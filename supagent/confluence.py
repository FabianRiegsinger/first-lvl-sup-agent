"""Liest Seiten einmalig aus Confluence und macht daraus Entwürfe für die Wissensdatenbank.

Unterstützt Confluence Cloud (*.atlassian.net, REST v2) und selbst betriebenes Confluence (REST v1).
Zugangsdaten bleiben im Arbeitsspeicher und gehen nur an den Server aus dem Link.
"""
import base64
import re
import ssl
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote_plus, urljoin, urlsplit

import httpx

MAX_PAGES = 500
WHOLE_PAGE = 3000  # bis zu dieser Länge bleibt eine Seite ein Eintrag
MAX_ANSWER = 10000
MIN_TEXT = 40


class ImportProblem(Exception):
    """Meldung, die so im Dashboard erscheinen darf."""


@dataclass
class Link:
    base: str  # einschließlich Kontextpfad, ohne / am Ende
    cloud: bool
    page: str | None = None
    space: str | None = None
    title: str | None = None


def tiny_id(code: str) -> str:
    """Kurzlinks (/x/AbCd) enthalten die Seitennummer als Base64, kleinstes Byte zuerst."""
    raw = code.replace("-", "/").replace("_", "+").ljust(11, "A") + "="
    return str(int.from_bytes(base64.b64decode(raw), "little"))


def parse_link(url: str) -> Link:
    u = urlsplit(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname or u.username:
        raise ImportProblem("Das ist kein gültiger Link. Er muss mit https:// oder http:// beginnen.")
    origin, path, query = f"{u.scheme}://{u.netloc}", u.path, parse_qs(u.query)
    cloud = u.hostname.endswith(".atlassian.net")
    patterns = (
        (r"(.*?)/spaces/[^/]+/pages/(\d+)(?:/|$)", lambda m: {"page": m[2]}),
        (r"(.*?)/spaces/([^/]+)(?:/|$)", lambda m: {"space": unquote_plus(m[2])}),
        (r"(.*?)/pages/viewpage\.action$", lambda m: {"page": query.get("pageId", [None])[0], "space": query.get("spaceKey", [None])[0],
                                                       "title": query.get("title", [None])[0]}),
        (r"(.*?)/x/([\w-]+)/?$", lambda m: {"page": tiny_id(m[2])}),
        (r"(.*?)/display/([^/]+)/([^/]+)/?$", lambda m: {"space": unquote_plus(m[2]), "title": unquote_plus(m[3])}),
        (r"(.*?)/display/([^/]+)/?$", lambda m: {"space": unquote_plus(m[2])}),
    )
    for pattern, target in patterns:
        m = re.match(pattern, path)
        if m:
            found = target(m)
            if found.get("page") and not found["page"].isdigit():
                break
            if found.get("page") or found.get("space"):
                return Link(origin + ("/wiki" if cloud else m[1]), cloud, **found)
    raise ImportProblem("Der Link zeigt weder auf eine Confluence-Seite noch auf einen Bereich. Öffne die Seite und kopiere die Adresse aus dem Browser.")


class Confluence:
    def __init__(self, link: Link, user: str = "", token: str = "", transport=None):
        self.link = link
        self.origin = "{0.scheme}://{0.netloc}".format(urlsplit(link.base))
        headers, auth = {"Accept": "application/json"}, None
        if token and user:
            auth = httpx.BasicAuth(user, token)
        elif token:
            headers["Authorization"] = "Bearer " + token
        # Zertifikate des Betriebssystems, damit eine firmeneigene Stelle gilt. Umleitungen werden nicht verfolgt.
        self.http = httpx.Client(headers=headers, auth=auth, timeout=30, transport=transport, verify=ssl.create_default_context())

    def get(self, path: str, missing_ok=False, **params) -> dict | None:
        url = path if path.startswith("http") else self.link.base + path
        if not url.startswith(self.origin + "/"):
            raise ImportProblem("Confluence verweist auf einen fremden Server, der Import wurde abgebrochen.")
        for attempt in range(5):
            try:
                r = self.http.get(url, params=params or None)
            except httpx.HTTPError as e:
                raise ImportProblem(f"Confluence ist vom Server aus nicht erreichbar ({type(e).__name__}).") from e
            if r.status_code != 429 and r.status_code < 500:
                break
            wait = r.headers.get("retry-after", "")
            time.sleep(min(60, int(wait) if wait.isdigit() else 2 ** attempt))
        if r.status_code in (401, 403) or r.is_redirect:
            raise ImportProblem("Confluence verlangt eine Anmeldung oder der Zugang darf das nicht lesen. Bitte Benutzer und Token prüfen.")
        if r.status_code == 404:
            if missing_ok:
                return None
            raise ImportProblem("Nicht gefunden. Entweder stimmt der Link nicht oder der Zugang darf die Seite nicht sehen.")
        if r.status_code >= 400:
            raise ImportProblem(f"Confluence meldet Fehler {r.status_code}.")
        try:
            return r.json()
        except ValueError as e:
            raise ImportProblem("Die Adresse antwortet, aber nicht wie Confluence. Vermutlich steht eine Anmeldeseite davor.") from e

    def items(self, path: str, **params):
        data = self.get(path, **params)
        while True:
            yield from data.get("results", [])
            following = data.get("_links", {}).get("next")
            if not following:
                return
            # Cloud liefert den Pfad ab dem Server, die selbst betriebene Fassung ab dem Kontextpfad
            context = urlsplit(self.link.base).path
            data = self.get(urljoin(self.origin + "/", following) if following.startswith("http") or (self.link.cloud and following.startswith(context + "/"))
                            else self.link.base + following)

    def page_ids(self, children: bool) -> list[str]:
        link, ids = self.link, []
        page = link.page
        if not page and link.title:
            hit = self.get("/rest/api/content", spaceKey=link.space, title=link.title)["results"]
            if not hit:
                raise ImportProblem("Diese Seite wurde nicht gefunden oder der Zugang darf sie nicht sehen.")
            page = hit[0]["id"]
        if page:
            ids.append(str(page))
            found = self.descendants(page) if children else ()
        elif link.cloud:
            spaces = self.get("/api/v2/spaces", keys=link.space)["results"]
            if not spaces:
                raise ImportProblem("Dieser Bereich wurde nicht gefunden oder der Zugang darf ihn nicht sehen.")
            found = (p["id"] for p in self.items(f"/api/v2/spaces/{spaces[0]['id']}/pages", limit=100, status="current"))
        else:
            found = (p["id"] for p in self.items("/rest/api/content", spaceKey=link.space, type="page", limit=100))
        for i in found:
            if str(i) not in ids:
                ids.append(str(i))
            if len(ids) > MAX_PAGES:
                raise ImportProblem(f"Mehr als {MAX_PAGES} Seiten. Bitte einen Link auf einen kleineren Teilbaum verwenden.")
        return ids

    def descendants(self, page: str):
        if not self.link.cloud:
            yield from (p["id"] for p in self.items(f"/rest/api/content/{page}/descendant/page", limit=100))
            return
        # Cloud liefert höchstens fünf Ebenen auf einmal, tiefere ab der untersten Ebene nachladen
        todo = [("pages", page)]
        while todo:
            kind, parent = todo.pop()
            for p in self.items(f"/api/v2/{kind}/{parent}/descendants", limit=100, depth=5):
                if p.get("type") == "page" and p.get("status", "current") == "current":
                    yield p["id"]
                if p.get("depth", 0) >= 5 and p.get("type") in ("page", "folder"):
                    todo.append((p["type"] + "s", p["id"]))

    def page(self, page_id: str) -> dict | None:
        if self.link.cloud:
            p = self.get(f"/api/v2/pages/{page_id}", missing_ok=True, **{"body-format": "export_view"})
        else:
            p = self.get(f"/rest/api/content/{page_id}", missing_ok=True, expand="body.export_view")
        if not p:
            return None
        return {"id": page_id, "title": p["title"], "html": p.get("body", {}).get("export_view", {}).get("value", ""),
                "url": self.link.base + p.get("_links", {}).get("webui", "")}


class Text(HTMLParser):
    """HTML einer Seite als Abschnitte: [(Überschrift, Text)]. Der Text vor der ersten Überschrift hat die Überschrift ''."""
    BLOCK = {"p", "div", "br", "tr", "table", "ul", "ol", "pre", "blockquote", "section"}

    def __init__(self):
        super().__init__()
        self.sections, self.skip, self.lists, self.heading, self.href = [["", ""]], 0, [], False, None

    def add(self, text):
        self.sections[-1][0 if self.heading else 1] += text

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in ("h1", "h2", "h3"):
            self.sections.append(["", ""])
            self.heading = True
        elif tag in ("ul", "ol"):
            self.lists.append(0 if tag == "ol" else None)
        elif tag == "li":
            mark = "- "
            if self.lists and self.lists[-1] is not None:
                self.lists[-1] += 1
                mark = f"{self.lists[-1]}. "
            self.add("\n" + "  " * (len(self.lists) - 1) + mark)
        elif tag == "img":
            self.add(" [Bild] ")
        elif tag in ("td", "th"):
            self.add(" | ")
        elif tag == "a":
            self.href = dict(attrs).get("href")
        elif tag in self.BLOCK and not self.sections[-1][1].endswith((". ", "- ")):
            self.add("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("h1", "h2", "h3"):
            self.heading = False
        elif tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self.add("\n")
        elif tag == "a":
            # Externe Ziele sichtbar machen, denn die Antwort ist reiner Text
            if self.href and self.href.startswith("http") and not self.sections[-1][1].rstrip().endswith(self.href):
                self.add(f" ({self.href})")
            self.href = None
        elif tag in self.BLOCK:
            self.add("\n")

    def handle_data(self, data):
        if not self.skip:
            self.add(re.sub(r"\s+", " ", data))


def tidy(text: str) -> str:
    lines = [re.sub(r"(?<=\S)[ \t]+", " ", line).rstrip() for line in text.replace("\xa0", " ").split("\n")]
    lines = [re.sub(r"^ (?! )", "", line).removeprefix("| ") for line in lines]
    return re.sub(r"\n{2,}", "\n", "\n".join(lines)).strip()


def drafts(page: dict) -> list[dict]:
    """Eine kurze Seite wird ein Eintrag. Lange Seiten und Fragenlisten werden an den Überschriften geteilt."""
    parser = Text()
    parser.feed(page["html"])
    parser.close()
    sections = [(tidy(h), tidy(t)) for h, t in parser.sections]
    sections = [(h, t) for h, t in sections if h or t]
    whole = "\n".join(f"{h}\n{t}".strip() for h, t in sections)
    faq = sum(h.endswith("?") for h, _ in sections) >= 2
    if len(whole) <= WHOLE_PAGE and not faq:
        parts = [(page["title"], whole)]
    else:
        parts = [(h if h.endswith("?") else f"{page['title']}: {h}" if h else page["title"], t) for h, t in sections]
    out = []
    for n, (title, text) in enumerate(parts):
        if len(text) >= MIN_TEXT:
            out.append({"id": f"confluence-{page['id']}-{n}", "title": title[:200], "answer": text[:MAX_ANSWER], "source": page["url"][:1000],
                        "cut": len(text) > MAX_ANSWER})
    return out


def run_import(client: Confluence, children: bool, known: set[str], enrich, save, progress) -> dict:
    """Liest alle Seiten; enrich ergänzt Kategorie und Beispielfragen, save speichert den Entwurf."""
    ids = client.page_ids(children)
    result = {"pages": len(ids), "added": 0, "known": 0, "empty": 0, "problems": []}
    for n, page_id in enumerate(ids):
        progress(done=n, total=len(ids), **{k: result[k] for k in ("added", "known")})
        page = client.page(page_id)
        if page is None:
            result["problems"].append(f"Seite {page_id} ist nicht lesbar")
            continue
        found = drafts(page)
        result["empty"] += not found
        for entry in found:
            if entry["id"] in known:  # schon geprüfte oder bearbeitete Einträge nie überschreiben
                result["known"] += 1
                continue
            if entry.pop("cut"):
                result["problems"].append(f"„{entry['title']}“ war zu lang und wurde gekürzt")
            save({**entry, **enrich(entry)})
            result["added"] += 1
    return result
