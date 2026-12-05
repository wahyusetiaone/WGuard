#!/bin/bash
# install.sh — install WGuard (WG-over-TCP client) on a Muse VPS.
# v1.2.1: DIRECT mode + reverse forward + sshd auto-install/monitor +
# SSH public key auto-insert from github.com/<user>.keys.
# wgtcp dials the Cloud D relay directly over TCP (public port 48213),
# and listens inside the netstack for inbound tunnel connections
# (default <own-tunnel-IP>:22 -> sshd).
#
# Usage:
#   ./install.sh [--config /path/to/wg-muse.conf] [--dir /path/to/install]
#
# Env overrides:
#   WG_RELAY          TCP address of the relay (default 217.216.146.111:48213)
#   WG_RELEASE_URL    Prebuilt wgtcp binary URL (default: v1.2.1 release asset)
#   GO_VERSION        Go version used when building from source (default 1.27.4)
#   WGUARD_GITHUB_USER GitHub user whose public keys are auto-inserted
#                     (default wahyusetiaone; source: github.com/<user>.keys)
#
# Prerequisites (must be done BEFORE running this):
#   1. This Muse has its OWN WireGuard peer on Cloud D (wg0). Create it in
#      the WG panel (http://10.200.200.1:8088, menu Tambah Device) — the
#      panel generates a .conf with a unique private key + IP (10.200.200.x).
#      NEVER reuse another Muse's .conf: one private key = one peer.
#   2. x86-64 Linux. The wgtcp binary is fully static; no Go needed unless
#      building from source (installer does that automatically when needed).
#   3. Root (or sudo) — only for openssh-server install + sshd config.
#      wgtcp itself runs as an ordinary user; without root the sshd steps
#      are skipped with a warning and the tunnel still installs.
set -eu

DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="${INSTALL_DIR:-$HOME/wg-tcp}"
WG_RELAY="${WG_RELAY:-217.216.146.111:48213}"
WG_RELEASE_URL="${WG_RELEASE_URL:-https://github.com/wahyusetiaone/WGuard/releases/download/v1.2.1/wgtcp}"
GO_VERSION="${GO_VERSION:-1.27.4}"
WGUARD_GITHUB_USER="${WGUARD_GITHUB_USER:-wahyusetiaone}"
CONFIG_SRC=""

while [ $# -gt 0 ]; do
    case "$1" in
        --config) CONFIG_SRC="$2"; shift 2 ;;
        --dir) INSTALL_DIR="$2"; shift 2 ;;
        *) echo "unknown argument: $1" >&2; exit 1 ;;
    esac
done

echo "== WGuard installer (v1.2.1, direct) =="
echo "install dir : $INSTALL_DIR"
echo "relay       : $WG_RELAY"
echo "github user : $WGUARD_GITHUB_USER"

[ "$(uname -m)" = "x86_64" ] || { echo "ERROR: only x86_64 is supported (got $(uname -m))" >&2; exit 1; }
command -v curl >/dev/null || { echo "ERROR: curl not found" >&2; exit 1; }

mkdir -p "$INSTALL_DIR/logs"
cp "$DIR/supervise.sh" "$INSTALL_DIR/"
chmod +x "$INSTALL_DIR/supervise.sh"

# Config: explicit --config wins, else a wg-muse.conf next to the installer.
if [ -n "$CONFIG_SRC" ]; then
    cp "$CONFIG_SRC" "$INSTALL_DIR/wg-muse.conf"
elif [ -f "$DIR/wg-muse.conf" ]; then
    cp "$DIR/wg-muse.conf" "$INSTALL_DIR/wg-muse.conf"
elif [ -f "$INSTALL_DIR/wg-muse.conf" ]; then
    echo "keeping existing $INSTALL_DIR/wg-muse.conf"
else
    echo "ERROR: no WireGuard config found." >&2
    echo "Pass your own .conf: ./install.sh --config /path/to/wg-muse.conf" >&2
    echo "Get one from the WG panel (Tambah Device) — one peer per Muse." >&2
    exit 1
fi
chmod 600 "$INSTALL_DIR/wg-muse.conf"

# Sanity: config must have the three fields, and must not be the template.
grep -q '^PrivateKey *= *[^<]' "$INSTALL_DIR/wg-muse.conf" || { echo "ERROR: PrivateKey missing or still a placeholder in wg-muse.conf" >&2; exit 1; }
grep -q '^Address *=' "$INSTALL_DIR/wg-muse.conf" || { echo "ERROR: Address missing in wg-muse.conf" >&2; exit 1; }
grep -q '^PublicKey *=' "$INSTALL_DIR/wg-muse.conf" || { echo "ERROR: PublicKey missing in wg-muse.conf" >&2; exit 1; }

# --- Get the wgtcp binary -----------------------------------------------
# 1) bundled next to this script, 2) prebuilt release asset, 3) build from source.
get_wgtcp() {
    if [ -x "$DIR/wgtcp" ]; then
        echo "using bundled wgtcp binary"
        cp "$DIR/wgtcp" "$INSTALL_DIR/wgtcp"
        return 0
    fi
    echo "downloading prebuilt wgtcp from $WG_RELEASE_URL ..."
    if curl -fsSL -o "$INSTALL_DIR/wgtcp" "$WG_RELEASE_URL" && [ -s "$INSTALL_DIR/wgtcp" ]; then
        chmod +x "$INSTALL_DIR/wgtcp"
        if "$INSTALL_DIR/wgtcp" --help >/dev/null 2>&1; then
            echo "prebuilt wgtcp OK"
            return 0
        fi
        echo "downloaded file is not a working wgtcp binary, falling back to source build"
        rm -f "$INSTALL_DIR/wgtcp"
    else
        echo "release download failed, falling back to source build"
        rm -f "$INSTALL_DIR/wgtcp"
    fi
    build_wgtcp
}

build_wgtcp() {
    echo "building wgtcp from source..."
    local go_bin=""
    if command -v go >/dev/null 2>&1; then
        go_bin="$(command -v go)"
    else
        local go_dir="$HOME/go"
        if [ ! -x "$go_dir/bin/go" ]; then
            echo "downloading Go $GO_VERSION ..."
            mkdir -p "$HOME/go-dl"
            curl -fsSL -o "$HOME/go-dl/go.tgz" "https://go.dev/dl/go${GO_VERSION}.linux-amd64.tar.gz" || { echo "ERROR: Go download failed" >&2; return 1; }
            tar -C "$HOME" -xzf "$HOME/go-dl/go.tgz"
            rm -f "$HOME/go-dl/go.tgz"
        fi
        go_bin="$go_dir/bin/go"
    fi
    (cd "$DIR/src" && CGO_ENABLED=0 "$go_bin" build -trimpath -ldflags='-s -w' -o "$INSTALL_DIR/wgtcp" .) || { echo "ERROR: source build failed" >&2; return 1; }
    chmod +x "$INSTALL_DIR/wgtcp"
    echo "source build OK"
}

get_wgtcp || exit 1

# Relay on Cloud D: check the shared relay answers on its public port
# (it is installed once, shared by all Muses — do NOT reinstall it per Muse).
RELAY_HOST="${WG_RELAY%:*}"
RELAY_PORT="${WG_RELAY##*:}"
if timeout 5 bash -c "echo > /dev/tcp/$RELAY_HOST/$RELAY_PORT" 2>/dev/null; then
    echo "relay on Cloud D OK ($WG_RELAY)"
else
    echo "WARNING: relay on Cloud D $WG_RELAY is not reachable." >&2
    echo "Install it once on Cloud D (see README.md, section 'Relay Cloud D')." >&2
    echo "Continuing anyway — the tunnel will come up once the relay is running." >&2
fi

# --- sshd: auto-install + config + keys (v1.2.1, best-effort) -------------
# A fresh VM may have no SSH at all — then the reverse forward :22 has
# nothing listening behind it. These steps fix that, but NEVER fail the
# install: on any problem they warn and the tunnel install continues.
# The same logic runs every 5 minutes in supervise.sh (see that file).
SUDO=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then SUDO="sudo"; fi

has_line() { # has_line <line> <file> — fixed-string match, sudo-aware
    if [ -n "$SUDO" ]; then $SUDO grep -Fxq "$1" "$2" 2>/dev/null; else grep -Fxq "$1" "$2" 2>/dev/null; fi
}

append_line() { # append_line <line> <file> — sudo-aware
    if [ -n "$SUDO" ]; then echo "$1" | $SUDO tee -a "$2" >/dev/null; else echo "$1" >> "$2"; fi
}

ensure_sshd_setting() { # ensure_sshd_setting <file> <key> <value>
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
    $SUDO sed -i -E "/^[[:space:]]*#?[[:space:]]*${key}[[:space:]]/d" "$file" 2>/dev/null || return 1
    append_line "${key} ${value}" "$file" || return 1
    return 0
}

ensure_keys_in_file() { # ensure_keys_in_file <keyfile-src> <authorized_keys>
    local src="$1" ak="$2"
    local dir
    dir="$(dirname "$ak")"
    mkdir -p "$dir" 2>/dev/null || $SUDO mkdir -p "$dir" 2>/dev/null || return 1
    chmod 700 "$dir" 2>/dev/null || $SUDO chmod 700 "$dir" 2>/dev/null || true
    touch "$ak" 2>/dev/null || $SUDO touch "$ak" 2>/dev/null || return 1
    chmod 600 "$ak" 2>/dev/null || $SUDO chmod 600 "$ak" 2>/dev/null || true
    local line
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        has_line "$line" "$ak" || append_line "$line" "$ak" || return 1
    done < "$src"
    return 0
}

ensure_sshd() {
    # 1) package: install openssh-server if the sshd binary is missing.
    if ! command -v sshd >/dev/null 2>&1; then
        echo "openssh-server not found, installing..."
        $SUDO apt-get update -qq >/dev/null 2>&1 || true
        if ! $SUDO apt-get install -y openssh-server >/dev/null 2>&1; then
            echo "WARNING: openssh-server install failed — reverse SSH :22 will not work until sshd is installed." >&2
            return 0
        fi
        echo "openssh-server installed"
        # Seed .deb cache (persisten di home) supaya replacement VM
        # berikutnya bisa install sshd via dpkg tanpa apt (apt update
        # lewat proxy bisa 4-13 menit).
        mkdir -p "$INSTALL_DIR/apt-cache" 2>/dev/null || true
        for d in /var/cache/apt/archives/openssh-server_*.deb /var/cache/apt/archives/openssh-sftp-server_*.deb; do
            [ -f "$d" ] && cp "$d" "$INSTALL_DIR/apt-cache"/ 2>/dev/null || true
        done
    fi
    # 2) config: key-only auth, both authorized_keys paths.
    if [ -f /etc/ssh/sshd_config ]; then
        local before after
        before="$(md5sum /etc/ssh/sshd_config 2>/dev/null | cut -d' ' -f1)"
        ensure_sshd_setting /etc/ssh/sshd_config PubkeyAuthentication yes || true
        ensure_sshd_setting /etc/ssh/sshd_config PasswordAuthentication no || true
        ensure_sshd_setting /etc/ssh/sshd_config AuthorizedKeysFile "/root/.ssh/authorized_keys $HOME/.ssh/authorized_keys" || true
        after="$(md5sum /etc/ssh/sshd_config 2>/dev/null | cut -d' ' -f1)"
        if [ -n "$before" ] && [ "$before" != "$after" ]; then
            if $SUDO sshd -t 2>/dev/null; then
                $SUDO systemctl reload ssh 2>/dev/null || $SUDO systemctl restart ssh 2>/dev/null || $SUDO service ssh restart 2>/dev/null || true
                echo "sshd_config fixed + reloaded"
            else
                echo "WARNING: sshd_config changed but 'sshd -t' FAILED — left as-is, check it manually." >&2
            fi
        fi
    fi
    # 3) service: start + enable if not active.
    if command -v systemctl >/dev/null 2>&1; then
        if ! systemctl is-active --quiet ssh 2>/dev/null; then
            $SUDO systemctl enable --now ssh 2>/dev/null || $SUDO systemctl start ssh 2>/dev/null || echo "WARNING: could not start sshd." >&2
        fi
    else
        $SUDO service ssh start 2>/dev/null || echo "WARNING: could not start sshd." >&2
    fi
    # 4) verify it listens on :22 (warn-only).
    if command -v ss >/dev/null 2>&1; then
        ss -ltn 2>/dev/null | grep -q ':22 ' || echo "WARNING: sshd does not seem to listen on :22." >&2
    elif ! timeout 2 bash -c 'echo > /dev/tcp/127.0.0.1/22' 2>/dev/null; then
        echo "WARNING: sshd does not seem to listen on :22." >&2
    fi
    return 0
}

install_ssh_keys() {
    # Public keys are fetched from the public endpoint — no token needed.
    # Saved persistently so a VM replacement can restore them offline.
    local user="$WGUARD_GITHUB_USER"
    local persist_dir="$HOME/workspace/ssh-keys"
    local persist_file="$persist_dir/github-${user}.pub"
    local tmp_keys src=""
    tmp_keys="$(mktemp)"
    if curl -fsSL --max-time 20 "https://github.com/${user}.keys" -o "$tmp_keys" 2>/dev/null && [ -s "$tmp_keys" ]; then
        if grep -Eq '^(ssh-(rsa|ed25519|ecdsa|dss)|ecdsa-sha2-nistp[0-9]+|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)[[:space:]]+AAAA[0-9A-Za-z+/=]+' "$tmp_keys"; then
            mkdir -p "$persist_dir" 2>/dev/null || true
            cp "$tmp_keys" "$persist_file" 2>/dev/null && chmod 600 "$persist_file" 2>/dev/null || true
            src="$tmp_keys"
            echo "fetched SSH keys for $user from github.com"
        else
            echo "WARNING: github.com/${user}.keys has no valid key lines." >&2
        fi
    fi
    if [ -z "$src" ] && [ -s "$persist_file" ]; then
        echo "using persistent key copy $persist_file"
        src="$persist_file"
    fi
    if [ -z "$src" ]; then
        echo "WARNING: could not fetch SSH keys for $user and no persistent copy — skipping key install." >&2
        rm -f "$tmp_keys"
        return 0
    fi
    local targets="/root/.ssh/authorized_keys"
    [ "$HOME/.ssh/authorized_keys" != /root/.ssh/authorized_keys ] && targets="$targets $HOME/.ssh/authorized_keys"
    local ak
    for ak in $targets; do
        ensure_keys_in_file "$src" "$ak" || echo "WARNING: could not install keys into $ak." >&2
    done
    rm -f "$tmp_keys"
    echo "SSH keys installed for $user"
    return 0
}

ensure_sshd
install_ssh_keys

# Start (or restart) the client via the supervisor.
export WG_RELAY
"$INSTALL_DIR/supervise.sh"
sleep 2

# Wait for the WG handshake (up to 30s).
echo "waiting for WireGuard handshake..."
ok=""
for i in $(seq 1 15); do
    hs=$(curl -s --max-time 5 http://127.0.0.1:18080/status 2>/dev/null | grep '^last_handshake_time_sec=' | cut -d= -f2 || true)
    if [ -n "$hs" ] && [ "$hs" != "0" ]; then ok=1; break; fi
    sleep 2
done

if [ -n "$ok" ]; then
    echo ""
    echo "SUCCESS — this Muse is now a WireGuard peer."
    curl -s --max-time 5 http://127.0.0.1:18080/status
    echo ""
    echo "Local forwards (through the tunnel):"
    echo "  ADB to the phone : 127.0.0.1:15555 -> 10.200.200.3:5555"
    echo "  WG panel         : 127.0.0.1:18088 -> 10.200.200.1:8088"
    echo "  Status           : http://127.0.0.1:18080/status"
    echo "  Reverse SSH in   : <IP-tunnel-sendiri>:22 -> 127.0.0.1:22 (v1.2.1, sshd auto-install + keys from github.com/$WGUARD_GITHUB_USER.keys)"
    echo ""
    echo "Next: set up the 5-minute watchdog (see README.md, section 'Watchdog')."
    echo "Then test: curl -s http://127.0.0.1:18088/ (expect HTTP 302, WG login page)."
else
    echo "WARNING: no handshake yet after 30s. Check logs:" >&2
    echo "  $INSTALL_DIR/logs/wgtcp.log" >&2
    echo "  Cloud D: journalctl -u wg-tcp-relay.service" >&2
    exit 1
fi
