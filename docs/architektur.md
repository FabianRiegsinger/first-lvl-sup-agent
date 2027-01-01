# Architektur

## Ziel

Viele Geräte stellen Fragen an einen Server im gemeinsamen WLAN. Der Agent klassifiziert, antwortet aus lokalem Wissen und gibt Unbekanntes mit Metadaten per Mail weiter. Qualität und Betrieb sind in einem Dashboard messbar.

## Bausteine

| Datei | Aufgabe |
|---|---|
| `supagent/server.py` | HTTP-Schnittstelle, Anmeldung, Suche im WLAN (UDP), Hintergrundarbeiten |
| `supagent/llm.py` | Qwen über Ollama: Klassifikation und Bedeutungsvektoren |
| `supagent/agent.py` | Training, Suche, Entscheidung |
| `supagent/confluence.py` | Einmaliger Import aus Confluence als Entwürfe |
| `supagent/mail.py` | Postausgang mit Wiederholung |
| `supagent/evaluate.py`, `metrics.py` | Testläufe und Kennzahlen |
| `supagent/db.py` | SQLite |
| `supagent/static/` | Chat und Dashboard, ohne Internet nutzbar |
| `client/supagent_client.py` | Client für die Kommandozeile |

## Entscheidungen

- **Erst Qwen, dann der trainierte Agent.** Vorgabe von Fabian.
- **Antworten wörtlich aus der Datenbank.** So kann der Agent nichts erfinden. Der Schritt ist austauschbar (`Agent(responder=...)`), etwa gegen ein Modell, das umformuliert.
- **Die Sicherheit ist gelernt.** Eine kleine Regression schätzt aus Ähnlichkeit und Abstand zum zweitbesten Eintrag, ob der Treffer stimmt. Sie lernt aus den `tune`-Fragen und geprüften Antworten. Bis 20 solcher Fragen vorliegen, gilt für das Standardmodell eine mitgelieferte Kalibrierung aus dem Beispielwissen. Bei anderen Modellen und in der Wortsuche leitet sie Beispiele aus dem Wissen selbst ab, dann ist sie deutlich vorsichtiger.
- **Passt die Kategorie nicht zum Treffer, steigt die Schwelle** um `mismatch_penalty`. Ein hartes Ausschließen würde jeden Fehler von Qwen zu einer falschen Weitergabe machen.
- **Heikles erkennt auch das zweite Modell.** Hält der trainierte Klassifikator eine Frage für `sicherheit`, geht sie an Menschen, selbst wenn Qwen anders entscheidet.
- **Mails liegen zuerst in der Datenbank.** Frage und Mail werden gemeinsam gespeichert, der Versand wird bis zu achtmal versucht. Nach einem Absturz genau während des Versands kann eine Mail doppelt ankommen, verloren geht sie nicht.
- **Confluence wird einmal gelesen, nicht live abgefragt.** Vorgabe von Fabian. Importierte Seiten sind Entwürfe, weil Antworten wörtlich ausgegeben werden und deshalb geprüft sein müssen.
- **SQLite und ein Prozess** genügen für ein lokales Netz. Der Engpass ist Qwen.

## Modellvergleich

49 Testfragen (35 lösbar, 14 unlösbar), die weder im Wissen noch in der Kalibrierung stehen, 35 Einträge Beispielwissen, 4 CPU-Kerne ohne Grafikkarte, Schwelle 0,7:

| Klassifikation | Kategorie richtig | Antworten richtig | Lösbare beantwortet | Unlösbare beantwortet | Median |
|---|---|---|---|---|---|
| `qwen3:1.7b` (Standard) | 90 % | 96 % | 66 % | 0 % | 0,8 s |
| `qwen3.5:2b` | 86 % | 91 % | 57 % | 7 % | 0,8 s |
| ohne Qwen (Notbetrieb) | 73 % | 100 % | 11 % | 0 % | unter 1 ms |

Bei 49 Fragen verschiebt eine einzelne Antwort die Werte um mehrere Prozentpunkte. Sie zeigen die Richtung und ersetzen keine Messung mit eigenen Fragen.

## Grenzen

- Jede Frage wird für sich beantwortet, Rückfragen im Gespräch versteht der Agent nicht.
- Antworten auf Support-Mails fließen nicht automatisch zurück. Die Lösung wird im Dashboard eingetragen und erscheint dann beim Client.
