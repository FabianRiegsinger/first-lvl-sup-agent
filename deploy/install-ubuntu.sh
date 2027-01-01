#!/usr/bin/env bash
# Installiert oder aktualisiert den Support-Agenten auf Ubuntu ab 22.04.
set -euo pipefail

ZIEL=/opt/supagent
QUELLE="$(cd "$(dirname "$0")/.." && pwd)"

[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo ausführen: sudo deploy/install-ubuntu.sh" >&2; exit 1; }
[ "$QUELLE" != "$ZIEL" ] || { echo "Bitte aus einem anderen Ordner als $ZIEL starten" >&2; exit 1; }
. /etc/os-release
if [ "${ID:-}" != ubuntu ] || [ "${VERSION_ID%%.*}" -lt 22 ]; then
  echo "Nötig ist Ubuntu ab 22.04, gefunden: ${PRETTY_NAME:-unbekannt}" >&2; exit 1
fi

echo "== Pakete"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -yq python3-venv curl ca-certificates zstd

echo "== Programm nach $ZIEL"
id supagent >/dev/null 2>&1 || useradd --system --home-dir "$ZIEL" --shell /usr/sbin/nologin supagent
mkdir -p "$ZIEL"/{config,wissen,data}
rm -rf "$ZIEL/build"
mkdir "$ZIEL/build"
cp -r "$QUELLE"/pyproject.toml "$QUELLE"/supagent "$ZIEL/build/"
cp "$QUELLE/config/config.example.yaml" "$ZIEL/config/"
# Eigene Anpassungen nie überschreiben
[ -e "$ZIEL/config/config.yaml" ] || cp "$QUELLE/config/config.example.yaml" "$ZIEL/config/config.yaml"
for datei in "$QUELLE"/wissen/*.yaml; do
  [ -e "$ZIEL/wissen/$(basename "$datei")" ] || cp "$datei" "$ZIEL/wissen/"
done
[ -e "$ZIEL/.env" ] || install -m 600 /dev/stdin "$ZIEL/.env" <<< 'SUPAGENT_SMTP_PASSWORD=""'
chown supagent: "$ZIEL/data"
chmod 750 "$ZIEL/data"

# Nach einem Ubuntu-Upgrade passt die alte Umgebung nicht mehr zum neuen Python
"$ZIEL/.venv/bin/python" -c 'import sklearn' 2>/dev/null || python3 -m venv --clear "$ZIEL/.venv"
"$ZIEL/.venv/bin/pip" install -q --upgrade pip
"$ZIEL/.venv/bin/pip" install -q "$ZIEL/build"
"$ZIEL/.venv/bin/pip" install -q --force-reinstall --no-deps "$ZIEL/build"
rm -rf "$ZIEL/build"

cat > /usr/local/bin/supagent <<'WRAPPER'
#!/bin/sh
# Führt supagent mit denselben Rechten und Einstellungen aus wie der Dienst
[ "$(id -u)" = 0 ] || { echo "Bitte mit sudo ausführen" >&2; exit 1; }
exec systemd-run --quiet --pipe --wait --collect --uid=supagent \
  -p WorkingDirectory=/opt/supagent -p EnvironmentFile=-/opt/supagent/.env \
  /opt/supagent/.venv/bin/supagent "$@"
WRAPPER
chmod 755 /usr/local/bin/supagent

echo "== Qwen-Modelle"
command -v ollama >/dev/null || curl -fsSL https://ollama.com/install.sh | sh
for _ in $(seq 30); do ollama list >/dev/null 2>&1 && break; sleep 1; done
"$ZIEL/.venv/bin/python" - "$ZIEL/config/config.yaml" <<'PY' | while read -r modell; do ollama pull "$modell" </dev/null; done
import sys, yaml
llm = yaml.safe_load(open(sys.argv[1], encoding="utf-8")).get("llm", {})
if llm.get("enabled", True):
    print(llm.get("classify_model", "qwen3:1.7b"), llm.get("embed_model", "qwen3-embedding:0.6b"), sep="\n")
PY

echo "== Dienst"
/usr/local/bin/supagent import --if-empty wissen/beispiel.yaml
cp "$QUELLE/deploy/supagent.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q supagent
systemctl restart supagent
for _ in $(seq 60); do curl -fs --noproxy localhost http://localhost:8000/api/health >/dev/null 2>&1 && break; sleep 1; done
systemctl is-active -q supagent || { journalctl -u supagent -n 20 --no-pager; exit 1; }

echo
/usr/local/bin/supagent codes
ip="$(hostname -I | awk '{print $1}')"
echo "Chat:      http://$ip:8000"
echo "Dashboard: http://$ip:8000/dashboard"
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  echo "Die Firewall ufw ist aktiv. Bitte TCP 8000 und UDP 8477 für das WLAN freigeben, siehe README."
fi
