import sqlite3
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from test_agent import admin, ask, cfg, db, key  # noqa: F401

from supagent import confluence
from supagent.confluence import Confluence, ImportProblem, drafts, parse_link
from supagent.db import Db
from supagent.server import create_app

LONG = "Die Anleitung beschreibt jeden Schritt ausführlich. " * 2


@pytest.mark.parametrize("url, expected", [
    ("https://f.atlassian.net/wiki/spaces/IT/pages/123/VPN+einrichten", ("https://f.atlassian.net/wiki", True, "123", None, None)),
    ("https://f.atlassian.net/wiki/spaces/IT/overview?homepageId=1", ("https://f.atlassian.net/wiki", True, None, "IT", None)),
    ("https://wiki.firma.de/display/IT/VPN+einrichten", ("https://wiki.firma.de", False, None, "IT", "VPN einrichten")),
    ("https://firma.de/confluence/display/IT", ("https://firma.de/confluence", False, None, "IT", None)),
    ("http://wiki:8090/pages/viewpage.action?pageId=77", ("http://wiki:8090", False, "77", None, None)),
    ("https://wiki.firma.de/spaces/IT/pages/55/Titel", ("https://wiki.firma.de", False, "55", None, None)),
    ("https://wiki.firma.de/x/AQAB", ("https://wiki.firma.de", False, "65537", None, None)),
])
def test_links(url, expected):
    link = parse_link(url)
    assert (link.base, link.cloud, link.page, link.space, link.title) == expected


@pytest.mark.parametrize("url", ["wiki.firma.de/display/IT", "file:///etc/passwd", "https://firma.de/", "https://a:b@firma.de/display/IT"])
def test_bad_links(url):
    with pytest.raises(ImportProblem):
        parse_link(url)


def test_short_page_stays_whole_and_keeps_steps():
    html = ("<h2>Problem</h2><p>VPN trennt&nbsp;sich.</p><script>x()</script><h2>Lösung</h2><ol><li><p>Client <b>beenden</b></p></li><li>Neu starten</li></ol>"
            '<p>Siehe <a href="https://x.de/a">Portal</a> <img src="a.png"></p><table><tr><th>A</th><th>B</th></tr></table>')
    (d,) = drafts({"id": "1", "title": "VPN trennt sich", "html": html, "url": "u"})
    assert d["answer"] == "Problem\nVPN trennt sich.\nLösung\n1. Client beenden\n2. Neu starten\nSiehe Portal (https://x.de/a) [Bild]\nA | B"


def test_faq_and_long_pages_are_split():
    faq = f"<h2>Wie drucke ich?</h2><p>{LONG}</p><h2>Wo ist der Toner?</h2><p>{LONG}</p><h2>Leer?</h2>"
    assert [d["title"] for d in drafts({"id": "1", "title": "FAQ", "html": faq, "url": ""})] == ["Wie drucke ich?", "Wo ist der Toner?"]
    long = f"<p>{LONG}</p><h1>Einrichten</h1><p>{LONG * 40}</p>"
    assert [d["title"] for d in drafts({"id": "1", "title": "VPN", "html": long, "url": ""})] == ["VPN", "VPN: Einrichten"]


def cloud(req):
    assert req.headers["authorization"].startswith("Basic ")
    path, q = req.url.path, req.url.params
    if path == "/wiki/api/v2/pages/1/descendants":
        if "cursor" not in q:
            return httpx.Response(200, json={"results": [{"id": "2", "type": "page", "depth": 1}, {"id": "9", "type": "whiteboard", "depth": 1}],
                                             "_links": {"next": "/wiki/api/v2/pages/1/descendants?cursor=abc"}})
        return httpx.Response(200, json={"results": [{"id": "3", "type": "page", "depth": 5}], "_links": {}})
    if path == "/wiki/api/v2/pages/3/descendants":
        return httpx.Response(200, json={"results": [{"id": "4", "type": "page", "depth": 1}]})
    page = path.rsplit("/", 1)[1]
    if page == "4":
        return httpx.Response(404)
    assert q["body-format"] == "export_view"
    return httpx.Response(200, json={"id": page, "title": f"Seite {page}", "body": {"export_view": {"value": f"<p>{LONG}</p>"}}, "_links": {"webui": f"/spaces/IT/pages/{page}"}})


def server(req):
    assert req.headers["authorization"] == "Bearer geheim"
    path, q = req.url.path, req.url.params
    if path == "/c/rest/api/content" and q.get("title") == "Start":
        return httpx.Response(200, json={"results": [{"id": "1"}]})
    if path == "/c/rest/api/content/1/descendant/page":
        if "start" not in q:
            return httpx.Response(200, json={"results": [{"id": "2"}], "_links": {"next": "/rest/api/content/1/descendant/page?start=1"}})
        return httpx.Response(200, json={"results": [{"id": "3"}], "_links": {}})
    page = path.rsplit("/", 1)[1]
    return httpx.Response(200, json={"id": page, "title": f"Seite {page}", "body": {"export_view": {"value": f"<p>{LONG}</p>"}}, "_links": {"webui": f"/x/{page}"}})


def read(url, handler, user="", token="geheim", known=()):
    saved = []
    client = Confluence(parse_link(url), user, token, transport=httpx.MockTransport(handler))
    result = confluence.run_import(client, True, set(known), lambda e: {"category": "netzwerk", "questions": [e["title"]]}, saved.append, lambda **k: None)
    return result, saved


def test_cloud_reads_all_levels_and_reports_unreadable_pages():
    result, saved = read("https://f.atlassian.net/wiki/spaces/IT/pages/1/Start", cloud, user="a@example.org")
    assert [e["title"] for e in saved] == ["Seite 1", "Seite 2", "Seite 3"]
    assert saved[0]["source"] == "https://f.atlassian.net/wiki/spaces/IT/pages/1"
    assert len(result["problems"]) == 1


def test_self_hosted_reads_pages_and_keeps_existing_entries():
    result, saved = read("https://firma.de/c/display/IT/Start", server, known=["confluence-2-0"])
    assert [e["id"] for e in saved] == ["confluence-1-0", "confluence-3-0"] and result["known"] == 1


@pytest.mark.parametrize("response, text", [
    (httpx.Response(401), "Anmeldung"), (httpx.Response(302, headers={"location": "https://sso.example.org"}), "Anmeldung"),
    (httpx.Response(200, text="<html>Login"), "Anmeldeseite"), (httpx.Response(404), "Nicht gefunden"),
    (httpx.Response(200, json={"results": [], "_links": {"next": "https://boese.example.org/rest"}}), "fremden Server")])
def test_problems_are_explained(response, text):
    with pytest.raises(ImportProblem, match=text):
        read("https://firma.de/display/IT", lambda req: response)


def test_drafts_answer_only_after_approval(cfg, db, monkeypatch):  # noqa: F811
    original = Confluence.__init__
    monkeypatch.setattr(Confluence, "__init__", lambda self, link, user, token: original(self, link, user, token, httpx.MockTransport(server)))
    monkeypatch.setattr(confluence, "drafts", lambda p: [{"id": "c-" + p["id"], "title": "Beamer Saal Nord koppeln " + p["id"], "answer": "Taste F8 drücken", "source": p["url"], "cut": False}])
    with TestClient(create_app(cfg, db)) as web:
        h, a, q = key(web, cfg), admin(cfg), "Beamer Saal Nord koppeln 1"
        assert web.post("/api/admin/import", json={"url": "https://firma.de/c/display/IT/Start", "token": "geheim"}, headers=h).status_code == 401
        assert web.post("/api/admin/import", json={"url": "https://firma.de/c/display/IT/Start", "token": "geheim"}, headers=a).status_code == 200
        for _ in range(100):
            state = web.get("/api/admin/import", headers=a).json()
            if not state["running"]:
                break
            time.sleep(0.02)
        assert (state["added"], state.get("error")) == (3, None)
        assert ask(web, h, q)["status"] == "escalated"
        before = web.app.state.agent.trained_at
        web.post("/api/admin/drafts", json={"ids": ["c-1"], "accept": True}, headers=a)
        web.post("/api/admin/drafts", json={"ids": ["c-1", "c-2"], "accept": False}, headers=a)
        for _ in range(200):
            if web.app.state.agent.trained_at != before:
                break
            time.sleep(0.02)
        assert ask(web, h, q)["answer"] == "Taste F8 drücken"
        assert {e["id"]: e["draft"] for e in db.knowledge(False) if e["id"].startswith("c-")} == {"c-1": 0, "c-3": 1}
        web.delete("/api/admin/examples", headers=a)
        assert [e["id"] for e in db.knowledge()] == ["c-1"]
    db._con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    with open("data/test.db", "rb") as f:
        assert b"geheim" not in f.read()


def test_database_from_first_version_is_upgraded(tmp_path):
    con = sqlite3.connect(tmp_path / "alt.db")
    con.execute("CREATE TABLE kb(id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL, answer TEXT NOT NULL, questions TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL)")
    con.execute("INSERT INTO kb VALUES('a','netzwerk','Titel','Antwort','[\"Frage\"]',1,0)")
    con.commit()
    con.close()
    (e,) = Db(tmp_path / "alt.db").knowledge()
    assert (e["id"], e["draft"], e["source"]) == ("a", 0, None)
