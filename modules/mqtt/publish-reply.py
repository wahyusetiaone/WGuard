#!/usr/bin/env python3
"""WGuard-MQTT — kirim satu balasan Muse ke panel via topik .../out,
atau ke grup via topik wguard-mqtt/group/<id>/in.

Dipakai oleh tugas jawab-inbox (interval 2 menit) dan manual. Argumen:
satu file JSON berisi payload balasan, mis. {"msg_id": "...",
"muse_id": "muse-a", "text": "...", "in_reply_to": "...", "ts": ...}.
Panel menampilkan payload yang punya field "text" sebagai bubble Muse.

Balasan GRUP: kalau payload berisi "group_id", balasan dipublish ke
topik grup yang sama (wguard-mqtt/group/<id>/in) supaya semua anggota
menerimanya, dengan "sender" = id Muse ini. Worker WAJIB menyertakan
"members" + "brief" dari pesan grup asli di payload balasannya supaya
anggota lain (dan client mereka) mendapat konteks grup yang sama.
Tanpa "group_id", perilaku 1:1 seperti biasa (topik .../out).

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
import json
import os
import sys
import uuid

import paho.mqtt.client as mqtt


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
    if muse_id not in ("muse-a", "muse-b", "muse-c", "muse-d", "muse-e"):
        print("MUSE_ID tidak dikenal — set env MUSE_ID atau jalankan install.sh dulu",
              file=sys.stderr)
        sys.exit(2)
    return muse_id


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

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"wguard-mqtt-{muse_id}-pub")
    if args.host.startswith("10.200.200."):
        import socks
        client.proxy_set(proxy_type=socks.PROXY_TYPE_SOCKS5,
                         proxy_addr="127.0.0.1", proxy_port=18000)
    if user:
        client.username_pw_set(user, pw)
    client.connect(args.host, args.port, keepalive=30)
    client.loop_start()  # WAJIB: tanpa loop, PUBACK QoS 1 tidak pernah diproses
    group_id = payload.get("group_id") or ""
    if group_id:
        if not group_id.startswith("grp-") or "/" in group_id or ".." in group_id:
            print(f"group_id tidak valid: {group_id!r}", file=sys.stderr)
            return 1
        topic = f"wguard-mqtt/group/{group_id}/in"
    else:
        topic = f"wguard-mqtt/{muse_id}/out"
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
