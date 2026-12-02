#!/usr/bin/env python3
"""WGuard-MQTT — client daemon di tiap VM Muse (A/B/C/D/E).

Tugasnya cuma satu dan ringan: pegang koneksi MQTT ke broker Cloud D,
terima pesan panel <1 detik, tulis ke inbox lokal, kirim ack.
Daemon ini BUKAN Muse-nya — Muse dibangunkan terpisah oleh
hook-jawab-inbox.sh (hook runtime: cek inbox tiap 30 dtk, bangun hanya bila ada surat).

Jalankan:
  MUSE_ID=muse-a MQTT_HOST=10.200.200.1 MQTT_USER=wguard-mqtt \\
    MQTT_PASS=<pass> python3 muse-mqtt-client.py
Jangan hardcode password di file — lewat env / file cred (600) saja.

Perilaku:
- Connect ke broker via tunnel WGuard (TCP). Outbound dari VM, jadi
  TIDAK butuh inbound forward / forwardReverse baru.
- subscribe wguard-mqtt/<id>/in (QoS 1) + wguard-mqtt/broadcast/in
  + wguard-mqtt/group/+/in (pesan grup — hanya diteruskan ke inbox
  bila id Muse ini ada di member list payload; gema pesan sendiri
  diabaikan; pesan grup TIDAK di-ack 1:1).
- Last-will: wguard-mqtt/<id>/status = "offline" (retained); saat
  connect publish "online" (retained). Panel membaca ini sebagai status.
- Heartbeat: publish status "online" tiap 25 dtk (sama ritme keepalive WG).
- Pesan masuk -> tulis ATOMIK ke INBOX_DIR/<msg-id>.json (write .tmp +
  os.replace), log ke client.log, publish ack JSON ke .../out.
- Auto-reconnect dengan backoff (paho reconnect_delay_set 1..30 dtk);
  loop_forever + loop luar bila connect awal gagal.
- Survive VM recycle: file ini + config tinggal di ~/workspace
  (persisten), dijalankan ulang oleh supervise.sh (lihat install.sh modul ini).
"""
import json
import logging
import os
import sys
import time
import uuid

import paho.mqtt.client as mqtt

MUSE_ID = os.environ.get("MUSE_ID", "")
MQTT_HOST = os.environ.get("WGUARD_MQTT_HOST", "10.200.200.1")
MQTT_PORT = int(os.environ.get("WGUARD_MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("WGUARD_MQTT_USER", "wguard-mqtt")
MQTT_PASS = os.environ.get("WGUARD_MQTT_PASS", "")
CRED_FILE = os.environ.get("WGUARD_MQTT_CRED_FILE", "")
BASE_DIR = os.environ.get("WGUARD_MQTT_DIR", os.path.expanduser("~/wguard-mqtt"))
INBOX_DIR = os.path.join(BASE_DIR, "inbox")
LOG_FILE = os.path.join(BASE_DIR, "client.log")
TOPIC_PREFIX = "wguard-mqtt"

if not MUSE_ID:
    print("MUSE_ID wajib diisi (muse-a/b/c/d/e). Contoh: MUSE_ID=muse-b python3 muse-mqtt-client.py",
          file=sys.stderr)
    sys.exit(2)

if CRED_FILE:
    try:
        with open(CRED_FILE) as f:
            cred = json.load(f)
            MQTT_USER = cred.get("user", MQTT_USER)
            MQTT_PASS = cred.get("password", MQTT_PASS)
    except (FileNotFoundError, ValueError) as e:
        print(f"cred file {CRED_FILE} tidak bisa dibaca: {e}", file=sys.stderr)

os.makedirs(INBOX_DIR, exist_ok=True)
os.makedirs(BASE_DIR, exist_ok=True)
logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("muse-mqtt-client")
console = logging.StreamHandler(sys.stdout)
console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log.addHandler(console)


def inbox_write(data):
    """Tulis atomik: <msg-id>.json.tmp -> <msg-id>.json (rename).

    Dedup QoS 1 hanya bila isi SAMA (sender+text+ts sama = redelivery
    broker). Kalau file sudah ada tapi isinya BERBEDA, itu tabrakan
    msg_id (pernah terjadi 2 Des 2026: dua Muse kirim msg_id sama) —
    tulis ke <msg-id>-c<n>.json supaya pesan kedua tidak hilang diam-diam.
    """
    msg_id = data.get("msg_id") or ("msg-" + uuid.uuid4().hex[:12])
    data["msg_id"] = msg_id
    data["received_at"] = time.time()
    data["muse_id"] = MUSE_ID
    final = os.path.join(INBOX_DIR, msg_id + ".json")
    if os.path.exists(final):
        try:
            with open(final) as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = {}
        same = ((old.get("sender") or "") == (data.get("sender") or "") and
                (old.get("text") or "") == (data.get("text") or "") and
                (old.get("ts") or 0) == (data.get("ts") or 0))
        if same:
            return final, False  # redelivery QoS 1 — jangan proses 2x
        # Tabrakan msg_id: cari nama file bebas <msg-id>-c<n>.json
        n = 2
        while True:
            alt_id = f"{msg_id}-c{n}"
            alt = os.path.join(INBOX_DIR, alt_id + ".json")
            if not os.path.exists(alt):
                break
            n += 1
        log.warning("tabrakan msg_id %s (sender %s vs %s) — simpan sebagai %s",
                    msg_id, data.get("sender"), old.get("sender"), alt_id)
        data["orig_msg_id"] = msg_id
        data["msg_id"] = alt_id
        msg_id = alt_id
        final = alt
    tmp = os.path.join(INBOX_DIR, msg_id + ".json.tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, final)
    return final, True


def on_connect(client, userdata, flags, rc, properties=None):
    if rc == 0:
        log.info("connected to %s:%s as %s", MQTT_HOST, MQTT_PORT, MUSE_ID)
        client.subscribe(f"{TOPIC_PREFIX}/{MUSE_ID}/in", qos=1)
        client.subscribe(f"{TOPIC_PREFIX}/broadcast/in", qos=1)
        client.subscribe(f"{TOPIC_PREFIX}/group/+/in", qos=1)
        client.publish(f"{TOPIC_PREFIX}/{MUSE_ID}/status", "online", qos=1, retain=True)
    else:
        log.warning("connect gagal rc=%s", rc)


def on_disconnect(client, userdata, flags, rc, properties=None):
    log.warning("disconnected rc=%s — reconnect otomatis (backoff paho)", rc)


def on_message(client, userdata, msg):
    t0 = time.time()
    try:
        payload = msg.payload.decode("utf-8", "replace")
        try:
            data = json.loads(payload)
        except ValueError:
            data = {"text": payload}
        data.setdefault("topic", msg.topic)
        parts = msg.topic.split("/")
        is_group = len(parts) == 4 and parts[1] == "group" and parts[3] == "in"
        if is_group:
            # Pesan grup: hanya untuk anggota (member list di payload).
            # Bukan anggota -> abaikan. Gema balasan sendiri -> abaikan.
            members = data.get("members") or []
            if MUSE_ID not in members:
                log.info("group %s bukan untuk %s (members=%s) — abaikan",
                         parts[2], MUSE_ID, members)
                return
            sender = data.get("sender") or ""
            if sender == MUSE_ID:
                return
            data["kind"] = "group"
            data.setdefault("group_id", parts[2])
            data.setdefault("from", sender)
        path, is_new = inbox_write(data)
        latency_ms = (time.time() - t0) * 1000
        log.info("recv topic=%s msg_id=%s new=%s inbox=%s %.1fms",
                 msg.topic, data.get("msg_id"), is_new, path, latency_ms)
        if is_group:
            # Ack 1:1 tidak berlaku untuk grup (panel mencatat pesan grup
            # lewat thread, bukan ack per-Muse) — jangan kirim ack.
            return
        ack = {"msg_id": data.get("msg_id"), "muse_id": MUSE_ID,
               "ack": "received", "inbox": os.path.basename(path),
               "ts": time.time()}
        client.publish(f"{TOPIC_PREFIX}/{MUSE_ID}/out",
                       json.dumps(ack, ensure_ascii=False), qos=1)
    except Exception as e:
        log.exception("gagal proses pesan %s: %s", msg.topic, e)


def heartbeat(client):
    while True:
        time.sleep(25)
        try:
            if client.is_connected():
                client.publish(f"{TOPIC_PREFIX}/{MUSE_ID}/status",
                               "online", qos=1, retain=True)
        except Exception:
            pass


def main():
    import threading
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"wguard-mqtt-{MUSE_ID}")
    client.will_set(f"{TOPIC_PREFIX}/{MUSE_ID}/status", "offline", qos=1, retain=True)
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    # VM Muse tidak boleh konek langsung ke IP privat tunnel (sandbox:
    # connect() ke 10.200.200.x = [Errno 1] Operation not permitted).
    # Jalur yang diizinkan: SOCKS5 gateway wgtcp di 127.0.0.1:18000.
    # Jadi kalau broker ada di subnet tunnel, pakai proxy SOCKS5 itu.
    # Matikan dengan WGUARD_MQTT_SOCKS=0 (mis. broker di localhost).
    socks_host = os.environ.get("WGUARD_MQTT_SOCKS_HOST", "127.0.0.1")
    socks_port = int(os.environ.get("WGUARD_MQTT_SOCKS_PORT", "18000"))
    use_socks = os.environ.get("WGUARD_MQTT_SOCKS", "auto")
    if use_socks == "auto":
        use_socks = "1" if MQTT_HOST.startswith("10.200.200.") else "0"
    if use_socks == "1":
        try:
            import socks
            client.proxy_set(proxy_type=socks.PROXY_TYPE_SOCKS5,
                             proxy_addr=socks_host, proxy_port=socks_port)
            log.info("via SOCKS5 %s:%s (tunnel WGuard)", socks_host, socks_port)
        except ImportError:
            log.warning("PySocks tidak ada — coba direct (kemungkinan EPERM ke tunnel)")
    threading.Thread(target=heartbeat, args=(client,), daemon=True).start()
    while True:
        try:
            log.info("connecting %s:%s ...", MQTT_HOST, MQTT_PORT)
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
            client.loop_forever()
        except Exception as e:
            log.warning("connect error: %s — coba lagi 5 dtk", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
