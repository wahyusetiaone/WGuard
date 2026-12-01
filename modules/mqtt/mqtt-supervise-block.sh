# --- WGuard-MQTT (modul opsional, dikelola modules/mqtt/install.sh) ---
# Blok ini disisipkan install.sh modul MQTT ke supervise.sh WGuard
# (~/wg-userspace/supervise.sh) di antara marker BEGIN/END
# di bawah — splice idempotent, JANGAN edit manual di file tujuan.
# Rantai: tunnel (blok wgtcp di atas) HARUS sudah up dulu; blok ini
# hanya jalan bila tunnel up DAN modul MQTT terdaftar (flag true).
# Yang dijaga: dependensi pip, kredensial, proses client, script hook,
# dan liveness hook (apakah hook masih polling).
# Daemon cron + crontab sistem TIDAK lagi dijaga: pemicu tunggal adalah
# cron runtime wg-tunnel-watchdog tiap 5 menit (bertahan saat recycle).
# Status ditulis ke $MQTT_BASE/.supervise-status (OK / REPAIRED /
# WAITING / FAILED / OFF) — dibaca cron wg-tunnel-watchdog untuk laporan.
# BEGIN WGUARD-MQTT
MQTT_BASE="/home/hatch/wguard-mqtt"
supervise_mqtt() {
    local flag="$MQTT_BASE/.supervise-enabled"
    local status_file="$MQTT_BASE/.supervise-status"
    local mlog="$MQTT_BASE/supervise.log"
    local repairs=""
    local muse_id="muse-a"
    [ -f "$MQTT_BASE/muse-id" ] && muse_id="$(cat "$MQTT_BASE/muse-id")"
    # Modul tidak terdaftar = jangan cek apa-apa.
    if [ "$(cat "$flag" 2>/dev/null)" != "true" ]; then
        printf 'OFF %s modul tidak terdaftar di supervise\n' "$(date '+%F %T')" > "$status_file"
        return 0
    fi
    # Tunnel harus up dulu (blok wgtcp di atas sudah mencoba menyalakannya).
    if ! curl -s --max-time 5 http://127.0.0.1:18080/healthz 2>/dev/null | grep -q ok; then
        echo "$(date '+%F %T') supervise: tunnel wgtcp belum up — tunggu, client MQTT tidak dinyalakan" >> "$mlog"
        printf 'WAITING %s tunnel wgtcp belum up\n' "$(date '+%F %T')" > "$status_file"
        return 0
    fi
    # 1. dependensi Python (hilang tiap VM di-recycle — install ulang di sini).
    if ! python3 -c "import paho.mqtt.client, socks" 2>/dev/null; then
        timeout 120 apt-get update >/dev/null 2>&1 || true
        pip3 install --break-system-packages paho-mqtt PySocks >/dev/null 2>&1 || pip3 install paho-mqtt PySocks >/dev/null 2>&1
        if python3 -c "import paho.mqtt.client, socks" 2>/dev/null; then
            repairs="install ulang paho-mqtt+PySocks"
            echo "$(date '+%F %T') supervise: perbaiki: install ulang paho-mqtt+PySocks" >> "$mlog"
        else
            echo "$(date '+%F %T') supervise: GAGAL install paho-mqtt/PySocks — client tidak bisa start" >> "$mlog"
            printf 'FAILED %s pip install paho-mqtt/PySocks gagal\n' "$(date '+%F %T')" > "$status_file"
            return 0
        fi
    fi
    # 2. tanpa kredensial: jangan start (hindari crash-loop reconnect auth gagal).
    if [ ! -f "$MQTT_BASE/mqtt-cred.json" ]; then
        echo "$(date '+%F %T') supervise: mqtt-cred.json belum ada — tunggu password, client tidak dinyalakan" >> "$mlog"
        printf 'WAITING %s mqtt-cred.json belum ada\n' "$(date '+%F %T')" > "$status_file"
        return 0
    fi
    # 3. proses client masih hidup?
    if ! pgrep -f "$MQTT_BASE/muse-mqtt-client.py" >/dev/null 2>&1; then
        echo "$(date '+%F %T') supervise: client $muse_id mati/tidak ada — nyalakan ulang" >> "$mlog"
        MUSE_ID="$muse_id" WGUARD_MQTT_HOST="10.200.200.1" WGUARD_MQTT_PORT="1883" WGUARD_MQTT_CRED_FILE="$MQTT_BASE/mqtt-cred.json" WGUARD_MQTT_DIR="$MQTT_BASE" nohup python3 "$MQTT_BASE/muse-mqtt-client.py" >> "$MQTT_BASE/client.log" 2>&1 &
        local newpid=$!
        echo "$(date '+%F %T') supervise: client $muse_id dimulai pid $newpid" >> "$mlog"
        repairs="${repairs:+$repairs, }client dinyalakan ulang (pid $newpid)"
        sleep 2
        if ! pgrep -f "$MQTT_BASE/muse-mqtt-client.py" >/dev/null 2>&1; then
            echo "$(date '+%F %T') supervise: client $muse_id gagal start — lihat $MQTT_BASE/client.log" >> "$mlog"
            printf 'FAILED %s client gagal start\n' "$(date '+%F %T')" > "$status_file"
            return 0
        fi
    fi
    # 4. hook jawab-inbox — pastikan script polling-nya tetap ada.
    # hooks tinggal di home, sejajar $MQTT_BASE (bukan di dalam workspace).
    local hooks_dir="$(dirname "$MQTT_BASE")/hooks/scripts"
    local hook_src="$MQTT_BASE/hook-jawab-inbox.sh"
    local hook_dst="$hooks_dir/wguard-mqtt-jawab-inbox.sh"
    if [ -f "$hook_src" ]; then
        mkdir -p "$hooks_dir" 2>/dev/null || true
        if [ ! -f "$hook_dst" ] || [ ! -x "$hook_dst" ]; then
            cp "$hook_src" "$hook_dst" && chmod +x "$hook_dst" && repairs="${repairs:+$repairs, }script hook jawab-inbox dipulihkan ke $hook_dst"
        elif ! cmp -s "$hook_src" "$hook_dst"; then
            cp "$hook_src" "$hook_dst" && chmod +x "$hook_dst" && repairs="${repairs:+$repairs, }script hook jawab-inbox diperbarui ke $hook_dst"
        fi
    else
        echo "$(date '+%F %T') supervise: hook-jawab-inbox.sh tidak ada di $MQTT_BASE — lewati pantau hook" >> "$mlog"
    fi
    # 5. hook jawab-inbox — apakah masih polling? (Di blok yang sama:
    #    client sudah on, turunannya hook harus jalan juga.)
    #    Hook itu milik runtime (bukan proses di VM), jadi supervise
    #    TIDAK BISA me-restart-nya sendiri — yang bisa dicek adalah
    #    jejaknya: tiap poll menulis satu entri ke hooks log. Kalau
    #    tidak ada poll >5 menit, hook mati/dinonaktifkan dan butuh
    #    Muse untuk mengaktifkannya lagi (status FAILED di bawah,
    #    dilaporkan cron watchdog).
    local hook_def="$(dirname "$hooks_dir")/definitions/wguard-mqtt-jawab-inbox.json"
    local hook_log="$(dirname "$hooks_dir")/logs/wguard-mqtt-jawab-inbox.jsonl"
    local hook_dead=""
    if [ ! -f "$hook_def" ]; then
        hook_dead="definisi hook tidak ada"
    elif ! grep -q '"enabled": *true' "$hook_def" 2>/dev/null; then
        hook_dead="hook dinonaktifkan"
    elif [ ! -f "$hook_log" ]; then
        echo "$(date '+%F %T') supervise: log hook belum ada — lewati cek polling hook" >> "$mlog"
    else
        local last_ms now_ms age_s
        last_ms="$(tail -1 "$hook_log" 2>/dev/null | jq -r '.finished_at_ms // empty' 2>/dev/null || true)"
        now_ms="$(date +%s%3N)"
        if [ -n "$last_ms" ] && [ "$now_ms" -gt "$last_ms" ]; then
            age_s=$(( (now_ms - last_ms) / 1000 ))
            if [ "$age_s" -gt 300 ]; then
                hook_dead="hook tidak polling sejak ${age_s} detik"
            fi
        fi
    fi
    if [ -n "$hook_dead" ]; then
        echo "$(date '+%F %T') supervise: hook jawab-inbox mati: $hook_dead" >> "$mlog"
        printf 'FAILED %s hook jawab-inbox: %s\n' "$(date '+%F %T')" "$hook_dead" > "$status_file"
        return 0
    fi
    if [ -n "$repairs" ]; then
        printf 'REPAIRED %s %s\n' "$(date '+%F %T')" "$repairs" > "$status_file"
    else
        printf 'OK %s client hidup\n' "$(date '+%F %T')" > "$status_file"
    fi
    return 0
}
supervise_mqtt
# END WGUARD-MQTT
