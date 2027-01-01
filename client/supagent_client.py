#!/usr/bin/env python3
"""Client für den Support-Agenten. Eine Datei, nur Python 3.8+ nötig (Windows, macOS, Linux, Raspberry Pi).

  python supagent_client.py einrichten            Server im WLAN suchen und anmelden
  python supagent_client.py "Mein WLAN geht nicht"
  python supagent_client.py                       Gespräch
  python supagent_client.py --datei fragen.txt    eine Frage je Zeile
  python supagent_client.py --status TICKET
"""
import argparse
import json
import os
import platform
import socket
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = Path(os.environ.get("SUPAGENT_CLIENT", Path.home() / ".supagent-client.json"))


def discover(port=8477, wait=2.0):
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(wait)
        for target in ("255.255.255.255", "127.0.0.1"):
            try:
                s.sendto(b"SUPAGENT?", (target, port))
            except OSError:
                pass
        while True:
            try:
                data, sender = s.recvfrom(1024)
                info = json.loads(data.decode("utf-8"))
                url = "%s://%s:%d" % ("https" if info.get("tls") else "http", sender[0], int(info["port"]))
                found[url] = str(info["name"])
            except socket.timeout:
                return found
            except (ValueError, KeyError, OSError):
                continue


class Client:
    def __init__(self, url, key="", ca=None):
        self.url, self.key = url.rstrip("/"), key
        self.tls = ssl.create_default_context(cafile=ca) if self.url.startswith("https") else None

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.key})
        # Server steht im eigenen Netz: Proxy-Einstellungen des Systems umgehen
        handlers = [urllib.request.ProxyHandler({})] + ([urllib.request.HTTPSHandler(context=self.tls)] if self.tls else [])
        try:
            with urllib.request.build_opener(*handlers).open(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail")
            except ValueError:
                detail = None
            raise SystemExit("Fehler %d: %s" % (e.code, detail or e.reason))
        except (urllib.error.URLError, OSError) as e:
            raise SystemExit("Server nicht erreichbar: %s" % getattr(e, "reason", e))

    def ask(self, question, contact=""):
        return self.call("POST", "/api/questions", {"question": question, "contact": contact, "meta": {
            "rechner": platform.node(), "system": platform.platform(), "architektur": platform.machine()}})


def setup(args):
    url = args.server
    if not url:
        servers = list(discover().items())
        if not servers:
            raise SystemExit("Kein Server gefunden. Adresse angeben: einrichten --server http://192.168.x.x:8000")
        for i, (u, name) in enumerate(servers, 1):
            print("%d) %s  %s" % (i, name, u))
        choice = input("Welcher Server? [1] ").strip() or "1"
        if not choice.isdigit() or not 1 <= int(choice) <= len(servers):
            raise SystemExit("Ungültige Auswahl")
        url = servers[int(choice) - 1][0]
    code = args.code or input("Anmeldecode: ").strip()
    contact = args.kontakt if args.kontakt is not None else input("E-Mail für Rückfragen (optional): ").strip()
    key = Client(url, ca=args.ca).call("POST", "/api/clients", {
        "code": code, "name": args.name or platform.node() or "Client", "platform": "%s %s" % (platform.system(), platform.machine())})["key"]
    fd = os.open(str(CONFIG), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"url": url, "key": key, "ca": args.ca, "contact": contact}, f)
    print("Angemeldet bei " + url)


def show(r):
    if r["answer"]:
        print("\n" + r["answer"].strip() + "\n")
    if r["status"] == "escalated":
        print("Deine Frage wurde an das Support-Team weitergeleitet.\nTicket: %s\n" % r["ticket"])


def main():
    p = argparse.ArgumentParser(description="Client für den Support-Agenten")
    p.add_argument("frage", nargs="*", help="Frage oder: einrichten")
    p.add_argument("--datei")
    p.add_argument("--status", metavar="TICKET")
    p.add_argument("--server")
    p.add_argument("--code")
    p.add_argument("--name")
    p.add_argument("--kontakt")
    p.add_argument("--ca", help="Zertifikat des Servers bei HTTPS")
    args = p.parse_args()
    if args.frage == ["einrichten"]:
        return setup(args)
    if not CONFIG.exists():
        raise SystemExit("Zuerst anmelden: python supagent_client.py einrichten")
    saved = json.loads(CONFIG.read_text("utf-8"))
    client, contact = Client(saved["url"], saved["key"], saved.get("ca")), saved.get("contact", "")
    if args.status:
        return show(client.call("GET", "/api/questions/" + args.status))
    if args.datei:
        for line in Path(args.datei).read_text("utf-8").splitlines():
            if line.strip():
                print("> " + line.strip())
                show(client.ask(line.strip(), contact))
        return None
    if args.frage:
        return show(client.ask(" ".join(args.frage), contact))
    print("Frage eingeben, leere Zeile beendet.")
    while True:
        question = input("> ").strip()
        if not question:
            return None
        r = client.ask(question, contact)
        show(r)
        if r["status"] == "answered" and input("Hat das geholfen? [J/n] ").strip().lower() in ("n", "nein"):
            show(client.call("POST", "/api/questions/%s/feedback" % r["ticket"], {"helpful": False}))
        elif r["status"] == "answered":
            client.call("POST", "/api/questions/%s/feedback" % r["ticket"], {"helpful": True})


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit(0)
