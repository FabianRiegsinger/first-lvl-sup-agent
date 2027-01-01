"""HTTP-Schnittstelle, Hintergrundarbeiten und Suche im WLAN."""
import hashlib
import hmac
import json
import re
import secrets
import socket
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import confluence, mail, metrics
from .agent import Agent
from .config import Config
from .db import Db
from .evaluate import evaluate
from .llm import Llm

STATIC = Path(__file__).parent / "static"


class Enroll(BaseModel):
    code: str = Field(max_length=100)
    name: str = Field(min_length=1, max_length=80)
    platform: str = Field("", max_length=120)


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    contact: str = Field("", max_length=200)
    meta: dict[str, str] = {}


class Feedback(BaseModel):
    helpful: bool


class Review(BaseModel):
    correct: bool


class Resolution(BaseModel):
    answer: str = Field(min_length=1, max_length=10000)


class Entry(BaseModel):
    id: str = Field("", max_length=80)
    category: str
    title: str = Field(min_length=3, max_length=200)
    answer: str = Field(min_length=1, max_length=10000)
    questions: list[str] = Field(min_length=1, max_length=200)
    active: bool = True


class ImportRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    user: str = Field("", max_length=200)
    token: str = Field("", max_length=2000)
    children: bool = True


class Drafts(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000)
    accept: bool


class Threshold(BaseModel):
    value: float = Field(ge=0, le=1)


class Active(BaseModel):
    active: bool


def sha(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Limiter:
    def __init__(self, per_minute: int):
        self.per_minute, self.hits, self.lock = per_minute, defaultdict(deque), threading.Lock()

    def check(self, key: str):
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] < now - 60:
                q.popleft()
            if len(q) >= self.per_minute:
                raise HTTPException(429, "Zu viele Anfragen, bitte kurz warten")
            q.append(now)


def discovery(cfg: Config, stop: threading.Event):
    """Antwortet auf die Suche der Clients im selben Netz. Verrät nur Name und Port, keine Zugangsdaten."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("", cfg.server.discovery_port))
        s.settimeout(1)
        reply = json.dumps({"name": cfg.server.name, "port": cfg.server.port, "tls": bool(cfg.server.tls_cert)}).encode()
        while not stop.is_set():
            try:
                data, sender = s.recvfrom(64)
                if data == b"SUPAGENT?":
                    s.sendto(reply, sender)
            except OSError:
                continue


def create_app(cfg: Config, db: Db | None = None, llm: Llm | None = None) -> FastAPI:
    db = db or Db(Path(cfg.data_dir) / "supagent.db")
    llm = llm or Llm(cfg, on_error=db.event)
    agent = Agent(cfg, db, llm)
    worker = mail.Worker(cfg, db)
    train_lock, eval_lock, stop, started = threading.Lock(), threading.Lock(), threading.Event(), time.time()
    import_lock, importing = threading.Lock(), {"running": False}
    ask_limit, login_limit = Limiter(cfg.server.questions_per_minute), Limiter(10)

    def train():
        with train_lock:
            agent.train()

    def retrain():
        def job():
            try:
                train()
            except Exception as e:
                db.event("training", f"{type(e).__name__}: {e}")
        threading.Thread(target=job, daemon=True).start()

    def housekeeping():
        last_purge = 0.0
        while not stop.wait(60):
            try:
                metrics.sample(cfg, db)
                if time.time() - last_purge > metrics.DAY:
                    db.purge(cfg.retention_days)
                    last_purge = time.time()
                if agent.index and cfg.llm.enabled and "semantisch" not in agent.index.vectors and llm.status()["state"] == "bereit":
                    train()
            except Exception as e:
                db.event("wartung", f"{type(e).__name__}: {e}")

    @asynccontextmanager
    async def lifespan(_):
        train()
        # Modelle vorab laden, sonst wartet der erste Client mehrere Sekunden
        threading.Thread(target=agent.ask, args=("Aufwärmen",), daemon=True).start()
        worker.start()
        metrics.sample(cfg, db)
        threading.Thread(target=housekeeping, daemon=True).start()
        if cfg.server.discovery_port:
            threading.Thread(target=discovery, args=(cfg, stop), daemon=True).start()
        yield
        stop.set()
        worker.stop()

    app = FastAPI(title=cfg.server.name, lifespan=lifespan)
    app.state.agent, app.state.db, app.state.worker = agent, db, worker

    def bearer(request: Request) -> str:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        return token if scheme.lower() == "bearer" else ""

    def client(request: Request) -> dict:
        row = db.one("SELECT * FROM clients WHERE key_hash=? AND active=1", sha(bearer(request)))
        if not row:
            raise HTTPException(401, "Unbekannter oder gesperrter Client")
        db.run("UPDATE clients SET last_seen=?, last_ip=? WHERE id=?", time.time(), request.client.host, row["id"])
        return row

    def admin(request: Request):
        if not same(bearer(request), cfg.admin_token):
            login_limit.check(request.client.host)
            raise HTTPException(401, "Falscher Zugangscode")

    def ticket_or_404(ticket_id: str) -> dict:
        row = db.one("SELECT * FROM tickets WHERE id=?", ticket_id)
        if not row:
            raise HTTPException(404, "Ticket nicht gefunden")
        return row

    def own_ticket(ticket_id: str, c: dict = Depends(client)) -> dict:
        row = ticket_or_404(ticket_id)
        if row["client_id"] != c["id"]:
            raise HTTPException(404, "Ticket nicht gefunden")
        return row

    def public(t: dict) -> dict:
        return {"ticket": t["id"], "status": t["status"], "category": t["category"], "answer": t["resolution"] or t["answer"],
                "question": t["question"], "created_at": t["created_at"], "answered_by": "mensch" if t["resolution"] else "agent" if t["answer"] else None,
                "feedback": t["feedback"]}

    def escalate(ticket_id: str):
        t = ticket_or_404(ticket_id)
        mail.enqueue(cfg, db, t, db.one("SELECT * FROM clients WHERE id=?", t["client_id"]))

    # --- Clients ---------------------------------------------------------
    @app.get("/api/health")
    def health():
        return {"name": cfg.server.name, "ok": agent.index is not None}

    @app.post("/api/clients")
    def enroll(body: Enroll, request: Request):
        login_limit.check(request.client.host)
        if not same(body.code.strip(), cfg.enroll_code):
            raise HTTPException(403, "Falscher Anmeldecode")
        key, now = secrets.token_urlsafe(32), time.time()
        db.insert("clients", id=uuid.uuid4().hex, name=body.name.strip(), key_hash=sha(key), platform=body.platform,
                  created_at=now, last_seen=now, last_ip=request.client.host)
        return {"key": key}

    @app.post("/api/questions")
    def ask(body: Question, request: Request, c: dict = Depends(client)):
        ask_limit.check(c["id"])
        question = body.question.strip()
        meta = {k[:40]: v[:200] for k, v in list(body.meta.items())[:10]} | {"ip": request.client.host}
        row = dict(id=uuid.uuid4().hex, client_id=c["id"], created_at=time.time(), question=question,
                   contact=body.contact.strip() or None, meta=json.dumps(meta, ensure_ascii=False))
        try:
            r = agent.ask(question)
            row |= dict(category=r.category, category_source=r.category_source, priority=r.priority, kb_id=r.kb_id,
                        confidence=r.confidence, threshold=r.threshold, mode=r.mode,
                        candidates=json.dumps(r.candidates, ensure_ascii=False), answered=int(r.answered), reason=r.reason,
                        answer=r.answer, status="answered" if r.answered else "escalated",
                        **{f"ms_{k}": v for k, v in r.ms.items()})
        except Exception as e:  # auch bei einem Fehler im Agenten darf die Frage nicht verloren gehen
            db.event("anfrage", f"{type(e).__name__}: {e}")
            row |= dict(category="sonstiges", category_source="trainiert", priority="normal", confidence=0.0, threshold=0.0,
                        mode="wortbasiert", candidates="[]", answered=0, reason="fehler", status="escalated")
        with db.transaction():
            db.insert("tickets", **row)
            if not row["answered"]:
                escalate(row["id"])
        worker.wake.set()
        return public(ticket_or_404(row["id"]))

    @app.get("/api/questions/{ticket_id}")
    def status(t: dict = Depends(own_ticket)):
        return public(t)

    @app.post("/api/questions/{ticket_id}/feedback")
    def feedback(body: Feedback, t: dict = Depends(own_ticket)):
        with db.transaction():
            first = db.run("UPDATE tickets SET feedback=? WHERE id=? AND feedback IS NULL AND answered=1", int(body.helpful), t["id"])
            if first and not body.helpful:
                db.run("UPDATE tickets SET status='escalated', reason='nicht_geholfen' WHERE id=?", t["id"])
                escalate(t["id"])
        worker.wake.set()
        return public(ticket_or_404(t["id"]))

    # --- Verwaltung ------------------------------------------------------
    guard = [Depends(admin)]

    @app.get("/api/admin/metrics", dependencies=guard)
    def get_metrics(days: int = 7, client_id: str = "", category: str = ""):
        return metrics.report(db, max(1, min(days, 365)), client_id, category)

    @app.get("/api/admin/system", dependencies=guard)
    def get_system():
        return metrics.system(cfg, db, agent, started) | {"categories": list(cfg.categories), "name": cfg.server.name,
                                                          "target_precision": cfg.agent.target_precision}

    @app.get("/api/admin/tickets", dependencies=guard)
    def tickets(view: str = "alle", q: str = "", offset: int = 0):
        views = {"alle": "1", "offen": "t.status='escalated'", "ungeprueft": "t.answered=1 AND t.review IS NULL",
                 "schlecht": "(t.feedback=0 OR t.review=0)"}
        if view not in views:
            raise HTTPException(422, "Unbekannte Ansicht")
        rows = db.all(f"SELECT t.*, c.name client FROM tickets t JOIN clients c ON c.id=t.client_id WHERE {views[view]} "
                      "AND instr(lower(t.question), lower(?)) ORDER BY t.created_at DESC LIMIT 50 OFFSET ?", q, max(0, offset))
        for r in rows:
            r["candidates"], r["meta"] = json.loads(r["candidates"]), json.loads(r["meta"])
        return rows

    @app.post("/api/admin/tickets/{ticket_id}/review", dependencies=guard)
    def review(ticket_id: str, body: Review):
        ticket_or_404(ticket_id)
        db.run("UPDATE tickets SET review=? WHERE id=? AND answered=1", int(body.correct), ticket_id)
        retrain()
        return {"ok": True}

    @app.post("/api/admin/tickets/{ticket_id}/resolve", dependencies=guard)
    def resolve(ticket_id: str, body: Resolution):
        ticket_or_404(ticket_id)
        db.run("UPDATE tickets SET status='resolved', resolution=?, resolved_at=? WHERE id=?", body.answer.strip(), time.time(), ticket_id)
        return {"ok": True}

    @app.get("/api/admin/knowledge", dependencies=guard)
    def knowledge():
        return db.knowledge(active_only=False)

    @app.put("/api/admin/knowledge", dependencies=guard)
    def save(body: Entry):
        if body.category not in cfg.categories:
            raise HTTPException(422, "Unbekannte Kategorie")
        e = body.model_dump()
        e["questions"] = list(dict.fromkeys(q.strip() for q in e["questions"] if q.strip()))
        if not e["questions"]:
            raise HTTPException(422, "Mindestens eine Beispielfrage ist nötig")
        if not e["id"]:
            e["id"] = (re.sub(r"[^a-z0-9]+", "-", e["title"].lower()).strip("-")[:40] or "eintrag") + "-" + secrets.token_hex(3)
        db.save_entry(e)
        retrain()
        return {"id": e["id"]}

    def examples() -> list[str]:
        """Mitgelieferte Beispieleinträge, die noch unverändert aktiv sind."""
        path = Path("wissen/beispiel.yaml")
        if not path.exists():
            return []
        shipped = {e["id"]: e["answer"].strip() for e in yaml.safe_load(path.read_text("utf-8"))}
        return [e["id"] for e in db.knowledge() if shipped.get(e["id"]) == e["answer"]]

    @app.get("/api/admin/examples", dependencies=guard)
    def get_examples():
        return {"active": len(examples())}

    @app.delete("/api/admin/examples", dependencies=guard)
    def disable_examples():
        with db.transaction():
            for i in examples():
                db.run("UPDATE kb SET active=0, updated_at=? WHERE id=?", time.time(), i)
        retrain()
        return {"ok": True}

    @app.get("/api/admin/import", dependencies=guard)
    def import_state():
        return dict(importing)

    @app.post("/api/admin/import", dependencies=guard)
    def start_import(body: ImportRequest):
        try:
            source = confluence.Confluence(confluence.parse_link(body.url), body.user.strip(), body.token.strip())
        except confluence.ImportProblem as e:
            raise HTTPException(422, str(e))
        if not import_lock.acquire(blocking=False):
            raise HTTPException(409, "Es läuft schon ein Import")
        importing.clear()
        importing.update(running=True, done=0, total=None, added=0, known=0)

        def job():
            try:
                known = {e["id"] for e in db.knowledge(active_only=False)}
                result = confluence.run_import(source, body.children, known, lambda e: agent.describe(e["title"], e["answer"]),
                                               lambda e: db.save_entry({**e, "draft": True}), importing.update)
                importing.update(result, done=result["pages"], total=result["pages"])
            except confluence.ImportProblem as e:
                importing["error"] = str(e)
            except Exception as e:
                importing["error"] = "Unerwarteter Fehler, Einzelheiten unter System"
                db.event("import", f"{type(e).__name__}: {e}")
            finally:
                source.http.close()
                importing["running"] = False
                import_lock.release()
        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    @app.post("/api/admin/drafts", dependencies=guard)
    def decide_drafts(body: Drafts):
        with db.transaction():
            for i in body.ids:
                if body.accept:
                    db.run("UPDATE kb SET draft=0, updated_at=? WHERE id=? AND draft=1", time.time(), i)
                else:
                    db.run("DELETE FROM kb WHERE id=? AND draft=1", i)
        if body.accept:
            retrain()
        return {"ok": True}

    @app.get("/api/admin/knowledge.yaml", dependencies=guard)
    def export():
        keep = ("id", "category", "title", "questions", "answer")
        return PlainTextResponse(yaml.safe_dump([{k: e[k] for k in keep} for e in db.knowledge()], allow_unicode=True, sort_keys=False))

    @app.get("/api/admin/evaluations", dependencies=guard)
    def evaluations():
        rows = db.all("SELECT * FROM eval_runs ORDER BY id DESC LIMIT 30")
        for i, r in enumerate(rows):
            r["config"], r["metrics"] = json.loads(r["config"]), json.loads(r["metrics"])
            r["details"] = json.loads(r["details"]) if i == 0 else None
        return {"running": eval_lock.locked(), "runs": rows}

    @app.post("/api/admin/evaluations", dependencies=guard)
    def start_evaluation():
        if not eval_lock.acquire(blocking=False):
            raise HTTPException(409, "Es läuft schon eine Evaluation")

        def job():
            try:
                evaluate(agent)
            except Exception as e:
                db.event("evaluation", f"{type(e).__name__}: {e}")
            finally:
                eval_lock.release()
        threading.Thread(target=job, daemon=True).start()
        return {"ok": True}

    @app.put("/api/admin/threshold", dependencies=guard)
    def set_threshold(body: Threshold):
        db.set_setting("threshold", body.value)
        return {"ok": True}

    @app.put("/api/admin/clients/{client_id}", dependencies=guard)
    def set_client(client_id: str, body: Active):
        if not db.run("UPDATE clients SET active=? WHERE id=?", int(body.active), client_id):
            raise HTTPException(404, "Client nicht gefunden")
        return {"ok": True}

    @app.post("/api/admin/outbox/{mail_id}/retry", dependencies=guard)
    def retry(mail_id: int):
        db.run("UPDATE outbox SET state='pending', attempts=0, next_try=0 WHERE id=? AND state!='sent'", mail_id)
        worker.wake.set()
        return {"ok": True}

    @app.get("/metrics", dependencies=guard)
    def prom():
        return PlainTextResponse(metrics.prometheus(db, agent))

    # --- Oberfläche ------------------------------------------------------
    @app.middleware("http")
    async def headers(request: Request, call_next):
        r = await call_next(request)
        r.headers["X-Content-Type-Options"] = "nosniff"
        if not request.url.path.startswith("/docs"):
            r.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
        return r

    @app.get("/", include_in_schema=False)
    def chat_page():
        return FileResponse(STATIC / "chat.html")

    @app.get("/dashboard", include_in_schema=False)
    def dashboard_page():
        return FileResponse(STATIC / "dashboard.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
