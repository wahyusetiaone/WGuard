#!/usr/bin/env python3
"""WGuard-MQTT — panel pusat kontrol semua Muse via MQTT + tunnel WGuard.

Satu file, stdlib Python + paho-mqtt saja (tanpa framework berat),
mengikuti gaya panel.py WGuard:
- Listen HANYA 10.200.200.1:8090 + 127.0.0.1:8090 (tunnel). TIDAK publik.
- Auth: password + session cookie (PBKDF2-HMAC-SHA256, pola panel WG).
- Menu user (pojok kanan atas): logo SVG user -> dropdown "Ubah password"
  + "Keluar". Ubah password: POST /api/change-password (butuh login),
  cek password lama, baru >= 8 karakter + konfirmasi cocok, simpan
  hash baru ke panel-auth.json (600, atomik) dan cabut semua sesi.
- Desain Wahyu: SVG saja sebagai ikon (tanpa ASCII/emoji), grid kartu
  bukan tabel, warna HANYA hitam dan abu.
- Panel = MQTT client ke broker Mosquitto di Cloud D (127.0.0.1:1883
  bila panel jalan di Cloud D yang sama, atau MQTT_HOST dari env).
  Publish ke wguard-mqtt/<id>/in, subscribe wguard-mqtt/<id>/out +
  wguard-mqtt/<id>/status + broadcast. Riwayat di SQLite lokal.
- Grup multi-Muse (V1, generic): tabel `groups` di SQLite yang sama
  (id, name, members JSON, goal, description, expected_result,
  created_at) + folder bersama /var/www/wguard-mqtt/groups/<id>/
  (brief.json + files/ untuk artefak bersama: spek, skema, kontrak
  API). Pesan grup lewat topik wguard-mqtt/group/<id>/in, payload
  membawa member list + snapshot brief supaya client bisa filter dan
  Muse langsung dapat konteks. Lead grup = anggota pertama di members.
- Status online = MQTT last-will retained di .../status (online/offline)
  + handshake WireGuard terakhir bila `wg show` tersedia.

Env (dipakai install-panel.sh / tes lokal):
  WGUARD_MQTT_HOST (default 127.0.0.1), WGUARD_MQTT_PORT (1883),
  WGUARD_MQTT_USER (default wguard-mqtt), WGUARD_MQTT_PASS,
  WGUARD_MQTT_CRED_FILE (default /var/www/wguard-mqtt/mqtt-cred.json),
  WGUARD_MQTT_AUTH_FILE (default /var/www/wguard-mqtt/panel-auth.json),
  WGUARD_MQTT_DB (default /var/www/wguard-mqtt/history.db),
  WGUARD_MQTT_GROUPS_DIR (default /var/www/wguard-mqtt/groups),
  WGUARD_MQTT_LISTEN (default 10.200.200.1,127.0.0.1 — koma; tes lokal: 127.0.0.1),
  WGUARD_MQTT_PORT_HTTP (default 8090)
"""
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import paho.mqtt.client as mqtt

MUSES = [
    {"id": "muse-a", "name": "Muse A", "ip": "10.200.200.4"},
    {"id": "muse-b", "name": "Muse B", "ip": "10.200.200.5"},
    {"id": "muse-c", "name": "Muse C", "ip": "10.200.200.30"},
    {"id": "muse-d", "name": "Muse D", "ip": "10.200.200.31"},
    {"id": "muse-e", "name": "Muse E", "ip": "10.200.200.32"},
]
MUSE_IDS = {m["id"] for m in MUSES}
TOPIC_PREFIX = "wguard-mqtt"
SESSION_TTL = 86400  # 24 jam

MQTT_HOST = os.environ.get("WGUARD_MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.environ.get("WGUARD_MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("WGUARD_MQTT_USER", "wguard-mqtt")
MQTT_PASS = os.environ.get("WGUARD_MQTT_PASS", "")
CRED_FILE = os.environ.get("WGUARD_MQTT_CRED_FILE", "/var/www/wguard-mqtt/mqtt-cred.json")
AUTH_FILE = os.environ.get("WGUARD_MQTT_AUTH_FILE", "/var/www/wguard-mqtt/panel-auth.json")
DB_PATH = os.environ.get("WGUARD_MQTT_DB", "/var/www/wguard-mqtt/history.db")
GROUPS_DIR = os.environ.get("WGUARD_MQTT_GROUPS_DIR", "/var/www/wguard-mqtt/groups")
LISTEN_HOSTS = os.environ.get("WGUARD_MQTT_LISTEN", "10.200.200.1,127.0.0.1").split(",")
HTTP_PORT = int(os.environ.get("WGUARD_MQTT_PORT_HTTP", "8090"))

# --- state in-memory (diisi thread MQTT) ---
status = {m["id"]: {"online": False, "last_seen": 0, "last_will": "unknown"} for m in MUSES}
status_lock = threading.Lock()
sessions = {}  # token -> expiry
mqtt_client = None
mqtt_connected = False

# ---------- kredensial MQTT ----------
def load_mqtt_cred():
    global MQTT_USER, MQTT_PASS
    if MQTT_PASS:
        return
    try:
        with open(CRED_FILE) as f:
            c = json.load(f)
            MQTT_USER = c.get("user", MQTT_USER)
            MQTT_PASS = c.get("password", "")
    except FileNotFoundError:
        pass

def is_ack_text(text):
    """Kembalikan dict ack bila `text` adalah ack JSON client
    ({"ack": "received", "msg_id": ...}), kalau bukan kembalikan None.
    Ack BUKAN isi pesan Muse — hanya tanda terima — jadi tidak boleh
    dirender sebagai bubble chat."""
    try:
        d = json.loads(text)
    except (ValueError, TypeError):
        return None
    if isinstance(d, dict) and d.get("ack") == "received" and d.get("msg_id"):
        return d
    return None

def migrate_acks(con):
    """Sekali jalan saat DB dibuka: telan baris ack lama (direction='in'
    berisi JSON ack) menjadi status 'Diterima' pada pesan terkirim yang
    cocok, lalu hapus baris ack-nya. Pesan asli Wahyu TIDAK disentuh —
    hanya baris ack yang dihapus, setelah nilainya dipindahkan."""
    rows = con.execute("SELECT id,muse_id,text,msg_id,ts FROM messages "
                       "WHERE direction='in'").fetchall()
    for rid, mid, text, msg_id, ts in rows:
        ack = is_ack_text(text)
        if not ack:
            continue
        ack_ts = ack.get("ts") or ts
        if msg_id:
            con.execute("UPDATE messages SET ack_ts=? WHERE muse_id=? AND msg_id=? "
                        "AND direction='out' AND ack_ts IS NULL",
                        (ack_ts, mid, msg_id))
        con.execute("DELETE FROM messages WHERE id=?", (rid,))
    con.commit()

# ---------- SQLite ----------
def db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.execute("""CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        muse_id TEXT NOT NULL, direction TEXT NOT NULL,
        text TEXT NOT NULL, msg_id TEXT, ts REAL NOT NULL)""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_msg ON messages(muse_id, ts)")
    con.commit()
    cols = [r[1] for r in con.execute("PRAGMA table_info(messages)")]
    if "ack_ts" not in cols:
        con.execute("ALTER TABLE messages ADD COLUMN ack_ts REAL")
        con.commit()
    if "group_id" not in cols:
        con.execute("ALTER TABLE messages ADD COLUMN group_id TEXT")
        con.commit()
    if "sender" not in cols:
        con.execute("ALTER TABLE messages ADD COLUMN sender TEXT")
        con.commit()
    con.execute("""CREATE TABLE IF NOT EXISTS groups(
        id TEXT PRIMARY KEY, name TEXT NOT NULL,
        members TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        expected_result TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL)""")
    con.commit()
    migrate_acks(con)
    return con

DB = db()
DB_LOCK = threading.Lock()

def save_msg(muse_id, direction, text, msg_id=None, group_id=None, sender=None):
    with DB_LOCK:
        DB.execute("INSERT INTO messages(muse_id,direction,text,msg_id,ts,group_id,sender) VALUES(?,?,?,?,?,?,?)",
                   (muse_id, direction, text, msg_id, time.time(), group_id, sender))
        DB.commit()

def mark_acked(muse_id, msg_id, ack_ts):
    """Tandai pesan terkirim (direction='out', msg_id cocok) sebagai diterima."""
    with DB_LOCK:
        DB.execute("UPDATE messages SET ack_ts=? WHERE muse_id=? AND msg_id=? "
                   "AND direction='out' AND ack_ts IS NULL",
                   (ack_ts, muse_id, msg_id))
        DB.commit()

def get_history(muse_id, limit=100):
    with DB_LOCK:
        rows = DB.execute(
            "SELECT direction,text,ts,msg_id,ack_ts FROM messages WHERE muse_id=? ORDER BY ts ASC LIMIT ?",
            (muse_id, limit)).fetchall()
    out = []
    for r in rows:
        if r[0] == "in" and is_ack_text(r[1]) is not None:
            continue  # lapis kedua: ack tak boleh jadi bubble, apa pun jalurnya
        out.append({"direction": r[0], "text": r[1], "ts": r[2], "msg_id": r[3],
                    "ack_ts": r[4]})
    return out

# ---------- grup multi-Muse (generic) ----------
def group_dir(gid):
    return os.path.join(GROUPS_DIR, gid)

def group_brief_path(gid):
    return os.path.join(group_dir(gid), "brief.json")

def group_files_dir(gid):
    return os.path.join(group_dir(gid), "files")

def group_brief(group):
    """Snapshot brief yang ikut di tiap payload pesan grup."""
    members = group["members"]
    return {"goal": group["goal"], "description": group["description"],
            "expected_result": group["expected_result"],
            "lead": members[0] if members else None}

def list_groups():
    with DB_LOCK:
        rows = DB.execute("SELECT id,name,members,goal,description,expected_result,created_at "
                          "FROM groups ORDER BY created_at ASC").fetchall()
    return [{"id": r[0], "name": r[1], "members": json.loads(r[2]),
             "goal": r[3], "description": r[4], "expected_result": r[5],
             "created_at": r[6]} for r in rows]

def get_group(gid):
    with DB_LOCK:
        r = DB.execute("SELECT id,name,members,goal,description,expected_result,created_at "
                       "FROM groups WHERE id=?", (gid,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "name": r[1], "members": json.loads(r[2]),
            "goal": r[3], "description": r[4], "expected_result": r[5],
            "created_at": r[6]}

def create_group(name, members, goal, description, expected_result):
    gid = "grp-" + uuid.uuid4().hex[:8]
    now = time.time()
    with DB_LOCK:
        DB.execute("INSERT INTO groups(id,name,members,goal,description,expected_result,created_at) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (gid, name, json.dumps(members), goal, description, expected_result, now))
        DB.commit()
    group = {"id": gid, "name": name, "members": members, "goal": goal,
             "description": description, "expected_result": expected_result,
             "created_at": now}
    os.makedirs(group_files_dir(gid), exist_ok=True)
    with open(group_brief_path(gid), "w") as f:
        json.dump(group, f, ensure_ascii=False, indent=2)
    return group

def delete_group(gid):
    with DB_LOCK:
        DB.execute("DELETE FROM messages WHERE group_id=?", (gid,))
        DB.execute("DELETE FROM groups WHERE id=?", (gid,))
        DB.commit()
    import shutil
    shutil.rmtree(group_dir(gid), ignore_errors=True)

def get_group_history(gid, limit=200):
    with DB_LOCK:
        rows = DB.execute(
            "SELECT direction,text,ts,msg_id,ack_ts,sender FROM messages "
            "WHERE group_id=? ORDER BY ts ASC LIMIT ?", (gid, limit)).fetchall()
    return [{"direction": r[0], "text": r[1], "ts": r[2], "msg_id": r[3],
             "ack_ts": r[4], "sender": r[5]} for r in rows]

def group_file_path(gid, rel):
    """Jalur file di dalam files/ grup; tolak traversal (../, absolut)."""
    base = os.path.realpath(group_files_dir(gid))
    target = os.path.realpath(os.path.join(base, rel))
    if target != base and not target.startswith(base + os.sep):
        return None
    return target

def list_group_files(gid):
    out = []
    root = group_files_dir(gid)
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            out.append({"path": os.path.relpath(full, root),
                        "size": os.path.getsize(full)})
    return out

# ---------- auth panel (pola panel WG) ----------
def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default

def save_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)

def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200000).hex()
    return {"salt": salt, "hash": digest}

def check_password(password):
    auth = load_json(AUTH_FILE, {})
    if not auth:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                 bytes.fromhex(auth["salt"]), 200000).hex()
    return hmac.compare_digest(digest, auth["hash"])

def authed(handler):
    cookie = handler.headers.get("Cookie") or ""
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("wgm_session="):
            tok = part.split("=", 1)[1]
            if tok in sessions and sessions[tok] > time.time():
                return True
    return False

# ---------- WireGuard handshake (opsional, bila wg tersedia) ----------
def wg_handshakes():
    out = {}
    try:
        r = subprocess.run(["wg", "show", "wg0", "dump"], capture_output=True,
                           text=True, timeout=5)
        for line in r.stdout.splitlines()[1:]:
            p = line.split("\t")
            if len(p) >= 5:
                ip = p[3].split("/")[0]
                try:
                    out[ip] = int(p[4])
                except ValueError:
                    pass
    except (FileNotFoundError, subprocess.SubprocessError):
        pass
    return out

def valid_group_id(gid):
    return isinstance(gid, str) and gid.startswith("grp-") and "/" not in gid \
        and "\\" not in gid and ".." not in gid

# ---------- MQTT ----------
def on_connect(client, userdata, flags, rc, properties=None):
    global mqtt_connected
    mqtt_connected = (rc == 0)
    if rc == 0:
        for m in MUSES:
            client.subscribe(f"{TOPIC_PREFIX}/{m['id']}/out", qos=1)
            client.subscribe(f"{TOPIC_PREFIX}/{m['id']}/status", qos=1)
        client.subscribe(f"{TOPIC_PREFIX}/broadcast/out", qos=1)
        client.subscribe(f"{TOPIC_PREFIX}/group/+/in", qos=1)

def on_message(client, userdata, msg):
    try:
        parts = msg.topic.split("/")
        payload = msg.payload.decode("utf-8", "replace")
        if len(parts) == 3 and parts[2] == "status":
            mid = parts[1]
            if mid in status:
                with status_lock:
                    status[mid]["last_will"] = payload
                    status[mid]["online"] = (payload == "online")
                    status[mid]["last_seen"] = time.time()
            return
        if len(parts) == 3 and parts[2] == "out":
            mid = parts[1]
            ack = is_ack_text(payload)
            if ack is not None:
                # Ack client BUKAN balasan Muse: jangan jadi bubble.
                # Tandai pesan terkirim yang cocok sebagai "Diterima".
                if mid in MUSE_IDS:
                    mark_acked(mid, ack["msg_id"], ack.get("ts") or time.time())
                    with status_lock:
                        status[mid]["last_seen"] = time.time()
                return
            try:
                data = json.loads(payload)
                if isinstance(data, dict):
                    text, msg_id = data.get("text", payload), data.get("msg_id")
                else:
                    text, msg_id = payload, None
            except ValueError:
                text, msg_id = payload, None
            if mid in MUSE_IDS:
                save_msg(mid, "in", text, msg_id)
                with status_lock:
                    status[mid]["last_seen"] = time.time()
            return
        if len(parts) == 4 and parts[1] == "group" and parts[3] == "in":
            # Pesan grup: panel -> anggota (sender "panel", SUDAH disimpan
            # saat kirim — jangan simpan 2x) atau anggota -> grup
            # (sender id Muse, simpan ke thread grup).
            gid = parts[2]
            try:
                data = json.loads(payload)
                if not isinstance(data, dict):
                    return
            except ValueError:
                return
            sender = data.get("sender") or ""
            if sender == "panel":
                return
            group = get_group(gid)
            if not group or sender not in group["members"]:
                return
            save_msg(f"group:{gid}", "in", data.get("text", payload),
                     data.get("msg_id"), group_id=gid, sender=sender)
            with status_lock:
                if sender in status:
                    status[sender]["last_seen"] = time.time()
            return
    except Exception:
        pass

def mqtt_thread():
    global mqtt_client
    load_mqtt_cred()
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="wguard-mqtt-panel")
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    mqtt_client = client
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
            client.loop_forever()
        except Exception:
            time.sleep(5)

def publish(muse_id, text):
    msg_id = "panel-" + uuid.uuid4().hex[:12]
    payload = json.dumps({"msg_id": msg_id, "from": "panel",
                          "text": text, "ts": time.time()}, ensure_ascii=False)
    if mqtt_client and mqtt_connected:
        mqtt_client.publish(f"{TOPIC_PREFIX}/{muse_id}/in", payload, qos=1)
    save_msg(muse_id, "out", text, msg_id)
    return msg_id

def publish_group(group, text):
    """Kirim pesan panel ke grup: publish ke topik grup (payload membawa
    member list + snapshot brief) dan simpan ke thread grup."""
    msg_id = "panel-" + uuid.uuid4().hex[:12]
    payload = json.dumps({"msg_id": msg_id, "group_id": group["id"],
                          "group_name": group["name"], "sender": "panel",
                          "from": "panel", "text": text,
                          "members": group["members"],
                          "brief": group_brief(group),
                          "ts": time.time()}, ensure_ascii=False)
    if mqtt_client and mqtt_connected:
        mqtt_client.publish(f"{TOPIC_PREFIX}/group/{group['id']}/in", payload, qos=1)
    save_msg(f"group:{group['id']}", "out", text, msg_id,
             group_id=group["id"], sender="panel")
    return msg_id

# ---------- HTML (hitam + abu, SVG saja, grid kartu) ----------
SVG_CHAT = ('<svg width="22" height="22" viewBox="0 0 24 24" fill="none" '
            'stroke="currentColor" stroke-width="1.8"><path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5z"/></svg>')
SVG_BOLT = ('<svg width="22" height="22" viewBox="0 0 24 24" fill="none" '
            'stroke="currentColor" stroke-width="1.8"><path d="M13 2 4 14h6l-1 8 9-12h-6l1-8z"/></svg>')
SVG_DOT = '<span class="dot"></span>'

PAGE = """<!DOCTYPE html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>WGuard-MQTT — Panel Pusat Muse</title>
<style>
*{box-sizing:border-box}html,body{height:100%}body{margin:0;background:#111;color:#eee;
font-family:system-ui,-apple-system,sans-serif;height:100vh;height:100dvh;
display:flex;flex-direction:column;overflow:hidden}
a{color:#eee}header{background:#000;padding:14px 20px;display:flex;flex:none;
gap:12px;align-items:center;border-bottom:1px solid #333}
header h1{font-size:18px;margin:0}header span{color:#999;font-size:13px}
main{flex:1;min-height:0;padding:0;display:flex}
.shell{display:flex;flex:1;min-height:0;background:#1c1c1c;overflow:hidden}
#side{width:280px;flex:none;border-right:1px solid #333;overflow-y:auto}
.sideHead{display:flex;align-items:center;justify-content:space-between}
#side h3{margin:0;padding:14px 14px 8px;font-size:13px;color:#999;
text-transform:uppercase;letter-spacing:1px}
#sideClose{display:none;background:none;border:0;color:#999;cursor:pointer;padding:10px}
#overlay{display:none;position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:15}
#overlay.show{display:block}
.mrow{display:flex;gap:10px;padding:12px 14px;cursor:pointer;
border-bottom:1px solid #222;border-left:3px solid transparent}
.mrow:hover{background:#222}.mrow.sel{background:#2a2a2a;border-left-color:#fff}
.mrow .nm{font-size:15px;font-weight:600;display:flex;gap:8px;align-items:center}
.mrow .ip{color:#999;font-size:12px;font-family:monospace}
.mrow .st{font-size:12px;color:#bbb;line-height:1.5}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#555;flex:none}
.dot.on{background:#fff}.dot.off{background:#444}
.chat{flex:1;display:flex;flex-direction:column;padding:16px;min-width:0}
#chatHead{border-bottom:1px solid #333;padding-bottom:8px;flex:none;display:flex;align-items:flex-start;gap:8px}
#chatHead .headMain{flex:1;min-width:0}
#filesToggle{display:none;flex:none;align-items:center;gap:6px;padding:8px 10px}
#filesToggle.on{background:#444;color:#fff;border-color:#666}
#chatBody{flex:1;display:flex;min-height:0;gap:12px;margin-top:10px}
#chatMain{flex:1;display:flex;flex-direction:column;min-width:0;min-height:0}
/* Panel file bersama di kanan tampilan grup: collapsible, chat selalu kelihatan */
#groupInfo{display:none;flex:none;width:320px;flex-direction:column;min-height:0;
border:1px solid #333;border-radius:8px;padding:10px 12px;background:#1c1c1c;overflow:hidden}
#groupInfo.open{display:flex}
/* Explorer: menu + halaman drill-down (geser kiri), konten scroll sendiri */
#explorer{position:relative;flex:1;min-height:0;overflow:hidden;margin-top:6px}
.expScreen{position:absolute;inset:0;overflow-y:auto;transition:transform .25s ease}
#expMenu{transform:translateX(0)}
#expView{transform:translateX(100%)}
#explorer.page #expMenu{transform:translateX(-100%)}
#explorer.page #expView{transform:translateX(0)}
.expRow{display:flex;gap:10px;align-items:center;padding:12px 8px;cursor:pointer;
border-bottom:1px solid #222;font-size:14px}
.expRow:hover{background:#222}
.expRow .chev{margin-left:auto;color:#999;display:flex}
.expBack{display:flex;align-items:center;gap:6px;background:none;border:0;color:#ccc;
cursor:pointer;padding:8px 4px;font-size:14px}
.expBack:hover{color:#fff}
.expPage{display:none}
.expPage.on{display:block}
.expPage h4{margin:10px 0 6px;font-size:13px;color:#999;text-transform:uppercase;letter-spacing:1px}
.kv{font-size:13px;color:#ccc;line-height:1.7}
.kv b{color:#eee}
.treeRow{display:flex;gap:8px;align-items:center;padding:5px 4px;cursor:pointer;
font-size:13px;border-radius:4px}
.treeRow:hover{background:#222}
.treeRow .tnm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.treeRow .tsz{margin-left:auto;color:#999;font-size:11px;flex:none}
.treeRow .tchev{flex:none;color:#999;display:flex;transition:transform .2s ease}
.treeRow.open .tchev{transform:rotate(90deg)}
.treeKids{margin-left:16px}
.leadBadge{display:inline-block;background:#eee;color:#111;font-size:11px;font-weight:700;
border-radius:4px;padding:1px 6px;margin-left:6px}
#fileModalView{white-space:pre-wrap;word-break:break-word;background:#000;border:1px solid #333;
border-radius:8px;padding:10px;max-height:50vh;overflow:auto;font-size:13px;margin:10px 0}
#fileModalEdit{width:100%;min-height:50vh;font-family:monospace}
.filesHead{display:flex;align-items:center;justify-content:space-between;flex:none;
font-size:13px;font-weight:700;color:#ccc;margin-bottom:6px}
.filesHead button{background:none;border:0;color:#999;cursor:pointer;padding:6px;display:flex}
.filesHead button:hover{color:#fff}
#musePicker{background:none;border:0;color:#eee;padding:0;cursor:default;
text-align:left;display:flex;align-items:center;gap:8px}
#musePicker .chev{display:none;color:#999;flex:none}
#chatTitle{font-size:16px;font-weight:700}
#chatHead .st{font-size:13px;color:#bbb}
#log{flex:1;overflow:auto;background:#000;border:1px solid #333;
border-radius:8px;padding:12px;margin:0 0 10px;min-height:0}
#newMsgBtn{display:none;align-self:center;align-items:center;gap:6px;margin:0 0 8px;
padding:6px 12px;font-size:13px;background:#222;color:#eee;border:1px solid #666;border-radius:999px}
#newMsgBtn.show{display:inline-flex}
@media(max-width:700px){
header{padding:10px 12px}header .sub{display:none}
.chat{padding:12px}
.msg{max-width:92%}
#musePicker{cursor:pointer}
#musePicker .chev{display:inline-block}
#side{position:fixed;top:0;left:0;bottom:0;width:min(300px,85vw);z-index:20;
border-right:1px solid #333;transform:translateX(-105%);
transition:transform .25s ease;background:#1c1c1c}
#side.open{transform:none;box-shadow:4px 0 24px rgba(0,0,0,.5)}
#sideClose{display:block}
#chatBody{gap:0}
#groupInfo{position:fixed;top:0;right:0;bottom:0;width:min(340px,88vw);z-index:20;
border-radius:0;border-left:1px solid #333;transform:translateX(105%);
transition:transform .25s ease;display:flex}
#groupInfo.open{transform:none;box-shadow:-4px 0 24px rgba(0,0,0,.5)}}
.msg{margin:8px 0;max-width:80%;padding:8px 12px;border-radius:8px;font-size:14px;
white-space:pre-wrap;word-break:break-word}
.msg.out{background:#333;margin-left:auto;text-align:right}
.msg.in{background:#222;border:1px solid #444}
.msg .t{font-size:11px;color:#999;display:block;margin-top:4px}
.row{display:flex;gap:8px;align-items:flex-end}input,textarea{flex:1;background:#000;color:#eee;
border:1px solid #444;border-radius:8px;padding:10px;font-size:14px}
#inp{resize:none;max-height:120px;overflow-y:auto;line-height:1.4}
button{background:#eee;color:#111;border:0;border-radius:8px;padding:10px 16px;
cursor:pointer;font-weight:600}button.ghost{background:#222;color:#eee;border:1px solid #444}
.sendbtn{flex:none;padding:10px;display:flex;align-items:center;justify-content:center;
user-select:none;-webkit-user-select:none;-webkit-touch-callout:none;touch-action:none}
.sendbtn .ic-bc{display:none}
.sendbtn.bc{background:#444;color:#fff}
.sendbtn.bc .ic-send{display:none}
.sendbtn.bc .ic-bc{display:inline-block}
.login{max-width:360px;margin:80px auto;background:#1c1c1c;border:1px solid #333;
border-radius:10px;padding:24px}
.usermenu{position:relative;flex:none}
.usermenu>button{background:none;border:0;color:#eee;cursor:pointer;padding:6px;
display:flex;align-items:center}
.usermenu>button:hover{color:#fff}
.usermenu-list{display:none;position:absolute;right:0;top:calc(100% + 6px);
background:#1c1c1c;border:1px solid #333;border-radius:8px;min-width:170px;
overflow:hidden;z-index:30;box-shadow:0 8px 24px rgba(0,0,0,.5)}
.usermenu-list.open{display:block}
.usermenu-list a,.usermenu-list button{display:block;width:100%;text-align:left;
background:none;border:0;color:#eee;font-size:14px;padding:10px 14px;
cursor:pointer;text-decoration:none;font-family:inherit;border-radius:0}
.usermenu-list a:hover,.usermenu-list button:hover{background:#2a2a2a}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;
align-items:center;justify-content:center;z-index:40;padding:16px}
.modal.open{display:flex}
.modal .box{background:#1c1c1c;border:1px solid #333;border-radius:10px;
padding:20px;width:100%;max-width:360px}
.modal h3{margin:0 0 4px;font-size:16px}
.modal .note{color:#999;font-size:13px;margin:0}
.modal label{display:block;font-size:13px;color:#bbb;margin:10px 0 4px}
.modal input{width:100%}
.modal p.err{color:#ff9c9c;font-size:13px;min-height:16px;margin:8px 0}
.modal .actions{display:flex;gap:8px;margin-top:16px}
.modal .actions button{flex:1}
</style></head><body>
<header><span aria-hidden="true">__BOLT__</span><h1>WGuard-MQTT</h1>
<span class="sub">Panel pusat Muse &mdash; via tunnel WGuard, broker MQTT Cloud D</span>
<span style="margin-left:auto" id="mqtt">MQTT: ...</span>
<div class="usermenu"><button id="userBtn" onclick="toggleUserMenu(event)" aria-label="Pengaturan akun" aria-haspopup="true"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5"/></svg></button>
<div class="usermenu-list" id="userMenu">
<button onclick="openPwModal()">Ubah password</button>
<a href="/logout">Keluar</a>
</div></div></header>
<main>
<div class="shell">
<div id="overlay" onclick="closeDrawers()"></div>
<aside id="side"><div class="sideHead"><h3>Muse</h3><button id="sideClose" onclick="closeDrawer()" aria-label="Tutup daftar Muse"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div><div id="list"></div><h3>Grup</h3><div id="glist"></div><div style="padding:12px 14px"><button class="ghost" style="width:100%" onclick="openGroupModal()">+ Buat grup</button></div></aside>
<section class="chat" id="chat">
<div id="chatHead"><div class="headMain"><button id="musePicker" onclick="openDrawer()" title="Pilih Muse"><span id="chatTitle">Chat</span><svg class="chev" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg></button><div class="st" id="chatStatus"></div></div><button id="filesToggle" class="ghost" onclick="toggleFilesPanel()" aria-label="Tampilkan atau sembunyikan Explorer" title="Tampilkan Explorer"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="15" y1="4" x2="15" y2="20"/></svg><span>Explorer</span></button></div>
<div id="chatBody">
<div id="chatMain">
<div id="log"></div>
<button id="newMsgBtn" onclick="jumpToBottom()"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12l7 7 7-7"/></svg><span>Pesan baru</span></button>
<div class="row"><textarea id="inp" rows="1" placeholder="Tulis pesan ke Muse ini..." autocomplete="off"></textarea>
<button id="sendBtn" class="sendbtn" aria-label="Kirim" title="Kirim (tahan untuk Broadcast)"><svg class="ic-send" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg><svg class="ic-bc" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="2"/><path d="M4.93 19.07a10 10 0 0 1 0-14.14"/><path d="M7.76 16.24a6 6 0 0 1 0-8.49"/><path d="M16.24 7.76a6 6 0 0 1 0 8.49"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg></button></div>
</div>
<aside id="groupInfo" aria-label="Explorer">
<div class="filesHead"><span>Explorer</span><button id="filesClose" onclick="setFilesOpen(false)" aria-label="Tutup Explorer"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
<div id="explorer">
<div class="expScreen" id="expMenu"></div>
<div class="expScreen" id="expView">
<button class="expBack" onclick="expBack()"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 6l-6 6 6 6"/></svg><span>Kembali</span></button>
<div class="expPage" id="expDetails"></div>
<div class="expPage" id="expFiles"></div>
<div class="expPage" id="expMembers"></div>
</div>
</div>
</aside>
</div>
</section>
</div></main>
<div class="modal" id="pwModal"><div class="box">
<h3>Ubah password panel</h3>
<p class="note">Password ini hanya untuk login panel, bukan password MQTT.</p>
<label for="pwCur">Password saat ini</label>
<input type="password" id="pwCur" autocomplete="current-password">
<label for="pwNew">Password baru (minimal 8 karakter)</label>
<input type="password" id="pwNew" autocomplete="new-password">
<label for="pwConf">Konfirmasi password baru</label>
<input type="password" id="pwConf" autocomplete="new-password">
<p class="err" id="pwErr"></p>
<div class="actions"><button class="ghost" onclick="closePwModal()">Batal</button>
<button onclick="submitPw()">Simpan</button></div>
</div></div>
<div class="modal" id="groupModal"><div class="box" style="max-width:440px">
<h3>Buat grup baru</h3>
<p class="note">Grup itu generic: nama, anggota, tujuan, deskripsi, dan hasil yang diharapkan diisi bebas per grup.</p>
<label for="gName">Nama grup</label>
<input id="gName" placeholder="Nama grup">
<label>Anggota (pilih Muse)</label>
<div id="gMembers" style="display:flex;gap:14px;flex-wrap:wrap;padding:6px 0"></div>
<label for="gGoal">Tujuan</label>
<input id="gGoal" placeholder="Tujuan grup ini">
<label for="gDesc">Deskripsi</label>
<input id="gDesc" placeholder="Penjelasan singkat grup ini">
<label for="gExpected">Hasil yang diharapkan</label>
<input id="gExpected" placeholder="Hasil yang diharapkan dari grup ini">
<p class="err" id="gErr"></p>
<div class="actions"><button class="ghost" onclick="closeGroupModal()">Batal</button>
<button onclick="submitGroup()">Buat grup</button></div>
</div></div>
<div class="modal" id="fileModal"><div class="box" style="max-width:640px">
<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
<h3 id="fileModalTitle" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">file</h3>
<button class="ghost" onclick="closeFileModal()" aria-label="Tutup" style="flex:none;padding:8px;display:flex"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
</div>
<pre id="fileModalView"></pre>
<textarea id="fileModalEdit" style="display:none"></textarea>
<p class="err" id="fileModalErr"></p>
<div class="actions"><button class="ghost" onclick="closeFileModal()">Tutup</button>
<button id="fileModalEditBtn" onclick="toggleFileEdit()" style="display:flex;align-items:center;gap:6px;justify-content:center"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/></svg><span>Edit</span></button></div>
</div></div>
<script>
async function api(p,o){const r=await fetch(p,o);if(!r.ok)throw new Error(r.status);return r.json();}
// Pilihan chat bertahan saat refresh: hash URL diutamakan, lalu localStorage.
// Hash + localStorage selalu ditulis bersamaan setiap kali pilihan berubah.
function storedSel(){
  const h=(location.hash.match(/chat=(muse-[a-e]|group:grp-[0-9a-f]{8})/)||[])[1];
  if(h)return h;
  try{return localStorage.getItem('wgm_sel');}catch(e){return null;}
}
function saveSel(id){
  sel=id;
  try{localStorage.setItem('wgm_sel',id);}catch(e){}
  history.replaceState(null,'','#chat='+id);
}
let sel=storedSel();
let groups=[];
let currentGroup=null;   // objek grup aktif (diisi refresh)
let musePresence={};     // id Muse -> {online, last_seen} (diisi refresh)
let expPage=null;        // halaman Explorer yang dibuka: details/files/members
let expFilesCache=null;  // daftar file terakhir dari API
let openFolders=new Set(); // path folder yang sedang dibuka di tree File
let fileModalGid=null, fileModalPath=null, fileModalEditing=false;
async function refresh(){
  const d=await api('/api/muses');
  document.getElementById('mqtt').textContent='MQTT: '+(d.mqtt?'tersambung':'PUTUS');
  const muses=d.muses.slice().sort((a,b)=>(b.online-a.online)||a.name.localeCompare(b.name));
  try{groups=(await api('/api/groups')).groups||[];}catch(e){groups=[];}
  const isGroup=sel&&sel.indexOf('group:')===0;
  const gsel=isGroup?sel.slice(6):null;
  if(!sel||(!isGroup&&!muses.some(m=>m.id===sel))||(isGroup&&!groups.some(g=>g.id===gsel))){
    const keep=storedSel();
    if(keep&&keep.indexOf('group:')===0&&groups.some(g=>g.id===keep.slice(6))){sel=keep;}
    else if(keep&&muses.some(m=>m.id===keep)){sel=keep;}
    else{sel=muses[0]?muses[0].id:null;}
    if(sel)saveSel(sel);
  }
  const list=document.getElementById('list');list.innerHTML='';
  muses.forEach(m=>{
    const c=document.createElement('div');c.className='mrow'+(sel===m.id?' sel':'');
    c.onclick=()=>openChat(m.id,m.name);
    const wrap=document.createElement('div');
    const nm=document.createElement('div');nm.className='nm';
    const dot=document.createElement('span');dot.className='dot '+(m.online?'on':'off');
    nm.appendChild(dot);nm.appendChild(document.createTextNode(m.name));
    const ip=document.createElement('div');ip.className='ip';ip.textContent=m.ip;
    const st=document.createElement('div');st.className='st';
    st.textContent=(m.online?'Online':'Offline')+' • Terakhir terlihat: '+(m.last_seen||'-')+' • Handshake WG: '+(m.handshake||'-');
    wrap.append(nm,ip,st);c.appendChild(wrap);list.appendChild(c);
  });
  const glist=document.getElementById('glist');glist.innerHTML='';
  groups.forEach(g=>{
    const c=document.createElement('div');c.className='mrow'+(sel==='group:'+g.id?' sel':'');
    c.onclick=()=>openGroup(g.id);
    const wrap=document.createElement('div');
    const nm=document.createElement('div');nm.className='nm';
    nm.appendChild(document.createTextNode(g.name));
    const ip=document.createElement('div');ip.className='ip';ip.textContent=g.members.join(', ');
    const st=document.createElement('div');st.className='st';st.textContent=g.goal;
    wrap.append(nm,ip,st);c.appendChild(wrap);glist.appendChild(c);
  });
  const cur=muses.find(m=>m.id===sel);
  const inpEl=document.getElementById('inp');
  musePresence={};
  muses.forEach(m=>{musePresence[m.id]={online:m.online,last_seen:m.last_seen};});
  if(cur){
    currentGroup=null;
    document.getElementById('chatTitle').textContent='Chat — '+cur.name;
    document.getElementById('chatStatus').textContent=(cur.online?'Online':'Offline')+' • '+cur.ip+' • Terakhir terlihat: '+(cur.last_seen||'-');
    inpEl.placeholder='Tulis pesan ke Muse ini...';
  } else if(isGroup){
    const g=groups.find(x=>x.id===gsel);
    if(g){
      currentGroup=g;
      document.getElementById('chatTitle').textContent='Grup — '+g.name;
      document.getElementById('chatStatus').textContent='Anggota: '+g.members.join(', ')+' • Lead: '+(g.members[0]||'-');
      renderExplorerCurrent();
      inpEl.placeholder='Tulis pesan ke grup ini...';
    } else {
      currentGroup=null;
    }
  }
  applyFilesPanel();
}
function openDrawer(){
  if(window.matchMedia('(max-width:700px)').matches){
    document.getElementById('side').classList.add('open');
    document.getElementById('overlay').classList.add('show');
  }
}
function closeDrawer(){
  document.getElementById('side').classList.remove('open');
  if(!document.getElementById('groupInfo').classList.contains('open'))
    document.getElementById('overlay').classList.remove('show');
}
function closeDrawers(){closeDrawer();closeFilesDrawer();}
// Panel file bersama di kanan tampilan grup: collapsible, status tersimpan.
// Default terbuka di desktop; di layar sempit (<=700px) default tertutup dan
// panel tampil sebagai drawer dari kanan (overlay menutupnya).
function filesOpenStored(){
  try{return localStorage.getItem('wgm_files')!=='0';}catch(e){return true;}
}
let filesOpen=filesOpenStored();
if(window.matchMedia('(max-width:700px)').matches)filesOpen=false;
function setFilesOpen(v){
  filesOpen=v;
  try{localStorage.setItem('wgm_files',v?'1':'0');}catch(e){}
  applyFilesPanel();
}
function toggleFilesPanel(){setFilesOpen(!filesOpen);}
function applyFilesPanel(){
  const isGroup=sel&&sel.indexOf('group:')===0;
  const tg=document.getElementById('filesToggle');
  const panel=document.getElementById('groupInfo');
  const ov=document.getElementById('overlay');
  tg.style.display=isGroup?'inline-flex':'none';
  const narrow=window.matchMedia('(max-width:700px)').matches;
  const open=isGroup&&filesOpen;
  panel.classList.toggle('open',open);
  tg.classList.toggle('on',open);
  tg.title=open?'Sembunyikan Explorer':'Tampilkan Explorer';
  if(open&&narrow)ov.classList.add('show');
  else if(!document.getElementById('side').classList.contains('open'))ov.classList.remove('show');
}
function closeFilesDrawer(){
  if(window.matchMedia('(max-width:700px)').matches&&filesOpen)setFilesOpen(false);
}
let lastNarrow=window.matchMedia('(max-width:700px)').matches;
window.addEventListener('resize',()=>{
  const narrow=window.matchMedia('(max-width:700px)').matches;
  if(narrow!==lastNarrow){lastNarrow=narrow;
    if(narrow)filesOpen=false;else filesOpen=filesOpenStored();
    applyFilesPanel();}
});
document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeDrawer();closeFilesDrawer();closeUserMenu();closePwModal();closeGroupModal();closeFileModal();}});
function toggleUserMenu(e){
  e.stopPropagation();
  document.getElementById('userMenu').classList.toggle('open');
}
function closeUserMenu(){
  const m=document.getElementById('userMenu');
  if(m)m.classList.remove('open');
}
document.addEventListener('click',e=>{
  const m=document.getElementById('userMenu');
  if(m&&!e.target.closest('.usermenu'))m.classList.remove('open');
});
function openPwModal(){
  closeUserMenu();
  document.getElementById('pwErr').textContent='';
  ['pwCur','pwNew','pwConf'].forEach(id=>document.getElementById(id).value='');
  document.getElementById('pwModal').classList.add('open');
  document.getElementById('pwCur').focus();
}
function closePwModal(){document.getElementById('pwModal').classList.remove('open');}
document.getElementById('pwModal').addEventListener('click',e=>{if(e.target.id==='pwModal')closePwModal();});
document.getElementById('groupModal').addEventListener('click',e=>{if(e.target.id==='groupModal')closeGroupModal();});
document.getElementById('fileModal').addEventListener('click',e=>{if(e.target.id==='fileModal')closeFileModal();});
async function submitPw(){
  const err=document.getElementById('pwErr');
  const cur=document.getElementById('pwCur').value;
  const nw=document.getElementById('pwNew').value;
  const cf=document.getElementById('pwConf').value;
  err.textContent='';
  if(nw.length<8){err.textContent='Password baru minimal 8 karakter.';return;}
  if(nw!==cf){err.textContent='Konfirmasi password baru tidak cocok.';return;}
  try{
    const r=await fetch('/api/change-password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({current:cur,new:nw,confirm:cf})});
    const d=await r.json();
    if(!r.ok){err.textContent=d.error||'Gagal mengubah password.';return;}
    location.href='/login?changed=1';
  }catch(e){err.textContent='Tidak bisa terhubung ke panel.';}
}
async function openChat(id,name){
  saveSel(id);
  document.getElementById('chatTitle').textContent='Chat — '+name;
  closeDrawer();
  closeFileModal();
  await loadLog();refresh();
}
async function openGroup(id){
  saveSel('group:'+id);
  closeDrawer();
  closeFileModal();
  expBack();
  await loadLog();refresh();
}
const MUSE_NAMES={'muse-a':'Muse A','muse-b':'Muse B','muse-c':'Muse C','muse-d':'Muse D','muse-e':'Muse E'};
const SVG_INFO='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><line x1="12" y1="11" x2="12" y2="16"/><circle cx="12" cy="8" r="0.5" fill="currentColor"/></svg>';
const SVG_FOLDER='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>';
const SVG_FILE='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M13 2v7h7"/></svg>';
const SVG_CHEVRON='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 6l6 6-6 6"/></svg>';
const SVG_USERS='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.5 3-5.5 6.5-5.5s6.5 2 6.5 5.5"/><circle cx="17" cy="9" r="2.5"/><path d="M16 14.6c2.8.3 5 2 5 4.4"/></svg>';
const SVG_PENCIL='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5L17 3z"/></svg>';
const SVG_DISK='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/></svg>';
function openGroupModal(){
  const box=document.getElementById('gMembers');box.innerHTML='';
  Object.keys(MUSE_NAMES).forEach(id=>{
    const lab=document.createElement('label');
    lab.style.cssText='display:flex;gap:6px;align-items:center;font-size:14px;margin:0';
    const cb=document.createElement('input');cb.type='checkbox';cb.value=id;
    cb.style.cssText='width:auto;margin:0';
    lab.appendChild(cb);lab.appendChild(document.createTextNode(MUSE_NAMES[id]));
    box.appendChild(lab);
  });
  document.getElementById('gErr').textContent='';
  ['gName','gGoal','gDesc','gExpected'].forEach(i=>document.getElementById(i).value='');
  document.getElementById('groupModal').classList.add('open');
  document.getElementById('gName').focus();
}
function closeGroupModal(){document.getElementById('groupModal').classList.remove('open');}
async function submitGroup(){
  const err=document.getElementById('gErr');
  const name=document.getElementById('gName').value.trim();
  const goal=document.getElementById('gGoal').value.trim();
  const desc=document.getElementById('gDesc').value.trim();
  const exp=document.getElementById('gExpected').value.trim();
  const members=[...document.querySelectorAll('#gMembers input:checked')].map(c=>c.value);
  err.textContent='';
  if(!name){err.textContent='Nama grup wajib diisi.';return;}
  if(!members.length){err.textContent='Pilih minimal satu anggota.';return;}
  if(!goal){err.textContent='Tujuan wajib diisi.';return;}
  try{
    const r=await fetch('/api/groups',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,members,goal,description:desc,expected_result:exp})});
    const d=await r.json();
    if(!r.ok){err.textContent=d.error||'Gagal membuat grup.';return;}
    closeGroupModal();await refresh();openGroup(d.group.id);
  }catch(e){err.textContent='Tidak bisa terhubung ke panel.';}
}
// ---------- Explorer (panel kanan tampilan grup) ----------
// Menu (Details / File / Anggota) dirender JS supaya drill-down,
// tree, dan popup bisa diuji. Klik menu -> layar menu geser ke kiri,
// halaman muncul; tombol "Kembali" di kiri atas mengembalikan ke menu.
function renderExpMenu(){
  const box=document.getElementById('expMenu');box.innerHTML='';
  [['details','Details',SVG_INFO],['files','File',SVG_FOLDER],['members','Anggota',SVG_USERS]].forEach(([page,label,icon])=>{
    const row=document.createElement('div');row.className='expRow';
    const ic=document.createElement('span');ic.innerHTML=icon;ic.style.display='flex';row.appendChild(ic);
    const nm=document.createElement('span');nm.textContent=label;row.appendChild(nm);
    const ch=document.createElement('span');ch.className='chev';ch.innerHTML=SVG_CHEVRON;row.appendChild(ch);
    row.onclick=()=>expOpen(page);
    box.appendChild(row);
  });
}
function expOpen(page){
  expPage=page;
  document.getElementById('explorer').classList.add('page');
  document.getElementById('expDetails').classList.toggle('on',page==='details');
  document.getElementById('expFiles').classList.toggle('on',page==='files');
  document.getElementById('expMembers').classList.toggle('on',page==='members');
  if(page==='details')renderExpDetails();
  else if(page==='files')loadExpFiles();
  else if(page==='members')renderExpMembers();
}
function expBack(){
  expPage=null;
  document.getElementById('explorer').classList.remove('page');
}
function renderExplorerCurrent(){
  // Dipanggil refresh() tiap 5 detik: segarkan halaman yang sedang
  // dibuka tanpa menggeser pengguna kembali ke menu. Halaman File
  // tidak di-render ulang di sini supaya folder yang dibuka tidak
  // menutup sendiri; tree disegarkan saat dibuka atau sesudah simpan.
  if(!currentGroup)return;
  if(expPage==='details')renderExpDetails();
  else if(expPage==='members')renderExpMembers();
}
function renderExpDetails(){
  const g=currentGroup;if(!g)return;
  const box=document.getElementById('expDetails');box.innerHTML='';
  const h=document.createElement('h4');h.textContent='Details';box.appendChild(h);
  [['Nama',g.name],['Tujuan',g.goal],['Deskripsi',g.description||'-'],
   ['Hasil yang diharapkan',g.expected_result||'-'],
   ['Lead',MUSE_NAMES[g.members[0]]||g.members[0]||'-'],
   ['Anggota',g.members.map(m=>MUSE_NAMES[m]||m).join(', ')],
   ['Dibuat',g.created_at?new Date(g.created_at*1000).toLocaleString('id-ID'):'-']
  ].forEach(([k,v])=>{
    const div=document.createElement('div');div.className='kv';
    const b=document.createElement('b');b.textContent=k+': ';
    div.appendChild(b);div.appendChild(document.createTextNode(v));
    box.appendChild(div);
  });
}
function renderExpMembers(){
  const g=currentGroup;if(!g)return;
  const box=document.getElementById('expMembers');box.innerHTML='';
  const h=document.createElement('h4');h.textContent='Anggota ('+g.members.length+')';box.appendChild(h);
  g.members.forEach(id=>{
    const row=document.createElement('div');row.className='expRow';row.style.cursor='default';
    const dot=document.createElement('span');
    const on=musePresence[id]&&musePresence[id].online;
    dot.className='dot '+(on?'on':'off');
    row.appendChild(dot);
    const nm=document.createElement('span');nm.textContent=MUSE_NAMES[id]||id;row.appendChild(nm);
    if(id===g.members[0]){
      const badge=document.createElement('span');badge.className='leadBadge';badge.textContent='Lead';row.appendChild(badge);
    }
    const st=document.createElement('span');st.style.cssText='margin-left:auto;color:#999;font-size:12px';
    st.textContent=on?'Online':'Offline';row.appendChild(st);
    box.appendChild(row);
  });
}
function buildFileTree(files){
  const root={name:'',path:'',kids:{},files:[]};
  (files||[]).forEach(f=>{
    const parts=f.path.split('/');
    let node=root;
    for(let i=0;i<parts.length-1;i++){
      const p=parts.slice(0,i+1).join('/');
      if(!node.kids[parts[i]])node.kids[parts[i]]={name:parts[i],path:p,kids:{},files:[]};
      node=node.kids[parts[i]];
    }
    node.files.push({name:parts[parts.length-1],path:f.path,size:f.size});
  });
  return root;
}
function renderTreeNode(node,box){
  Object.keys(node.kids).sort().forEach(name=>{
    const dir=node.kids[name];
    const isOpen=openFolders.has(dir.path);
    const row=document.createElement('div');
    row.className='treeRow'+(isOpen?' open':'');
    const chev=document.createElement('span');chev.className='tchev';chev.innerHTML=SVG_CHEVRON;
    row.appendChild(chev);
    const ic=document.createElement('span');ic.innerHTML=SVG_FOLDER;ic.style.display='flex';row.appendChild(ic);
    const nm=document.createElement('span');nm.className='tnm';nm.textContent=name;row.appendChild(nm);
    const kids=document.createElement('div');kids.className='treeKids';
    kids.style.display=isOpen?'block':'none';
    row.onclick=()=>{if(openFolders.has(dir.path))openFolders.delete(dir.path);else openFolders.add(dir.path);renderExpFiles();};
    box.appendChild(row);box.appendChild(kids);
    renderTreeNode(dir,kids);
  });
  node.files.slice().sort((a,b)=>a.name.localeCompare(b.name)).forEach(f=>{
    const row=document.createElement('div');row.className='treeRow';
    const ic=document.createElement('span');ic.innerHTML=SVG_FILE;ic.style.display='flex';row.appendChild(ic);
    const nm=document.createElement('span');nm.className='tnm';nm.textContent=f.name;row.appendChild(nm);
    const sz=document.createElement('span');sz.className='tsz';sz.textContent='('+f.size+' B)';row.appendChild(sz);
    row.onclick=()=>openFileModal(f.path);
    box.appendChild(row);
  });
}
async function loadExpFiles(){
  if(!currentGroup)return;
  try{
    const d=await api('/api/groups/'+currentGroup.id+'/files');
    expFilesCache=d.files||[];
    renderExpFiles();
  }catch(e){}
}
function renderExpFiles(){
  const box=document.getElementById('expFiles');if(!box)return;
  box.innerHTML='';
  const h=document.createElement('h4');h.textContent='File bersama ('+(expFilesCache?expFilesCache.length:0)+')';box.appendChild(h);
  if(!expFilesCache||!expFilesCache.length){
    const em=document.createElement('div');em.className='kv';em.textContent='Belum ada file.';box.appendChild(em);return;
  }
  renderTreeNode(buildFileTree(expFilesCache),box);
}
// ---------- Popup file (lihat / edit / simpan) ----------
function setFileEditMode(on){
  fileModalEditing=on;
  document.getElementById('fileModalView').style.display=on?'none':'block';
  document.getElementById('fileModalEdit').style.display=on?'block':'none';
  const b=document.getElementById('fileModalEditBtn');
  b.innerHTML=(on?SVG_DISK:SVG_PENCIL)+'<span>'+(on?'Simpan':'Edit')+'</span>';
}
async function openFileModal(path){
  if(!currentGroup)return;
  fileModalGid=currentGroup.id;fileModalPath=path;
  document.getElementById('fileModalErr').textContent='';
  document.getElementById('fileModalTitle').textContent=path;
  try{
    const r=await fetch('/api/groups/'+fileModalGid+'/files/'+path.split('/').map(encodeURIComponent).join('/'));
    if(!r.ok)throw new Error('HTTP '+r.status);
    const t=await r.text();
    document.getElementById('fileModalView').textContent=t;
    document.getElementById('fileModalEdit').value=t;
  }catch(e){
    document.getElementById('fileModalView').textContent='Tidak bisa membaca file.';
    document.getElementById('fileModalEdit').value='';
  }
  setFileEditMode(false);
  document.getElementById('fileModal').classList.add('open');
}
function closeFileModal(){
  document.getElementById('fileModal').classList.remove('open');
  fileModalEditing=false;fileModalPath=null;fileModalGid=null;
}
async function toggleFileEdit(){
  if(!fileModalEditing){
    setFileEditMode(true);
    document.getElementById('fileModalEdit').focus();
    return;
  }
  // Mode simpan: tulis lewat API; gagal -> pesan error, tetap di mode edit.
  const content=document.getElementById('fileModalEdit').value;
  const err=document.getElementById('fileModalErr');
  err.textContent='';
  try{
    const r=await fetch('/api/groups/'+fileModalGid+'/files',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:fileModalPath,content})});
    const d=await r.json();
    if(!r.ok)throw new Error((d&&d.error)||('HTTP '+r.status));
    document.getElementById('fileModalView').textContent=content;
    setFileEditMode(false);
    await loadExpFiles(); // segarkan ukuran file di tree
  }catch(e){
    err.textContent='Gagal menyimpan: '+(e.message||'tidak bisa terhubung ke panel.');
  }
}
// Scroll log: otomatis ke bawah hanya saat muat pertama/ganti chat,
// saat pengguna sudah di dekat bawah, atau sesudah mengirim sendiri.
// Kalau pengguna sedang baca ke atas, posisi dipertahankan dan tombol
// "Pesan baru" muncul saat ada pesan baru di bawah.
const SCROLL_BOTTOM_TOL=100;
let lastLogSel=null,logMsgCount=0,newBelow=false;
function isNearBottom(el){return el.scrollHeight-el.scrollTop-el.clientHeight<=SCROLL_BOTTOM_TOL;}
function showNewMsgBtn(on){document.getElementById('newMsgBtn').classList.toggle('show',!!on);}
function jumpToBottom(){const log=document.getElementById('log');log.scrollTop=log.scrollHeight;newBelow=false;showNewMsgBtn(false);}
async function loadLog(force){
  if(!sel)return;
  const log=document.getElementById('log');
  const wasNearBottom=isNearBottom(log);
  const firstLoad=(sel!==lastLogSel);
  const prevCount=logMsgCount;
  const prevTop=log.scrollTop;
  const done=()=>{
    const newCount=log.childElementCount;
    if(force||firstLoad||wasNearBottom){log.scrollTop=log.scrollHeight;newBelow=false;}
    else{log.scrollTop=prevTop;if(newCount>prevCount)newBelow=true;}
    logMsgCount=newCount;lastLogSel=sel;showNewMsgBtn(newBelow);
  };
  if(sel.indexOf('group:')===0){
    const gid=sel.slice(6);
    const d=await api('/api/groups/'+gid+'/messages');
    log.innerHTML='';
    d.messages.forEach(m=>{
      const el=document.createElement('div');
      el.className='msg '+(m.direction==='out'?'out':'in');
      el.textContent=m.text;
      const t=document.createElement('span');t.className='t';
      const who=m.direction==='out'?'Kamu':(MUSE_NAMES[m.sender]||m.sender||'Muse');
      t.textContent=who+' — '+new Date(m.ts*1000).toLocaleString('id-ID');
      el.appendChild(t);
      log.appendChild(el);
    });
    done();
    return;
  }
  const d=await api('/api/chat/'+sel);
  log.innerHTML='';
  d.messages.forEach(m=>{
    try{const p=JSON.parse(m.text);if(p&&p.ack==='received'&&p.msg_id)return;}catch(e){}
    const el=document.createElement('div');
    el.className='msg '+(m.direction==='out'?'out':'in');
    el.innerHTML='';el.textContent=m.text;
    const t=document.createElement('span');t.className='t';
    t.textContent=(m.direction==='out'?'Kamu':'Muse')+' — '+new Date(m.ts*1000).toLocaleString('id-ID');
    el.appendChild(t);
    if(m.direction==='out'&&m.ack_ts){
      const a=document.createElement('span');a.className='t';
      a.textContent='Diterima • '+new Date(m.ack_ts*1000).toLocaleTimeString('id-ID',{hour:'2-digit',minute:'2-digit'});
      el.appendChild(a);
    }
    log.appendChild(el);
  });
  done();
}
const inp=document.getElementById('inp');
const sendBtn=document.getElementById('sendBtn');
function autoGrow(){inp.style.height='auto';inp.style.height=Math.min(inp.scrollHeight,120)+'px';}
inp.addEventListener('input',autoGrow);
inp.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send();}});
autoGrow();
// Satu tombol kirim, dua mode. Mode biasa = pesawat kertas (kirim ke Muse aktif).
// Tahan ~700ms = masuk mode broadcast (ikon menara radio); klik = kirim broadcast,
// lalu langsung kembali ke pesawat kertas. Tahan lagi di mode broadcast = batal.
// Ketuk biasa (<700ms) langsung mengirim — hold TIDAK mengirim apa-apa saat dilepas.
// (Dialog confirm lama dihapus: hold adalah pengaman anti-salah-kirim yang baru.)
let bcMode=false,holdTimer=null,held=false;
function setBcMode(on){bcMode=on;sendBtn.classList.toggle('bc',on);
  sendBtn.setAttribute('aria-label',on?'Kirim Broadcast':'Kirim');
  sendBtn.title=on?'Mode Broadcast — klik untuk kirim ke semua Muse (tahan lagi untuk batal)':'Kirim (tahan untuk Broadcast)';}
sendBtn.addEventListener('pointerdown',e=>{e.preventDefault();held=false;
  holdTimer=setTimeout(()=>{held=true;setBcMode(!bcMode);},700);});
sendBtn.addEventListener('pointerup',()=>clearTimeout(holdTimer));
sendBtn.addEventListener('pointerleave',()=>clearTimeout(holdTimer));
sendBtn.addEventListener('pointercancel',()=>clearTimeout(holdTimer));
sendBtn.addEventListener('contextmenu',e=>e.preventDefault());
sendBtn.addEventListener('click',()=>{if(held){held=false;return;}if(bcMode){sendBroadcast();}else{send();}});
async function send(){
  const v=inp.value.trim();if(!v||!sel)return;
  inp.value='';autoGrow();
  if(sel.indexOf('group:')===0){
    await api('/api/groups/'+sel.slice(6)+'/messages',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:v})});
  } else {
    await api('/api/chat/'+sel,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:v})});
  }
  await loadLog(true);
}
async function sendBroadcast(){
  const v=inp.value.trim();if(!v)return;
  inp.value='';autoGrow();setBcMode(false);
  await api('/api/broadcast',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:v})});
  await loadLog(true);
}
document.getElementById('log').addEventListener('scroll',()=>{const log=document.getElementById('log');if(isNearBottom(log)){newBelow=false;showNewMsgBtn(false);}});
renderExpMenu();
refresh();setInterval(refresh,5000);setInterval(loadLog,3000);
</script></body></html>""".replace("__BOLT__", SVG_BOLT)

LOGIN_PAGE = """<!DOCTYPE html><html lang="id"><head><meta charset="utf-8">
<title>Login — WGuard-MQTT</title><style>
body{margin:0;background:#111;color:#eee;font-family:system-ui,sans-serif}
.login{max-width:360px;margin:80px auto;background:#1c1c1c;border:1px solid #333;
border-radius:10px;padding:24px}
input{width:100%;background:#000;color:#eee;border:1px solid #444;border-radius:8px;
padding:10px;margin:8px 0}button{background:#eee;color:#111;border:0;border-radius:8px;
padding:10px 16px;width:100%;font-weight:600;cursor:pointer}
p{color:#999;font-size:13px}</style></head><body><div class="login">
<h2 style="margin:0">WGuard-MQTT</h2><p>Panel pusat Muse — hanya via tunnel WGuard.</p>
<form method="post" action="/login"><input type="password" name="password"
placeholder="Password panel" autofocus autocomplete="current-password">
<button type="submit">Masuk</button></form></div></body></html>"""

# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json")

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/login":
            page = LOGIN_PAGE
            if "changed=1" in (u.query or ""):
                page = page.replace("</form>", "</form><p>Password berhasil diubah. Silakan login dengan password baru.</p>")
            return self._send(200, page)
        if u.path == "/logout":
            cookie = self.headers.get("Cookie") or ""
            for part in cookie.split(";"):
                part = part.strip()
                if part.startswith("wgm_session="):
                    sessions.pop(part.split("=", 1)[1], None)
            return self._send(302, "", extra={"Set-Cookie": "wgm_session=; Path=/; Max-Age=0",
                                              "Location": "/login"})
        if not authed(self):
            return self._send(302, "", extra={"Location": "/login"})
        if u.path == "/":
            return self._send(200, PAGE)
        if u.path == "/api/muses":
            hs = wg_handshakes()
            out = []
            for m in MUSES:
                with status_lock:
                    s = dict(status[m["id"]])
                h = hs.get(m["ip"])
                out.append({"id": m["id"], "name": m["name"], "ip": m["ip"],
                            "online": s["online"], "last_will": s["last_will"],
                            "last_seen": (datetime.fromtimestamp(s["last_seen"]).strftime("%H:%M:%S")
                                         if s["last_seen"] else "-"),
                            "handshake": (datetime.fromtimestamp(h).strftime("%H:%M:%S")
                                         if h else "-")})
            return self._json({"mqtt": mqtt_connected, "muses": out})
        if u.path.startswith("/api/chat/"):
            mid = unquote(u.path.split("/")[-1])
            if mid not in MUSE_IDS:
                return self._json({"error": "muse tidak dikenal"}, 404)
            return self._json({"messages": get_history(mid)})
        if u.path == "/api/groups":
            return self._json({"groups": list_groups()})
        if u.path.startswith("/api/groups/"):
            rest = u.path[len("/api/groups/"):]
            parts = [unquote(p) for p in rest.split("/")]
            gid = parts[0]
            if not valid_group_id(gid):
                return self._json({"error": "group tidak valid"}, 400)
            group = get_group(gid)
            if not group:
                return self._json({"error": "group tidak ditemukan"}, 404)
            if len(parts) == 1:
                return self._json({"group": group})
            if len(parts) == 2 and parts[1] == "messages":
                return self._json({"messages": get_group_history(gid)})
            if len(parts) == 2 and parts[1] == "brief":
                return self._json({"brief": group})
            if len(parts) == 2 and parts[1] == "files":
                return self._json({"files": list_group_files(gid)})
            if len(parts) >= 3 and parts[1] == "files":
                rel = "/".join(parts[2:])
                target = group_file_path(gid, rel)
                if not target or not os.path.isfile(target):
                    return self._json({"error": "file tidak ditemukan"}, 404)
                try:
                    with open(target, encoding="utf-8") as f:
                        content = f.read()
                except (UnicodeDecodeError, OSError):
                    return self._json({"error": "file bukan teks"}, 400)
                return self._send(200, content, "text/plain; charset=utf-8")
        return self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        u = urlparse(self.path)
        if not authed(self):
            return self._json({"error": "unauthorized"}, 401)
        if u.path.startswith("/api/groups/"):
            gid = unquote(u.path[len("/api/groups/"):].split("/")[0])
            if not valid_group_id(gid) or not get_group(gid):
                return self._json({"error": "group tidak ditemukan"}, 404)
            delete_group(gid)
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if u.path == "/login":
            pw = parse_qs(raw.decode()).get("password", [""])[0]
            if check_password(pw):
                tok = secrets.token_hex(16)
                sessions[tok] = time.time() + SESSION_TTL
                return self._send(302, "", extra={
                    "Set-Cookie": f"wgm_session={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL}",
                    "Location": "/"})
            return self._send(200, LOGIN_PAGE.replace("</form>", "</form><p>Password salah.</p>"))
        if not authed(self):
            return self._json({"error": "unauthorized"}, 401)
        try:
            data = json.loads(raw.decode() or "{}")
        except ValueError:
            return self._json({"error": "json tidak valid"}, 400)
        if u.path == "/api/change-password":
            cur = (data.get("current") or "")
            new = (data.get("new") or "")
            conf = (data.get("confirm") or "")
            if not check_password(cur):
                return self._json({"error": "Password saat ini salah."}, 400)
            if len(new) < 8:
                return self._json({"error": "Password baru minimal 8 karakter."}, 400)
            if new != conf:
                return self._json({"error": "Konfirmasi password baru tidak cocok."}, 400)
            save_json(AUTH_FILE, hash_password(new))
            os.chmod(AUTH_FILE, 0o600)
            sessions.clear()  # semua sesi lama tidak berlaku lagi
            return self._json({"ok": True})
        if u.path.startswith("/api/chat/"):
            mid = unquote(u.path.split("/")[-1])
            text = (data.get("text") or "").strip()
            if mid not in MUSE_IDS or not text:
                return self._json({"error": "muse/text tidak valid"}, 400)
            return self._json({"msg_id": publish(mid, text)})
        if u.path == "/api/groups":
            name = (data.get("name") or "").strip()
            members = data.get("members") or []
            members = [m for m in members if m in MUSE_IDS]
            goal = (data.get("goal") or "").strip()
            description = (data.get("description") or "").strip()
            expected_result = (data.get("expected_result") or "").strip()
            if not name or not members or not goal:
                return self._json({"error": "nama, anggota, dan tujuan wajib diisi"}, 400)
            group = create_group(name, members, goal, description, expected_result)
            return self._json({"group": group})
        if u.path.startswith("/api/groups/"):
            rest = u.path[len("/api/groups/"):]
            parts = [unquote(p) for p in rest.split("/")]
            gid = parts[0]
            if not valid_group_id(gid):
                return self._json({"error": "group tidak valid"}, 400)
            group = get_group(gid)
            if not group:
                return self._json({"error": "group tidak ditemukan"}, 404)
            if len(parts) == 2 and parts[1] == "messages":
                text = (data.get("text") or "").strip()
                if not text:
                    return self._json({"error": "text kosong"}, 400)
                return self._json({"msg_id": publish_group(group, text)})
            if len(parts) == 2 and parts[1] == "files":
                rel = (data.get("path") or "").strip()
                content = data.get("content")
                if not rel or content is None:
                    return self._json({"error": "path/content wajib diisi"}, 400)
                if len(content) > 1024 * 1024:
                    return self._json({"error": "file maksimal 1 MB"}, 400)
                target = group_file_path(gid, rel)
                if not target:
                    return self._json({"error": "path tidak valid"}, 400)
                os.makedirs(os.path.dirname(target) or group_files_dir(gid), exist_ok=True)
                tmp = target + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(content)
                os.replace(tmp, target)
                return self._json({"ok": True, "path": rel})
        if u.path == "/api/broadcast":
            text = (data.get("text") or "").strip()
            if not text:
                return self._json({"error": "text kosong"}, 400)
            ids = [publish(m["id"], text) for m in MUSES]
            if mqtt_client and mqtt_connected:
                mqtt_client.publish(f"{TOPIC_PREFIX}/broadcast/in",
                                    json.dumps({"text": text, "ts": time.time()}), qos=1)
            return self._json({"msg_ids": ids})
        return self._json({"error": "not found"}, 404)

def serve(host):
    srv = ThreadingHTTPServer((host, HTTP_PORT), Handler)
    print(f"WGuard-MQTT panel listen {host}:{HTTP_PORT}", flush=True)
    srv.serve_forever()

if __name__ == "__main__":
    threading.Thread(target=mqtt_thread, daemon=True).start()
    threads = []
    for h in LISTEN_HOSTS:
        h = h.strip()
        if not h:
            continue
        t = threading.Thread(target=serve, args=(h,), daemon=True)
        t.start()
        threads.append(t)
    if not threads:
        serve("127.0.0.1")
    for t in threads:
        t.join()
