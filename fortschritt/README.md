# Fortschritt

Diese Datei zeigt den aktuellen Stand und wird mit jedem Arbeitsschritt zusammen mit dem Code committet.

| Schritt | Stand |
|---|---|
| Projektordner und Fortschrittsdatei | erledigt |
| Architektur festlegen | erledigt |
| Server: Klassifikation mit Qwen, Antwortsuche, Mail-Eskalation | erledigt |
| Clients: Browser und Kommandozeile | erledigt |
| Dashboard und Metriken | erledigt |
| Evaluation | erledigt |
| Tests und Probelauf mit echten Qwen-Modellen | erledigt |
| Installation auf Ubuntu ab 22.04 | erledigt |
| Import aus Confluence | erledigt |
| Echtes Wissen einpflegen | offen, über den Confluence-Import |
| Mailserver und Empfänger eintragen | offen, braucht Zugangsdaten |
| Auf dem Zielserver installieren | offen |

## Protokoll

- **2027-01-01**: Projekt angelegt.
- **2027-01-01**: Qwen als erste Stufe eingebaut, drei Modelle verglichen, `qwen3:1.7b` gewählt ([Zahlen](../docs/architektur.md#modellvergleich)).
- **2027-01-01**: Server, Clients, Dashboard, Evaluation und Tests fertig. Probelauf mit Testmail-Server, Ausfall von Qwen und gleichzeitigen Anfragen bestanden.
- **2027-01-01**: PR 1 zusammengeführt. Zielsystem ist Ubuntu ab 22.04 für Server und Clients. Installationsskript ergänzt, Python 3.10 wird unterstützt.
- **2027-01-01**: PR 2 zusammengeführt. Einmaliger Import aus Confluence im laufenden Betrieb ergänzt, mit Entwürfen zum Prüfen.
