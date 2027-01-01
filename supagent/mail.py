"""Weitergabe per Mail. Jede Mail liegt erst im Postausgang der Datenbank, damit keine verloren geht."""
import json
import re
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .config import Config
from .db import Db

ADDRESS = re.compile(r"^[^@\s<>,;\"]+@[^@\s<>,;\"]+$")
REASONS = {"unsicher": "Keine ausreichend sichere Antwort gefunden",
           "immer_weiterleiten": "Diese Kategorie geht immer an Menschen",
           "keine_wissensbasis": "Die Wissensdatenbank ist leer",
           "nicht_geholfen": "Die Antwort des Agenten hat nicht geholfen",
           "fehler": "Technischer Fehler im Agenten"}


def enqueue(cfg: Config, db: Db, ticket: dict, client: dict):
    meta = json.loads(ticket["meta"])
    lines = [
        ticket["question"], "", "-" * 40,
        f"Grund: {REASONS.get(ticket['reason'], ticket['reason'])}",
        f"Kategorie: {ticket['category']} (erkannt durch: {ticket['category_source']})",
        f"Priorität: {ticket['priority']}",
        f"Sicherheit des besten Treffers: {ticket['confidence']:.0%} (nötig: {ticket['threshold']:.0%})",
        f"Zeit: {time.strftime('%d.%m.%Y %H:%M:%S', time.localtime(ticket['created_at']))}",
        f"Client: {client['name']} ({client['platform'] or 'unbekannt'}), IP {meta.get('ip', '?')}",
        f"Kontakt: {ticket['contact'] or 'nicht angegeben'}",
        f"Ticket: {ticket['id']}",
    ]
    lines += [f"{k}: {v}" for k, v in meta.items() if k != "ip"]
    if ticket["answer"]:
        lines += ["", "Bereits gegebene Antwort:", ticket["answer"]]
    lines += ["", "Ähnlichste Einträge:"] + [f"- {c['title']} ({c['score']})" for c in json.loads(ticket["candidates"])]
    words = " ".join(ticket["question"].split())
    subject = f"[Support {ticket['id'][:8]}] {'DRINGEND ' if ticket['priority'] == 'hoch' else ''}{ticket['category']}: {words[:70]}"
    contact = ticket["contact"] if ticket["contact"] and ADDRESS.match(ticket["contact"]) else None
    now = time.time()
    for recipient in cfg.recipients_for(ticket["category"]) or [""]:
        # Ohne Empfänger bleibt die Mail sichtbar liegen, statt still zu verschwinden
        db.insert("outbox", ticket_id=ticket["id"], recipient=recipient, subject=subject, body="\n".join(lines),
                  reply_to=contact, next_try=now, created_at=now)


def connect(cfg: Config) -> smtplib.SMTP:
    m, tls = cfg.mail, ssl.create_default_context()
    smtp = smtplib.SMTP_SSL(m.host, m.port, timeout=20, context=tls) if m.security == "ssl" else smtplib.SMTP(m.host, m.port, timeout=20)
    try:
        if m.security == "starttls":
            smtp.starttls(context=tls)
        if m.user:
            smtp.login(m.user, cfg.smtp_password)
    except BaseException:
        smtp.close()
        raise
    return smtp


def build(cfg: Config, recipient: str, subject: str, body: str, reply_to: str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg.mail.sender, recipient, subject
    msg["Date"], msg["Message-ID"] = formatdate(localtime=True), make_msgid(domain="support-agent.local")
    msg["Auto-Submitted"] = "auto-generated"
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(body)
    return msg


def configured(cfg: Config) -> bool:
    return bool(cfg.mail.host and (cfg.mail.recipients or cfg.mail.routing))


class Worker(threading.Thread):
    def __init__(self, cfg: Config, db: Db):
        super().__init__(daemon=True, name="mail")
        self.cfg, self.db, self.wake, self.stopping = cfg, db, threading.Event(), False

    def run(self):
        while not self.stopping:
            try:
                self.deliver()
            except Exception as e:  # der Versand darf nie dauerhaft stehen bleiben
                self.db.event("mail", f"{type(e).__name__}: {e}")
            self.wake.wait(15)
            self.wake.clear()

    def stop(self):
        self.stopping = True
        self.wake.set()

    def deliver(self):
        if not configured(self.cfg):
            return
        for row in self.db.all("SELECT * FROM outbox WHERE state='pending' AND next_try<=? ORDER BY id LIMIT 50", time.time()):
            recipients = [row["recipient"]]
            if not row["recipient"]:  # entstand vor der Einrichtung der Empfänger
                ticket = self.db.one("SELECT category FROM tickets WHERE id=?", row["ticket_id"])
                recipients = self.cfg.recipients_for(ticket["category"] if ticket else "sonstiges")
                if not recipients:
                    continue
            # Zeile beanspruchen, damit zwei gleichzeitige Durchläufe sie nicht doppelt senden.
            # Stürzt der Versand ab, wird sie nach fünf Minuten wieder fällig.
            if not self.db.run("UPDATE outbox SET next_try=? WHERE id=? AND state='pending' AND next_try=?",
                               time.time() + 300, row["id"], row["next_try"]):
                continue
            try:
                with connect(self.cfg) as smtp:
                    for recipient in recipients:
                        smtp.send_message(build(self.cfg, recipient, row["subject"], row["body"], row["reply_to"]))
                self.db.run("UPDATE outbox SET state='sent', sent_at=?, attempts=attempts+1, recipient=?, error=NULL WHERE id=?",
                            time.time(), ", ".join(recipients), row["id"])
            except (OSError, smtplib.SMTPException, ValueError) as e:
                attempts = row["attempts"] + 1
                state = "failed" if attempts >= self.cfg.mail.max_attempts else "pending"
                self.db.run("UPDATE outbox SET attempts=?, state=?, next_try=?, error=? WHERE id=?",
                            attempts, state, time.time() + min(3600, 30 * 2 ** attempts), f"{type(e).__name__}: {e}"[:300], row["id"])
                self.db.event("mail", f"{type(e).__name__}: {e}")
