import json
import shutil
import smtplib
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from supagent import mail
from supagent.cli import import_file
from supagent.config import load
from supagent.db import Db
from supagent.llm import Llm
from supagent.server import create_app

ROOT = Path(__file__).parent.parent


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    shutil.copy(ROOT / "config/config.example.yaml", tmp_path / "config.yaml")
    shutil.copytree(ROOT / "wissen", tmp_path / "wissen")
    monkeypatch.chdir(tmp_path)
    c = load("config.yaml")
    c.llm.enabled = False
    c.server.discovery_port = 0
    c.agent.threshold = 0.4
    c.mail.recipients = ["a@example.org", "b@example.org"]
    return c


@pytest.fixture
def db(cfg):
    d = Db("data/test.db")
    import_file(cfg, d, "wissen/beispiel.yaml")
    return d


@pytest.fixture
def web(cfg, db):
    with TestClient(create_app(cfg, db)) as c:
        yield c


def key(web, cfg, name="PC"):
    r = web.post("/api/clients", json={"code": cfg.enroll_code, "name": name, "platform": "Linux arm64"})
    return {"Authorization": "Bearer " + r.json()["key"]}


def admin(cfg):
    return {"Authorization": "Bearer " + cfg.admin_token}


def ask(web, h, q, **more):
    r = web.post("/api/questions", json={"question": q, **more}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_known_question_gets_verbatim_answer_and_no_mail(web, cfg, db):
    r = ask(web, key(web, cfg), "Im Drucker klemmt Papier")
    assert r["status"] == "answered"
    assert r["answer"] == next(e["answer"] for e in db.knowledge() if e["id"] == "papierstau")
    assert db.all("SELECT * FROM outbox") == []


def test_unknown_question_goes_to_every_recipient_with_metadata(web, cfg, db):
    r = ask(web, key(web, cfg, "Empfang"), "Wann hat die Kantine geöffnet?", contact="x@example.org", meta={"rechner": "pc-7"})
    assert r["status"] == "escalated" and r["answer"] is None
    box = db.all("SELECT * FROM outbox")
    assert [m["recipient"] for m in box] == ["a@example.org", "b@example.org"]
    for part in ("Wann hat die Kantine geöffnet?", "Empfang", "Linux arm64", "pc-7", "x@example.org", r["ticket"]):
        assert part in box[0]["body"]
    assert box[0]["reply_to"] == "x@example.org"


def test_security_is_always_escalated_with_own_routing(web, cfg, db):
    cfg.mail.routing = {"sicherheit": ["ciso@example.org"]}
    ask(web, key(web, cfg), "Ich habe auf einen Phishing-Link geklickt")
    (m,) = db.all("SELECT * FROM outbox")
    assert m["recipient"] == "ciso@example.org" and "DRINGEND" in m["subject"]


def test_negative_feedback_escalates_once(web, cfg, db):
    h = key(web, cfg)
    t = ask(web, h, "Im Drucker klemmt Papier")["ticket"]
    for _ in range(2):
        r = web.post(f"/api/questions/{t}/feedback", json={"helpful": False}, headers=h).json()
    assert r["status"] == "escalated"
    assert len(db.all("SELECT * FROM outbox")) == 2  # zwei Empfänger, nicht vier Mails


def test_access_control(web, cfg):
    a, b = key(web, cfg, "A"), key(web, cfg, "B")
    t = ask(web, a, "Im Drucker klemmt Papier")["ticket"]
    assert web.get(f"/api/questions/{t}", headers=b).status_code == 404
    assert web.post("/api/questions", json={"question": "Hallo Welt"}).status_code == 401
    assert web.post("/api/clients", json={"code": "falsch", "name": "x"}).status_code == 403
    for path in ("metrics", "system", "tickets", "knowledge", "knowledge.yaml", "evaluations"):
        assert web.get("/api/admin/" + path, headers=a).status_code == 401, path
    assert web.get("/metrics").status_code == 401
    (c,) = [c for c in web.get("/api/admin/system", headers=admin(cfg)).json()["clients"] if c["name"] == "A"]
    web.put(f"/api/admin/clients/{c['id']}", json={"active": False}, headers=admin(cfg))
    assert web.get(f"/api/questions/{t}", headers=a).status_code == 401


def test_rate_limit(cfg, db):
    cfg.server.questions_per_minute = 2
    with TestClient(create_app(cfg, db)) as web:
        h = key(web, cfg)
        codes = [web.post("/api/questions", json={"question": "Im Drucker klemmt Papier"}, headers=h).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_agent_error_still_reaches_humans(web, cfg, db, monkeypatch):
    monkeypatch.setattr(web.app.state.agent, "ask", lambda q: 1 / 0)
    assert ask(web, key(web, cfg), "Im Drucker klemmt Papier")["status"] == "escalated"
    assert len(db.all("SELECT * FROM outbox")) == 2
    assert web.get("/api/admin/metrics", headers=admin(cfg)).json()["now"]["error_rate"] == 0.5


def test_learning_from_resolution(web, cfg, db):
    h, q = key(web, cfg), "Bitte Port 8443 in der Firewall öffnen"
    t = ask(web, h, q)
    assert t["status"] == "escalated"
    web.post(f"/api/admin/tickets/{t['ticket']}/resolve", json={"answer": "Formular F7"}, headers=admin(cfg))
    r = web.get(f"/api/questions/{t['ticket']}", headers=h).json()
    assert (r["status"], r["answer"], r["answered_by"]) == ("resolved", "Formular F7", "mensch")
    before = web.app.state.agent.trained_at
    r = web.put("/api/admin/knowledge", headers=admin(cfg), json={"category": "netzwerk", "title": "Firewall-Port freigeben", "answer": "Formular F7", "questions": [q]})
    assert r.status_code == 200
    for _ in range(100):
        if web.app.state.agent.trained_at != before:
            break
        time.sleep(0.05)
    assert ask(web, h, q)["answer"] == "Formular F7"


class FakeSmtp:
    sent, fail = [], False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def send_message(self, m):
        if FakeSmtp.fail:
            raise smtplib.SMTPServerDisconnected("weg")
        FakeSmtp.sent.append(m)


def stop_worker(web):
    """Der Server verschickt im Hintergrund selbst; der Test steuert den Versand allein."""
    web.app.state.worker.stop()
    web.app.state.worker.join(5)
    assert not web.app.state.worker.is_alive()


def test_simultaneous_delivery_sends_each_mail_once(web, cfg, db, monkeypatch):
    both_read = threading.Barrier(2)
    FakeSmtp.sent, FakeSmtp.fail = [], False
    monkeypatch.setattr(mail, "connect", lambda c: FakeSmtp())
    ask(web, key(web, cfg), "Wann hat die Kantine geöffnet?")
    stop_worker(web)
    cfg.mail.host = "smtp.example.org"
    original = db.all

    def read_together(sql, *args):
        rows = original(sql, *args)
        if "FROM outbox WHERE state='pending'" in sql:
            both_read.wait(5)
        return rows
    monkeypatch.setattr(db, "all", read_together)
    threads = [threading.Thread(target=mail.Worker(cfg, db).deliver) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    assert sorted(m["To"] for m in FakeSmtp.sent) == ["a@example.org", "b@example.org"]


def test_mail_retries_until_sent(web, cfg, db, monkeypatch):
    monkeypatch.setattr(mail, "connect", lambda c: FakeSmtp())
    FakeSmtp.sent, FakeSmtp.fail = [], True
    ask(web, key(web, cfg), "Zeile eins\nBcc: boese@example.org\nKantine")
    stop_worker(web)
    cfg.mail.host = "smtp.example.org"
    w = mail.Worker(cfg, db)
    w.deliver()
    assert {m["state"] for m in db.all("SELECT state FROM outbox")} == {"pending"}
    FakeSmtp.fail = False
    db.run("UPDATE outbox SET next_try=0")
    w.deliver()
    w.deliver()
    assert sorted(m["To"] for m in FakeSmtp.sent) == ["a@example.org", "b@example.org"]
    assert FakeSmtp.sent[0]["Bcc"] is None


def test_mail_waits_until_recipients_are_configured(web, cfg, db, monkeypatch):
    monkeypatch.setattr(mail, "connect", lambda c: FakeSmtp())
    FakeSmtp.sent, FakeSmtp.fail, cfg.mail.recipients = [], False, []
    ask(web, key(web, cfg), "Wann hat die Kantine geöffnet?")
    stop_worker(web)
    w = mail.Worker(cfg, db)
    w.deliver()
    assert FakeSmtp.sent == []
    cfg.mail.host, cfg.mail.recipients = "smtp.example.org", ["c@example.org"]
    w.deliver()
    assert [m["To"] for m in FakeSmtp.sent] == ["c@example.org"]


def fake_ollama(category, calls):
    def handle(req):
        calls.append(req.url.path)
        if category is None:
            return httpx.Response(500)
        if req.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": json.dumps({"category": category})}})
        texts = json.loads(req.content)["input"]
        # einfache Buchstabenvektoren: gleiche Texte sind gleich, das genügt hier
        return httpx.Response(200, json={"embeddings": [[t.lower().count(c) + 0.01 for c in "abcdefghijklmnopqrstuvwxyz"] for t in texts]})
    return httpx.MockTransport(handle)


def test_qwen_classifies_first(cfg, db):
    cfg.llm.enabled, calls = True, []
    with TestClient(create_app(cfg, db, Llm(cfg, transport=fake_ollama("sicherheit", calls)))) as web:
        calls.clear()
        assert ask(web, key(web, cfg), "Im Drucker klemmt Papier")["category"] == "sicherheit"
    assert calls[:2] == ["/api/chat", "/api/embed"]
    assert db.one("SELECT * FROM tickets")["category_source"] == "qwen"


def test_qwen_outage_falls_back_and_pauses(cfg, db):
    cfg.llm.enabled, calls = True, []
    with TestClient(create_app(cfg, db, Llm(cfg, transport=fake_ollama(None, calls)))) as web:
        h = key(web, cfg)
        calls.clear()
        for _ in range(3):
            assert ask(web, h, "Im Drucker klemmt Papier")["status"] == "answered"
    assert len(calls) <= 1
    assert db.one("SELECT * FROM tickets")["category_source"] == "trainiert"


def test_rush_uses_trained_classifier_without_pausing_qwen(cfg, db):
    cfg.llm.enabled, cfg.llm.max_wait_s, cfg.llm.timeout_s = True, 0.05, 0.05
    llm = Llm(cfg, transport=fake_ollama("drucker", []))
    with TestClient(create_app(cfg, db, llm)) as web:
        h = key(web, cfg)
        with llm._turn:
            ask(web, h, "Im Drucker klemmt Papier")
        ask(web, h, "Im Drucker klemmt Papier")
    assert [t["category_source"] for t in db.all("SELECT * FROM tickets ORDER BY created_at")] == ["trainiert", "qwen"]
    assert llm.available


def test_evaluation_matches_live_decisions(web, cfg, db):
    from supagent.evaluate import evaluate
    run = evaluate(web.app.state.agent)
    m, test = run["metrics"], [d for d in run["details"] if d["split"] == "test"]
    assert m["cases"] == len(test) == 49
    answered = [d for d in test if d["answered"]]
    assert m["answer_rate"] == len(answered) / len(test)
    assert m["precision"] == sum(d["ok"] for d in answered) / len(answered)
    assert m["precision"] > 0.9 and m["hit1"] > 0.7


def test_old_data_is_deleted(web, cfg, db):
    ask(web, key(web, cfg), "Wann hat die Kantine geöffnet?")
    db.run("UPDATE tickets SET created_at=created_at-200*86400")
    db.run("UPDATE outbox SET created_at=created_at-200*86400")
    db.purge(180)
    assert db.all("SELECT * FROM tickets") == db.all("SELECT * FROM outbox") == []
