"""Evaluation gegen Testfragen mit bekannter richtiger Antwort."""
import json
import time
from pathlib import Path

import numpy as np
import yaml
from sklearn.metrics import confusion_matrix, f1_score

from .agent import Agent


def load_cases(path: str | Path, agent: Agent) -> list[dict]:
    cases = yaml.safe_load(Path(path).read_text("utf-8"))
    known = {e["id"] for e in agent.db.knowledge()}
    for c in cases:
        if c["category"] not in agent.cfg.categories:
            raise ValueError(f"Unbekannte Kategorie in Testfrage: {c}")
        if c["split"] not in ("tune", "test"):
            raise ValueError(f"split muss tune oder test sein: {c}")
    # Fragen zu gelöschten Einträgen würden sonst als Fehler des Agenten zählen
    return [c for c in cases if c["kb"] is None or c["kb"] in known]


def ratio(a: int, b: int) -> float | None:
    return a / b if b else None


def decisions(rows: list[dict], threshold: float, penalty: float) -> dict:
    """Ergebnis bei einer gedachten Schwelle; nutzt dieselbe Regel wie Agent.ask."""
    answered = [r for r in rows if not r["forced"] and r["confidence"] >= min(1.0, threshold + (penalty if r["mismatch"] else 0))]
    correct = sum(r["kb"] is not None and r["top"][0] == r["kb"] for r in answered)
    solvable = sum(r["kb"] is not None for r in rows)
    wrong_outside = sum(r["kb"] is None for r in answered)
    outside = len(rows) - solvable
    return {"threshold": round(threshold, 2), "precision": ratio(correct, len(answered)), "coverage": ratio(correct, solvable),
            "answer_rate": ratio(len(answered), len(rows)), "false_answer_rate": ratio(wrong_outside, outside),
            "success": ratio(correct + outside - wrong_outside, len(rows))}


def calibration_error(rows: list[dict], bins: int = 5) -> float:
    p = np.array([r["confidence"] for r in rows])
    ok = np.array([r["kb"] is not None and r["top"][0] == r["kb"] for r in rows], float)
    which = np.minimum((p * bins).astype(int), bins - 1)
    return float(sum(abs(p[which == b].mean() - ok[which == b].mean()) * (which == b).mean() for b in range(bins) if (which == b).any()))


def summarize(rows: list[dict], threshold: float, penalty: float, categories: list[str]) -> dict:
    inside = [r for r in rows if r["kb"] is not None]
    ranks = [r["top"].index(r["kb"]) + 1 if r["kb"] in r["top"] else 0 for r in inside]
    truth, found = [r["category"] for r in rows], [r["found_category"] for r in rows]
    latency = [r["ms"] for r in rows]
    return {
        "cases": len(rows), **decisions(rows, threshold, penalty),
        "category_accuracy": float(np.mean([a == b for a, b in zip(truth, found)])),
        "category_f1": float(f1_score(truth, found, average="macro", labels=sorted(set(truth)), zero_division=0)),
        "hit1": ratio(sum(r == 1 for r in ranks), len(ranks)), "hit3": ratio(sum(r > 0 for r in ranks), len(ranks)),
        "mrr": float(np.mean([1 / r if r else 0 for r in ranks])) if ranks else None,
        "calibration_error": calibration_error(rows),
        "ms_p50": float(np.percentile(latency, 50)), "ms_p95": float(np.percentile(latency, 95)),
        "confusion": {"labels": categories, "matrix": confusion_matrix(truth, found, labels=categories).tolist()},
    }


def evaluate(agent: Agent, path: str | Path | None = None, save: bool = True) -> dict:
    cfg, threshold = agent.cfg, agent.threshold
    categories, penalty = list(cfg.categories), cfg.agent.mismatch_penalty
    rows = []
    for c in load_cases(path or cfg.agent.cases_file, agent):
        r = agent.ask(c["question"], threshold=threshold)
        rows.append({**c, "found_category": r.category, "source": r.category_source, "mode": r.mode,
                     "confidence": r.confidence, "top": [x["kb_id"] for x in r.candidates] or [None],
                     "mismatch": r.threshold > threshold, "forced": r.reason in ("immer_weiterleiten", "keine_wissensbasis"),
                     "answered": r.answered, "ms": r.ms["total"],
                     "ok": r.kb_id == c["kb"]})
    tune, test = ([r for r in rows if r["split"] == s] for s in ("tune", "test"))
    if not tune or not test:
        raise ValueError("Die Testfragen brauchen beide Gruppen: tune und test")
    steps = [i / 20 for i in range(20)]
    good = [d for d in (decisions(tune, t, penalty) for t in steps)
            if d["precision"] is not None and d["precision"] >= cfg.agent.target_precision]
    best = max(good, key=lambda d: (d["coverage"] or 0, d["threshold"]), default=None)
    metrics = {**summarize(test, threshold, penalty, categories),
               "sweep": [decisions(test, t, penalty) for t in steps],
               "recommended_threshold": best["threshold"] if best else None}
    config = {"classify": cfg.llm.classify_model if any(r["source"] == "qwen" for r in rows) else "trainiert",
              "embed": cfg.llm.embed_model if any(r["mode"] == "semantisch" for r in rows) else "wortbasiert",
              "entries": len(agent.db.knowledge()), "fallbacks": sum(r["source"] != "qwen" for r in rows)}
    run = {"created_at": time.time(), "config": config, "metrics": metrics, "details": rows}
    if save:
        agent.db.insert("eval_runs", created_at=run["created_at"],
                        **{k: json.dumps(run[k], ensure_ascii=False) for k in ("config", "metrics", "details")})
    return run
