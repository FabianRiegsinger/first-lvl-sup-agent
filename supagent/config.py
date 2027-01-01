"""Konfiguration aus YAML. Geheimnisse kommen aus der Umgebung oder aus data/secrets.json."""
import json
import os
import secrets
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # Tippfehler in der Konfiguration fallen sofort auf


class Server(Strict):
    name: str = "Support-Agent"
    host: str = "0.0.0.0"
    port: int = 8000
    discovery_port: int = 8477  # 0 schaltet die Suche im WLAN ab
    tls_cert: str | None = None
    tls_key: str | None = None
    questions_per_minute: int = 30  # je Client


class Llm(Strict):
    enabled: bool = True
    url: str = "http://127.0.0.1:11434"
    classify_model: str = "qwen3:1.7b"
    embed_model: str = "qwen3-embedding:0.6b"
    timeout_s: float = 20
    max_wait_s: float = 4  # bei Andrang so lange auf Qwen warten, dann ordnet der trainierte Agent zu
    retry_after_s: float = 30  # nach einem Ausfall so lange ohne Sprachmodell arbeiten


class Agent(Strict):
    threshold: float = Field(0.7, ge=0, le=1)
    mismatch_penalty: float = Field(0.15, ge=0, le=1)
    target_precision: float = Field(0.95, ge=0, le=1)
    cases_file: str = "wissen/testfragen.yaml"  # Fragen mit bekanntem Ergebnis für Kalibrierung und Evaluation


class Mail(Strict):
    host: str | None = None
    port: int = 587
    security: str = Field("starttls", pattern="^(starttls|ssl|none)$")
    user: str | None = None
    sender: str = "support-agent@localhost"
    recipients: list[str] = []
    routing: dict[str, list[str]] = {}  # Kategorie -> eigene Empfänger statt der allgemeinen
    max_attempts: int = 8


class Category(Strict):
    description: str
    priority: str = Field("normal", pattern="^(niedrig|normal|hoch)$")
    always_escalate: bool = False
    examples: list[str] = []


class Config(Strict):
    data_dir: str = "data"
    retention_days: int = 180  # danach werden Fragen und Metadaten gelöscht; 0 = nie
    server: Server = Server()
    llm: Llm = Llm()
    agent: Agent = Agent()
    mail: Mail = Mail()
    categories: dict[str, Category]
    admin_token: str = ""
    enroll_code: str = ""
    smtp_password: str = ""

    def recipients_for(self, category: str) -> list[str]:
        return self.mail.routing.get(category) or self.mail.recipients


def load(path: str | None = None) -> Config:
    file = Path(path or os.environ.get("SUPAGENT_CONFIG", "config/config.yaml"))
    if not file.exists():
        file = Path("config/config.example.yaml")
    cfg = Config(**yaml.safe_load(file.read_text("utf-8")))
    if "SUPAGENT_LLM_URL" in os.environ:
        cfg.llm.url = os.environ["SUPAGENT_LLM_URL"]
    unknown = set(cfg.mail.routing) - set(cfg.categories)
    if unknown:
        raise ValueError(f"mail.routing nennt unbekannte Kategorien: {sorted(unknown)}")
    if "sonstiges" not in cfg.categories:
        raise ValueError("Die Kategorie 'sonstiges' muss vorhanden sein")

    data = Path(cfg.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    store = data / "secrets.json"
    saved = json.loads(store.read_text()) if store.exists() else {}
    if not saved:
        saved = {"admin_token": secrets.token_urlsafe(24), "enroll_code": secrets.token_hex(5)}
        fd = os.open(store, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(saved, f)
    cfg.admin_token = os.environ.get("SUPAGENT_ADMIN_TOKEN") or saved["admin_token"]
    cfg.enroll_code = os.environ.get("SUPAGENT_ENROLL_CODE") or saved["enroll_code"]
    cfg.smtp_password = os.environ.get("SUPAGENT_SMTP_PASSWORD", "")
    return cfg
