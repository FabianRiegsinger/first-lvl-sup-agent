"""Zugriff auf freie Modelle (Qwen) über einen lokalen Ollama-Server."""
import json
import threading
import time

import httpx
import numpy as np

from .config import Config


class LlmUnavailable(Exception):
    pass


class Llm:
    def __init__(self, cfg: Config, on_error=lambda kind, msg: None, transport=None):
        self.cfg = cfg.llm
        self.on_error = on_error
        self._http = httpx.Client(base_url=self.cfg.url, timeout=self.cfg.timeout_s, transport=transport, trust_env=False)
        self._down_until = 0.0
        self._lock = threading.Lock()
        self._turn = threading.Lock()

    @property
    def available(self) -> bool:
        return self.cfg.enabled and time.monotonic() >= self._down_until

    def _post(self, path: str, body: dict, wait: float) -> dict:
        # Ein Aufruf nach dem anderen: laufen beide Modelle zugleich auf einer CPU, bremsen sie sich
        # gegenseitig auf ein Vielfaches aus. Warten zählt nicht als Ausfall.
        if not self._turn.acquire(timeout=wait):
            raise LlmUnavailable("Andrang")
        try:
            return self._send(path, body)
        finally:
            self._turn.release()

    def _send(self, path: str, body: dict) -> dict:
        if not self.available:
            raise LlmUnavailable("Sprachmodell pausiert")
        try:
            r = self._http.post(path, json=body)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as e:
            # Nicht jede weitere Frage auf denselben Ausfall warten lassen
            with self._lock:
                self._down_until = time.monotonic() + self.cfg.retry_after_s
            self.on_error("llm", f"{type(e).__name__}: {e}")
            raise LlmUnavailable(str(e)) from e

    def classify(self, question: str, system: str, categories: list[str]) -> str:
        data = self._chat(question, system, categories)
        try:
            category = json.loads(data["message"]["content"])["category"]
        except (KeyError, ValueError, TypeError) as e:
            self.on_error("llm", f"Unlesbare Klassifikation: {str(data)[:200]}")
            raise LlmUnavailable("unlesbare Antwort") from e
        if category not in categories:
            raise LlmUnavailable("unbekannte Kategorie")
        return category

    def _chat(self, question, system, categories) -> dict:
        return self._post("/api/chat", {
            "model": self.cfg.classify_model, "stream": False, "think": False, "keep_alive": "60m",
            "options": {"temperature": 0, "num_predict": 40},
            "format": {"type": "object", "properties": {"category": {"type": "string", "enum": categories}},
                       "required": ["category"]},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": question}]}, self.cfg.max_wait_s)

    def embed(self, texts: list[str]) -> np.ndarray:
        out = []
        for i in range(0, len(texts), 16):
            out += self._post("/api/embed", {"model": self.cfg.embed_model, "input": texts[i:i + 16],
                                             "keep_alive": "60m"}, self.cfg.timeout_s)["embeddings"]
        v = np.asarray(out, dtype=np.float32)
        return v / np.linalg.norm(v, axis=1, keepdims=True)

    def status(self) -> dict:
        if not self.cfg.enabled:
            return {"state": "aus", "missing": []}
        try:
            r = self._http.get("/api/tags", timeout=3)
            r.raise_for_status()
            names = {m["name"] for m in r.json()["models"]}
        except (httpx.HTTPError, ValueError, KeyError):
            return {"state": "nicht erreichbar", "missing": []}
        missing = [m for m in (self.cfg.classify_model, self.cfg.embed_model) if m not in names]
        return {"state": "Modell fehlt" if missing else "bereit", "missing": missing}
