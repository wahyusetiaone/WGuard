#!/usr/bin/env python3
"""WGuard-MQTT — client daemon di tiap VM Muse (A/B/C/D/E).

Tugasnya cuma satu dan ringan: pegang koneksi MQTT ke broker Cloud D,
terima pesan panel <1 detik, tulis ke inbox lokal, kirim ack.
Daemon ini BUKAN Muse-nya — Muse dibangunkan terpisah oleh
hook-jawab-inbox.sh (hook runtime: cek inbox tiap 5 dtk, bangun hanya bila ada surat).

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
  diabaikan; pesan grup TIDAK di-ack 1:1)
  + wguard-mqtt/group/+/status (status hold grup, retained — pesan
  grup dari grup yang di-hold dibuang, kecuali pengumuman hold/unhold
  dari panel; @mention di payload menyaring siapa yang dibangunkan).
- Last-will: wguard-mqtt/<id>/status = "offline" (retained); saat
  connect publish "online" (retained). Panel membaca ini sebagai status.
- Heartbeat: publish status "online" tiap 25 dtk (sama ritme keepalive WG).
- Pesan masuk -> tulis ATOMIK ke INBOX_DIR/<msg-id>.json (write .tmp +
  os.replace), log ke client.log, publish ack JSON ke .../out.
- Auto-reconnect dengan backoff (paho reconnect_delay_set 1..30 dtk);
  loop_forever + loop luar bila connect awal gagal.
- Survive VM recycle: file ini + config tinggal di ~/wguard-mqtt
  (persisten, di home), dijalankan ulang oleh supervise.sh (lihat install.sh modul ini).
"""
import base64
import http.client
import json
import logging
import os
import socket
import sys
import threading
import time
import urllib.parse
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
HOLD_STATE_FILE = os.path.join(BASE_DIR, "group-hold.json")
LOG_FILE = os.path.join(BASE_DIR, "client.log")
TOPIC_PREFIX = "wguard-mqtt"
MEDIA_MAX_BYTES = 25 * 1024 * 1024  # batas media 25 MB (sama dengan panel)
PANEL_PORT = int(os.environ.get("WGUARD_MQTT_PANEL_PORT", "8090"))
# Ack per-anggota (no. 10): client menandai otomatis "sudah baca" atas
# pesan grup yang sudah dibaca worker (file .done ada), via POST ke
# panel dengan MQTT Basic auth. acked.json persisten (tahan recycle VM)
# supaya ack tidak dikirim 2x; dibatasi 5000 entri terakhir.
ACKED_FILE = os.path.join(BASE_DIR, "acked.json")
ACK_INTERVAL_SEC = 10
ACKED_MAX = 5000

# Status hold per grup, dari topik retained wguard-mqtt/group/<id>/status.
# Cache di memori + file (supaya publish-reply.py bisa ikut memeriksa).
# Retained message terkirim ulang saat subscribe, jadi state pulih
# sendiri sesudah client restart. Satu-satunya penulis file ini adalah
# client ini (dari pesan status MQTT); tidak ada yang lain yang menulis.
GROUP_HOLD = {}

def _load_hold_state():
    try:
        with open(HOLD_STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            GROUP_HOLD.clear()
            for gid, v in data.items():
                GROUP_HOLD[gid] = bool(v)
    except (OSError, ValueError):
        pass

def _save_hold_state():
    try:
        tmp = HOLD_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(GROUP_HOLD, f)
        os.replace(tmp, HOLD_STATE_FILE)
    except OSError as e:
        log.warning("WARN gagal menyimpan state hold: %s", e)

def _update_hold_state(gid, held):
    GROUP_HOLD[gid] = bool(held)
    _save_hold_state()
    log.info("grup %s status hold: %s", gid, "DI-HOLD" if held else "dibuka")

def _is_group_held(gid):
    return bool(GROUP_HOLD.get(gid))

_load_hold_state()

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
        client.subscribe(f"{TOPIC_PREFIX}/group/+/status", qos=1)
        client.publish(f"{TOPIC_PREFIX}/{MUSE_ID}/status", "online", qos=1, retain=True)
    else:
        log.warning("connect gagal rc=%s", rc)


def on_disconnect(client, userdata, flags, rc, properties=None):
    log.warning("disconnected rc=%s — reconnect otomatis (backoff paho)", rc)


def download_media(media_url, dest):
    """Download file media dari panel via HTTP. Kembalikan (True, None)
    atau (False, alasan). Hanya host panel yang diizinkan
    (10.200.200.1:8090 atau 127.0.0.1:8090); ke tunnel pakai SOCKS5
    wgtcp, ke localhost langsung. Auth: HTTP Basic kredensial MQTT."""
    try:
        u = urllib.parse.urlparse(media_url)
        host = (u.hostname or "").lower()
        port = u.port or 80
        if u.scheme != "http" or host not in ("10.200.200.1", "127.0.0.1") \
                or port != PANEL_PORT:
            return False, "host media tidak diizinkan"
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        if host.startswith("10.200.200."):
            import socks
            sock = socks.socksocket()
            sock.set_proxy(socks.PROXY_TYPE_SOCKS5, "127.0.0.1", 18000)
            sock.settimeout(120)
            sock.connect((host, port))
        else:
            sock = socket.create_connection((host, port), timeout=120)
        conn = http.client.HTTPConnection(host, port, timeout=120)
        conn.sock = sock
        headers = {}
        if MQTT_USER:
            token = base64.b64encode(f"{MQTT_USER}:{MQTT_PASS}".encode()).decode()
            headers["Authorization"] = "Basic " + token
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        if resp.status != 200:
            return False, f"HTTP {resp.status}"
        length = resp.getheader("Content-Length")
        if length is not None and int(length) > MEDIA_MAX_BYTES:
            return False, "file lebih dari 25 MB"
        data = resp.read(MEDIA_MAX_BYTES + 1)
        if len(data) > MEDIA_MAX_BYTES:
            return False, "file lebih dari 25 MB"
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        return True, None
    except Exception as e:
        return False, str(e)


def _handle_media(client, data, is_group, t0):
    """Download media lalu tulis inbox (dijalankan di thread latar supaya
    loop MQTT tidak macet — file 25 MB di tunnel bisa ~20 dtk). Kalau
    download gagal, pesan TETAP ditulis dengan download_error."""
    try:
        msg_id = data.get("msg_id") or ("msg-" + uuid.uuid4().hex[:12])
        data["msg_id"] = msg_id
        meta = data.get("meta") or {}
        ext = os.path.splitext(meta.get("filename") or "")[1].lower()
        ext = "".join(c for c in ext if c.isalnum())[:10]
        dest = os.path.join(INBOX_DIR, msg_id + ("." + ext if ext else ".bin"))
        ok, err = download_media(meta.get("media_url") or "", dest)
        if ok:
            data["local_path"] = dest
            log.info("media %s di-download -> %s", msg_id, dest)
        else:
            data["download_error"] = err or "gagal download"
            log.warning("media %s gagal download: %s", msg_id, err)
        path, is_new = inbox_write(data)
        latency_ms = (time.time() - t0) * 1000
        log.info("recv media msg_id=%s new=%s inbox=%s %.1fms",
                 data.get("msg_id"), is_new, path, latency_ms)
        if not is_group:
            ack = {"msg_id": data.get("msg_id"), "muse_id": MUSE_ID,
                   "ack": "received", "inbox": os.path.basename(path),
                   "ts": time.time()}
            client.publish(f"{TOPIC_PREFIX}/{MUSE_ID}/out",
                           json.dumps(ack, ensure_ascii=False), qos=1)
    except Exception as e:
        log.exception("gagal proses media %s: %s", data.get("msg_id"), e)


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
        is_hold_status = len(parts) == 4 and parts[1] == "group" and parts[3] == "status"
        if is_hold_status:
            # Status hold grup (retained): simpan state, jangan ke inbox.
            # Payload kosong = status dibersihkan (grup dihapus).
            if payload.strip():
                held = bool(data.get("held")) if isinstance(data, dict) else False
                _update_hold_state(parts[2], held)
            else:
                GROUP_HOLD.pop(parts[2], None)
                _save_hold_state()
                log.info("grup %s status hold dibersihkan", parts[2])
            return
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else None
        msg_kind = (meta or {}).get("kind") or "text"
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
            if msg_kind == "vote":
                # Suara polling dicatat panel; bukan untuk inbox Muse.
                return
            # @mention: bila payload membawa daftar mentions dan tidak
            # berisi "all" dan tidak berisi id saya, pesan ini bukan
            # untuk saya — jangan tulis ke inbox (tidak dibangunkan).
            mentions = data.get("mentions") or (meta or {}).get("mentions") or []
            if mentions and "all" not in mentions and MUSE_ID not in mentions:
                log.info("group %s msg %s bukan untuk %s (mentions=%s) — abaikan",
                         parts[2], data.get("msg_id"), MUSE_ID, mentions)
                return
            if _is_group_held(parts[2]):
                # Grup di-hold: buang pesan grup (jangan ke inbox).
                # Pengecualian: pengumuman hold/unhold dari panel
                # (kind system, sender panel) tetap disampaikan.
                if not (msg_kind == "system" and sender == "panel"):
                    log.info("group %s di-hold — pesan %s dibuang",
                             parts[2], data.get("msg_id"))
                    return
            data["kind"] = "group"
            data.setdefault("group_id", parts[2])
            data.setdefault("from", sender)
        if msg_kind == "media" and meta:
            # Download di thread latar; inbox ditulis sesudah download
            # selesai (atau gagal) supaya worker hanya bangun bila file
            # sudah siap (atau pesan sudah lengkap dengan catatannya).
            threading.Thread(target=_handle_media,
                             args=(client, data, is_group, t0),
                             daemon=True).start()
            return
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


def _load_acked():
    """Baca acked.json -> (list terurut, set). Kosong bila belum ada."""
    try:
        with open(ACKED_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            items = [str(x) for x in data if isinstance(x, str)]
            return items, set(items)
    except (OSError, ValueError):
        pass
    return [], set()


def _save_acked(items):
    try:
        tmp = ACKED_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items[-ACKED_MAX:], f)
        os.replace(tmp, ACKED_FILE)
    except OSError as e:
        log.warning("WARN gagal menyimpan acked.json: %s", e)


def post_group_ack(gid, msg_id):
    """POST satu ack ke panel. Kembalikan True bila panel menerima (200).
    Auth: HTTP Basic kredensial MQTT (sama seperti download media).
    Hanya host panel yang diizinkan; ke tunnel pakai SOCKS5 wgtcp."""
    try:
        body = json.dumps({"msg_id": msg_id, "muse_id": MUSE_ID}).encode()
        host = MQTT_HOST
        if host.startswith("10.200.200."):
            import socks
            sock = socks.socksocket()
            sock.set_proxy(socks.PROXY_TYPE_SOCKS5, "127.0.0.1", 18000)
            sock.settimeout(30)
            sock.connect((host, PANEL_PORT))
        else:
            sock = socket.create_connection((host, PANEL_PORT), timeout=30)
        conn = http.client.HTTPConnection(host, PANEL_PORT, timeout=30)
        conn.sock = sock
        headers = {"Content-Type": "application/json"}
        if MQTT_USER:
            token = base64.b64encode(f"{MQTT_USER}:{MQTT_PASS}".encode()).decode()
            headers["Authorization"] = "Basic " + token
        conn.request("POST", f"/api/groups/{gid}/acks", body=body, headers=headers)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status == 200
    except Exception as e:
        log.warning("gagal POST ack %s/%s: %s", gid, msg_id, e)
        return False


def ack_watcher():
    """Thread latar: scan inbox tiap 10 dtk; pesan grup yang SUDAH dibaca
    worker (file .done ada) dan belum di-ack -> POST ack ke panel.
    Ack BUKAN pesan chat: tidak membangunkan worker lain, tidak masuk
    thread. Gagal POST -> coba lagi di scan berikutnya (tidak dihapus
    dari antrean). acked.json disimpan tiap 10 ack baru supaya progres
    tidak hilang bila client restart di tengah backfill (VM recycle)."""
    acked_list, acked = _load_acked()
    since_save = 0
    while True:
        try:
            for name in os.listdir(INBOX_DIR):
                if not name.endswith(".json") or name.endswith(".tmp.json"):
                    continue
                base = name[:-5]
                path = os.path.join(INBOX_DIR, name)
                if not os.path.exists(os.path.join(INBOX_DIR, base + ".done")):
                    continue  # worker belum membaca
                try:
                    with open(path, encoding="utf-8") as f:
                        data = json.load(f)
                except (OSError, ValueError):
                    continue
                gid = data.get("group_id")
                msg_id = data.get("msg_id") or base
                if not gid or not msg_id:
                    continue  # bukan pesan grup
                if (data.get("sender") or "") == MUSE_ID:
                    continue  # pesan sendiri (pengaman)
                key = f"{gid}/{msg_id}"
                if key in acked:
                    continue
                if post_group_ack(gid, msg_id):
                    acked.add(key)
                    acked_list.append(key)
                    since_save += 1
                    log.info("ack grup %s msg %s terkirim", gid, msg_id)
                    if since_save >= 10:
                        _save_acked(acked_list)
                        since_save = 0
            _save_acked(acked_list)
            since_save = 0
        except Exception as e:
            log.warning("ack_watcher error: %s", e)
        time.sleep(ACK_INTERVAL_SEC)


def main():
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
    threading.Thread(target=ack_watcher, daemon=True).start()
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
