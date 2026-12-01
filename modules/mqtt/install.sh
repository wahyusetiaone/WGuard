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
# KEEP-ALIVE (blok MQTT di dalam supervise WGuard — SATU supervise):
#   Supervise WGuard (~/workspace/wg-userspace/supervise.sh) adalah
#   SATU-SATUNYA tempat logika self-heal — blok MQTT disisipkan ke
#   dalamnya oleh install.sh (mqtt-splice-supervise.py, idempotent,
#   di antara marker # BEGIN/END WGUARD-MQTT). TIDAK ADA lagi
#   supervise.sh MQTT sendiri dan TIDAK ADA cron watchdog MQTT sendiri.
#   install.sh menulis "true" ke
#   ~/workspace/wguard-mqtt/.supervise-enabled saat install awal —
#   tanpa flag itu blok MQTT diam (client tidak dicek).
#   Tiap dipanggil (cron runtime wg-tunnel-watchdog 5 menit, saat
#   install, dan setelah VM diganti) blok MQTT memeriksa, berurutan:
#     0. flag .supervise-enabled == "true" — kalau tidak, diam;
#     1. tunnel wgtcp up dulu (healthz 127.0.0.1:18080) — kalau tunnel
#        mati, TUNGGU tunnel up (client tidak bisa konek tanpa tunnel);
#     2. dependensi pip paho-mqtt + PySocks — hilang tiap VM diganti,
#        install ulang di sini (apt-get update dulu — pelajaran recycle);
#     3. file kredensial ada — tanpa itu jangan start (hindari loop
#        reconnect yang gagal auth terus-menerus);
#     4. proses muse-mqtt-client.py untuk BASE ini masih hidup atau
#        tidak — kalau mati, nyalakan ulang. Reconnect ke broker
#        ditangani client sendiri (heartbeat status tiap 25 dtk +
#        backoff auto-reconnect paho 1..30 dtk);
#     5. script hook-jawab-inbox.sh masih ada di ~/hooks/scripts —
#        kalau hilang, pulihkan dari $BASE;
#     6. hook jawab-inbox masih polling — dicek dari jejaknya (entri
#        terakhir hooks log < 5 menit). Hook itu milik runtime, jadi
#        supervise TIDAK BISA me-restart-nya sendiri: kalau hook mati
#        atau dinonaktifkan, status jadi FAILED supaya cron watchdog
#        melapor dan Muse mengaktifkannya lagi.
#   Daemon cron + crontab sistem TIDAK lagi dijaga: pemicu tunggal
#   adalah cron runtime wg-tunnel-watchdog (bertahan saat recycle).
#   Hasil tiap jalan ditulis ke ~/.supervise-status (OK / REPAIRED /
#   WAITING / FAILED / OFF) supaya pemanggil bisa melapor.
#   BASE dihitung dari lokasi script ini sendiri, BUKAN $HOME — cron
#   sistem jalan dengan HOME=/root, dan supervise lama (pakai $HOME)
#   malah membuat direktori bayangan /root/workspace/wguard-mqtt dan
#   tidak pernah mengawasi client yang benar.
#   Catatan jujur soal recycle: crontab sistem, daemon cron, dan paket
#   pip IKUT HILANG saat VM diganti (sama seperti setting sistem lain).
#   Yang persisten di ~/workspace: kode client, mqtt-cred.json, flag
#   .supervise-enabled, dan blok MQTT di supervise WGuard. Cron runtime
#   wg-tunnel-watchdog (interval 5 menit) bertahan saat recycle dan
#   memicu supervise, yang memulihkan sisanya sendiri. Menjalankan
#   ulang install.sh (idempotent) juga memulihkan semuanya.
#
# HOOK JAWAB-INBOX (wg-mqtt, poll 30 detik) — WAJIB saat install:
#   install.sh memasang publish-reply.py + hook-jawab-inbox.md
#   (definisi hook, id sudah diganti id Muse ini) ke $BASE, dan script
#   polling hook-jawab-inbox.sh ke ~/hooks/scripts/.
#   Shell TIDAK BISA membuat runtime hook — Muse yang menjalankan
#   install WAJIB membuat hook itu sendiri sekali saja dari file
#   tersebut (id wguard-mqtt-jawab-inbox, poll 30 detik).
#   Tanpa hook itu, pesan panel hanya sampai inbox, tidak pernah dijawab.
#   Hook MENGGANTIKAN cron jawab-inbox 2 menit: cron membangunkan Muse
#   tiap 2 menit walau inbox kosong; hook hanya membangunkan bila ada
#   pesan panel baru (script ringan cek inbox tiap 30 detik).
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
cp "$SCRIPT_DIR/muse-mqtt-client.py" "$SCRIPT_DIR/hook-jawab-inbox.sh" "$SCRIPT_DIR/publish-reply.py" "$BASE/"
chmod +x "$BASE/muse-mqtt-client.py" "$BASE/hook-jawab-inbox.sh" "$BASE/publish-reply.py"
# Identitas untuk publish-reply.py + definisi hook jawab-inbox (id diganti)
printf '%s' "$MUSE_ID" > "$BASE/muse-id"
sed "s/{MUSE_ID}/$MUSE_ID/g" "$SCRIPT_DIR/hook-jawab-inbox.md" > "$BASE/hook-jawab-inbox.md"
mkdir -p "$HOME/hooks/scripts"
cp "$BASE/hook-jawab-inbox.sh" "$HOME/hooks/scripts/wguard-mqtt-jawab-inbox.sh"
chmod +x "$HOME/hooks/scripts/wguard-mqtt-jawab-inbox.sh"
echo "hook jawab-inbox: $BASE/hook-jawab-inbox.md (id wguard-mqtt-jawab-inbox, poll 30 detik)"

echo "== [$MUSE_ID] install paho-mqtt =="
python3 -c "import paho.mqtt.client" 2>/dev/null || pip3 install --break-system-packages paho-mqtt 2>/dev/null || pip3 install paho-mqtt
python3 -c "import paho.mqtt.client; print('paho ok')"
# PySocks WAJIB: client konek ke broker tunnel via SOCKS5 wgtcp
# (127.0.0.1:18000) — direct ke 10.200.200.x diblokir sandbox (EPERM).
python3 -c "import socks" 2>/dev/null || pip3 install --break-system-packages PySocks 2>/dev/null || pip3 install PySocks
python3 -c "import socks; print('pysocks ok')"

# ---------- 3b. Daftarkan modul ke supervise (flag "true") ----------
# supervise.sh hanya mengawasi client bila flag ini "true" — modul yang
# terinstall di VM ini ikut dicek, yang tidak terinstall tidak dicek.
echo "true" > "$BASE/.supervise-enabled"
echo "modul terdaftar di supervise ($BASE/.supervise-enabled = true)"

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

# ---------- 5. Splice blok MQTT ke supervise WGuard (SATU supervise) ----------
# Supervise WGuard (~/workspace/wg-userspace/supervise.sh) adalah
# SATU-SATUNYA supervise — blok MQTT disisipkan ke dalamnya, bukan
# file supervise sendiri. WGuard wajib sudah terpasang (file
# supervise-nya harus ada); kalau tidak ada, install GAGAL bersih —
# modul MQTT tidak bisa jalan tanpa WGuard.
WG_SUPERVISE="$HOME/workspace/wg-userspace/supervise.sh"
if [ ! -f "$WG_SUPERVISE" ]; then
    echo "GAGAL: supervise WGuard tidak ditemukan di $WG_SUPERVISE."
    echo "Pasang WGuard dulu (jalankan install.sh WGuard), lalu jalankan"
    echo "install MQTT ini lagi."
    exit 1
fi
python3 "$SCRIPT_DIR/mqtt-splice-supervise.py" "$SCRIPT_DIR/mqtt-supervise-block.sh" "$WG_SUPERVISE"
bash -n "$WG_SUPERVISE" || { echo "GAGAL: syntax supervise WGuard rusak sesudah splice."; exit 1; }
echo "blok MQTT tersisip di supervise WGuard: $WG_SUPERVISE"

# ---------- 6. Pemicu (cron runtime wg-tunnel-watchdog — WAJIB) ----------
# TIDAK ADA lagi baris crontab sistem untuk MQTT: daemon cron + crontab
# hilang tiap VM diganti, jadi pemicu tunggal adalah runtime cron
# wg-tunnel-watchdog (interval 5 menit, milik WGuard) yang memanggil
# supervise WGuard — dan supervise itu menjalankan blok MQTT.
# Shell tidak bisa membuat runtime cron; Muse yang menjalankan install
# ini WAJIB memastikan tugas wg-tunnel-watchdog sudah ada — cek dulu
# (daftar cron), kalau belum ada buat dari definisi WGuard, sekali saja.
# Tanpa tugas itu, supervise tidak terpanggil setelah VM diganti.
echo ""
echo "WAJIB — PEMICU wg-tunnel-watchdog:"
echo "Pastikan runtime cron ini sudah ada (cek daftar cron dulu):"
echo "  id: wg-tunnel-watchdog | interval: 5 menit"
echo "  tugas: jalankan ~/workspace/wg-userspace/supervise.sh"
echo "Tanpa tugas ini, supervise tidak terpanggil setelah VM diganti."

# ---------- 6b. Hook jawab-inbox (WAJIB — seperti supervise) ----------
# Shell tidak bisa membuat runtime hook; Muse yang menjalankan install
# ini WAJIB memastikan hook wguard-mqtt-jawab-inbox (poll 30 detik)
# sudah ada — cek dulu (daftar hook), kalau belum ada buat dari
# $BASE/hook-jawab-inbox.md, sekali saja. Tanpa itu pesan panel hanya
# sampai inbox, tidak pernah dijawab.
echo ""
echo "WAJIB — HOOK JAWAB-INBOX:"
echo "Pastikan runtime hook ini sudah ada (cek daftar hook dulu):"
echo "  id: wguard-mqtt-jawab-inbox | poll: 30 detik | timeout: 600 dtk"
echo "  judul: WGuard-MQTT — jawab inbox $MUSE_ID (hook)"
echo "  script: ~/hooks/scripts/wguard-mqtt-jawab-inbox.sh"
echo "  prompt: isi $BASE/hook-jawab-inbox.md (sudah berisi id Muse ini)."
echo "Kalau cron jawab-inbox 2 menit (wguard-mqtt-jawab-inbox) masih ada,"
echo "hapus cron itu setelah hook aktif — hook menggantikannya."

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

bash "$HOME/workspace/wg-userspace/supervise.sh"
sleep 3
pgrep -af "$BASE/muse-mqtt-client.py" || { echo "client GAGAL start — lihat $BASE/client.log"; tail -n 30 "$BASE/client.log"; exit 1; }
tail -n 10 "$BASE/client.log"
echo ""
echo "OK [$MUSE_ID] — client jalan. Cek dari panel: status harus jadi Online."
echo "Uji: kirim pesan dari panel ke $MUSE_ID, lalu cek: ls $BASE/inbox/"
