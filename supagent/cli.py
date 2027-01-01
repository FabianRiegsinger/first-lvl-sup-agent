"""Befehle: serve, import, evaluate, codes, testmail."""
import argparse
import sys
from pathlib import Path

import yaml

from . import mail
from .agent import Agent
from .config import Config, load
from .db import Db
from .evaluate import evaluate
from .llm import Llm


def import_file(cfg: Config, db: Db, path: str) -> int:
    entries = yaml.safe_load(Path(path).read_text("utf-8"))
    seen = set()
    for e in entries:
        missing = {"id", "category", "title", "answer", "questions"} - set(e)
        if missing:
            raise ValueError(f"{e.get('id', e)}: es fehlt {sorted(missing)}")
        if e["category"] not in cfg.categories:
            raise ValueError(f"{e['id']}: unbekannte Kategorie {e['category']}")
        if e["id"] in seen:
            raise ValueError(f"{e['id']}: Kennung doppelt")
        if not e["questions"] or not all(isinstance(q, str) for q in e["questions"]):
            raise ValueError(f"{e['id']}: questions muss eine Liste von Texten sein")
        seen.add(e["id"])
    with db.transaction():
        for e in entries:
            db.save_entry(e)
    return len(entries)


def main(argv=None):
    p = argparse.ArgumentParser(prog="supagent")
    p.add_argument("--config")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="Server starten")
    i = sub.add_parser("import", help="Wissen aus YAML übernehmen")
    i.add_argument("file")
    i.add_argument("--if-empty", action="store_true", help="nur wenn die Datenbank noch leer ist")
    e = sub.add_parser("evaluate", help="Testfragen auswerten")
    e.add_argument("--file")
    e.add_argument("--min-precision", type=float, help="Fehlercode 1, wenn die Trefferquote darunter liegt")
    sub.add_parser("codes", help="Anmeldecode und Dashboard-Zugang anzeigen")
    t = sub.add_parser("testmail", help="Testmail senden")
    t.add_argument("recipient")
    a = p.parse_args(argv)

    cfg = load(a.config)
    db = Db(Path(cfg.data_dir) / "supagent.db")
    if a.cmd == "codes":
        print(f"Anmeldecode für Clients: {cfg.enroll_code}\nZugang zum Dashboard:    {cfg.admin_token}")
    elif a.cmd == "import":
        if a.if_empty and db.knowledge(active_only=False):
            print("Datenbank enthält schon Wissen, nichts übernommen")
        else:
            print(f"{import_file(cfg, db, a.file)} Einträge übernommen")
    elif a.cmd == "testmail":
        with mail.connect(cfg) as smtp:
            smtp.send_message(mail.build(cfg, a.recipient, "[Support] Testmail", "Der Versand funktioniert."))
        print("Gesendet")
    elif a.cmd == "evaluate":
        agent = Agent(cfg, db, Llm(cfg, on_error=db.event))
        agent.train()
        run = evaluate(agent, a.file)
        m = run["metrics"]
        show = lambda v: "-" if v is None else f"{v:.0%}"
        print(f"Modelle: {run['config']['classify']} / {run['config']['embed']}, Testfragen: {m['cases']}, Schwelle: {m['threshold']}")
        for label, key in (("Kategorie richtig", "category_accuracy"), ("Richtiger Eintrag auf Platz 1", "hit1"),
                           ("Gegebene Antworten richtig", "precision"), ("Lösbare Fragen beantwortet", "coverage"),
                           ("Unlösbare fälschlich beantwortet", "false_answer_rate"), ("Insgesamt richtig gehandelt", "success")):
            print(f"  {label:34} {show(m[key])}")
        print(f"  {'Antwortzeit p50 / p95':34} {m['ms_p50']:.0f} / {m['ms_p95']:.0f} ms\n  {'Empfohlene Schwelle':34} {m['recommended_threshold']}")
        if a.min_precision is not None and (m["precision"] is None or m["precision"] < a.min_precision):
            sys.exit(1)
    else:
        import uvicorn

        from .server import create_app
        uvicorn.run(create_app(cfg, db), host=cfg.server.host, port=cfg.server.port,
                    ssl_certfile=cfg.server.tls_cert, ssl_keyfile=cfg.server.tls_key, log_level="warning")


if __name__ == "__main__":
    main()
