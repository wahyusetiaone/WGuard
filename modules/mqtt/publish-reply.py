#!/usr/bin/env python3
"""WGuard-MQTT — kirim satu balasan Muse ke panel via topik .../out,
atau ke grup via topik wguard-mqtt/group/<id>/in.

Dipakai oleh worker jawab-inbox (hook runtime) dan manual. Argumen:
satu file JSON berisi payload balasan, mis. {"msg_id": "...",
"muse_id": "muse-a", "text": "...", "in_reply_to": "...", "ts": ...}.
Panel menampilkan payload yang punya field "text" sebagai bubble Muse.

Balasan GRUP: kalau payload berisi "group_id", balasan dipublish ke
topik grup yang sama (wguard-mqtt/group/<id>/in) supaya semua anggota
menerimanya, dengan "sender" = id Muse ini. Worker WAJIB menyertakan
"members" + "brief" dari pesan grup asli di payload balasannya supaya
anggota lain (dan client mereka) mendapat konteks grup yang sama.
Tanpa "group_id", perilaku 1:1 seperti biasa (topik .../out).

Balasan MEDIA: kalau payload berisi "media_file" (path file lokal),
file di-upload dulu ke panel (/api/upload, maks 25 MB) lalu balasan
dikirim sebagai pesan media (meta dari hasil upload). Tanpa "text",
caption diisi nama file.

msg_id balasan SELALU dibuat di sini (uuid fresh tiap publish) dan
"sender"/"from" dipaksa ke identitas lokal — JANGAN mengarang msg_id di
payload (worker pernah menyalin msg_id pesan yang dibalas, tabrakan
reply-3f7a91c2d8e4, 2 Des 2026).

Identitas (MUSE_ID): dari environment, lalu dari file muse-id yang
ditulis install.sh di ~/wguard-mqtt/muse-id. Tidak ada
default muse-a — Muse lain harus punya identitasnya sendiri.

Koneksi ke broker tunnel HARUS lewat SOCKS5 wgtcp (127.0.0.1:18000) —
direct ke 10.200.200.x diblokir sandbox VM (EPERM). Kredensial dibaca
dari mqtt-cred.json (600), TIDAK pernah di-print atau di-log.
"""
import argparse
import base64
import http.client
import json
import mimetypes
import os
import re
import sys
import uuid

import paho.mqtt.client as mqtt

MEDIA_MAX_BYTES = 25 * 1024 * 1024  # batas media 25 MB (sama dengan panel)
PANEL_PORT = int(os.environ.get("WGUARD_MQTT_PANEL_PORT", "8090"))

def _load_muse_ids():
    """Baca muse-ids.conf (sefolder dengan skrip ini): format 'IP muse-id'
    per baris. Fallback ke a-j bila file tidak ada/rusak — supaya
    @muse-f..j ikut dikenali sebagai mention (sebelumnya hardcoded
    a-e, mention ke F-J diabaikan)."""
    ids = set()
    conf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "muse-ids.conf")
    try:
        with open(conf, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 2 and parts[1].startswith("muse-"):
                    ids.add(parts[1])
    except OSError:
        pass
    if not ids:
        ids = {f"muse-{c}" for c in "abcdefghij"}
    return ids

MUSE_IDS = _load_muse_ids()

def parse_mentions(text):
    """Parse @mention dari teks balasan (otomatis — worker cukup menulis
    "@muse-e ..." secara natural). Normalisasi: underscore -> hyphen,
    case-insensitive. Kembalikan daftar muse id, atau ["all"] bila ada
    @all. Mention ke id yang tidak dikenal diabaikan."""
    found = []
    for tok in re.findall(r"@([A-Za-z0-9_\-]+)", text or ""):
        norm = tok.lower().replace("_", "-")
        if norm == "all":
            return ["all"]
        if norm in MUSE_IDS and norm not in found:
            found.append(norm)
    return found

def group_hold_state(gid):
    """Baca state hold grup dari cache yang ditulis client
    (~/wguard-mqtt/group-hold.json). Kembalikan True bila grup sedang
    di-hold. File tidak ada / rusak = tidak di-hold."""
    try:
        with open(os.path.expanduser("~/wguard-mqtt/group-hold.json"),
                  encoding="utf-8") as f:
            data = json.load(f)
        return bool(data.get(gid)) if isinstance(data, dict) else False
    except (OSError, ValueError):
        return False


def resolve_muse_id():
    muse_id = os.environ.get("MUSE_ID", "")
    if muse_id:
        return muse_id
    id_file = os.path.expanduser("~/wguard-mqtt/muse-id")
    try:
        with open(id_file) as f:
            muse_id = f.read().strip()
    except OSError:
        muse_id = ""
    if muse_id not in MUSE_IDS:
        print("MUSE_ID tidak dikenal — set env MUSE_ID atau jalankan install.sh dulu",
              file=sys.stderr)
        sys.exit(2)
    return muse_id


def upload_media(path, host, user, pw):
    """Upload file lokal ke panel (/api/upload) via HTTP. Kembalikan meta
    media dari panel. Auth: HTTP Basic kredensial MQTT. Ke tunnel pakai
    SOCKS5 wgtcp; host lain langsung. Raise ValueError/OSError bila gagal."""
    size = os.path.getsize(path)
    if size > MEDIA_MAX_BYTES:
        raise ValueError(f"file lebih dari 25 MB ({size} byte)")
    filename = os.path.basename(path)
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    boundary = "----wguard-mqtt-" + uuid.uuid4().hex
    with open(path, "rb") as f:
        data = f.read()
    head = (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {mime}\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    body = head + data + tail
    if host.startswith("10.200.200."):
        import socks
        sock = socks.socksocket()
        sock.set_proxy(socks.PROXY_TYPE_SOCKS5, "127.0.0.1", 18000)
        sock.settimeout(120)
        sock.connect((host, PANEL_PORT))
    else:
        import socket
        sock = socket.create_connection((host, PANEL_PORT), timeout=120)
    conn = http.client.HTTPConnection(host, PANEL_PORT, timeout=120)
    conn.sock = sock
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}",
               "Content-Length": str(len(body))}
    if user:
        token = base64.b64encode(f"{user}:{pw}".encode()).decode()
        headers["Authorization"] = "Basic " + token
    conn.request("POST", "/api/upload", body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    if resp.status != 200:
        raise ValueError(f"upload gagal HTTP {resp.status}: "
                         f"{raw.decode(errors='replace')[:200]}")
    try:
        d = json.loads(raw.decode())
    except ValueError:
        raise ValueError("upload: balasan panel bukan JSON")
    media = d.get("media")
    if not isinstance(media, dict):
        raise ValueError("upload: balasan panel tidak berisi media")
    return media


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("payload_file")
    ap.add_argument("--host", default=os.environ.get("WGUARD_MQTT_HOST", "10.200.200.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("WGUARD_MQTT_PORT", "1883")))
    ap.add_argument("--cred", default=os.path.expanduser("~/wguard-mqtt/mqtt-cred.json"))
    ap.add_argument("--muse-id", default="")
    args = ap.parse_args()

    muse_id = args.muse_id or resolve_muse_id()

    with open(args.payload_file) as f:
        payload = json.load(f)
    # msg_id + sender SELALU dibuat/dipaksa di sini (kode), bukan dari teks
    # worker: worker pernah menyalin msg_id pesan yang dibalas (tabrakan
    # reply-3f7a91c2d8e4, 2 Des 2026) — tabrakan 48-bit acak praktis
    # mustahil, jadi yang tersalin pasti dari pesan masuk.
    payload["msg_id"] = "reply-" + uuid.uuid4().hex[:12]
    payload["sender"] = muse_id
    payload["from"] = muse_id
    with open(args.cred) as f:
        cred = json.load(f)
    user = cred.get("user", "wguard-mqtt")
    pw = cred.get("password", "")

    # Media: upload dulu ke panel, lalu kirim sebagai pesan media.
    media_file = payload.pop("media_file", None)
    if media_file:
        try:
            meta = upload_media(media_file, args.host, user, pw)
        except (OSError, ValueError) as e:
            print(f"upload media gagal: {e}", file=sys.stderr)
            return 1
        payload["meta"] = meta
        if not (payload.get("text") or "").strip():
            payload["text"] = meta.get("filename", "")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"wguard-mqtt-{muse_id}-pub")
    if args.host.startswith("10.200.200."):
        import socks
        client.proxy_set(proxy_type=socks.PROXY_TYPE_SOCKS5,
                         proxy_addr="127.0.0.1", proxy_port=18000)
    if user:
        client.username_pw_set(user, pw)
    group_id = payload.get("group_id") or ""
    if group_id:
        if not group_id.startswith("grp-") or "/" in group_id or ".." in group_id:
            print(f"group_id tidak valid: {group_id!r}", file=sys.stderr)
            return 1
        # Hold: grup di-hold -> tolak sebelum publish (exit 2) supaya
        # worker tahu balasannya tidak terkirim. Pengecualian: suara
        # polling (kind vote) dan pengumuman sistem tetap boleh —
        # suara direkam panel walau grup di-hold.
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        kind = meta.get("kind") or "text"
        if kind not in ("vote", "system") and group_hold_state(group_id):
            print(f"group {group_id} sedang di-hold — balasan tidak dikirim",
                  file=sys.stderr)
            return 2
        # @mention: parse dari teks balasan, sertakan di payload supaya
        # client anggota lain tahu siapa yang dituju. Saring ke member
        # list; bila sesudah disaring tidak ada mention valid, kirim
        # normal ke semua anggota (tanpa field mentions).
        mentions = parse_mentions(payload.get("text") or "")
        if mentions == ["all"]:
            payload["mentions"] = ["all"]
        else:
            members = payload.get("members") or []
            mentions = [m for m in mentions if m in members]
            if mentions:
                payload["mentions"] = mentions
        topic = f"wguard-mqtt/group/{group_id}/in"
    else:
        topic = f"wguard-mqtt/{muse_id}/out"
    client.connect(args.host, args.port, keepalive=30)
    client.loop_start()  # WAJIB: tanpa loop, PUBACK QoS 1 tidak pernah diproses
    msg = json.dumps(payload, ensure_ascii=False)
    info = client.publish(topic, msg, qos=1)
    info.wait_for_publish(timeout=10)
    client.loop_stop()
    client.disconnect()
    if not info.is_published():
        print("publish GAGAL (tidak terkonfirmasi broker)", file=sys.stderr)
        return 1
    print(f"published to {topic}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
