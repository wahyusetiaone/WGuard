#!/usr/bin/env bash
# WGuard-MQTT — install panel pusat di Cloud D.
# JALANKAN DI CLOUD D sebagai root, VIA TUNNEL. Backup dulu.
# Prasyarat: broker sudah terinstall (install-broker.sh) + MQTT user/pass sudah dicatat.
# Panel jalan di 10.200.200.1:8090 + 127.0.0.1:8090 (tunnel-only, bukan publik).
set -euo pipefail
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
DEST="/var/www/wguard-mqtt"
BACKUP_DIR="/root/wguard-mqtt-backup-$(date +%Y%m%d-%H%M%S)"

echo "== WGuard-MQTT panel install =="
mkdir -p "$BACKUP_DIR"
[ -d "$DEST" ] && cp -a "$DEST" "$BACKUP_DIR/wguard-mqtt" || true
mkdir -p "$DEST"
cp "$SRC_DIR/panel-mqtt.py" "$DEST/panel-mqtt.py"
chmod +x "$DEST/panel-mqtt.py"

echo "== password panel (login web) =="
if [ -f "$DEST/panel-auth.json" ]; then
  echo "panel-auth.json sudah ada — password panel DIPERTAHANKAN."
else
  PANEL_PASS="$(openssl rand -base64 18 | tr -d '/+=' | head -c 16)"
  python3 - "$DEST/panel-auth.json" "$PANEL_PASS" <<'PY'
import hashlib, json, secrets, sys
path, pw = sys.argv[1], sys.argv[2]
salt = secrets.token_hex(16)
digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200000).hex()
json.dump({"salt": salt, "hash": digest}, open(path, "w"))
PY
  chmod 600 "$DEST/panel-auth.json"
  echo ""
  echo "!!! CATAT SEKALI INI !!!"
  echo "Password panel WGuard-MQTT : $PANEL_PASS"
  echo "Login di http://10.200.200.1:8090 (via tunnel). Simpan di tempat aman."
  echo ""
fi

echo "== kredensial MQTT untuk panel =="
if [ -f "$DEST/mqtt-cred.json" ]; then
  echo "mqtt-cred.json sudah ada — DIPERTAHANKAN."
else
  read -rsp "Masukkan password MQTT user wguard-mqtt (dari install-broker.sh): " MQTT_PASS
  echo ""
  printf '{"user":"wguard-mqtt","password":"%s"}' "$MQTT_PASS" > "$DEST/mqtt-cred.json"
  chmod 600 "$DEST/mqtt-cred.json"
  unset MQTT_PASS
fi

cat > /etc/systemd/system/wguard-mqtt-panel.service <<'UNIT'
[Unit]
Description=WGuard-MQTT panel pusat (8090, tunnel-only)
After=network.target mosquitto.service
Requires=mosquitto.service

[Service]
Type=simple
WorkingDirectory=/var/www/wguard-mqtt
ExecStart=/usr/bin/python3 /var/www/wguard-mqtt/panel-mqtt.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable wguard-mqtt-panel
systemctl restart wguard-mqtt-panel
sleep 2
systemctl is-active wguard-mqtt-panel
echo "== verifikasi listener (HARUS hanya 10.200.200.1:8090 + 127.0.0.1:8090) =="
ss -tlnp | grep 8090 || ss -tln | grep 8090
if ss -tln | grep -q "0.0.0.0:8090"; then echo "!!! BAHAYA: panel listen publik !!!"; exit 1; fi
curl -s -o /dev/null -w "panel /login HTTP %{http_code}\n" http://127.0.0.1:8090/login
echo "OK — panel WGuard-MQTT jalan di http://10.200.200.1:8090 (via tunnel)."
