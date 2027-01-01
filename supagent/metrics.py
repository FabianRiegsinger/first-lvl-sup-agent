"""Kennzahlen aus den gespeicherten Vorgängen."""
import json
import time
from collections import Counter, defaultdict

import numpy as np
import psutil

from . import mail
from .db import Db

DAY = 86400
SHORT = {"unsicher": "Keine sichere Antwort", "immer_weiterleiten": "Heikle Kategorie", "keine_wissensbasis": "Kein Wissen vorhanden",
         "nicht_geholfen": "Antwort hat nicht geholfen", "fehler": "Technischer Fehler"}


def pct(values, q):
    values = [v for v in values if v is not None]
    return float(np.percentile(values, q)) if len(values) else None


def rate(hits: int, total: int):
    return hits / total if total else None


def kpis(rows: list[dict], errors: int) -> dict:
    n = len(rows)
    answered = [r for r in rows if r["answered"]]
    rated = [r for r in rows if r["feedback"] is not None]
    reviewed = [r for r in answered if r["review"] is not None]
    total_ms = [r["ms_total"] for r in rows]
    solved = [(r["resolved_at"] - r["created_at"]) / 3600 for r in rows if r["resolved_at"]]
    return {
        "questions": n,
        "answered": len(answered),
        "answer_rate": rate(len(answered), n),
        # selbst gelöst: beantwortet und nicht als unbrauchbar gemeldet
        "deflection": rate(sum(r["feedback"] != 0 for r in answered), n),
        "escalated": sum(r["reason"] is not None for r in rows),
        "helpful": rate(sum(r["feedback"] for r in rated), len(rated)), "rated": len(rated),
        "precision": rate(sum(r["review"] for r in reviewed), len(reviewed)), "reviewed": len(reviewed),
        "confidence": float(np.mean([r["confidence"] for r in rows])) if n else None,
        "p50": pct(total_ms, 50), "p95": pct(total_ms, 95), "p99": pct(total_ms, 99),
        "error_rate": rate(errors, n + errors),
        "resolution_hours": pct(solved, 50),
        "open": sum(r["status"] == "escalated" for r in rows),
        "clients": len({r["client_id"] for r in rows}),
        "fallback_rate": rate(sum(r["mode"] != "semantisch" for r in rows), n),
        "qwen_rate": rate(sum(r["category_source"] == "qwen" for r in rows), n),
    }


def report(db: Db, days: int, client: str = "", category: str = "") -> dict:
    now = time.time()
    today = time.mktime((*time.localtime(now)[:3], 0, 0, 0, 0, 0, -1))
    start = today - (days - 1) * DAY
    where, args = "", []
    for column, value in (("client_id", client), ("category", category)):
        if value:
            where += f" AND {column}=?"
            args.append(value)
    both = db.all("SELECT * FROM tickets WHERE created_at>=?" + where, start - days * DAY, *args)
    rows = [r for r in both if r["created_at"] >= start]
    errors = db.all("SELECT ts FROM events WHERE kind='anfrage' AND ts>=?", start - days * DAY) if not where else []

    by_day = defaultdict(list)
    for r in rows:
        by_day[time.strftime("%Y-%m-%d", time.localtime(r["created_at"]))].append(r)
    daily = []
    for i in range(days):
        key = time.strftime("%Y-%m-%d", time.localtime(start + i * DAY + DAY / 2))  # Mittag: unempfindlich gegen Zeitumstellung
        d = by_day.get(key, [])
        ms = [r["ms_total"] for r in d]
        conf = [r["confidence"] for r in d]
        daily.append({"day": key, "answered": sum(r["answered"] for r in d), "escalated": sum(not r["answered"] for r in d),
                      "p50": pct(ms, 50), "p95": pct(ms, 95), "confidence": float(np.mean(conf)) if conf else None})

    categories = []
    for name, group in Counter(r["category"] for r in rows).most_common():
        g = [r for r in rows if r["category"] == name]
        categories.append({"name": name, "questions": group, "answer_rate": rate(sum(r["answered"] for r in g), group)})
    usage = []
    counts = {r["kb_id"]: r for r in db.all(
        "SELECT kb_id, COUNT(*) n, SUM(feedback=1) up, SUM(feedback=0) down, SUM(review=0) wrong, MAX(created_at) last "
        "FROM tickets WHERE kb_id IS NOT NULL AND created_at>=? GROUP BY kb_id", start)}
    for e in db.knowledge(active_only=False):
        c = counts.get(e["id"], {})
        usage.append({"id": e["id"], "uses": c.get("n", 0), "up": c.get("up") or 0, "down": c.get("down") or 0,
                      "wrong": c.get("wrong") or 0, "last": c.get("last")})
    stage = {s: {"p50": pct([r[f"ms_{s}"] for r in rows], 50), "p95": pct([r[f"ms_{s}"] for r in rows], 95)}
             for s in ("classify", "embed", "search")}
    return {
        "now": kpis(rows, sum(e["ts"] >= start for e in errors)),
        "before": kpis([r for r in both if r["created_at"] < start], sum(e["ts"] < start for e in errors)),
        "daily": daily, "categories": categories, "stages": stage, "usage": usage,
        "reasons": [{"name": SHORT.get(k, k), "count": v} for k, v in Counter(r["reason"] for r in rows if r["reason"]).most_common()],
        "confidence": np.histogram([r["confidence"] for r in rows], bins=10, range=(0, 1))[0].tolist(),
        "hours": [Counter(time.localtime(r["created_at"]).tm_hour for r in rows).get(h, 0) for h in range(24)],
    }


def sample(cfg, db: Db):
    db.insert("samples", ts=time.time(), cpu=psutil.cpu_percent(), ram=psutil.virtual_memory().percent,
              disk=psutil.disk_usage(cfg.data_dir).percent)


def system(cfg, db: Db, agent, started: float) -> dict:
    since = time.time() - DAY
    box = {r["state"]: r["n"] for r in db.all("SELECT state, COUNT(*) n FROM outbox GROUP BY state")}
    delay = [r["d"] for r in db.all("SELECT sent_at-created_at d FROM outbox WHERE state='sent' AND created_at>=?", since - 6 * DAY)]
    return {
        "uptime_s": time.time() - started, "trained_at": agent.trained_at, "threshold": agent.threshold,
        "modes": list(agent.index.vectors) if agent.index else [], "llm": agent.llm.status(),
        "models": {"classify": cfg.llm.classify_model, "embed": cfg.llm.embed_model},
        "cpu": psutil.cpu_percent(), "ram": psutil.virtual_memory().percent, "disk": psutil.disk_usage(cfg.data_dir).percent,
        "samples": db.all("SELECT CAST(ts/900 AS INT)*900 t, AVG(cpu) cpu, AVG(ram) ram FROM samples WHERE ts>=? GROUP BY 1 ORDER BY 1", since),
        "mail": {"configured": mail.configured(cfg), "pending": box.get("pending", 0), "sent": box.get("sent", 0),
                 "failed": box.get("failed", 0), "delay_p50_s": pct(delay, 50)},
        "outbox": db.all("SELECT id, ticket_id, recipient, subject, state, attempts, error, created_at FROM outbox "
                         "WHERE state!='sent' ORDER BY id DESC LIMIT 50"),
        "events": db.all("SELECT * FROM events ORDER BY ts DESC LIMIT 30"),
        "clients": db.all("SELECT c.id, c.name, c.platform, c.last_ip, c.last_seen, c.active, COUNT(t.id) questions "
                          "FROM clients c LEFT JOIN tickets t ON t.client_id=c.id GROUP BY c.id ORDER BY c.last_seen DESC"),
    }


def prometheus(db: Db, agent) -> str:
    """Zähler für ein vorhandenes Prometheus. Ohne Frageninhalte."""
    out = ["# TYPE supagent_tickets gauge"]
    for r in db.all("SELECT category, answered, COUNT(*) n FROM tickets GROUP BY 1, 2"):
        out.append(f'supagent_tickets{{category={json.dumps(r["category"])},answered="{r["answered"]}"}} {r["n"]}')
    ms = [r["ms_total"] for r in db.all("SELECT ms_total FROM tickets WHERE created_at>=? AND ms_total IS NOT NULL", time.time() - 3600)]
    out += ["# TYPE supagent_latency_ms gauge"] + [f'supagent_latency_ms{{quantile="0.{q}"}} {pct(ms, q) or 0}' for q in (50, 95, 99)]
    out.append("# TYPE supagent_outbox gauge")
    out += [f'supagent_outbox{{state="{r["state"]}"}} {r["n"]}' for r in db.all("SELECT state, COUNT(*) n FROM outbox GROUP BY 1")]
    for name, sql in (("open_tickets", "SELECT COUNT(*) n FROM tickets WHERE status='escalated'"),
                      ("knowledge_entries", "SELECT COUNT(*) n FROM kb WHERE active=1"),
                      ("errors", "SELECT COUNT(*) n FROM events")):
        out += [f"# TYPE supagent_{name} gauge", f"supagent_{name} {db.one(sql)['n']}"]
    out += ["# TYPE supagent_semantic_mode gauge", f"supagent_semantic_mode {int(bool(agent.index and 'semantisch' in agent.index.vectors and agent.llm.available))}"]
    return "\n".join(out) + "\n"
