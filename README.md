# First-Level-Support-Agent

Ein Server im eigenen WLAN beantwortet IT-Fragen beliebig vieler Geräte aus einer geprüften Wissensdatenbank. Kennt er keine sichere Antwort, schickt er die Frage mit Metadaten per Mail an das Support-Team. Alles läuft lokal, nur die Mails verlassen den Server.

Stand der Arbeit: [fortschritt/](fortschritt/README.md) · Aufbau und Entscheidungen: [docs/architektur.md](docs/architektur.md)

## Ablauf einer Frage

1. **Qwen klassifiziert.** Ein freies Modell (`qwen3:1.7b`) ordnet die Frage einer Kategorie zu.
2. **Der trainierte Agent sucht.** Er vergleicht die Frage nach Bedeutung (`qwen3-embedding:0.6b`) mit dem Wissen und schätzt, wie sicher der Treffer ist.
3. **Antwort oder Mail.** Über der Schwelle kommt die geprüfte Antwort wörtlich zurück, sonst geht die Frage an Menschen. Heikle Kategorien wie `sicherheit` gehen immer an Menschen.

Fällt Qwen aus oder ist es überlastet, übernimmt der trainierte Agent auch die Klassifikation.

## Installation

### Ubuntu ab 22.04 (empfohlen)

```sh
git clone https://github.com/FabianRiegsinger/first-lvl-sup-agent.git
cd first-lvl-sup-agent
sudo deploy/install-ubuntu.sh
```

Das Skript installiert [Ollama](https://ollama.com), lädt die Qwen-Modelle (rund 2 GB), richtet den Dienst `supagent` unter `/opt/supagent` ein und zeigt am Ende Anmeldecode und Dashboard-Zugang. Danach:

```sh
sudo nano /opt/supagent/config/config.yaml   # Mailserver und Empfänger
sudo nano /opt/supagent/.env                 # SUPAGENT_SMTP_PASSWORD="..."
sudo systemctl restart supagent
sudo supagent testmail du@example.org        # Versand prüfen
```

`sudo supagent codes` zeigt die Zugänge erneut, `journalctl -u supagent` die Meldungen. Für ein Update `git pull` und das Skript noch einmal ausführen. Konfiguration, Wissen und Daten bleiben erhalten.

### Mit Docker (Linux)

```sh
cp config/config.example.yaml config/config.yaml   # Mailserver und Empfänger eintragen
echo 'SUPAGENT_SMTP_PASSWORD=...' > .env
docker compose up -d --build
docker compose exec agent supagent codes
```

### Von Hand (auch macOS und Windows)

Voraussetzung: Python ab 3.10 und Ollama.

```sh
ollama pull qwen3:1.7b
ollama pull qwen3-embedding:0.6b
python3 -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install .
cp config/config.example.yaml config/config.yaml
supagent import wissen/beispiel.yaml
supagent codes
supagent serve
```

In der Firewall des Servers müssen TCP 8000 und für die automatische Suche UDP 8477 offen sein. Bei aktiver `ufw` zum Beispiel: `sudo ufw allow from 192.168.0.0/16 to any port 8000 proto tcp`, ebenso Port 8477 mit `proto udp`. Manche WLANs trennen Geräte voneinander ("Client Isolation"), das muss dort ausgeschaltet sein.

## Clients

- **Browser** (Handy, Tablet, PC): `http://<server>:8000` öffnen und den Anmeldecode eingeben.
- **Kommandozeile** (Windows, macOS, Linux, Raspberry Pi): nur `client/supagent_client.py` kopieren, es braucht keine weiteren Pakete.

  ```sh
  curl -O https://raw.githubusercontent.com/FabianRiegsinger/first-lvl-sup-agent/main/client/supagent_client.py
  python3 supagent_client.py einrichten            # findet den Server im WLAN
  python3 supagent_client.py "Mein WLAN geht nicht"
  python3 supagent_client.py --datei fragen.txt    # viele Fragen auf einmal
  ```
- **Eigene Programme**: HTTP-Schnittstelle, beschrieben unter `http://<server>:8000/openapi.json`.

## Dashboard

`http://<server>:8000/dashboard`

| Bereich | Inhalt |
|---|---|
| Übersicht | Fragen, Anteil selbst beantwortet und gelöst, Richtigkeit, Rückmeldungen, Antwortzeiten (Median, p95, p99, je Schritt), Gründe der Weitergabe, Kategorien, Sicherheit der Treffer, Fehlerquote, Lösungszeit |
| Anfragen | Antworten prüfen, Tickets lösen, Lösungen ins Wissen übernehmen |
| Wissen | Einträge pflegen, Nutzung, ungenutzte und schlechte Einträge erkennen |
| Evaluation | Testlauf mit bekannten Antworten: Genauigkeit, Abdeckung, F1, Trefferplatz, MRR, Kalibrierung, Verwechslungen, Wirkung der Schwelle, Vergleich früherer Läufe |
| System | Qwen, CPU, Speicher, Mailversand, Clients, Störungen |

Für Prometheus gibt es `/metrics` mit dem Dashboard-Zugang als Bearer-Token.

## Wissen aus Confluence

Unter "Wissen" auf "Aus Confluence übernehmen" klicken und den Link zu einer Seite oder einem Bereich eingeben. Das geht im laufenden Betrieb.

- **Confluence Cloud:** E-Mail-Adresse und ein [API-Token](https://id.atlassian.com/manage-profile/security/api-tokens) eingeben.
- **Selbst betriebenes Confluence:** nur ein persönliches Zugangstoken eingeben (Profil, "Persönliche Zugriffstoken").
- **Öffentliche Seiten:** beide Felder leer lassen.

Der Server liest die Seiten einmal ein und legt Entwürfe in der lokalen Datenbank an. Das Token wird nicht gespeichert, und Confluence wird danach nicht mehr gebraucht. Qwen schlägt zu jedem Entwurf Kategorie und Beispielfragen vor. Erst nach der Übernahme nutzt der Agent einen Eintrag. Ein zweiter Import ergänzt nur neue Einträge und überschreibt nichts.

Bilder und Anhänge werden nicht übernommen, im Text steht dann `[Bild]`. Das mitgelieferte Beispielwissen lässt sich danach mit einem Klick ausschalten.

## Besser werden

1. Unter "Anfragen" Antworten als richtig oder falsch markieren. Das verbessert die Einschätzung der Sicherheit.
2. Offene Fragen lösen und ins Wissen übernehmen oder einem Eintrag zuordnen. Der Agent trainiert sofort neu.
3. Eigene Testfragen (die mitgelieferten passen nur zum Beispielwissen) in `wissen/testfragen.yaml` ergänzen und die Evaluation starten. Fragen mit `split: tune` stellen den Agenten ein, `split: test` misst ihn. Testfragen nie ins Wissen übernehmen, sonst ist die Messung wertlos.
4. Die empfohlene Schwelle übernehmen.

Auf der Kommandozeile: `supagent evaluate --min-precision 0.9` endet mit Fehlercode 1, wenn die Qualität sinkt.

## Sicherheit und Daten

- Dieses Repository ist öffentlich. `config/config.yaml`, `.env` und `data/` sind ausgeschlossen. Internes Wissen gehört in `data/` oder in ein privates Repository, nicht nach `wissen/`.
- Ohne TLS sind Fragen und Schlüssel im WLAN mitlesbar. Für den echten Betrieb `tls_cert` und `tls_key` setzen, dem Client das Zertifikat mit `--ca` geben.
- Fragen, IP-Adressen und Gerätenamen werden nach 180 Tagen gelöscht (`retention_days`).

## Entwicklung

```sh
pip install -e '.[dev]'
pytest
```
