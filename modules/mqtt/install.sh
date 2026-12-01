#!/usr/bin/env bash
# WGuard-MQTT — installer modul client (OPSIONAL) untuk SATU VM Muse.
#
# Modul ini HANYA sisi client. Broker + panel sudah live di Cloud D
# (10.200.200.1:1883 / :8090, tunnel-only). install.sh UTAMA WGuard
# TIDAK memasang modul ini — pasang hanya kalau Wahyu yang minta.
#
# Cara pakai (di VM Muse itu sendiri, sebagai root):
#   git clone https://github.com/wahyusetiaone/WGuard.git
#   cd WGuard
#   bash modules/mqtt/install.sh
#
# IDENTITAS — single source of truth:
#   Script membaca Address dari wg-muse.conf VM ini (file yang sama yang
#   dipakai tunnel WGuard), lalu memetakannya ke id lewat muse-ids.conf
#   di sebelah script ini. TIDAK ada MUSE_ID manual di prompt.
#   Urutan pencarian wg-muse.conf:
#     ./wg-muse.conf, ~/workspace/wg-muse.conf,
#     ~/workspace/wg-muse-*.conf, ~/wg-muse.conf
#   IP yang tidak ada di muse-ids.conf = GAGAL, tidak install setengah
#   jalan. Pengecualian darurat: MUSE_ID=<id> di environment (validasi
#   tetap muse-a..e).
#
# PASSWORD — Muse yang bertanya, bukan prompt yang menempelkannya:
#   - Kalau ~/workspace/wguard-mqtt/mqtt-cred.json sudah ada, pakai itu.
#   - Kalau MQTT_PASS di-set di environment SAAT install di chat Muse itu
#     sendiri, simpan sekali ke mqtt-cred.json (600) lalu unset.
#   - Kalau tidak ada keduanya, install kode TETAP selesai (exit 0) tapi
#     client TIDAK dinyalakan — script mencetak pesan jelas bahwa password
#     MQTT belum ada dan Muse harus minta ke Wahyu di chat ini.
#     supervise.sh juga menolak start tanpa file kredensial, jadi tidak
#     ada crash-loop reconnect.
#
# Pola WGuard: file tinggal di ~/workspace/wguard-mqtt (persisten saat VM
# di-recycle), jalan via supervise.sh + cron 5 menit — BUKAN systemd.
#
# KEEP-ALIVE (wg-mqtt terdaftar di supervise):
#   supervise.sh adalah penjaga client: tiap dipanggil (cron 5 menit,
#   saat install, dan setelah VM diganti) ia memeriksa, berurutan:
#     1. tunnel wgtcp up dulu — kalau tunnel mati, JANGAN start MQTT,
#        tunggu tunnel up (client tidak bisa konek tanpa tunnel);
#     2. file kredensial ada — tanpa itu jangan start (hindari loop
#        reconnect yang gagal auth terus-menerus);
#     3. proses muse-mqtt-client.py untuk BASE ini masih hidup atau tidak
#        — kalau mati, nyalakan ulang. Reconnect ke broker ditangani
#        client sendiri (heartbeat status tiap 25 dtk + backoff
#        auto-reconnect paho 1..30 dtk), supervise hanya memastikan
#        prosesnya ada.
#   Catatan jujur soal recycle: crontab sistem IKUT HILANG saat VM
#   diganti (sama seperti setting sistem lain). Yang persisten di
#   ~/workspace: kode client, mqtt-cred.json, dan supervise.sh ini.
#   Setelah VM diganti, pulihkan sekali dengan menjalankan ulang
#   install.sh modul ini (idempotent — kredensial sudah ada, jadi tidak
#   minta password lagi) atau langsung `bash ~/workspace/wguard-mqtt/supervise.sh`;
#   cron 5 menit ikut terpasang lagi oleh install.sh.
#
# TUGAS JAWAB-INBOX (wg-mqtt, interval 2 menit) — WAJIB saat install:
#   install.sh memasang publish-reply.py + cron-jawab-inbox.md
#   (definisi tugas, id sudah diganti id Muse ini) ke $BASE.
#   Shell TIDAK BISA membuat runtime cron — Muse yang menjalankan
#   install WAJIB membuat tugas itu sendiri sekali saja dari file
#   tersebut (id wguard-mqtt-jawab-inbox, interval 2 menit).
#   Tanpa tugas itu, pesan panel hanya sampai inbox, tidak pernah dijawab.
#
# Env yang dihormati (opsional):
#   MQTT_PASS, MUSE_ID (override darurat), WGUARD_MQTT_HOST (default
#   10.200.200.1), WGUARD_MQTT_PORT (default 1883),
#   WGUARD_MQTT_NO_CRON=1 (tes saja: jangan pasang cron).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BASE="$HOME/workspace/wguard-mqtt"
IDS_FILE="$SCRIPT_DIR/muse-ids.conf"
MQTT_HOST="${WGUARD_MQTT_HOST:-10.200.200.1}"
MQTT_PORT="${WGUARD_MQTT_PORT:-1883}"

# ---------- 1. Cari wg-muse.conf + baca Address (SEBELUM install apa pun) ----------
CONF_FILE=""
for cand in "./wg-muse.conf" "$HOME/workspace/wg-muse.conf" "$HOME/wg-muse.conf"; do
    if [ -f "$cand" ] && grep -qi '^Address' "$cand" 2>/dev/null; then
        CONF_FILE="$cand"; break
    fi
done
if [ -z "$CONF_FILE" ]; then
    for cand in "$HOME"/workspace/wg-muse-*.conf; do
        [ -f "$cand" ] || continue
        if grep -qi '^Address' "$cand" 2>/dev/null; then
            CONF_FILE="$cand"; break
        fi
    done
fi

MY_IP=""
if [ -n "$CONF_FILE" ]; then
    ADDR="$(grep -i -m1 '^Address' "$CONF_FILE" | sed 's/.*=[[:space:]]*//;s/[[:space:]]//g')"
    MY_IP="${ADDR%%/*}"
    echo "wg-muse.conf: $CONF_FILE (Address $ADDR)"
fi

# ---------- 2. Petakan IP -> id ----------
lookup_id() {
    local ip="$1" f="$2" found=""
    if [ -f "$f" ]; then
        found="$(awk -v ip="$ip" '$1 == ip {print $2; exit}' "$f")"
    fi
    if [ -z "$found" ]; then
        case "$ip" in
            10.200.200.4)  found="muse-a" ;;
            10.200.200.5)  found="muse-b" ;;
            10.200.200.30) found="muse-c" ;;
            10.200.200.31) found="muse-d" ;;
            10.200.200.32) found="muse-e" ;;
        esac
    fi
    printf '%s' "$found"
}

MUSE_ID_RESOLVED=""
if [ -n "$MY_IP" ]; then
    MUSE_ID_RESOLVED="$(lookup_id "$MY_IP" "$IDS_FILE")"
fi

if [ -n "${MUSE_ID:-}" ]; then
    case "$MUSE_ID" in muse-a|muse-b|muse-c|muse-d|muse-e) ;;
        *) echo "MUSE_ID override tidak valid: $MUSE_ID (harus muse-a..e)"; exit 1 ;;
    esac
    if [ "$MUSE_ID" != "${MUSE_ID_RESOLVED:-}" ]; then
        echo "PERINGATAN: MUSE_ID override $MUSE_ID dipakai (wg-muse.conf bilang ${MUSE_ID_RESOLVED:-tidak dikenal})."
    fi
    MUSE_ID_RESOLVED="$MUSE_ID"
fi

if [ -z "$MUSE_ID_RESOLVED" ]; then
    if [ -z "$CONF_FILE" ]; then
        echo "GAGAL: wg-muse.conf tidak ditemukan di ./wg-muse.conf, ~/workspace/wg-muse.conf, ~/workspace/wg-muse-*.conf, atau ~/wg-muse.conf."
    else
        echo "GAGAL: IP $MY_IP (dari $CONF_FILE) tidak ada di muse-ids.conf — Muse baru? Tambahkan dulu baris '$MY_IP muse-x' ke muse-ids.conf di repo."
    fi
    echo "Tidak ada yang diinstall. MUSE_ID manual TIDAK dipakai sebagai fallback."
    exit 1
fi
MUSE_ID="$MUSE_ID_RESOLVED"
echo "Identitas Muse ini: $MUSE_ID (IP $MY_IP)"

# ---------- 3. Install kode ----------
mkdir -p "$BASE/inbox" "$BASE/logs"
cp "$SCRIPT_DIR/muse-mqtt-client.py" "$SCRIPT_DIR/hook-check-inbox.py" "$SCRIPT_DIR/publish-reply.py" "$BASE/"
chmod +x "$BASE/muse-mqtt-client.py" "$BASE/hook-check-inbox.py" "$BASE/publish-reply.py"
# Identitas untuk publish-reply.py + definisi tugas jawab-inbox (id diganti)
printf '%s' "$MUSE_ID" > "$BASE/muse-id"
sed "s/{MUSE_ID}/$MUSE_ID/g" "$SCRIPT_DIR/cron-jawab-inbox.md" > "$BASE/cron-jawab-inbox.md"
echo "tugas jawab-inbox: $BASE/cron-jawab-inbox.md (id wguard-mqtt-jawab-inbox, interval 2 menit)"

echo "== [$MUSE_ID] install paho-mqtt =="
python3 -c "import paho.mqtt.client" 2>/dev/null || pip3 install --break-system-packages paho-mqtt 2>/dev/null || pip3 install paho-mqtt
python3 -c "import paho.mqtt.client; print('paho ok')"
# PySocks WAJIB: client konek ke broker tunnel via SOCKS5 wgtcp
# (127.0.0.1:18000) — direct ke 10.200.200.x diblokir sandbox (EPERM).
python3 -c "import socks" 2>/dev/null || pip3 install --break-system-packages PySocks 2>/dev/null || pip3 install PySocks
python3 -c "import socks; print('pysocks ok')"

# ---------- 4. Kredensial ----------
NO_CRED=0
CRED_FILE="$BASE/mqtt-cred.json"
if [ -f "$CRED_FILE" ]; then
    echo "Kredensial MQTT sudah ada ($CRED_FILE) — dipakai, tidak minta lagi."
elif [ -n "${MQTT_PASS:-}" ]; then
    printf '{"user":"wguard-mqtt","password":"%s"}' "$MQTT_PASS" > "$CRED_FILE"
    chmod 600 "$CRED_FILE"
    unset MQTT_PASS
    echo "Kredensial MQTT disimpan sekali ke $CRED_FILE (600)."
else
    NO_CRED=1
    echo ""
    echo "MQTT password belum ada — minta ke Wahyu di chat ini."
    echo "Client TIDAK dinyalakan dulu (supervise menolak start tanpa kredensial)."
fi

# ---------- 5. supervise.sh (pola WGuard) — keep-alive wg-mqtt ----------
cat > "$BASE/supervise.sh" <<EOF
#!/usr/bin/env bash
# WGuard-MQTT client supervise — KEEP-ALIVE wg-mqtt.
# Dipanggil tiap 5 menit via cron, saat install, dan setelah VM diganti
# (jalankan ulang install.sh modul ini atau script ini langsung).
# Urutan cek (jangan dibalik): tunnel dulu, kredensial, baru proses.
# File ini dibuat oleh modules/mqtt/install.sh; JANGAN edit manual kecuali perlu.
set -u
BASE="\$HOME/workspace/wguard-mqtt"
export MUSE_ID="$MUSE_ID"
export WGUARD_MQTT_HOST="$MQTT_HOST"
export WGUARD_MQTT_PORT="$MQTT_PORT"
export WGUARD_MQTT_CRED_FILE="\$BASE/mqtt-cred.json"
export WGUARD_MQTT_DIR="\$BASE"
log() { echo "\$(date '+%F %T') supervise: \$*" >> "\$BASE/supervise.log"; }
# 1. tunnel WGuard up dulu (wgtcp jalan) — kalau tunnel mati, jangan start MQTT
pgrep -f "wgtcp" >/dev/null 2>&1 || { log "tunnel wgtcp belum up — tunggu, client tidak dinyalakan"; exit 0; }
# 2. tanpa kredensial: jangan start (hindari crash-loop reconnect auth gagal)
[ -f "\$BASE/mqtt-cred.json" ] || { log "mqtt-cred.json belum ada — tunggu password, client tidak dinyalakan"; exit 0; }
# 3. proses client untuk BASE ini masih hidup?
if pgrep -f "\$BASE/muse-mqtt-client.py" >/dev/null 2>&1; then
  exit 0
fi
log "client \$MUSE_ID mati/tidak ada — nyalakan ulang"
nohup python3 "\$BASE/muse-mqtt-client.py" >> "\$BASE/client.log" 2>&1 &
log "client \$MUSE_ID dimulai pid \$!"
echo "client \$MUSE_ID dimulai pid \$!"
EOF
chmod +x "$BASE/supervise.sh"

# ---------- 6. cron ----------
if [ "${WGUARD_MQTT_NO_CRON:-}" = "1" ]; then
    echo "(tes: cron dilewati karena WGUARD_MQTT_NO_CRON=1)"
else
    echo "== [$MUSE_ID] cron supervise tiap 5 menit + hook tiap menit =="
    (crontab -l 2>/dev/null | grep -v "wguard-mqtt/supervise.sh" | grep -v "wguard-mqtt/hook-check-inbox.py" || true
     echo "*/5 * * * * $BASE/supervise.sh >/dev/null 2>&1"
     echo "* * * * * python3 $BASE/hook-check-inbox.py >> $BASE/hook.log 2>&1") | crontab -
fi

# ---------- 6b. Tugas jawab-inbox (WAJIB — seperti supervise) ----------
# Shell tidak bisa membuat runtime cron; Muse yang menjalankan install
# ini WAJIB membuat tugas wguard-mqtt-jawab-inbox (interval 2 menit)
# dari $BASE/cron-jawab-inbox.md, sekali saja. Tanpa itu pesan panel
# hanya sampai inbox, tidak pernah dijawab. Cek apakah sudah ada:
if ls "$HOME"/workspace/cron.d/minutely/wguard-mqtt-jawab-inbox__interval@2m.md >/dev/null 2>&1; then
    echo "tugas jawab-inbox SUDAH ADA (wguard-mqtt-jawab-inbox, interval 2 menit)."
else
    echo ""
    echo "WAJIB — TUGAS JAWAB-INBOX BELUM ADA:"
    echo "Buat runtime cron dari $BASE/cron-jawab-inbox.md sekarang:"
    echo "  id: wguard-mqtt-jawab-inbox | interval: 2 menit | timeout: 600 dtk"
    echo "  judul: WGuard-MQTT — jawab inbox $MUSE_ID"
    echo "  body: isi file tersebut (sudah berisi id Muse ini)."
    echo "Tanpa tugas ini, Muse ini TIDAK menjawab pesan panel."
fi

# ---------- 7. Start (hanya bila ada kredensial) ----------
if [ "$NO_CRED" = "1" ]; then
    echo ""
    echo "OK [$MUSE_ID] — kode terpasang, client BELUM jalan (menunggu password)."
    echo "Langkah berikut: Muse ini minta password MQTT ke Wahyu di chat ini,"
    echo "lalu install ulang sekali (kode tidak diulang dari nol, kredensial"
    echo "yang disimpan): MQTT_PASS='<pass>' bash modules/mqtt/install.sh"
    echo "dari clone repo WGuard — atau dari \$BASE bila install.sh masih ada."
    exit 0
fi

bash "$BASE/supervise.sh"
sleep 3
pgrep -af "$BASE/muse-mqtt-client.py" || { echo "client GAGAL start — lihat $BASE/client.log"; tail -n 30 "$BASE/client.log"; exit 1; }
tail -n 10 "$BASE/client.log"
echo ""
echo "OK [$MUSE_ID] — client jalan. Cek dari panel: status harus jadi Online."
echo "Uji: kirim pesan dari panel ke $MUSE_ID, lalu cek: ls $BASE/inbox/"
