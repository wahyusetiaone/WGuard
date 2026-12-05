#!/bin/bash
# supervise.sh — watchdog for the WG-over-TCP tunnel (generic version).
# Safe to run every few minutes (e.g. via a Muse cron every 5 minutes).
# Restarts wgtcp when down.
# v1.1.0: NO SSH tunnel anymore. wgtcp dials the Cloud D relay DIRECTLY over
# TCP (public port 48213). The relay is a systemd service
# (wg-tcp-relay.service) and restarts itself; nothing to do for it here.
# v1.2.1: this script ALSO keeps sshd alive — install openssh-server if
# the package is gone, fix sshd_config, start sshd if dead, and make sure
# the GitHub public keys are in both authorized_keys files. A fresh VM
# with no SSH used to leave the reverse forward :22 with nothing behind
# it; now supervise.sh closes that hole every cycle (ported from the
# Muse-A watchdog cron reverse-tunnel-5222-watchdog).
# Uses PID files, never pkill patterns (pkill -f can match this script itself).
#
# Env overrides:
#   WG_RELAY   TCP address of the relay (default 217.216.146.111:48213)
#   WG_CONFIG  WireGuard .conf (default $BASE/wg-muse.conf)
#   WGUARD_GITHUB_USER  GitHub user whose public keys are auto-inserted
#                       (default wahyusetiaone; source: github.com/<user>.keys)
set -u
BASE="$(cd "$(dirname "$0")" && pwd)"
LOG="$BASE/logs/supervise.log"
mkdir -p "$BASE/logs"

WG_RELAY="${WG_RELAY:-217.216.146.111:48213}"
WG_CONFIG="${WG_CONFIG:-$BASE/wg-muse.conf}"

log() { echo "$(date '+%F %T') [supervise] $*" >> "$LOG"; }

alive_pid() { # alive_pid <pidfile> <pattern-in-cmdline>
    local pidfile="$1" pattern="$2"
    [ -f "$pidfile" ] || return 1
    local pid
    pid=$(cat "$pidfile" 2>/dev/null) || return 1
    [ -n "$pid" ] || return 1
    [ -d "/proc/$pid" ] || return 1
    grep -q "$pattern" "/proc/$pid/cmdline" 2>/dev/null
}

# wgtcp: health endpoint must answer.
if ! curl -s --max-time 5 http://127.0.0.1:18080/healthz 2>/dev/null | grep -q ok; then
    log "wgtcp down, starting (relay $WG_RELAY)"
    if alive_pid "$BASE/logs/wgtcp.pid" "wgtcp"; then
        kill "$(cat "$BASE/logs/wgtcp.pid")" 2>/dev/null || true
        sleep 1
    fi
    setsid nohup "$BASE/wgtcp" -config "$WG_CONFIG" -relay "$WG_RELAY" > "$BASE/logs/wgtcp.log" 2>&1 < /dev/null &
    echo $! > "$BASE/logs/wgtcp.pid"
    sleep 5
    if curl -s --max-time 5 http://127.0.0.1:18080/healthz 2>/dev/null | grep -q ok; then
        log "wgtcp started"
    else
        log "wgtcp FAILED to start"
    fi
fi

# --- sshd: keep alive + config + keys (v1.2.1) ---------------------------
# Best-effort, never breaks wgtcp supervision above: every failure here
# only logs. Ported from the Muse-A watchdog cron
# (reverse-tunnel-5222-watchdog, every 5 min).
WGUARD_GITHUB_USER="${WGUARD_GITHUB_USER:-wahyusetiaone}"
SSHD_KEYS_PERSIST="$HOME/workspace/ssh-keys/github-${WGUARD_GITHUB_USER}.pub"
SUDO_SSH=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then SUDO_SSH="sudo"; fi

sshd_has_line() { # sshd_has_line <line> <file>
    if [ -n "$SUDO_SSH" ]; then $SUDO_SSH grep -Fxq "$1" "$2" 2>/dev/null; else grep -Fxq "$1" "$2" 2>/dev/null; fi
}

sshd_append_line() { # sshd_append_line <line> <file>
    if [ -n "$SUDO_SSH" ]; then echo "$1" | $SUDO_SSH tee -a "$2" >/dev/null; else echo "$1" >> "$2"; fi
}

sshd_ensure_setting() { # sshd_ensure_setting <file> <key> <value>
    # Exactly one active line with the right value, and no other line
    # mentioning this key (commented or not) -> already good, touch nothing.
    local file="$1" key="$2" value="$3"
    [ -f "$file" ] || return 1
    if [ "$(grep -c "^${key}[[:space:]]" "$file" 2>/dev/null)" = 1 ] \
       && grep -Eq "^${key}[[:space:]]+${value}([[:space:]]|$)" "$file" 2>/dev/null \
       && [ "$(grep -c "^[[:space:]]*#?[[:space:]]*${key}[[:space:]]" "$file" 2>/dev/null)" = 1 ]; then
        return 0
    fi
    # Otherwise delete EVERY line for this key (a plain sed replace would
    # only hit the first match and could leave a stale second line behind),
    # then append exactly one correct line.
    $SUDO_SSH sed -i -E "/^[[:space:]]*#?[[:space:]]*${key}[[:space:]]/d" "$file" 2>/dev/null || return 1
    sshd_append_line "${key} ${value}" "$file" || return 1
    return 0
}

sshd_ensure_keys_in_file() { # sshd_ensure_keys_in_file <keyfile-src> <authorized_keys>
    local src="$1" ak="$2"
    local dir
    dir="$(dirname "$ak")"
    mkdir -p "$dir" 2>/dev/null || $SUDO_SSH mkdir -p "$dir" 2>/dev/null || return 1
    chmod 700 "$dir" 2>/dev/null || $SUDO_SSH chmod 700 "$dir" 2>/dev/null || true
    touch "$ak" 2>/dev/null || $SUDO_SSH touch "$ak" 2>/dev/null || return 1
    chmod 600 "$ak" 2>/dev/null || $SUDO_SSH chmod 600 "$ak" 2>/dev/null || true
    local line
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        sshd_has_line "$line" "$ak" || sshd_append_line "$line" "$ak" || return 1
    done < "$src"
    return 0
}

ensure_sshd() {
    # 1) package: install openssh-server if the sshd binary is missing
    #    (fresh VM: /etc and /root are gone, the package with them).
    if ! command -v sshd >/dev/null 2>&1; then
        log "sshd binary missing, installing openssh-server"
        # Cache dulu (tanpa apt, tanpa jaringan): .deb di $BASE/apt-cache
        # (persisten di home, diisi dari /var/cache/apt/archives sehabis
        # install apt yang sukses). apt update lewat egress proxy bisa
        # 4-13 menit — itu yang bikin sshd lama hidup sehabis ganti VM.
        local cache_dir="$BASE/apt-cache"
        local cached=0
        if [ -f "$cache_dir"/openssh-sftp-server_*.deb ] && [ -f "$cache_dir"/openssh-server_*.deb ]; then
            # dpkg bisa terkunci proses lain (replay apt runtime sehabis
            # ganti VM) — coba ulang sampai ~90 detik sebelum menyerah ke apt.
            local tries=0
            while [ "$tries" -lt 18 ]; do
                if $SUDO_SSH dpkg -i "$cache_dir"/openssh-sftp-server_*.deb "$cache_dir"/openssh-server_*.deb >/dev/null 2>&1; then
                    cached=1
                    log "openssh-server installed from cache (dpkg, tanpa apt)"
                    break
                fi
                tries=$((tries + 1))
                sleep 5
            done
            [ "$cached" -eq 0 ] && log "install dari cache gagal, fallback ke apt"
        fi
        if [ "$cached" -eq 0 ]; then
            $SUDO_SSH apt-get update -qq >/dev/null 2>&1 || true
            if $SUDO_SSH apt-get install -y openssh-server >/dev/null 2>&1; then
                log "openssh-server installed via apt"
            else
                log "openssh-server install FAILED"
                return 0
            fi
        fi
        # Isi ulang cache dari /var/cache (supaya replacement berikutnya
        # juga bisa pakai cache, walau apt sempat jalan).
        for d in /var/cache/apt/archives/openssh-server_*.deb /var/cache/apt/archives/openssh-sftp-server_*.deb; do
            [ -f "$d" ] && cp "$d" "$cache_dir"/ 2>/dev/null || true
        done
        $SUDO_SSH systemctl enable --now ssh 2>/dev/null || $SUDO_SSH service ssh start 2>/dev/null || true
        log "openssh-server installed, sshd started"
    fi
    # 2) service: start if not active.
    if command -v systemctl >/dev/null 2>&1; then
        if ! systemctl is-active --quiet ssh 2>/dev/null; then
            if $SUDO_SSH systemctl start ssh 2>/dev/null; then
                log "sshd was down, started"
            else
                log "sshd down and start FAILED"
            fi
        fi
    else
        $SUDO_SSH service ssh start 2>/dev/null || true
    fi
    # 3) config: key-only auth, both authorized_keys paths; reload if changed.
    if [ -f /etc/ssh/sshd_config ]; then
        local before after
        before="$(md5sum /etc/ssh/sshd_config 2>/dev/null | cut -d' ' -f1)"
        sshd_ensure_setting /etc/ssh/sshd_config PubkeyAuthentication yes || true
        sshd_ensure_setting /etc/ssh/sshd_config PasswordAuthentication no || true
        sshd_ensure_setting /etc/ssh/sshd_config AuthorizedKeysFile "/root/.ssh/authorized_keys $HOME/.ssh/authorized_keys" || true
        after="$(md5sum /etc/ssh/sshd_config 2>/dev/null | cut -d' ' -f1)"
        if [ -n "$before" ] && [ "$before" != "$after" ]; then
            if $SUDO_SSH sshd -t 2>/dev/null; then
                $SUDO_SSH systemctl reload ssh 2>/dev/null || $SUDO_SSH systemctl restart ssh 2>/dev/null || $SUDO_SSH service ssh restart 2>/dev/null || true
                log "sshd_config fixed + reloaded"
            else
                log "sshd_config changed but sshd -t FAILED (left as-is)"
            fi
        fi
    fi
    # 4) keys: restore /root file wholesale if missing (old watchdog behavior),
    #    then make sure the GitHub keys are in BOTH authorized_keys files.
    if [ ! -s /root/.ssh/authorized_keys ] && [ -s "$HOME/.ssh/authorized_keys" ]; then
        mkdir -p /root/.ssh 2>/dev/null || $SUDO_SSH mkdir -p /root/.ssh 2>/dev/null || true
        if cp "$HOME/.ssh/authorized_keys" /root/.ssh/authorized_keys 2>/dev/null || $SUDO_SSH cp "$HOME/.ssh/authorized_keys" /root/.ssh/authorized_keys 2>/dev/null; then
            chmod 600 /root/.ssh/authorized_keys 2>/dev/null || $SUDO_SSH chmod 600 /root/.ssh/authorized_keys 2>/dev/null || true
            log "restored /root/.ssh/authorized_keys from home copy"
        fi
    fi
    local key_src=""
    if [ -s "$SSHD_KEYS_PERSIST" ]; then
        key_src="$SSHD_KEYS_PERSIST"
    else
        # No persistent copy: one best-effort fetch from the public endpoint.
        local tmpk
        tmpk="$(mktemp)"
        if curl -fsSL --max-time 15 "https://github.com/${WGUARD_GITHUB_USER}.keys" -o "$tmpk" 2>/dev/null && [ -s "$tmpk" ]; then
            mkdir -p "$(dirname "$SSHD_KEYS_PERSIST")" 2>/dev/null || true
            cp "$tmpk" "$SSHD_KEYS_PERSIST" 2>/dev/null && chmod 600 "$SSHD_KEYS_PERSIST" 2>/dev/null || true
            [ -s "$SSHD_KEYS_PERSIST" ] && key_src="$SSHD_KEYS_PERSIST"
        fi
        rm -f "$tmpk"
    fi
    if [ -n "$key_src" ]; then
        local ak
        for ak in /root/.ssh/authorized_keys "$HOME/.ssh/authorized_keys"; do
            sshd_ensure_keys_in_file "$key_src" "$ak" || log "could not install keys into $ak"
        done
    fi
    return 0
}

ensure_sshd || log "sshd ensure failed (non-fatal)"
