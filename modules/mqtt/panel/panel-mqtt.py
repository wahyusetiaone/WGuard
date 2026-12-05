#!/usr/bin/env python3
"""WGuard-MQTT — panel pusat kontrol semua Muse via MQTT + tunnel WGuard.

Satu file, stdlib Python + paho-mqtt saja (tanpa framework berat),
mengikuti gaya panel.py WGuard:
- Listen HANYA 10.200.200.1:8090 + 127.0.0.1:8090 (tunnel). TIDAK publik.
- Auth: password + session cookie (PBKDF2-HMAC-SHA256, pola panel WG).
- Menu user (pojok kanan atas): logo SVG user -> dropdown "Settings"
  + "Keluar" (ikon exit SVG). Ubah password ada di dalam modal Settings
  (bareng Key): POST /api/change-password (butuh login),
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
  created_at, held, held_by, held_at) + folder bersama /var/www/wguard-mqtt/groups/<id>/
  (brief.json + files/ untuk artefak bersama: spek, skema, kontrak
  API). Pesan grup lewat topik wguard-mqtt/group/<id>/in, payload
  membawa member list + snapshot brief supaya client bisa filter dan
  Muse langsung dapat konteks. Lead grup = anggota pertama di members.
  Grup bisa di-hold (held=1: chat dijeda; status retained di
  wguard-mqtt/group/<id>/status). Pesan grup bisa @mention (@all /
  @muse-x — hanya Muse yang disebut yang dibangunkan).
- Bagian Key di modal Settings (menu Account, di sebelah Keluar): isi
  /root/wguard-mqtt-credentials.txt ditampilkan setelah password panel
  benar (POST /api/credentials, butuh sesi + password, throttle
  5 gagal/5 menit). Kredensial tidak pernah ditulis ke log/DB/repo.
- Realtime (SSE): browser membuka EventSource ke GET /api/stream; pesan
  baru (1:1/grup), ack, presence, hold, dan vote polling didorong panel
  begitu sampai (tanpa nunggu polling 3 detik). Polling loadLog tetap
  jalan sebagai fallback saat stream putus (interval dijeda saat realtime
  hidup, nyala lagi saat putus).
- Riwayat chat di-paging: load awal 50 pesan TERBARU, scroll ke atas
  memuat 50 pesan lama per batch (prepend, posisi baca dijaga).
  GET /api/chat/<id> dan /api/groups/<id>/messages dukung
  ?limit&before=<id>&after=<id>, kembalikan has_more + oldest_id.
  Polling hanya mengambil pesan baru (after=id terakhir).
- Jam 'Terakhir terlihat'/'Handshake WG' di /api/muses berupa epoch
  detik (angka); diformat di browser (zona waktu lokal, sama seperti
  jam chat) — server tetap UTC, tidak diubah.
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
import base64
import binascii
import hashlib
import hmac
import html
import io
import json
import mimetypes
import os
import queue
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import paho.mqtt.client as mqtt

META_PATH = os.environ.get("WGUARD_META_PATH", "/etc/wireguard/panel-meta.json")
# Fallback bila panel-meta.json tidak bisa dibaca — panel tidak pernah kosong.
FALLBACK_MUSES = [
    {"id": "muse-a", "name": "Muse A", "ip": "10.200.200.4"},
    {"id": "muse-b", "name": "Muse B", "ip": "10.200.200.5"},
    {"id": "muse-c", "name": "Muse C", "ip": "10.200.200.30"},
    {"id": "muse-d", "name": "Muse D", "ip": "10.200.200.31"},
    {"id": "muse-e", "name": "Muse E", "ip": "10.200.200.32"},
]


def _muse_id_from_name(name):
    """'Muse F' -> 'muse-f'; nama lain di-slugify jadi id topik MQTT."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "muse"


def load_muses():
    """Daftar Muse DINAMIS dari panel-meta.json (source of truth peer WGuard):
    semua peer yang namanya diawali 'Muse', diurutkan abjad. Kembalikan None
    bila file meta tidak bisa dibaca (pemanggil mempertahankan daftar lama)."""
    try:
        with open(META_PATH, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    out = []
    for v in meta.values():
        if not isinstance(v, dict):
            continue
        name = (v.get("name") or "").strip()
        ip = (v.get("address") or "").strip()
        if not name.startswith("Muse") or not ip:
            continue
        out.append({"id": _muse_id_from_name(name), "name": name, "ip": ip})
    out.sort(key=lambda m: m["name"])
    return out


MUSES = load_muses() or list(FALLBACK_MUSES)
MUSE_IDS = {m["id"] for m in MUSES}
TOPIC_PREFIX = "wguard-mqtt"
SESSION_TTL = 86400  # 24 jam

MQTT_HOST = os.environ.get("WGUARD_MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.environ.get("WGUARD_MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("WGUARD_MQTT_USER", "wguard-mqtt")
MQTT_PASS = os.environ.get("WGUARD_MQTT_PASS", "")
CRED_FILE = os.environ.get("WGUARD_MQTT_CRED_FILE", "/var/www/wguard-mqtt/mqtt-cred.json")
AUTH_FILE = os.environ.get("WGUARD_MQTT_AUTH_FILE", "/var/www/wguard-mqtt/panel-auth.json")
CRED_TXT_FILE = os.environ.get("WGUARD_MQTT_CRED_TXT_FILE", "/root/wguard-mqtt-credentials.txt")
# Kontak Muse (no. 1): email Meta tertaut per Muse, diisi Wahyu. Disimpan
# di file panel sendiri (600) — BUKAN di panel-meta.json (milik panel
# WGuard, bisa ditimpa) dan TIDAK PERNAH masuk repo/git atau MQTT.
CONTACTS_FILE = os.environ.get("WGUARD_MQTT_CONTACTS_FILE", "/var/www/wguard-mqtt/contacts.json")

def read_contacts():
    """Baca contacts.json: {muse_id: {"email": "..."}}. Kosong bila belum ada."""
    try:
        with open(CONTACTS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}

def write_contacts(contacts):
    """Tulis contacts.json atomik (tmp + replace, mode 600)."""
    tmp = CONTACTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(contacts, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONTACTS_FILE)
    return contacts

def valid_email(addr):
    """Validasi email longgar: kosong (hapus) atau bentuk user@domain.tld."""
    if addr == "":
        return True
    if len(addr) > 254 or " " in addr or addr.count("@") != 1:
        return False
    local, domain = addr.split("@")
    return bool(local) and "." in domain and len(domain) >= 3 and not domain.startswith(".")
DB_PATH = os.environ.get("WGUARD_MQTT_DB", "/var/www/wguard-mqtt/history.db")
GROUPS_DIR = os.environ.get("WGUARD_MQTT_GROUPS_DIR", "/var/www/wguard-mqtt/groups")
LISTEN_HOSTS = os.environ.get("WGUARD_MQTT_LISTEN", "10.200.200.1,127.0.0.1").split(",")
HTTP_PORT = int(os.environ.get("WGUARD_MQTT_PORT_HTTP", "8090"))
MEDIA_DIR = os.environ.get("WGUARD_MQTT_MEDIA_DIR", "/var/www/wguard-mqtt/media")
MEDIA_MAX_BYTES = 25 * 1024 * 1024  # batas upload 25 MB per file
MEDIA_BASE_URL = os.environ.get("WGUARD_MQTT_PANEL_URL", "http://10.200.200.1:8090")
MEDIA_EXTS = {
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg"},
    "video": {".mp4", ".webm", ".mov", ".mkv", ".avi"},
    "audio": {".mp3", ".wav", ".ogg", ".oga", ".m4a", ".flac", ".opus"},
    "doc": {".pdf", ".doc", ".docx", ".txt", ".xls", ".xlsx", ".ppt", ".pptx"},
}

# --- state in-memory (diisi thread MQTT) ---
status = {m["id"]: {"online": False, "last_seen": 0, "last_will": "unknown"} for m in MUSES}
status_lock = threading.Lock()
_meta_mtime = None


def refresh_muses():
    """Muat ulang daftar Muse dari panel-meta.json bila filenya berubah
    (dicek via mtime — murah, aman dipanggil tiap request/pesan). Kembalikan
    True bila daftar id berubah. Entri status Muse baru dibuat otomatis;
    Muse yang hilang tidak dihapus dari status (riwayat tetap aman)."""
    global MUSES, MUSE_IDS, _meta_mtime
    try:
        mtime = os.path.getmtime(META_PATH)
    except OSError:
        return False
    if mtime == _meta_mtime:
        return False
    _meta_mtime = mtime
    fresh = load_muses()
    if not fresh:
        return False
    if [m["id"] for m in fresh] == [m["id"] for m in MUSES]:
        return False
    MUSES = fresh
    MUSE_IDS = {m["id"] for m in fresh}
    with status_lock:
        for m in fresh:
            status.setdefault(m["id"], {"online": False, "last_seen": 0, "last_will": "unknown"})
    return True
sessions = {}  # token -> expiry
cred_failures = []  # timestamp percobaan buka Key yang gagal (throttle 5/5 menit)
mqtt_client = None
mqtt_connected = False

# --- SSE realtime (panel -> browser) ---
# Daftar antrian subscriber SSE (satu per tab browser). Broadcast tidak
# pernah memblokir loop MQTT / request HTTP: antrian berbatas, client
# lambat (antrian penuh) dibuang.
sse_clients = []  # list[queue.Queue]
sse_lock = threading.Lock()

def sse_broadcast(obj):
    """Kirim satu event JSON ke semua subscriber SSE. Non-blocking:
    antrian penuh -> client dibuang (lambat/putus)."""
    try:
        payload = json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        return
    dead = []
    with sse_lock:
        for q in sse_clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                dead.append(q)
        for q in dead:
            try:
                sse_clients.remove(q)
            except ValueError:
                pass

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
    if "meta" not in cols:
        con.execute("ALTER TABLE messages ADD COLUMN meta TEXT")
        con.commit()
    con.execute("""CREATE TABLE IF NOT EXISTS polls(
        id TEXT PRIMARY KEY, group_id TEXT NOT NULL, question TEXT NOT NULL,
        options TEXT NOT NULL, created_by TEXT NOT NULL,
        created_at REAL NOT NULL, closed INTEGER NOT NULL DEFAULT 0)""")
    con.execute("""CREATE TABLE IF NOT EXISTS poll_votes(
        poll_id TEXT NOT NULL, voter TEXT NOT NULL, option_index INTEGER NOT NULL,
        ts REAL NOT NULL, PRIMARY KEY (poll_id, voter))""")
    # Ack per-anggota (no. 10): tanda "sudah baca/setuju" per Muse atas
    # sebuah pesan/putusan grup — TANPA kirim pesan chat. Satu baris per
    # (grup, pesan, Muse); INSERT OR REPLACE = ack idempotent.
    con.execute("""CREATE TABLE IF NOT EXISTS group_acks(
        group_id TEXT NOT NULL, msg_id TEXT NOT NULL, muse_id TEXT NOT NULL,
        ts REAL NOT NULL, PRIMARY KEY (group_id, msg_id, muse_id))""")
    con.commit()
    con.commit()
    con.execute("""CREATE TABLE IF NOT EXISTS groups(
        id TEXT PRIMARY KEY, name TEXT NOT NULL,
        members TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        expected_result TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL, held INTEGER NOT NULL DEFAULT 0,
        held_by TEXT NOT NULL DEFAULT '', held_at REAL,
        lead TEXT NOT NULL DEFAULT '')""")
    con.commit()
    gcols = [r[1] for r in con.execute("PRAGMA table_info(groups)")]
    if "held" not in gcols:
        con.execute("ALTER TABLE groups ADD COLUMN held INTEGER NOT NULL DEFAULT 0")
        con.commit()
    if "held_by" not in gcols:
        con.execute("ALTER TABLE groups ADD COLUMN held_by TEXT NOT NULL DEFAULT ''")
        con.commit()
    if "held_at" not in gcols:
        con.execute("ALTER TABLE groups ADD COLUMN held_at REAL")
        con.commit()
    if "lead" not in gcols:
        con.execute("ALTER TABLE groups ADD COLUMN lead TEXT NOT NULL DEFAULT ''")
        con.commit()
    # Backfill lead = anggota pertama untuk grup lama (lead eksplisit).
    for _gid, _mem_json, _lead in con.execute("SELECT id,members,lead FROM groups"):
        if not _lead:
            try:
                _mem = json.loads(_mem_json) or []
            except ValueError:
                _mem = []
            if _mem:
                con.execute("UPDATE groups SET lead=? WHERE id=?", (_mem[0], _gid))
    con.commit()
    migrate_acks(con)
    return con

DB = db()
DB_LOCK = threading.Lock()

def _meta_json(meta):
    if not meta:
        return None
    try:
        return json.dumps(meta, ensure_ascii=False)
    except (TypeError, ValueError):
        return None

def _meta_parse(raw):
    if not raw:
        return None
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else None
    except (TypeError, ValueError):
        return None

def save_msg(muse_id, direction, text, msg_id=None, group_id=None, sender=None, meta=None):
    """Simpan pesan ke DB dan dorong ke browser lewat SSE (realtime).
    Kembalikan dict pesan (dipakai event SSE; pemanggil lama mengabaikannya)."""
    ts = time.time()
    with DB_LOCK:
        cur = DB.execute("INSERT INTO messages(muse_id,direction,text,msg_id,ts,group_id,sender,meta) VALUES(?,?,?,?,?,?,?,?)",
                   (muse_id, direction, text, msg_id, ts, group_id, sender,
                    _meta_json(meta)))
        DB.commit()
        mid = cur.lastrowid
    msg = {"id": mid, "muse_id": muse_id, "direction": direction,
           "text": text, "ts": ts, "msg_id": msg_id, "ack_ts": None,
           "meta": meta, "group_id": group_id, "sender": sender}
    sse_broadcast({"type": "message", "message": msg})
    return msg

def mark_acked(muse_id, msg_id, ack_ts):
    """Tandai pesan terkirim (direction='out', msg_id cocok) sebagai diterima."""
    with DB_LOCK:
        cur = DB.execute("UPDATE messages SET ack_ts=? WHERE muse_id=? AND msg_id=? "
                   "AND direction='out' AND ack_ts IS NULL",
                   (ack_ts, muse_id, msg_id))
        DB.commit()
        changed = cur.rowcount
    if changed:
        sse_broadcast({"type": "ack", "muse_id": muse_id, "msg_id": msg_id,
                       "ack_ts": ack_ts})

# Batas halaman riwayat chat: load awal + tiap batch scroll ke atas.
LOG_PAGE_DEFAULT = 50
LOG_PAGE_MAX = 200

def _page_params(qs):
    """limit/before/after dari query string riwayat. limit default 50,
    dijepit 1..200; before/after = id pesan (int) atau None bila kosong."""
    try:
        limit = int((qs.get("limit") or [""])[0] or LOG_PAGE_DEFAULT)
    except ValueError:
        limit = LOG_PAGE_DEFAULT
    limit = max(1, min(LOG_PAGE_MAX, limit))

    def _int(name):
        try:
            v = (qs.get(name) or [""])[0]
            return int(v) if v else None
        except ValueError:
            return None
    return limit, _int("before"), _int("after")

def _history_rows(select, where, params, limit, before_id, after_id):
    """Satu halaman riwayat: pesan TERBARU dulu (ORDER BY id DESC),
    dibalik ke urutan tampil (menaik). before_id = muat yang lebih lama
    dari id itu; after_id = muat yang lebih baru dari id itu (dipakai
    polling pesan baru). Kembalikan (baris, has_more): has_more True bila
    masih ada pesan lebih lama di luar halaman ini (diuji dengan
    mengambil limit+1 baris). id dipakai sebagai kursor karena monoton
    dengan urutan sisip — tahan terhadap baris ack yang difilter."""
    q = "SELECT " + select + " FROM messages WHERE " + where
    args = list(params)
    if after_id is not None:
        q += " AND id>? ORDER BY id ASC LIMIT ?"
        args += [after_id, limit]
        with DB_LOCK:
            rows = DB.execute(q, args).fetchall()
        return rows, False
    if before_id is not None:
        q += " AND id<? ORDER BY id DESC LIMIT ?"
        args += [before_id, limit + 1]
    else:
        q += " ORDER BY id DESC LIMIT ?"
        args += [limit + 1]
    with DB_LOCK:
        rows = DB.execute(q, args).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()
    return rows, has_more

def get_history(muse_id, limit=LOG_PAGE_DEFAULT, before_id=None, after_id=None):
    rows, has_more = _history_rows(
        "id,direction,text,ts,msg_id,ack_ts,meta", "muse_id=?", (muse_id,),
        limit, before_id, after_id)
    # oldest_id = id baris tertua di halaman ini (sebelum filter ack),
    # supaya kursor 'before' selalu maju walau ada baris yang difilter.
    oldest_id = rows[0][0] if rows else None
    out = []
    for r in rows:
        if r[1] == "in" and is_ack_text(r[2]) is not None:
            continue  # lapis kedua: ack tak boleh jadi bubble, apa pun jalurnya
        out.append({"id": r[0], "direction": r[1], "text": r[2], "ts": r[3], "msg_id": r[4],
                    "ack_ts": r[5], "meta": _meta_parse(r[6])})
    return out, has_more, oldest_id

# ---------- grup multi-Muse (generic) ----------
def group_dir(gid):
    return os.path.join(GROUPS_DIR, gid)

def group_brief_path(gid):
    return os.path.join(group_dir(gid), "brief.json")

def group_files_dir(gid):
    # Workspace grup = ROOT grup (bukan lagi subfolder files/).
    # Panel menampilkan be/, runtime/, files/, brief.json, state.json.
    return group_dir(gid)

def group_state_path(gid):
    return os.path.join(group_dir(gid), "state.json")

def read_group_state(gid):
    """Baca state.json grup — SATU sumber kebenaran status yang sudah
    disepakati (items/keys/resolutions/files). Kembalikan dict dengan
    keempat kunci (default kosong bila file belum ada / rusak)."""
    p = group_state_path(gid)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {"items": {}, "keys": {}, "resolutions": [], "files": {}}
    except (OSError, ValueError):
        return {"items": {}, "keys": {}, "resolutions": [], "files": {}}
    for k, default in (("items", {}), ("keys", {}), ("resolutions", []), ("files", {})):
        if k not in d or not isinstance(d[k], type(default)):
            d[k] = default
    return d

def write_group_state(gid, state):
    """Tulis state.json grup secara atomik (tmp + replace)."""
    p = group_state_path(gid)
    os.makedirs(group_dir(gid), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return state

def group_brief(group):
    """Snapshot brief yang ikut di tiap payload pesan grup."""
    members = group["members"]
    return {"goal": group["goal"], "description": group["description"],
            "expected_result": group["expected_result"],
            "lead": group.get("lead") or (members[0] if members else None)}

def parse_mentions(text):
    """Parse @mention dari teks. Normalisasi: underscore -> hyphen,
    case-insensitive. Kembalikan (mentions, has_all): mentions = daftar
    muse id yang dikenal (MUSE_IDS), has_all True bila ada @all.
    Mention ke id yang tidak dikenal diabaikan di sini (penyaringan ke
    anggota grup dilakukan pemanggil)."""
    found = []
    for tok in re.findall(r"@([A-Za-z0-9_\-]+)", text or ""):
        norm = tok.lower().replace("_", "-")
        if norm == "all":
            return ["all"], True
        if norm in MUSE_IDS and norm not in found:
            found.append(norm)
    return found, False

def list_groups():
    with DB_LOCK:
        rows = DB.execute("SELECT id,name,members,goal,description,expected_result,created_at,held,held_by,held_at,lead "
                          "FROM groups ORDER BY created_at ASC").fetchall()
    return [{"id": r[0], "name": r[1], "members": json.loads(r[2]),
             "goal": r[3], "description": r[4], "expected_result": r[5],
             "created_at": r[6], "held": bool(r[7]), "held_by": r[8],
             "held_at": r[9], "lead": r[10] or (json.loads(r[2])[0] if json.loads(r[2]) else "")} for r in rows]

def get_group(gid):
    with DB_LOCK:
        r = DB.execute("SELECT id,name,members,goal,description,expected_result,created_at,held,held_by,held_at,lead "
                       "FROM groups WHERE id=?", (gid,)).fetchone()
    if not r:
        return None
    members = json.loads(r[2])
    return {"id": r[0], "name": r[1], "members": members,
            "goal": r[3], "description": r[4], "expected_result": r[5],
            "created_at": r[6], "held": bool(r[7]), "held_by": r[8],
            "held_at": r[9], "lead": r[10] or (members[0] if members else "")}

def set_group_lead(gid, lead):
    """Ganti lead grup (harus anggota grup). Kembalikan grup yang sudah
    diperbarui (atau None bila grup tidak ada / lead bukan anggota).
    brief.json di folder grup ikut diperbarui supaya kontrak bersama
    selalu membawa lead yang benar."""
    group = get_group(gid)
    if not group or lead not in group["members"]:
        return None
    with DB_LOCK:
        DB.execute("UPDATE groups SET lead=? WHERE id=?", (lead, gid))
        DB.commit()
    group = get_group(gid)
    try:
        with open(group_brief_path(gid), "w") as f:
            json.dump(group, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    sse_broadcast({"type": "group_lead", "group_id": gid, "lead": lead})
    return group

def ack_group_message(gid, msg_id, muse_id):
    """Tandai sebuah pesan grup sebagai sudah dibaca/setuju oleh satu Muse
    (no. 10). Idempotent (INSERT OR REPLACE). Kembalikan jumlah ack pesan
    itu, atau None bila grup tidak ada / muse bukan anggota."""
    group = get_group(gid)
    if not group or muse_id not in group["members"]:
        return None
    with DB_LOCK:
        DB.execute("INSERT OR REPLACE INTO group_acks(group_id,msg_id,muse_id,ts)"
                   " VALUES(?,?,?,?)", (gid, msg_id, muse_id, time.time()))
        DB.commit()
        n = DB.execute("SELECT COUNT(*) FROM group_acks"
                       " WHERE group_id=? AND msg_id=?", (gid, msg_id)).fetchone()[0]
    sse_broadcast({"type": "group_ack", "group_id": gid, "msg_id": msg_id,
                   "muse_id": muse_id, "count": n})
    return n

def get_group_acks(gid, msg_ids):
    """Baca ack per-anggota untuk sekumpulan msg_id: {msg_id: [muse_id...]}."""
    if not msg_ids:
        return {}
    out = {m: [] for m in msg_ids}
    with DB_LOCK:
        q = ",".join("?" * len(msg_ids))
        rows = DB.execute("SELECT msg_id, muse_id FROM group_acks"
                          " WHERE group_id=? AND msg_id IN (%s)"
                          " ORDER BY ts" % q, (gid, *msg_ids)).fetchall()
    for mid, muse_id in rows:
        if mid in out and muse_id not in out[mid]:
            out[mid].append(muse_id)
    return out

def set_group_hold(gid, held, by="panel"):
    """Ubah status hold grup di DB. Kembalikan grup yang sudah diperbarui
    (atau None bila grup tidak ada). held_at = waktu perubahan terakhir."""
    now = time.time()
    with DB_LOCK:
        cur = DB.execute("UPDATE groups SET held=?, held_by=?, held_at=? WHERE id=?",
                         (1 if held else 0, by or "", now, gid))
        DB.commit()
        if cur.rowcount == 0:
            return None
    group = get_group(gid)
    if group is not None:
        sse_broadcast({"type": "hold", "group_id": gid, "held": bool(held)})
    return group

def publish_hold_status(group):
    """Publish retained status hold grup ke MQTT (untuk client Muse).
    Dipanggil tiap kali status berubah dan untuk semua grup saat panel
    (re)connect — retained message terkirim ulang ke client yang baru
    subscribe, jadi state selalu pulih."""
    if mqtt_client and mqtt_connected:
        payload = {"held": bool(group.get("held")),
                   "by": group.get("held_by") or "panel",
                   "ts": group.get("held_at") or time.time()}
        mqtt_client.publish(f"{TOPIC_PREFIX}/group/{group['id']}/status",
                            json.dumps(payload, ensure_ascii=False),
                            qos=1, retain=True)

def create_group(name, members, goal, description, expected_result):
    gid = "grp-" + uuid.uuid4().hex[:8]
    now = time.time()
    lead = members[0] if members else ""
    with DB_LOCK:
        DB.execute("INSERT INTO groups(id,name,members,goal,description,expected_result,created_at,lead) "
                   "VALUES(?,?,?,?,?,?,?,?)",
                   (gid, name, json.dumps(members), goal, description, expected_result, now, lead))
        DB.commit()
    group = {"id": gid, "name": name, "members": members, "goal": goal,
             "description": description, "expected_result": expected_result,
             "created_at": now, "held": False, "held_by": "", "held_at": None,
             "lead": lead}
    os.makedirs(group_files_dir(gid), exist_ok=True)
    with open(group_brief_path(gid), "w") as f:
        json.dump(group, f, ensure_ascii=False, indent=2)
    return group

def delete_group(gid):
    with DB_LOCK:
        DB.execute("DELETE FROM messages WHERE group_id=?", (gid,))
        DB.execute("DELETE FROM poll_votes WHERE poll_id IN (SELECT id FROM polls WHERE group_id=?)", (gid,))
        DB.execute("DELETE FROM polls WHERE group_id=?", (gid,))
        DB.execute("DELETE FROM groups WHERE id=?", (gid,))
        DB.commit()
    import shutil
    shutil.rmtree(group_dir(gid), ignore_errors=True)

def get_group_history(gid, limit=LOG_PAGE_DEFAULT, before_id=None, after_id=None):
    rows, has_more = _history_rows(
        "id,direction,text,ts,msg_id,ack_ts,sender,meta", "group_id=?", (gid,),
        limit, before_id, after_id)
    oldest_id = rows[0][0] if rows else None
    return [{"id": r[0], "direction": r[1], "text": r[2], "ts": r[3], "msg_id": r[4],
             "ack_ts": r[5], "sender": r[6], "meta": _meta_parse(r[7])} for r in rows], has_more, oldest_id

def group_file_path(gid, rel):
    """Jalur file di dalam workspace grup; tolak traversal (../, absolut)."""
    base = os.path.realpath(group_files_dir(gid))
    target = os.path.realpath(os.path.join(base, rel))
    if target != base and not target.startswith(base + os.sep):
        return None
    return target

def list_group_files(gid):
    # Workspace = root grup. Lewati direktori dependensi/cache supaya
    # listing tidak tenggelam (vonis-rag/deps berisi puluhan ribu file).
    SKIP_DIRS = {"__pycache__", ".git", "node_modules", ".venv", "venv", "deps"}
    out = []
    root = group_files_dir(gid)
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            out.append({"path": os.path.relpath(full, root),
                        "size": os.path.getsize(full)})
    return out

# ---------- media (gambar/video/audio/dokumen) ----------
# Media TIDAK dikirim biner lewat MQTT: file di-upload dulu ke panel
# (HTTP, disimpan di MEDIA_DIR/<id>/), yang lewat MQTT hanya referensi
# (meta: kind, media_url, media_path, filename, size, mime). Batas 25 MB.
# "doc" = dokumen (pdf/doc/xls/ppt/txt) — dikirim sebagai kartu file,
# bukan preview inline. Audio ada di menu lampiran panel (accept audio/*)
# dan tetap bisa dikirim Muse via publish-reply.
def media_kind_for(filename, mime):
    """Kembalikan 'image'/'video'/'audio'/'doc' atau None bila tidak didukung."""
    ext = os.path.splitext(filename or "")[1].lower()
    for kind, exts in MEDIA_EXTS.items():
        if ext in exts:
            return kind
    mime = (mime or "").lower()
    for kind in ("image", "video", "audio"):
        if mime.startswith(kind + "/"):
            return kind
    if mime in ("application/pdf", "application/msword",
                "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
                "text/plain") or mime.startswith(
                    "application/vnd.openxmlformats-officedocument"):
        return "doc"
    return None

# Peta MIME cadangan: mimetypes di Cloud D tidak kenal .wav/.mp4 (dan
# curl -F mengirim application/octet-stream untuk keduanya), jadi
# ekstensi yang didukung selalu punya MIME yang benar.
MEDIA_MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".avi": "video/x-msvideo",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".m4a": "audio/mp4", ".flac": "audio/flac",
    ".opus": "audio/opus",
    ".pdf": "application/pdf", ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain", ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

def mime_for(filename, mime=""):
    """MIME dari ekstensi (diutamakan untuk jenis yang didukung) atau
    klaim pengirim bila spesifik; terakhir mimetypes / octet-stream."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in MEDIA_MIME:
        return MEDIA_MIME[ext]
    if mime and mime != "application/octet-stream":
        return mime
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"

def safe_media_name(name):
    name = os.path.basename(name or "file")
    name = "".join(c for c in name if c.isalnum() or c in "._- ")
    name = name.strip(" .") or "file"
    return name[:120]

def save_media_bytes(data, filename, mime):
    """Simpan byte upload ke MEDIA_DIR/<id>/<nama-aman>.
    Kembalikan (meta, None) bila sukses, (None, pesan_error) bila gagal."""
    kind = media_kind_for(filename, mime)
    if kind is None:
        return None, "jenis file tidak didukung (hanya gambar, video, audio, dokumen)"
    if len(data) > MEDIA_MAX_BYTES:
        return None, "file maksimal 25 MB"
    mid = uuid.uuid4().hex[:12]
    safe = safe_media_name(filename)
    d = os.path.join(MEDIA_DIR, mid)
    os.makedirs(d, exist_ok=True)
    target = os.path.join(d, safe)
    tmp = target + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, target)
    meta = {"kind": "media", "media_kind": kind, "media_id": mid,
            "filename": safe, "size": len(data),
            "mime": mime_for(safe, mime),
            "media_path": f"/media/{mid}/{safe}",
            "media_url": f"{MEDIA_BASE_URL}/media/{mid}/{safe}"}
    return meta, None

def media_file_path(mid, filename):
    """Jalur file media; tolak id/nama yang tidak valid (traversal)."""
    if not isinstance(mid, str) or len(mid) != 12 \
            or not all(c in "0123456789abcdef" for c in mid):
        return None
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        return None
    base = os.path.realpath(os.path.join(MEDIA_DIR, mid))
    target = os.path.realpath(os.path.join(base, filename))
    if target != base and not target.startswith(base + os.sep):
        return None
    return target

def valid_media_meta(meta):
    """Validasi meta media dari pengirim (UI/panel API): meta harus
    menunjuk file yang BENAR-BENAR ada di disk; kembalikan meta bersih
    (ukuran/mime dari file, bukan dari klaim pengirim) atau None."""
    if not isinstance(meta, dict) or meta.get("kind") != "media":
        return None
    mid = meta.get("media_id") or ""
    fn = meta.get("filename") or ""
    target = media_file_path(mid, fn)
    if not target or not os.path.isfile(target):
        return None
    kind = media_kind_for(fn, meta.get("mime") or "")
    if kind is None:
        return None
    return {"kind": "media", "media_kind": kind, "media_id": mid,
            "filename": fn, "size": os.path.getsize(target),
            "mime": mime_for(fn, meta.get("mime") or ""),
            "media_path": f"/media/{mid}/{fn}",
            "media_url": f"{MEDIA_BASE_URL}/media/{mid}/{fn}"}

# ---------- polling grup ----------
# Satu suara per voter, bisa diubah (suara terbaru menggantikan yang
# lama — PRIMARY KEY (poll_id, voter) + INSERT OR REPLACE). Voter bisa
# muse_id atau 'panel' (Wahyu). Polling hanya di grup, bukan 1:1.
def create_poll(gid, question, options, created_by="panel"):
    poll_id = "poll-" + uuid.uuid4().hex[:12]
    now = time.time()
    with DB_LOCK:
        DB.execute("INSERT INTO polls(id,group_id,question,options,created_by,created_at,closed) "
                   "VALUES(?,?,?,?,?,?,0)",
                   (poll_id, gid, question, json.dumps(options, ensure_ascii=False),
                    created_by, now))
        DB.commit()
    return {"id": poll_id, "group_id": gid, "question": question,
            "options": options, "created_by": created_by,
            "created_at": now, "closed": False}

def get_poll(poll_id):
    with DB_LOCK:
        r = DB.execute("SELECT id,group_id,question,options,created_by,created_at,closed "
                       "FROM polls WHERE id=?", (poll_id,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "group_id": r[1], "question": r[2],
            "options": json.loads(r[3]), "created_by": r[4],
            "created_at": r[5], "closed": bool(r[6])}

def get_polls(gid):
    with DB_LOCK:
        rows = DB.execute("SELECT id,question,options,created_by,created_at,closed "
                          "FROM polls WHERE group_id=? ORDER BY created_at ASC", (gid,)).fetchall()
        votes = DB.execute("SELECT poll_id,voter,option_index,ts FROM poll_votes "
                           "WHERE poll_id IN (SELECT id FROM polls WHERE group_id=?) "
                           "ORDER BY ts ASC", (gid,)).fetchall()
    out = []
    for r in rows:
        opts = json.loads(r[2])
        vs = [{"voter": v[1], "option_index": v[2], "ts": v[3]}
              for v in votes if v[0] == r[0]]
        counts = [0] * len(opts)
        for v in vs:
            if 0 <= v["option_index"] < len(counts):
                counts[v["option_index"]] += 1
        out.append({"id": r[0], "question": r[1], "options": opts,
                    "created_by": r[3], "created_at": r[4],
                    "closed": bool(r[5]), "votes": vs, "counts": counts,
                    "total": len(vs)})
    return out

def record_vote(poll_id, voter, option_index):
    """Rekam suara (gantikan suara lama voter yang sama). Kembalikan
    True bila terekam, False bila polling tidak ada/tutup/opsi tidak
    valid/voter bukan anggota grup."""
    if not isinstance(poll_id, str) or not poll_id.startswith("poll-"):
        return False
    if not isinstance(option_index, int) or isinstance(option_index, bool):
        return False
    if not isinstance(voter, str) or not voter:
        return False
    with DB_LOCK:
        row = DB.execute("SELECT group_id, options, closed FROM polls WHERE id=?",
                         (poll_id,)).fetchone()
        if not row:
            return False
        gid, options_json, closed = row
        if closed:
            return False
        try:
            options = json.loads(options_json)
        except ValueError:
            return False
        if not (0 <= option_index < len(options)):
            return False
        if voter != "panel":
            mrow = DB.execute("SELECT members FROM groups WHERE id=?", (gid,)).fetchone()
            if not mrow:
                return False
            try:
                members = json.loads(mrow[0])
            except ValueError:
                return False
            if voter not in members:
                return False
        DB.execute("INSERT OR REPLACE INTO poll_votes(poll_id, voter, option_index, ts) "
                   "VALUES(?,?,?,?)", (poll_id, voter, option_index, time.time()))
        DB.commit()
    sse_broadcast({"type": "poll", "group_id": gid, "poll_id": poll_id})
    return True

def close_poll(poll_id):
    """Tutup polling. Kembalikan (poll, was_open) atau (None, False)."""
    with DB_LOCK:
        row = DB.execute("SELECT group_id, question, closed FROM polls WHERE id=?",
                         (poll_id,)).fetchone()
        if not row:
            return None, False
        if row[2]:
            return {"id": poll_id, "group_id": row[0], "question": row[1],
                    "closed": True}, False
        DB.execute("UPDATE polls SET closed=1 WHERE id=?", (poll_id,))
        DB.commit()
    return {"id": poll_id, "group_id": row[0], "question": row[1],
            "closed": True}, True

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

def read_cred_txt():
    """Parse /root/wguard-mqtt-credentials.txt (format 'Label: nilai').
    Kembalikan list [{'label': ..., 'value': ...}] atau None bila file
    tidak bisa dibaca. TIDAK PERNAH log nilainya."""
    try:
        items = []
        with open(CRED_TXT_FILE) as f:
            for line in f:
                line = line.strip()
                if ": " not in line:
                    continue
                label, _, value = line.partition(": ")
                label, value = label.strip(), value.strip()
                if label and value:
                    items.append({"label": label, "value": value})
        return items
    except (FileNotFoundError, PermissionError, OSError):
        return None

def authed(handler):
    cookie = handler.headers.get("Cookie") or ""
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("wgm_session="):
            tok = part.split("=", 1)[1]
            if tok in sessions and sessions[tok] > time.time():
                return True
    return False

def mqtt_basic_authed(handler):
    """Auth alternatif untuk akses mesin (client Muse / publish-reply):
    HTTP Basic dengan kredensial MQTT yang sama (user + password dari
    mqtt-cred.json, yang panel sendiri pakai untuk broker). Dipakai
    endpoint media (/media/*, /api/upload) supaya Muse bisa download
    dan upload tanpa sesi login panel. Trust domain-nya sama (tunnel
    WGuard, panel + broker di Cloud D yang sama)."""
    auth = handler.headers.get("Authorization") or ""
    if not auth.startswith("Basic "):
        return False
    try:
        raw = base64.b64decode(auth[6:]).decode()
        user, _, pw = raw.partition(":")
    except (ValueError, binascii.Error):
        return False
    load_mqtt_cred()
    if not MQTT_USER:
        return False
    return hmac.compare_digest(user, MQTT_USER) and hmac.compare_digest(pw, MQTT_PASS)

def authed_or_mqtt(handler):
    return authed(handler) or mqtt_basic_authed(handler)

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
        refresh_muses()
        for m in MUSES:
            client.subscribe(f"{TOPIC_PREFIX}/{m['id']}/out", qos=1)
            client.subscribe(f"{TOPIC_PREFIX}/{m['id']}/status", qos=1)
        client.subscribe(f"{TOPIC_PREFIX}/broadcast/out", qos=1)
        client.subscribe(f"{TOPIC_PREFIX}/group/+/in", qos=1)
        # Publish ulang semua status hold (retained) supaya state
        # hold pulih di client yang baru subscribe.
        for group in list_groups():
            publish_hold_status(group)

def on_message(client, userdata, msg):
    try:
        refresh_muses()
        parts = msg.topic.split("/")
        payload = msg.payload.decode("utf-8", "replace")
        if len(parts) == 3 and parts[2] == "status":
            mid = parts[1]
            if mid in status:
                now = time.time()
                with status_lock:
                    status[mid]["last_will"] = payload
                    status[mid]["online"] = (payload == "online")
                    status[mid]["last_seen"] = now
                sse_broadcast({"type": "presence", "muse_id": mid,
                               "online": payload == "online", "last_seen": now})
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
                    meta = data.get("meta") if isinstance(data.get("meta"), dict) else None
                else:
                    text, msg_id, meta = payload, None, None
            except ValueError:
                text, msg_id, meta = payload, None, None
            if mid in MUSE_IDS:
                save_msg(mid, "in", text, msg_id, meta=meta)
                with status_lock:
                    status[mid]["last_seen"] = time.time()
            return
        if len(parts) == 4 and parts[1] == "group" and parts[3] == "in":
            # Pesan grup: panel -> anggota (sender "panel", SUDAH disimpan
            # saat kirim — jangan simpan 2x) atau anggota -> grup
            # (sender id Muse, simpan ke thread grup). Jenis pesan dilihat
            # dari meta.kind: text (biasa), media, poll, vote.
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
            meta = data.get("meta") if isinstance(data.get("meta"), dict) else None
            kind = (meta or {}).get("kind") or "text"
            with status_lock:
                if sender in status:
                    status[sender]["last_seen"] = time.time()
            if kind == "vote":
                # Suara polling: rekam saja, jangan jadi bubble chat.
                # record_vote menolak suara untuk polling yang sudah
                # ditutup / opsi tidak valid / voter bukan anggota.
                record_vote(meta.get("poll_id"), sender, meta.get("option_index"))
                return
            if kind == "poll":
                # Poll hanya dibuat panel; abaikan poll dari Muse.
                return
            if group.get("held"):
                # Backstop hold: grup di-hold -> pesan Muse TIDAK
                # direkam di thread (kecuali pengumuman hold/unhold
                # dari panel, yang tidak sampai ke cabang ini karena
                # sender == "panel" di atas). Ini juga menjaga client
                # lama yang belum mengenal hold.
                log(f"grup {gid} di-hold — pesan dari {sender} tidak direkam")
                return
            save_msg(f"group:{gid}", "in", data.get("text", payload),
                     data.get("msg_id"), group_id=gid, sender=sender, meta=meta)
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

def muse_refresh_thread():
    """Tiap 60 dtk: refresh daftar Muse; bila ada Muse baru, subscribe ke
    topik out/status-nya supaya pesannya langsung diterima tanpa restart
    panel. (Muse lama tidak di-unsubscribe — aman.)"""
    known = {m["id"] for m in MUSES}
    while True:
        time.sleep(60)
        try:
            refresh_muses()
            if mqtt_client and mqtt_connected:
                for m in MUSES:
                    if m["id"] not in known:
                        mqtt_client.subscribe(f"{TOPIC_PREFIX}/{m['id']}/out", qos=1)
                        mqtt_client.subscribe(f"{TOPIC_PREFIX}/{m['id']}/status", qos=1)
                        known.add(m["id"])
        except Exception:
            pass

def publish(muse_id, text, meta=None):
    msg_id = "panel-" + uuid.uuid4().hex[:12]
    payload = {"msg_id": msg_id, "from": "panel",
               "text": text, "ts": time.time()}
    if meta:
        payload["meta"] = meta
    if mqtt_client and mqtt_connected:
        mqtt_client.publish(f"{TOPIC_PREFIX}/{muse_id}/in",
                            json.dumps(payload, ensure_ascii=False), qos=1)
    save_msg(muse_id, "out", text, msg_id, meta=meta)
    return msg_id

def publish_group(group, text, meta=None):
    """Kirim pesan panel ke grup: publish ke topik grup (payload membawa
    member list + snapshot brief) dan simpan ke thread grup. Meta bisa
    membawa kind 'system' untuk pengumuman (hold/unhold, polling) —
    pengumuman tetap dikirim walau grup di-hold. Pesan biasa ke grup
    yang di-hold DITOLAK (raise ValueError) — penegakan di sini, bukan
    cuma di UI. @mention di-parse dari teks; field 'mentions' di
    payload + meta memberitahu client Muse siapa yang dituju."""
    meta = dict(meta or {})
    is_system = meta.get("kind") == "system"
    if group.get("held") and not is_system:
        raise ValueError("Grup sedang di-hold — pesan tidak dikirim")
    mentions, has_all = parse_mentions(text)
    if has_all:
        mentions = ["all"]
    else:
        # Saring ke anggota grup; mention ke bukan-anggota diabaikan.
        # Kalau sesudah disaring tidak ada mention valid, kirim normal
        # ke semua anggota (tanpa field mentions).
        mentions = [m for m in mentions if m in group["members"]]
    if mentions:
        meta["mentions"] = mentions
    msg_id = "panel-" + uuid.uuid4().hex[:12]
    payload = {"msg_id": msg_id, "group_id": group["id"],
               "group_name": group["name"], "sender": "panel",
               "from": "panel", "text": text,
               "members": group["members"],
               "brief": group_brief(group),
               "ts": time.time()}
    if mentions:
        payload["mentions"] = mentions
    if meta:
        payload["meta"] = meta
    if mqtt_client and mqtt_connected:
        mqtt_client.publish(f"{TOPIC_PREFIX}/group/{group['id']}/in",
                            json.dumps(payload, ensure_ascii=False), qos=1)
    save_msg(f"group:{group['id']}", "out", text, msg_id,
             group_id=group["id"], sender="panel", meta=meta)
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
#rtMode{display:inline-flex;align-items:center;gap:6px}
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
.setRow{display:flex;align-items:center;gap:10px;padding:12px 0;
border-bottom:1px solid #222;font-size:14px}
.setRow .setLabel{flex:1}
.setRow button{flex:none;padding:8px 14px;font-size:13px}
.setNote{font-size:13px;color:#999;line-height:1.6;margin:10px 0}
.keyHead{display:flex;align-items:center;gap:8px;margin:18px 0 4px;font-size:13px;
font-weight:700;color:#ccc;text-transform:uppercase;letter-spacing:1px}
.keyHead span{display:flex}
.keyRow{display:flex;align-items:center;gap:10px;padding:10px 0;
border-bottom:1px solid #222;font-size:14px}
.keyRow .keyLabel{flex:none;width:110px;color:#999}
.keyRow .keyVal{flex:1;font-family:monospace;word-break:break-all}
.keyRow button{flex:none;padding:6px 10px;font-size:12px}
.keyErr{color:#ff9c9c;font-size:13px;margin:8px 0}
#keyPwBox{gap:8px;margin:8px 0}
#keyPw{flex:1;min-width:0;padding:8px 10px;font-size:14px;background:#000;color:#eee;
border:1px solid #555;border-radius:6px}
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
/* Sembunyikan scrollbar di tampilan chat (grup & 1:1): scroll tetap jalan
   via wheel/touch/keyboard; tanpa indikator posisi. */
#log,#inp{scrollbar-width:none;-ms-overflow-style:none}
#log::-webkit-scrollbar,#inp::-webkit-scrollbar{display:none}
#newMsgBtn{display:none;align-self:center;align-items:center;gap:6px;margin:0 0 8px;
padding:6px 12px;font-size:13px;background:#222;color:#eee;border:1px solid #666;border-radius:999px}
#newMsgBtn.show{display:inline-flex}
#olderLoading{display:none;align-self:center;font-size:12px;color:#999;margin:0 0 8px}
#olderLoading.show{display:block}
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
.usermenu-list button.umItem{display:flex;align-items:center;gap:8px}
.usermenu-list button.umItem .mi{display:flex}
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
.ctTable{width:100%;border-collapse:collapse;font-size:13px;margin-top:10px}
.ctTable th,.ctTable td{padding:7px 6px;border-bottom:1px solid #2a2a2a;text-align:left;vertical-align:middle}
.ctTable th{color:#999;font-weight:600;font-size:12px}
.ctTable input{width:100%;min-width:140px}
.ctTable .on{color:#8fce8f}.ctTable .off{color:#777}
.ctTable thead th{position:sticky;top:0;background:#1c1c1c;z-index:1}
#contactsModal .box{max-height:90vh;display:flex;flex-direction:column}
#contactsBody{overflow-y:auto;min-height:0}
.ackline{font-size:11px;color:#888;margin-top:2px}
#attachBar{display:none;align-items:center;gap:8px;background:#222;border:1px solid #444;
border-radius:8px;padding:8px 10px;margin:0 0 8px;font-size:13px;color:#ccc}
#attachBar.show{display:flex}
#attachBar .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#attachBar .sz{color:#999;font-size:12px;flex:none}
#attachBar .err{color:#ff9c9c}
#attachBar button{background:none;border:0;color:#999;cursor:pointer;padding:4px;display:flex;flex:none}
#attachBar button:hover{color:#fff}
#attachBtn{flex:none;padding:10px;display:flex;align-items:center;justify-content:center}
#attachWrap{position:relative;flex:none;display:flex}
#attachMenu{display:none;position:absolute;left:0;bottom:calc(100% + 6px);
background:#1c1c1c;border:1px solid #444;border-radius:8px;min-width:150px;
overflow:hidden;z-index:30;box-shadow:0 8px 24px rgba(0,0,0,.5)}
#attachMenu.open{display:block}
#attachMenu .amItem{display:flex;align-items:center;gap:10px;width:100%;
text-align:left;background:none;border:0;color:#eee;font-size:14px;
padding:10px 14px;cursor:pointer;font-family:inherit}
#attachMenu .amItem:hover{background:#2a2a2a}
#attachMenu .amItem svg{flex:none}
.mediaWrap{margin:4px 0}
.mediaImg{max-width:100%;max-height:320px;border-radius:8px;display:block}
.mediaMeta{font-size:12px;color:#999;margin-top:4px}
.docCard{display:flex;align-items:center;gap:10px;background:#222;border:1px solid #444;
border-radius:8px;padding:10px 12px;margin:4px 0;max-width:92%;text-decoration:none;color:#eee}
.docCard:hover{background:#2a2a2a}
.docCard .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.docCard .sz{color:#999;font-size:12px;flex:none}
.pollCard{margin:8px 0;max-width:92%;padding:10px 12px;border-radius:8px;font-size:14px;
background:#222;border:1px solid #444}
.pollQ{font-weight:700}
.pollOpt{margin:10px 0}
.pollOptLabel{display:flex;justify-content:space-between;gap:8px}
.pollCount{color:#999;font-size:12px;flex:none}
.pollBar{height:6px;background:#111;border-radius:3px;margin-top:4px;overflow:hidden}
.pollFill{height:100%;background:#eee}
.pollVoters{color:#999;font-size:12px;margin-top:2px}
.pollVoteBtn{margin-top:6px;padding:6px 10px;font-size:13px}
.pollVoteBtn.voted{background:#444;color:#fff;border-color:#666}
.pollFoot{color:#999;font-size:12px;margin-top:8px}
.holdBadge{display:none;background:#eee;color:#111;font-size:11px;font-weight:700;
border-radius:4px;padding:2px 8px;margin-left:8px;vertical-align:middle}
.holdBadge.show{display:inline-block}
.holdNotice{display:none;background:#222;border:1px solid #666;border-radius:8px;
padding:10px 12px;margin:0 0 8px;font-size:13px;color:#eee;align-items:center;gap:8px}
.holdNotice.show{display:flex}
.holdNotice .txt{flex:1}
.holdNotice button{padding:6px 12px;font-size:13px;flex:none}
.mention{font-weight:700;background:#333;border-radius:4px;padding:0 5px;
border:1px solid #555;white-space:nowrap}
.sysmsg{text-align:center;color:#999;font-size:12px;margin:12px 0}
.sysmsg span{border:1px solid #444;border-radius:999px;padding:3px 12px}
#mentionBox{display:none;position:absolute;left:0;right:0;bottom:calc(100% + 4px);
background:#1c1c1c;border:1px solid #444;border-radius:8px;max-height:160px;
overflow-y:auto;z-index:25;box-shadow:0 8px 24px rgba(0,0,0,.5)}
#mentionBox.show{display:block}
#mentionBox .mItem{padding:9px 12px;cursor:pointer;font-size:14px}
#mentionBox .mItem:hover,#mentionBox .mItem.sel{background:#2a2a2a}
#mentionBox .mItem .sub{color:#999;font-size:12px;margin-left:6px}
#inputWrap{position:relative;flex:1;min-width:0}
#inputWrap textarea{width:100%;display:block}
#sendErr{display:none;color:#ff9c9c;font-size:13px;margin:0 0 8px}
#sendErr.show{display:block}
</style></head><body>
<header><span aria-hidden="true">__BOLT__</span><h1>WGuard-MQTT</h1>
<span class="sub">Panel pusat Muse &mdash; via tunnel WGuard, broker MQTT Cloud D</span>
<span style="margin-left:auto" id="rtMode" title="Mode update panel"><span class="dot off"></span><span>Polling</span></span><span id="mqtt">MQTT: ...</span>
<button class="ghost" onclick="openContactsModal()" aria-label="Kontak Muse" title="Kontak Muse" style="display:flex;align-items:center;gap:6px;padding:7px 10px"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M6 15c.6-1.5 1.7-2.2 3-2.2s2.4.7 3 2.2"/><line x1="15" y1="9" x2="18" y2="9"/><line x1="15" y1="13" x2="18" y2="13"/></svg><span>Kontak</span></button>
<div class="usermenu"><button id="userBtn" onclick="toggleUserMenu(event)" aria-label="Pengaturan akun" aria-haspopup="true"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5"/></svg></button>
<div class="usermenu-list" id="userMenu">
<button class="umItem" onclick="openSettingsModal()"><span class="mi"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg></span><span>Settings</span></button>
<button class="umItem" onclick="location.href='/logout'"><span class="mi"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg></span><span>Keluar</span></button>
</div></div></header>
<main>
<div class="shell">
<div id="overlay" onclick="closeDrawers()"></div>
<aside id="side"><div class="sideHead"><h3>Muse</h3><button id="sideClose" onclick="closeDrawer()" aria-label="Tutup daftar Muse"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div><div id="list"></div><h3>Grup</h3><div id="glist"></div><div style="padding:12px 14px"><button class="ghost" style="width:100%" onclick="openGroupModal()">+ Buat grup</button></div></aside>
<section class="chat" id="chat">
<div id="chatHead"><div class="headMain"><button id="musePicker" onclick="openDrawer()" title="Pilih Muse"><span id="chatTitle">Chat</span><span class="holdBadge" id="holdBadge">DI-HOLD</span><svg class="chev" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 9l6 6 6-6"/></svg></button><div class="st" id="chatStatus"></div></div><button id="filesToggle" class="ghost" onclick="toggleFilesPanel()" aria-label="Tampilkan atau sembunyikan Explorer" title="Tampilkan Explorer"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="15" y1="4" x2="15" y2="20"/></svg><span>Explorer</span></button></div>
<div id="chatBody">
<div id="chatMain">
<div id="olderLoading">Memuat pesan lama…</div>
<div id="log"></div>
<button id="newMsgBtn" onclick="jumpToBottom()"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12l7 7 7-7"/></svg><span>Pesan baru</span></button>
<div id="attachBar"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" style="flex:none"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg><span class="nm" id="attachName"></span><span class="sz" id="attachSize"></span><span class="err" id="attachErr"></span><button onclick="clearAttach()" aria-label="Hapus lampiran"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
<div class="holdNotice" id="holdNotice"><span class="txt">Grup sedang di-hold — tidak ada yang bisa chat.</span><button class="ghost" onclick="openHoldSettings()">Buka pengaturan</button></div>
<p id="sendErr"></p>
<div class="row"><div id="attachWrap"><button id="attachBtn" class="ghost" onclick="toggleAttachMenu(event)" aria-label="Lampirkan file" aria-haspopup="true" title="Lampirkan file (maks 25 MB)"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg></button><div id="attachMenu" role="menu"><button class="amItem" data-kind="image" onclick="attachMenuPick('image')"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg><span>Image</span></button><button class="amItem" data-kind="video" onclick="attachMenuPick('video')"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg><span>Video</span></button><button class="amItem" data-kind="audio" onclick="attachMenuPick('audio')"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg><span>Audio</span></button><button class="amItem" data-kind="doc" onclick="attachMenuPick('doc')"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg><span>Doc</span></button><button class="amItem" id="attachMenuPoll" data-kind="poll" onclick="attachMenuPick('poll')"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><line x1="12" y1="20" x2="12" y2="10"/><line x1="18" y1="20" x2="18" y2="4"/><line x1="6" y1="20" x2="6" y2="16"/></svg><span>Polling</span></button></div></div><input type="file" id="fileInput" accept="image/*,video/*,audio/*,.pdf,.doc,.docx,.txt,.xls,.xlsx,.ppt,.pptx" style="display:none"><div id="inputWrap"><div id="mentionBox"></div><textarea id="inp" rows="1" placeholder="Tulis pesan ke Muse ini..." autocomplete="off"></textarea></div>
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
<div class="expPage" id="expSettings"></div>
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
<div class="modal" id="pollModal"><div class="box" style="max-width:440px">
<h3>Buat polling</h3>
<p class="note">Polling hanya di grup ini. Satu suara per anggota, bisa diubah. Muses akan vote sekali.</p>
<label for="pollQ">Pertanyaan</label>
<input id="pollQ" placeholder="Pertanyaan polling">
<label>Opsi (minimal 2)</label>
<div id="pollOpts"></div>
<div style="margin-top:8px"><button class="ghost" onclick="addPollOpt()">+ Tambah opsi</button></div>
<p class="err" id="pollErr"></p>
<div class="actions"><button class="ghost" onclick="closePollModal()">Batal</button>
<button onclick="submitPoll()">Buat polling</button></div>
</div></div>
<div class="modal" id="settingsModal"><div class="box" style="max-width:520px">
<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
<h3>Settings</h3>
<button class="ghost" onclick="closeSettingsModal()" aria-label="Tutup" style="flex:none;padding:8px;display:flex"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
</div>
<div id="settingsKeyBody"></div>
<div class="keyHead"><span><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg></span><span>Ubah password</span></div>
<p class="setNote">Password ini hanya untuk login panel, bukan password MQTT.</p>
<div class="setRow"><span class="setLabel">Password panel</span><button class="ghost" onclick="openPwFromSettings()">Ubah password</button></div>
<div class="actions"><button class="ghost" onclick="closeSettingsModal()">Tutup</button></div>
</div></div>
<div class="modal" id="contactsModal"><div class="box" style="max-width:640px">
<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
<h3>Kontak Muse</h3>
<button class="ghost" onclick="closeContactsModal()" aria-label="Tutup" style="flex:none;padding:8px;display:flex"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
</div>
<p class="note">Nama, IP, terakhir terlihat dan handshake diambil otomatis dari daftar Muse. Kolom email Meta diisi sendiri (kosong = belum diisi) — email hanya tampil di panel ini, tidak disebar ke Muse lain.</p>
<div id="contactsBody"></div>
<p class="err" id="contactsErr"></p>
<div class="actions"><button class="ghost" onclick="closeContactsModal()">Tutup</button></div>
</div></div>
<script>
async function api(p,o){const r=await fetch(p,o);if(!r.ok)throw new Error(r.status);return r.json();}
// Pilihan chat bertahan saat refresh: hash URL diutamakan, lalu localStorage.
// Hash + localStorage selalu ditulis bersamaan setiap kali pilihan berubah.
function storedSel(){
  const h=(location.hash.match(/chat=(muse-[a-z]+|group:grp-[0-9a-f]{8})/)||[])[1];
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
// Epoch detik -> jam lokal browser (WIB di perangkat Wahyu), sama seperti
// jam pesan chat. 0/null = belum ada -> '-'. API /api/muses mengembalikan
// epoch (angka); pemformatan TIDAK dilakukan di server (UTC).
function fmtEpoch(ts){if(!ts)return '-';return new Date(ts*1000).toLocaleString('id-ID');}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
let expPage=null;        // halaman Explorer yang dibuka: details/files/members/settings
let keyCreds=null;      // null = Key terkunci; array = kredensial yang sudah dibuka
let keyPwOpen=false;    // kolom password Key sedang ditampilkan
let keyErr='';          // pesan error buka Key (generik, tanpa petunjuk)
let expFilesCache=null;  // daftar file terakhir dari API
let openFolders=new Set(); // path folder yang sedang dibuka di tree File
let fileModalGid=null, fileModalPath=null, fileModalEditing=false;
async function refresh(){
  const d=await api('/api/muses');
  document.getElementById('mqtt').textContent='MQTT: '+(d.mqtt?'tersambung':'PUTUS');
  const muses=d.muses.slice().sort((a,b)=>(b.online-a.online)||a.name.localeCompare(b.name));
  muses.forEach(m=>{MUSE_NAMES[m.id]=m.name;});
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
    st.textContent=(m.online?'Online':'Offline')+' • Terakhir terlihat: '+fmtEpoch(m.last_seen)+' • Handshake WG: '+fmtEpoch(m.handshake);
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
    document.getElementById('chatStatus').textContent=(cur.online?'Online':'Offline')+' • '+cur.ip+' • Terakhir terlihat: '+fmtEpoch(cur.last_seen);
    inpEl.placeholder='Tulis pesan ke Muse ini...';
    applyHoldUI();
  } else if(isGroup){
    const g=groups.find(x=>x.id===gsel);
    if(g){
      currentGroup=g;
      document.getElementById('chatTitle').textContent='Grup — '+g.name;
      document.getElementById('chatStatus').textContent='Anggota: '+g.members.join(', ')+' • Lead: '+(g.members[0]||'-');
      renderExplorerCurrent();
      applyHoldUI();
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
  updateAttachMenu();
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
document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeDrawer();closeFilesDrawer();closeUserMenu();closePwModal();closeGroupModal();closeFileModal();closePollModal();closeSettingsModal();closeAttachMenu();}});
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
document.addEventListener('click',e=>{
  const w=document.getElementById('attachWrap');
  if(w&&!e.target.closest('#attachWrap'))closeAttachMenu();
});
function openPwModal(){
  closeUserMenu();
  document.getElementById('pwErr').textContent='';
  ['pwCur','pwNew','pwConf'].forEach(id=>document.getElementById(id).value='');
  document.getElementById('pwModal').classList.add('open');
  document.getElementById('pwCur').focus();
}
function closePwModal(){document.getElementById('pwModal').classList.remove('open');}
function openSettingsModal(){
  closeUserMenu();
  renderSettingsKey();
  document.getElementById('settingsModal').classList.add('open');
}
function closeSettingsModal(){
  document.getElementById('settingsModal').classList.remove('open');
  // Tutup modal -> kunci lagi Key + bersihkan isi modal dari DOM.
  keyCreds=null;keyPwOpen=false;keyErr='';
  const b=document.getElementById('settingsKeyBody');if(b)b.innerHTML='';
}
// Buka modal ubah password dari dalam modal Settings: tutup Settings
// dulu (sekalian kunci lagi Key) baru buka modal password.
function openPwFromSettings(){
  closeSettingsModal();
  openPwModal();
}
// Kontak Muse (no. 1): daftar nama/IP/last seen/handshake/online + email
// Meta tertaut yang bisa diedit. Email kosong sampai Wahyu mengisinya.
async function openContactsModal(){
  document.getElementById('contactsModal').classList.add('open');
  const body=document.getElementById('contactsBody');
  const err=document.getElementById('contactsErr');
  err.textContent='';body.innerHTML='<p class="note">Memuat...</p>';
  try{
    const d=await api('/api/contacts');
    let h='<table class="ctTable"><thead><tr><th>Muse</th><th>IP</th><th>Terakhir terlihat</th><th>Handshake</th><th>Email Meta</th><th></th></tr></thead><tbody>';
    for(const c of (d.contacts||[])){
      const on=c.online?'<span class="on">Online</span>':'<span class="off">Offline</span>';
      h+='<tr><td><b>'+esc(c.name)+'</b><br>'+on+'</td><td>'+esc(c.ip)+'</td>'
        +'<td>'+(c.last_seen?fmtEpoch(c.last_seen):'-')+'</td>'
        +'<td>'+(c.handshake?fmtEpoch(c.handshake):'-')+'</td>'
        +'<td><input id="ct-'+esc(c.id)+'" value="'+esc(c.email||'')+'" placeholder="email belum diisi" inputmode="email"></td>'
        +'<td><button class="ghost" onclick="saveContactEmail(\\''+esc(c.id)+'\\')">Simpan</button></td></tr>';
    }
    body.innerHTML=h+'</tbody></table>';
  }catch(e){err.textContent='Gagal memuat kontak.';}
}
function closeContactsModal(){
  document.getElementById('contactsModal').classList.remove('open');
}
async function saveContactEmail(mid){
  const inp=document.getElementById('ct-'+mid);
  const err=document.getElementById('contactsErr');
  if(!inp)return;
  err.textContent='';
  try{
    await api('/api/contacts',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({muse_id:mid,email:inp.value.trim()})});
    err.textContent='Tersimpan.';
  }catch(e){err.textContent='Gagal menyimpan (periksa format email).';}
}
// Isi modal Settings: bagian Key (kredensial global) — terkunci secara
// default; kredensial TIDAK ada di DOM sebelum dibuka dengan password panel.
function renderSettingsKey(){
  const box=document.getElementById('settingsKeyBody');if(!box)return;box.innerHTML='';
  const kh=document.createElement('div');kh.className='keyHead';
  const kic=document.createElement('span');kic.innerHTML=SVG_KEY;kh.appendChild(kic);
  const kt=document.createElement('span');kt.textContent='Key';kh.appendChild(kt);
  box.appendChild(kh);
  const knote=document.createElement('p');knote.className='setNote';
  knote.textContent='Kredensial global — sama untuk semua grup.';
  box.appendChild(knote);
  if(!keyCreds){
    const row=document.createElement('div');row.className='setRow';
    const lab=document.createElement('span');lab.className='setLabel';
    lab.textContent='Kredensial';row.appendChild(lab);
    const btn=document.createElement('button');btn.id='keyUnlockBtn';btn.className='ghost';
    btn.textContent='Lihat kredensial';btn.onclick=()=>showKeyPw();
    row.appendChild(btn);box.appendChild(row);
    const pwBox=document.createElement('div');pwBox.id='keyPwBox';pwBox.style.display='none';
    box.appendChild(pwBox);
    if(keyPwOpen)buildKeyPwBox(pwBox);
    if(keyErr){
      const e=document.createElement('p');e.className='keyErr';e.textContent=keyErr;
      box.appendChild(e);
    }
  }else{
    keyCreds.forEach(c=>{
      const row=document.createElement('div');row.className='keyRow';
      const lab=document.createElement('span');lab.className='keyLabel';
      lab.textContent=c.label;row.appendChild(lab);
      const val=document.createElement('span');val.className='keyVal';
      val.textContent=c.value;row.appendChild(val);
      const cp=document.createElement('button');cp.className='ghost';cp.textContent='Salin';
      cp.onclick=()=>copyKeyVal(c.value,cp);row.appendChild(cp);
      box.appendChild(row);
    });
    const row=document.createElement('div');row.className='setRow';
    const lab=document.createElement('span');lab.className='setLabel';
    lab.textContent='';row.appendChild(lab);
    const btn=document.createElement('button');btn.id='keyLockBtn';btn.className='ghost';
    btn.textContent='Sembunyikan';
    btn.onclick=()=>{keyCreds=null;keyPwOpen=false;keyErr='';renderSettingsKey();};
    row.appendChild(btn);box.appendChild(row);
  }
}
document.getElementById('pwModal').addEventListener('click',e=>{if(e.target.id==='pwModal')closePwModal();});
document.getElementById('groupModal').addEventListener('click',e=>{if(e.target.id==='groupModal')closeGroupModal();});
document.getElementById('fileModal').addEventListener('click',e=>{if(e.target.id==='fileModal')closeFileModal();});
document.getElementById('pollModal').addEventListener('click',e=>{if(e.target.id==='pollModal')closePollModal();});
document.getElementById('settingsModal').addEventListener('click',e=>{if(e.target.id==='settingsModal')closeSettingsModal();});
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
const MUSE_NAMES={}; // diisi refresh() dari /api/muses — dinamis, bukan hardcode A-E.
const SVG_INFO='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><line x1="12" y1="11" x2="12" y2="16"/><circle cx="12" cy="8" r="0.5" fill="currentColor"/></svg>';
const SVG_FOLDER='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>';
const SVG_FILE='<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M13 2v7h7"/></svg>';
const SVG_CHEVRON='<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 6l6 6-6 6"/></svg>';
const SVG_USERS='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.5 3-5.5 6.5-5.5s6.5 2 6.5 5.5"/><circle cx="17" cy="9" r="2.5"/><path d="M16 14.6c2.8.3 5 2 5 4.4"/></svg>';
const SVG_GEAR='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>';
const SVG_KEY='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="8" cy="16" r="4"/><path d="M11.5 12.5L20 4"/><path d="M16 8l2.5 2.5"/><path d="M19 5l2 2"/></svg>';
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
// Menu (Details / File / Anggota / Settings) dirender JS supaya drill-down,
// tree, dan popup bisa diuji. Klik menu -> layar menu geser ke kiri,
// halaman muncul; tombol "Kembali" di kiri atas mengembalikan ke menu.
function renderExpMenu(){
  const box=document.getElementById('expMenu');box.innerHTML='';
  [['details','Details',SVG_INFO],['files','Workspace',SVG_FOLDER],['members','Anggota',SVG_USERS],['settings','Settings',SVG_GEAR]].forEach(([page,label,icon])=>{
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
  document.getElementById('expSettings').classList.toggle('on',page==='settings');
  if(page==='details')renderExpDetails();
  else if(page==='files')loadExpFiles();
  else if(page==='members')renderExpMembers();
  else if(page==='settings')renderExpSettings();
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
  else if(expPage==='settings')renderExpSettings();
}
function renderExpDetails(){
  const g=currentGroup;if(!g)return;
  const box=document.getElementById('expDetails');box.innerHTML='';
  const h=document.createElement('h4');h.textContent='Details';box.appendChild(h);
  [['Nama',g.name],['Tujuan',g.goal],['Deskripsi',g.description||'-'],
   ['Hasil yang diharapkan',g.expected_result||'-'],
   ['Lead',MUSE_NAMES[g.lead]||g.lead||'-'],
   ['Anggota',g.members.map(m=>MUSE_NAMES[m]||m).join(', ')],
   ['Status',g.held?'DI-HOLD — tidak ada yang bisa chat':'Aktif'],
   ['Dibuat',g.created_at?new Date(g.created_at*1000).toLocaleString('id-ID'):'-']
  ].forEach(([k,v])=>{
    const div=document.createElement('div');div.className='kv';
    const b=document.createElement('b');b.textContent=k+': ';
    div.appendChild(b);div.appendChild(document.createTextNode(v));
    box.appendChild(div);
  });
  // Status grup (state.json — satu sumber kebenaran). Diambil async.
  const sh=document.createElement('h4');sh.textContent='Status grup';box.appendChild(sh);
  const sbox=document.createElement('div');sbox.id='expState';
  sbox.textContent='Memuat status…';box.appendChild(sbox);
  loadExpState();
}
async function loadExpState(){
  const g=currentGroup;if(!g)return;
  const box=document.getElementById('expState');if(!box)return;
  let st=null;
  try{const d=await api('/api/groups/'+g.id+'/state');st=d.state||null;}catch(e){}
  box.innerHTML='';
  if(!st){box.textContent='Belum ada status yang dicatat.';return;}
  const items=st.items||{},keys=st.keys||{},res=st.resolutions||[],files=st.files||{};
  const hasItems=Object.keys(items).length,hasKeys=Object.keys(keys).length,
        hasRes=res.length,hasFiles=Object.keys(files).length;
  if(!hasItems&&!hasKeys&&!hasRes&&!hasFiles){box.textContent='Belum ada status yang dicatat.';return;}
  const kv=(k,v)=>{
    const div=document.createElement('div');div.className='kv';
    const b=document.createElement('b');b.textContent=k+': ';
    div.appendChild(b);div.appendChild(document.createTextNode(v));box.appendChild(div);
  };
  Object.keys(items).sort().forEach(k=>{
    const it=items[k]||{};
    kv(k,(it.value!==undefined?String(it.value):'-')+
      (it.ts?' • '+new Date(it.ts*1000).toLocaleString('id-ID'):'')+
      (it.by?' • '+(MUSE_NAMES[it.by]||it.by):''));
  });
  Object.keys(keys).sort().forEach(k=>{
    const kk=keys[k]||{};
    kv('Kunci '+k,(kk.status||'-')+
      (kk.holder?' • pemegang '+(MUSE_NAMES[kk.holder]||kk.holder):'')+
      (kk.ts?' • '+new Date(kk.ts*1000).toLocaleString('id-ID'):''));
  });
  res.forEach(r=>{
    kv('Resolusi: '+(r.item||'-'),(r.resolution||'-')+
      (r.by?' • '+(MUSE_NAMES[r.by]||r.by):'')+
      (r.ts?' • '+new Date(r.ts*1000).toLocaleString('id-ID'):''));
  });
  Object.keys(files).sort().forEach(k=>{
    const ff=files[k]||{};
    if(ff.status==='superseded')
      kv('File '+k,'digantikan'+(ff.superseded_by?' oleh '+ff.superseded_by:'')+
        (ff.ts?' • '+new Date(ff.ts*1000).toLocaleString('id-ID'):''));
  });
  if(st.updated_at)
    kv('Terakhir diperbarui',new Date(st.updated_at*1000).toLocaleString('id-ID')+
      (st.updated_by?' • '+(MUSE_NAMES[st.updated_by]||st.updated_by):''));
}
// Pengaturan grup — V1 hanya kontrol Hold. Satu-satunya toggle hold:
// tombol Hold di header grup sudah dihapus, notice hold hanya jalan
// pintas navigasi ke halaman ini (openHoldSettings).
function renderExpSettings(){
  const g=currentGroup;if(!g)return;
  const box=document.getElementById('expSettings');box.innerHTML='';
  const h=document.createElement('h4');h.textContent='Settings';box.appendChild(h);
  const row=document.createElement('div');row.className='setRow';
  const lab=document.createElement('span');lab.className='setLabel';lab.textContent='Hold grup';row.appendChild(lab);
  const btn=document.createElement('button');btn.id='holdToggle';btn.className='ghost';
  btn.textContent=g.held?'Buka hold':'Hold';
  btn.title=g.held?'Buka kembali chat grup ini':'Jeda chat grup ini (hold)';
  btn.onclick=()=>toggleHold();
  row.appendChild(btn);box.appendChild(row);
  const note=document.createElement('p');note.className='setNote';
  note.textContent='Saat di-hold, tidak ada yang bisa chat di grup ini sampai dibuka kembali.';
  box.appendChild(note);
  // Lead grup — hanya lead (atau Wahyu) yang boleh keluarkan putusan
  // yang mengikat; anggota lain usul/konfirmasi saja.
  const lrow=document.createElement('div');lrow.className='setRow';
  const llab=document.createElement('span');llab.className='setLabel';llab.textContent='Lead grup';lrow.appendChild(llab);
  const sel=document.createElement('select');sel.id='leadSelect';
  (g.members||[]).forEach(id=>{
    const o=document.createElement('option');o.value=id;
    o.textContent=MUSE_NAMES[id]||id;if(id===g.lead)o.selected=true;sel.appendChild(o);
  });
  lrow.appendChild(sel);
  const lbtn=document.createElement('button');lbtn.className='ghost';lbtn.textContent='Ganti lead';
  lbtn.onclick=async()=>{
    const d=await api('/api/groups/'+currentGroup.id+'/lead',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({lead:sel.value})});
    if(d&&d.group){currentGroup=d.group;applyHoldUI();renderExpSettings();renderExpMembers();renderExpDetails();}
  };
  lrow.appendChild(lbtn);box.appendChild(lrow);
  const lnote=document.createElement('p');lnote.className='setNote';
  lnote.textContent='Hanya lead (atau Wahyu) yang mengeluarkan putusan yang mengikat di grup ini.';
  box.appendChild(lnote);
}
function buildKeyPwBox(pwBox){
  pwBox.innerHTML='';pwBox.style.display='flex';
  const inp=document.createElement('input');inp.id='keyPw';inp.type='password';
  inp.placeholder='Password panel';inp.autocomplete='current-password';
  pwBox.appendChild(inp);
  const btn=document.createElement('button');btn.textContent='Buka';btn.className='ghost';
  btn.onclick=()=>unlockKey();pwBox.appendChild(btn);
  inp.onkeydown=(e)=>{if(e.key==='Enter')unlockKey();};
  return inp;
}
function showKeyPw(){
  keyPwOpen=true;
  const pwBox=document.getElementById('keyPwBox');if(!pwBox)return;
  const inp=buildKeyPwBox(pwBox);inp.focus();
}
async function unlockKey(){
  const inp=document.getElementById('keyPw');if(!inp)return;
  const pw=inp.value;inp.value='';
  try{
    const d=await api('/api/credentials',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({password:pw})});
    keyCreds=d.credentials||[];keyPwOpen=false;keyErr='';
  }catch(e){
    keyCreds=null;keyPwOpen=true;
    keyErr=(e&&e.message==='401')?'Password salah.':'Gagal membuka kredensial.';
  }
  renderSettingsKey();
}
function copyKeyVal(v,btn){
  const done=()=>{if(btn){btn.textContent='Disalin';
    setTimeout(()=>{btn.textContent='Salin';},1500);}};
  const nav=(typeof navigator!=='undefined')?navigator:null;
  if(nav&&nav.clipboard&&nav.clipboard.writeText){
    nav.clipboard.writeText(v).then(done).catch(()=>copyKeyFallback(v,done));
  }else copyKeyFallback(v,done);
}
function copyKeyFallback(v,done){
  try{
    const ta=document.createElement('textarea');ta.value=v;
    ta.style.cssText='position:fixed;opacity:0';
    document.body.appendChild(ta);ta.select();
    document.execCommand('copy');document.body.removeChild(ta);done();
  }catch(e){/* clipboard tidak tersedia */}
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
    if(id===g.lead){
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
// ---------- Pesan media (render) ----------
function mediaEl(meta){
  const wrap=document.createElement('div');wrap.className='mediaWrap';
  const url=meta.media_path||meta.media_url||'';
  const kind=meta.media_kind||'';
  if(kind==='image'){
    const a=document.createElement('a');a.href=url;a.target='_blank';a.rel='noopener';
    const img=document.createElement('img');img.className='mediaImg';img.src=url;img.alt=meta.filename||'gambar';
    a.appendChild(img);wrap.appendChild(a);
  } else if(kind==='video'){
    const v=document.createElement('video');v.className='mediaImg';v.controls=true;v.preload='metadata';v.src=url;wrap.appendChild(v);
  } else if(kind==='audio'){
    const a=document.createElement('audio');a.controls=true;a.preload='metadata';a.src=url;a.style.width='100%';wrap.appendChild(a);
  } else if(kind==='doc'){
    // Dokumen: kartu file (ikon + nama + ukuran), klik = unduh.
    // Kartu sudah memuat nama+ukuran, jadi tanpa caption terpisah.
    const a=document.createElement('a');a.className='docCard';a.href=url;
    a.download=meta.filename||'file';a.target='_blank';a.rel='noopener';
    const ic=document.createElement('span');ic.style.cssText='display:flex;flex:none';
    ic.innerHTML='<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>';
    a.appendChild(ic);
    const nm=document.createElement('span');nm.className='nm';nm.textContent=meta.filename||'dokumen';a.appendChild(nm);
    const sz=document.createElement('span');sz.className='sz';sz.textContent=fmtSize(meta.size||0);a.appendChild(sz);
    wrap.appendChild(a);
    return wrap;
  }
  const cap=document.createElement('div');cap.className='mediaMeta';
  cap.textContent=(meta.filename||'file')+' ('+fmtSize(meta.size||0)+')';
  wrap.appendChild(cap);
  return wrap;
}
// ---------- Polling grup (render kartu + vote + tutup) ----------
function pollCardEl(m,poll){
  const meta=m.meta||{};
  const card=document.createElement('div');card.className='pollCard';
  const opts=meta.options||(poll&&poll.options)||[];
  const counts=(poll&&poll.counts)||opts.map(()=>0);
  const votes=(poll&&poll.votes)||[];
  const closed=!!(poll&&poll.closed);
  const total=(poll&&poll.total)||0;
  const who=m.direction==='out'?'Kamu':(MUSE_NAMES[m.sender]||m.sender||'Muse');
  const h=document.createElement('div');h.className='pollQ';h.textContent=meta.question||(poll&&poll.question)||'Polling';card.appendChild(h);
  opts.forEach((opt,i)=>{
    const row=document.createElement('div');row.className='pollOpt';
    const label=document.createElement('div');label.className='pollOptLabel';
    const t=document.createElement('span');t.textContent=opt;label.appendChild(t);
    const c=document.createElement('span');c.className='pollCount';c.textContent=counts[i]+' suara';label.appendChild(c);
    row.appendChild(label);
    const bar=document.createElement('div');bar.className='pollBar';
    const fill=document.createElement('div');fill.className='pollFill';
    fill.style.width=(total?Math.round(counts[i]/total*100):0)+'%';
    bar.appendChild(fill);row.appendChild(bar);
    const voters=votes.filter(v=>v.option_index===i).map(v=>v.voter==='panel'?'Kamu':(MUSE_NAMES[v.voter]||v.voter));
    if(voters.length){
      const vs=document.createElement('div');vs.className='pollVoters';vs.textContent=voters.join(', ');row.appendChild(vs);
    }
    if(!closed){
      const myVote=votes.some(v=>v.voter==='panel'&&v.option_index===i);
      const vb=document.createElement('button');vb.className='ghost pollVoteBtn'+(myVote?' voted':'');
      vb.textContent=myVote?'Dipilih':'Pilih';
      vb.onclick=()=>votePoll(meta.poll_id,i);
      row.appendChild(vb);
    }
    card.appendChild(row);
  });
  const foot=document.createElement('div');foot.className='pollFoot';
  foot.textContent='Total '+total+' suara'+(closed?' • Ditutup':'')+' • '+who+' — '+new Date(m.ts*1000).toLocaleString('id-ID');
  card.appendChild(foot);
  if(!closed){
    const cb=document.createElement('button');cb.className='ghost';cb.textContent='Tutup polling';
    cb.style.cssText='margin-top:8px';
    cb.onclick=()=>closePoll(meta.poll_id);
    card.appendChild(cb);
  }
  return card;
}
async function votePoll(pollId,idx){
  if(!currentGroup)return;
  try{await api('/api/groups/'+currentGroup.id+'/polls/'+pollId+'/vote',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({option_index:idx})});}
  catch(e){}
  await refreshPollCards();
}
async function closePoll(pollId){
  if(!currentGroup)return;
  try{await api('/api/groups/'+currentGroup.id+'/polls/'+pollId+'/close',{method:'POST'});}
  catch(e){}
  await refreshPollCards();
}
// ---------- Modal buat polling ----------
function openPollModal(){
  if(!currentGroup)return;
  document.getElementById('pollErr').textContent='';
  document.getElementById('pollQ').value='';
  const box=document.getElementById('pollOpts');box.innerHTML='';
  addPollOpt();addPollOpt();
  document.getElementById('pollModal').classList.add('open');
  document.getElementById('pollQ').focus();
}
function closePollModal(){document.getElementById('pollModal').classList.remove('open');}
function addPollOpt(){
  const box=document.getElementById('pollOpts');
  if(box.childElementCount>=10)return;
  const row=document.createElement('div');row.style.cssText='display:flex;gap:8px;margin:6px 0';
  const inp=document.createElement('input');inp.placeholder='Opsi '+(box.childElementCount+1);
  row.appendChild(inp);
  const rm=document.createElement('button');rm.className='ghost';rm.textContent='Hapus';
  rm.style.cssText='flex:none;padding:8px 10px';
  rm.onclick=()=>{if(box.childElementCount>2)row.remove();};
  row.appendChild(rm);
  box.appendChild(row);
}
async function submitPoll(){
  const err=document.getElementById('pollErr');
  const q=document.getElementById('pollQ').value.trim();
  const opts=[...document.querySelectorAll('#pollOpts input')].map(i=>i.value.trim()).filter(Boolean);
  err.textContent='';
  if(!q){err.textContent='Pertanyaan wajib diisi.';return;}
  if(opts.length<2){err.textContent='Minimal 2 opsi.';return;}
  try{
    const r=await fetch('/api/groups/'+currentGroup.id+'/polls',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,options:opts})});
    const d=await r.json();
    if(!r.ok){err.textContent=d.error||'Gagal membuat polling.';return;}
    closePollModal();await loadLog(true);
  }catch(e){err.textContent='Tidak bisa terhubung ke panel.';}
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
// ---------- @mention + group hold ----------
// @mention: @all / @muse-x (underscore -> hyphen, case-insensitive).
// Hanya Muse yang disebut yang dibangunkan; pesan tetap tampil di thread.
// Hold: grup di-hold = tidak ada yang bisa chat sampai dibuka kembali.
function appendTextWithMentions(el,text){
  const re=/@([A-Za-z0-9_-]+)/g;let last=0,m;
  while((m=re.exec(text))){
    const norm=m[1].toLowerCase().replace(/_/g,'-');
    if(norm==='all'||MUSE_NAMES[norm]){
      if(m.index>last)el.appendChild(document.createTextNode(text.slice(last,m.index)));
      const chip=document.createElement('span');chip.className='mention';
      chip.textContent='@'+norm;el.appendChild(chip);last=m.index+m[0].length;
    }
  }
  if(last<text.length)el.appendChild(document.createTextNode(text.slice(last)));
}
function isGroupHeld(){return !!(currentGroup&&currentGroup.held);}
function applyHoldUI(){
  const isGroup=!!currentGroup;
  const held=isGroupHeld();
  document.getElementById('holdBadge').classList.toggle('show',isGroup&&held);
  document.getElementById('holdNotice').classList.toggle('show',isGroup&&held);
  if(expPage==='settings')renderExpSettings();
  const inpEl=document.getElementById('inp');
  inpEl.disabled=isGroup&&held;
  if(isGroup)inpEl.placeholder=held?'Grup sedang di-hold':'Tulis pesan ke grup ini...';
  if(!held)document.getElementById('sendErr').classList.remove('show');
}
// Notice hold -> buka Explorer di halaman Settings (satu-satunya kontrol hold).
function openHoldSettings(){
  setFilesOpen(true);
  expOpen('settings');
}
async function toggleHold(){
  if(!currentGroup)return;
  const act=currentGroup.held?'unhold':'hold';
  const d=await api('/api/groups/'+currentGroup.id+'/'+act,{method:'POST'});
  if(d&&d.group){currentGroup=d.group;applyHoldUI();await loadLog(true);}
}
// Saran @ saat mengetik di kotak pesan grup: @all + anggota grup.
// @ + 0 huruf langsung menampilkan semua; ketik huruf untuk menyaring.
let mentionSel=-1;
function mentionCandidates(){
  if(!currentGroup)return [];
  const v=inp.value;const at=v.lastIndexOf('@');
  if(at<0)return [];
  if(at>0&&v[at-1].trim())return [];
  const q=v.slice(at+1).toLowerCase().replace(/_/g,'-');
  const all=['all'].concat(currentGroup.members);
  return all.filter(id=>id.indexOf(q)===0);
}
function showMentionBox(){
  const box=document.getElementById('mentionBox');
  const cands=mentionCandidates();
  if(!cands.length){box.classList.remove('show');mentionSel=-1;return;}
  box.innerHTML='';
  cands.forEach((id,i)=>{
    const d=document.createElement('div');d.className='mItem'+(i===mentionSel?' sel':'');
    d.textContent='@'+id;
    const sub=document.createElement('span');sub.className='sub';
    sub.textContent=id==='all'?'semua anggota':(MUSE_NAMES[id]||id);
    d.appendChild(sub);
    d.onclick=()=>insertMention(id);
    box.appendChild(d);
  });
  box.classList.add('show');
}
function hideMentionBox(){document.getElementById('mentionBox').classList.remove('show');mentionSel=-1;}
function insertMention(id){
  const v=inp.value;const at=v.lastIndexOf('@');
  if(at<0)return;
  const rest=v.slice(at+1);
  const m=rest.match(/^([A-Za-z0-9_-]*)/);
  const tokEnd=at+1+(m?m[1].length:0);
  inp.value=v.slice(0,at)+'@'+id+' '+v.slice(tokEnd).trimStart();
  hideMentionBox();inp.focus();autoGrow();
}
// Satu pesan -> elemen DOM (dipakai loadLog dan append realtime SSE).
// Bentuk sama persis dengan render loadLog lama; elemen ditandai data-mid
// (id baris DB) supaya append SSE bisa dedup terhadap hasil loadLog.
function msgEl(m,isGroup,pollsById){
  const meta=m.meta||null;
  if(isGroup&&meta&&meta.kind==='poll'){
    const el=pollCardEl(m,(pollsById||{})[meta.poll_id]);
    if(m.id!=null)el.dataset.mid=m.id;
    if(m.msg_id)el.dataset.msgid=m.msg_id;
    // Catat kartu polling supaya vote/tutup bisa di-refresh in-place
    // tanpa render ulang log (lihat refreshPollCards).
    if(meta.poll_id)logPollCards[meta.poll_id]={m:m,el:el,sig:pollSig((pollsById||{})[meta.poll_id]||{})};
    return el;
  }
  if(isGroup&&meta&&meta.kind==='system'){
    const el=document.createElement('div');el.className='sysmsg';
    if(m.id!=null)el.dataset.mid=m.id;
    if(m.msg_id)el.dataset.msgid=m.msg_id;
    const s=document.createElement('span');s.textContent=m.text||'';
    el.appendChild(s);return el;
  }
  if(!isGroup){
    try{const p=JSON.parse(m.text);if(p&&p.ack==='received'&&p.msg_id)return null;}catch(e){}
  }
  const el=document.createElement('div');
  el.className='msg '+(m.direction==='out'?'out':'in');
  if(m.id!=null)el.dataset.mid=m.id;
  if(m.msg_id)el.dataset.msgid=m.msg_id;
  if(meta&&meta.kind==='media')el.appendChild(mediaEl(meta));
  if(m.text){
    if(isGroup)appendTextWithMentions(el,m.text);
    else el.appendChild(document.createTextNode(m.text));
  }
  const t=document.createElement('span');t.className='t';
  if(isGroup){
    const who=m.direction==='out'?'Kamu':(MUSE_NAMES[m.sender]||m.sender||'Muse');
    t.textContent=who+' — '+new Date(m.ts*1000).toLocaleString('id-ID');
  } else {
    t.textContent=(m.direction==='out'?'Kamu':'Muse')+' — '+new Date(m.ts*1000).toLocaleString('id-ID');
  }
  el.appendChild(t);
  if(!isGroup&&m.direction==='out'&&m.ack_ts){
    const a=document.createElement('span');a.className='t ack';
    a.textContent='Diterima • '+new Date(m.ack_ts*1000).toLocaleTimeString('id-ID',{hour:'2-digit',minute:'2-digit'});
    el.appendChild(a);
  }
  if(isGroup&&m.msg_id){
    // Ack per-anggota (no. 10): baris kecil "Dibaca: ..." di bawah pesan.
    const al=document.createElement('div');al.className='ackline';
    al.dataset.ackfor=m.msg_id;
    el.appendChild(al);
  }
  return el;
}
// ---------- Paging riwayat chat ----------
// Load awal hanya 50 pesan TERBARU; scroll ke atas memuat batch lama (50)
// dan prepend tanpa menggeser posisi baca. Polling/SSE hanya mengambil
// pesan baru (after=id terbaru) — tidak render ulang seluruh riwayat.
const LOG_PAGE=50;
let logOldestId=null,logNewestId=null,logHasMore=false,logLoadingMore=false;
let logPollCards={}; // poll_id -> {m, el, sig} (refresh kartu polling in-place)
function logIsGroup(){return sel&&sel.indexOf('group:')===0;}
async function fetchLogPage(q){
  const base=logIsGroup()?'/api/groups/'+sel.slice(6)+'/messages':'/api/chat/'+sel;
  return api(base+q);
}
async function fetchPollsById(){
  if(!logIsGroup())return {};
  let pollsById={};
  try{const pd=await api('/api/groups/'+sel.slice(6)+'/polls');(pd.polls||[]).forEach(p=>{pollsById[p.id]=p;});}catch(e){}
  return pollsById;
}
function renderLogMsgs(msgs,pollsById,prepend){
  const log=document.getElementById('log');
  const frag=document.createDocumentFragment();
  msgs.forEach(m=>{const el=msgEl(m,logIsGroup(),pollsById);if(el)frag.appendChild(el);});
  if(prepend&&log.firstChild)log.insertBefore(frag,log.firstChild);
  else log.appendChild(frag);
}
function trackLogIds(d){
  if(d.messages&&d.messages.length){
    const newest=d.messages[d.messages.length-1].id;
    if(newest!=null)logNewestId=(logNewestId==null?newest:Math.max(logNewestId,newest));
  }
  if(d.oldest_id!=null)logOldestId=d.oldest_id;
  logHasMore=!!d.has_more;
}
async function resetLog(){
  const log=document.getElementById('log');
  const pollsById=await fetchPollsById();
  const d=await fetchLogPage('?limit='+LOG_PAGE);
  log.innerHTML='';
  logPollCards={};
  logOldestId=null;logNewestId=null;logHasMore=false;
  renderLogMsgs(d.messages,pollsById,false);
  trackLogIds(d);
  loadAcksForVisible();
  showOlderLoading(false);
}
async function loadLog(force){
  if(!sel)return;
  const mySel=sel;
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
  // Muat pertama/ganti chat ATAU force (sesudah kirim/buat polling/
  // hold): muat ulang 50 pesan terbaru + scroll ke bawah.
  if(firstLoad||force){
    await resetLog();
    if(sel!==mySel)return; // ganti chat di tengah muat: abaikan hasil basi
    done();
    return;
  }
  // Refresh biasa (polling 3 detik / SSE / sesudah kirim): hanya pesan baru
  // sejak id terakhir — tanpa render ulang seluruh riwayat.
  const pollsById=await fetchPollsById();
  if(sel!==mySel)return;
  let d;
  try{d=await fetchLogPage('?limit='+LOG_PAGE+(logNewestId!=null?'&after='+logNewestId:''));}
  catch(e){return;}
  if(sel!==mySel)return;
  if(d.messages&&d.messages.length){
    renderLogMsgs(d.messages,pollsById,false);
    trackLogIds(d);
    loadAcksForVisible();
  }
  // Kartu polling bisa berubah tanpa pesan baru (vote/tutup): refresh in-place.
  await refreshPollCards(pollsById);
  done();
}
// Muat batch pesan yang lebih lama (scroll ke atas). Prepend di atas
// tanpa menggeser posisi baca: scrollTop dikoreksi selisih tinggi.
async function loadOlder(){
  if(!sel||logLoadingMore||!logHasMore||logOldestId==null)return;
  const mySel=sel;
  logLoadingMore=true;showOlderLoading(true);
  const log=document.getElementById('log');
  const prevH=log.scrollHeight,prevTop=log.scrollTop;
  try{
    const pollsById=await fetchPollsById();
    const d=await fetchLogPage('?limit='+LOG_PAGE+'&before='+logOldestId);
    if(sel!==mySel)return;
    if(d.messages&&d.messages.length)renderLogMsgs(d.messages,pollsById,true);
    trackLogIds(d);
    loadAcksForVisible();
    log.scrollTop=prevTop+(log.scrollHeight-prevH);
    logMsgCount=log.childElementCount;
  }catch(e){}
  logLoadingMore=false;showOlderLoading(false);
}
function showOlderLoading(on){const el=document.getElementById('olderLoading');if(el)el.classList.toggle('show',!!on);}
// Tanda tangan isi polling (untuk tahu kartu berubah atau tidak).
function pollSig(p){p=p||{};return [(p.closed?1:0),(p.total||0),(p.counts||[]).join(','),(p.votes||[]).length].join('|');}
// Refresh kartu polling yang sudah tampil (vote/tutup) tanpa render ulang log.
async function refreshPollCards(pollsById){
  if(!logIsGroup())return;
  if(!pollsById)pollsById=await fetchPollsById();
  for(const pid in logPollCards){
    const rec=logPollCards[pid];
    const poll=pollsById[pid];
    if(!poll)continue;
    if(rec.sig===pollSig(poll))continue; // tidak berubah: jangan ganti elemen
    const fresh=pollCardEl(rec.m,poll);
    if(rec.m.id!=null)fresh.dataset.mid=rec.m.id;
    if(rec.m.msg_id)fresh.dataset.msgid=rec.m.msg_id;
    rec.el.replaceWith(fresh);
    rec.el=fresh;rec.sig=pollSig(poll);
  }
}
// Ack per-anggota (no. 10): isi baris "Dibaca: ..." di bawah pesan grup
// yang terlihat. Dipanggil sesudah loadLog/loadOlder dan sesudah pesan
// baru masuk (SSE group_ack). Ack BUKAN pesan — tidak membangunkan worker.
async function loadAcksForVisible(){
  if(!logIsGroup())return;
  const ids=[...document.querySelectorAll('#log .msg[data-msgid]')].map(e=>e.dataset.msgid);
  if(!ids.length)return;
  let acks={};
  try{const d=await api('/api/groups/'+sel.slice(6)+'/acks?ids='+encodeURIComponent(ids.join(',')));acks=d.acks||{};}catch(e){return;}
  for(const mid of Object.keys(acks))updateAckLine(mid,acks[mid]);
}
function updateAckLine(mid,names){
  const el=document.querySelector('.ackline[data-ackfor="'+mid+'"]');
  if(!el)return;
  if(!names||!names.length){el.textContent='';return;}
  el.textContent='Dibaca: '+names.map(n=>MUSE_NAMES[n]||n).join(', ');
}
async function refreshAckLine(mid){
  if(!logIsGroup())return;
  try{const d=await api('/api/groups/'+sel.slice(6)+'/acks?ids='+encodeURIComponent(mid));updateAckLine(mid,(d.acks||{})[mid]||[]);}catch(e){}
}
// Tandai pesan 'out' sebagai diterima (label "Diterima • jam") tanpa render ulang.
function updateAckLabel(msgId,ackTs){
  if(!msgId)return;
  const log=document.getElementById('log');
  const el=log.querySelector('[data-msgid="'+msgId+'"]');
  if(!el)return;
  let a=el.querySelector('.ack');
  if(!a){
    a=document.createElement('span');a.className='t ack';
    el.appendChild(a);
  }
  a.textContent='Diterima • '+new Date(ackTs*1000).toLocaleTimeString('id-ID',{hour:'2-digit',minute:'2-digit'});
}
const inp=document.getElementById('inp');
const sendBtn=document.getElementById('sendBtn');
function autoGrow(){inp.style.height='auto';inp.style.height=Math.min(inp.scrollHeight,120)+'px';}
inp.addEventListener('input',()=>{autoGrow();showMentionBox();document.getElementById('sendErr').classList.remove('show');});
inp.addEventListener('keydown',e=>{
  const boxOpen=document.getElementById('mentionBox').classList.contains('show');
  if(boxOpen&&(e.key==='ArrowDown'||e.key==='ArrowUp')){
    e.preventDefault();
    const cands=mentionCandidates();
    if(cands.length){
      mentionSel=e.key==='ArrowDown'?(mentionSel+1)%cands.length:(mentionSel-1+cands.length)%cands.length;
      showMentionBox();
    }
    return;
  }
  if(boxOpen&&(e.key==='Enter'||e.key==='Tab')){
    const cands=mentionCandidates();
    if(cands.length&&mentionSel>=0){e.preventDefault();insertMention(cands[mentionSel]);return;}
    if(cands.length&&e.key==='Tab'){e.preventDefault();insertMention(cands[0]);return;}
  }
  if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send();}
});
document.addEventListener('click',e=>{
  if(!e.target.closest('#inputWrap'))hideMentionBox();
});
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
// ---------- Lampiran (menu: Image/Video/Audio/Doc/Polling, maks 25 MB) ----------
// Tombol penjepit membuka menu dulu (bukan langsung file picker); yang
// empat (image/video/audio/doc) membuka file picker dengan filter sesuai
// jenis, Polling membuka modal polling (hanya di grup). File di-upload
// dulu ke panel (/api/upload), lalu pesan dikirim dengan meta media; yang
// lewat MQTT hanya referensi (bukan biner).
const MEDIA_MAX_BYTES=25*1024*1024;
const ATTACH_ACCEPT={image:'image/*',video:'video/*',audio:'audio/*',doc:'.pdf,.doc,.docx,.txt,.xls,.xlsx,.ppt,.pptx'};
let pendingFile=null, pendingMedia=null;
const fileInput=document.getElementById('fileInput');
function fmtSize(n){if(n>=1048576)return (n/1048576).toFixed(1)+' MB';if(n>=1024)return (n/1024).toFixed(1)+' KB';return n+' B';}
function toggleAttachMenu(e){
  if(e)e.stopPropagation();
  const m=document.getElementById('attachMenu');
  if(m.classList.contains('open')){closeAttachMenu();return;}
  updateAttachMenu();
  m.classList.add('open');
}
function closeAttachMenu(){document.getElementById('attachMenu').classList.remove('open');}
function updateAttachMenu(){
  const isGroup=sel&&sel.indexOf('group:')===0;
  document.getElementById('attachMenuPoll').style.display=isGroup?'flex':'none';
}
function attachMenuPick(kind){
  closeAttachMenu();
  if(kind==='poll'){openPollModal();return;}
  fileInput.accept=ATTACH_ACCEPT[kind]||'';
  fileInput.click();
}
function showAttachBar(name,size,err){
  const bar=document.getElementById('attachBar');
  document.getElementById('attachName').textContent=name||'';
  document.getElementById('attachSize').textContent=size!=null?'('+fmtSize(size)+')':'';
  document.getElementById('attachErr').textContent=err||'';
  bar.classList.add('show');
}
function hideAttachBar(){document.getElementById('attachBar').classList.remove('show');}
fileInput.addEventListener('change',()=>{
  const f=fileInput.files[0];
  if(!f)return;
  if(f.size>MEDIA_MAX_BYTES){showAttachBar(f.name,f.size,'File maksimal 25 MB.');fileInput.value='';pendingFile=null;pendingMedia=null;return;}
  pendingFile=f;pendingMedia=null;
  showAttachBar(f.name,f.size,'');
});
function clearAttach(){pendingFile=null;pendingMedia=null;fileInput.value='';hideAttachBar();}
async function uploadPending(){
  if(pendingMedia)return pendingMedia;
  if(!pendingFile)return null;
  const fd=new FormData();fd.append('file',pendingFile);
  const r=await fetch('/api/upload',{method:'POST',body:fd});
  const d=await r.json();
  if(!r.ok)throw new Error((d&&d.error)||('HTTP '+r.status));
  pendingMedia=d.media;
  return pendingMedia;
}
async function send(){
  const v=inp.value.trim();
  if((!v&&!pendingFile&&!pendingMedia)||!sel)return;
  const isGroup=sel.indexOf('group:')===0;
  if(isGroup&&currentGroup&&currentGroup.held){
    const err=document.getElementById('sendErr');
    err.textContent='Grup sedang di-hold — pesan tidak dikirim.';
    err.classList.add('show');
    return;
  }
  let meta=null;
  if(pendingFile||pendingMedia){
    try{meta=await uploadPending();}
    catch(e){showAttachBar(pendingFile?pendingFile.name:'',pendingFile?pendingFile.size:null,'Gagal upload: '+(e.message||'tidak bisa terhubung ke panel.'));return;}
  }
  inp.value='';autoGrow();hideMentionBox();
  const body={text:v};
  if(meta)body.meta=meta;
  try{
    if(isGroup){
      await api('/api/groups/'+sel.slice(6)+'/messages',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    } else {
      await api('/api/chat/'+sel,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    }
  }catch(e){
    // Grup di-hold di antara refresh dan kirim (API 403): kembalikan
    // teks supaya tidak hilang, tampilkan alasannya.
    inp.value=v;autoGrow();
    const err=document.getElementById('sendErr');
    err.textContent=(e&&e.message==='403')?'Grup sedang di-hold — pesan tidak dikirim.':'Gagal mengirim ('+(e&&e.message||'tidak bisa terhubung ke panel')+').';
    err.classList.add('show');
    return;
  }
  clearAttach();
  await loadLog(true);
}
async function sendBroadcast(){
  const v=inp.value.trim();
  if(!v&&!pendingFile&&!pendingMedia)return;
  let meta=null;
  if(pendingFile||pendingMedia){
    try{meta=await uploadPending();}
    catch(e){showAttachBar(pendingFile?pendingFile.name:'',pendingFile?pendingFile.size:null,'Gagal upload: '+(e.message||'tidak bisa terhubung ke panel.'));return;}
  }
  inp.value='';autoGrow();setBcMode(false);
  const body={text:v};
  if(meta)body.meta=meta;
  await api('/api/broadcast',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  clearAttach();
  await loadLog(true);
}
document.getElementById('log').addEventListener('scroll',()=>{
  const log=document.getElementById('log');
  if(isNearBottom(log)){newBelow=false;showNewMsgBtn(false);}
  // Dekat atas: muat batch pesan yang lebih lama (paging, tanpa loncat).
  if(log.scrollTop<200)loadOlder();
});
renderExpMenu();
// ---------- Realtime SSE (panel -> browser) ----------
// Pesan baru didorong panel lewat EventSource begitu sampai di panel
// (tanpa nunggu polling 3 detik). Polling loadLog tetap ada sebagai
// fallback: saat stream hidup, interval loadLog 3 detik dijeda;
// saat stream putus, polling nyala lagi. refresh() status 5 detik
// tetap jalan di kedua mode.
let rtOn=false,rtEs=null,loadLogTimer=null,refreshTimer=null;
function setRtMode(on){
  rtOn=on;
  const el=document.getElementById('rtMode');
  if(el){
    const dot=el.querySelector('.dot');
    if(dot)dot.className='dot '+(on?'on':'off');
    const tx=el.querySelector('span:last-child');
    if(tx)tx.textContent=on?'Realtime':'Polling';
  }
  if(on){
    if(loadLogTimer){clearInterval(loadLogTimer);loadLogTimer=null;}
  } else if(!loadLogTimer){
    loadLogTimer=setInterval(loadLog,3000);
  }
}
function startStream(){
  if(typeof EventSource==='undefined')return;
  if(rtEs)return;
  const es=new EventSource('/api/stream');
  rtEs=es;
  es.onopen=()=>{
    const wasOff=!rtOn;
    setRtMode(true);
    // Reconnect (atau konek pertama): loadLog penuh sekali untuk
    // mengejar pesan yang terlewat saat stream putus.
    if(wasOff)loadLog();
  };
  es.onmessage=(ev)=>{
    let d=null;
    try{d=JSON.parse(ev.data);}catch(e){return;}
    if(!d||!d.type)return;
    if(d.type==='message')onStreamMsg(d.message);
    else if(d.type==='ack'){
      // Ack hanya mengubah label "Diterima" di pesan 'out' — update in-place.
      if(sel&&sel.indexOf('group:')!==0&&d.muse_id===sel)updateAckLabel(d.msg_id,d.ack_ts);
    }
    else if(d.type==='presence'||d.type==='hold')refresh();
    else if(d.type==='poll'){
      // Vote/tutup polling: kartu polling di-refresh in-place (tanpa pesan baru).
      if(sel&&sel.indexOf('group:')===0&&d.group_id===sel.slice(6))refreshPollCards();
    }
    else if(d.type==='group_ack'){
      // Ack per-anggota (no. 10): baris "Dibaca: ..." di-refresh in-place.
      if(sel&&sel.indexOf('group:')===0&&d.group_id===sel.slice(6))refreshAckLine(d.msg_id);
    }
  };
  es.onerror=()=>{
    // Stream putus: kembali ke polling (loadLog 3 detik nyala lagi).
    // EventSource reconnect otomatis; onopen nanti menyalakan lagi
    // mode realtime + loadLog penuh.
    setRtMode(false);
  };
}
// Tambah satu pesan SSE ke log (tanpa reload penuh). Dedup by id:
// pesan yang sudah ada (mis. dari loadLog sesudah kirim) tidak ditambah.
// Poll & pengumuman sistem juga di-append seperti pesan biasa (bukan
// render ulang penuh); kartu polling lalu di-refresh in-place, status
// hold di-refresh.
function onStreamMsg(m){
  if(!m||!sel)return;
  const isGroup=sel.indexOf('group:')===0;
  if(isGroup){if(m.group_id!==sel.slice(6))return;}
  else{if(m.muse_id!==sel)return;}
  const log=document.getElementById('log');
  if(m.id!=null&&log.querySelector('[data-mid="'+m.id+'"]'))return;
  const meta=m.meta||null;
  const wasNearBottom=isNearBottom(log);
  const prevTop=log.scrollTop;
  const el=msgEl(m,isGroup);
  if(!el)return;
  log.appendChild(el);
  logMsgCount=log.childElementCount;
  if(m.id!=null)logNewestId=(logNewestId==null?m.id:Math.max(logNewestId,m.id));
  if(wasNearBottom){log.scrollTop=log.scrollHeight;newBelow=false;}
  else{log.scrollTop=prevTop;newBelow=true;}
  showNewMsgBtn(newBelow);
  if(meta&&meta.kind==='poll')refreshPollCards();
  if(meta&&meta.kind==='system')refresh();
  if(isGroup&&m.msg_id)refreshAckLine(m.msg_id);
}
refresh();refreshTimer=setInterval(refresh,5000);loadLogTimer=setInterval(loadLog,3000);startStream();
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
    # HTTP/1.1 supaya koneksi SSE (/api/stream) bisa bertahan tanpa
    # Content-Length (stream ditutup saat client putus). Semua respons
    # biasa tetap mengirim Content-Length lewat _send.
    protocol_version = "HTTP/1.1"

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

    def _send_media(self, target):
        """Sajikan satu file media; dukung satu Range (bytes=) supaya
        video/audio bisa di-seek dari pemutar browser."""
        size = os.path.getsize(target)
        ctype = mime_for(target)
        start, end, status = 0, size - 1, 200
        range_hdr = self.headers.get("Range") or ""
        if range_hdr.startswith("bytes="):
            try:
                spec = range_hdr[6:].split(",", 1)[0].strip()
                a, _, b = spec.partition("-")
                start = int(a) if a else 0
                end = int(b) if b else size - 1
                end = min(end, size - 1)
                if start > end or start >= size:
                    raise ValueError
                status = 206
            except ValueError:
                start, end, status = 0, size - 1, 200
        with open(target, "rb") as f:
            f.seek(start)
            data = f.read(end - start + 1)
        extra = {"Accept-Ranges": "bytes"}
        if status == 206:
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        return self._send(status, data, ctype, extra)

    def _handle_upload(self, raw):
        """Terima multipart/form-data field 'file', simpan via
        save_media_bytes, kembalikan meta media."""
        import cgi
        ctype = self.headers.get("Content-Type") or ""
        if "multipart/form-data" not in ctype:
            return self._json({"error": "harus multipart/form-data"}, 400)
        try:
            fs = cgi.FieldStorage(fp=io.BytesIO(raw), headers=self.headers,
                                  environ={"REQUEST_METHOD": "POST",
                                           "CONTENT_TYPE": ctype,
                                           "CONTENT_LENGTH": str(len(raw))})
        except Exception:
            return self._json({"error": "multipart tidak valid"}, 400)
        if "file" not in fs:
            return self._json({"error": "field file wajib diisi"}, 400)
        item = fs["file"]
        if not getattr(item, "filename", None):
            return self._json({"error": "pilih file dulu"}, 400)
        try:
            data = item.file.read()
        except (OSError, ValueError):
            return self._json({"error": "tidak bisa membaca file"}, 400)
        meta, err = save_media_bytes(data, item.filename, item.type or "")
        if err:
            return self._json({"error": err}, 400)
        return self._json({"ok": True, "media": meta})

    def _handle_stream(self):
        """SSE realtime panel -> browser. Satu thread per client
        (ThreadingHTTPServer). Heartbeat komentar tiap 25 detik supaya
        koneksi tidak mati diam-diam. Client putus/lambat dibuang tanpa
        mengganggu client lain atau loop MQTT."""
        q = queue.Queue(maxsize=50)
        with sse_lock:
            sse_clients.append(q)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.write(b'data: {"type":"hello"}\n\n')
            self.wfile.flush()
            while True:
                try:
                    payload = q.get(timeout=25)
                except queue.Empty:
                    try:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        break
                    continue
                try:
                    self.wfile.write(("data: " + payload + "\n\n").encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    break
        finally:
            with sse_lock:
                try:
                    sse_clients.remove(q)
                except ValueError:
                    pass

    def do_GET(self):
        refresh_muses()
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
        if u.path.startswith("/media/"):
            # File media: butuh sesi panel ATAU Basic auth kredensial MQTT
            # (client Muse download tanpa sesi login).
            if not authed_or_mqtt(self):
                return self._json({"error": "unauthorized"}, 401)
            rest = u.path[len("/media/"):]
            parts = [unquote(p) for p in rest.split("/")]
            if len(parts) != 2:
                return self._json({"error": "not found"}, 404)
            target = media_file_path(parts[0], parts[1])
            if not target or not os.path.isfile(target):
                return self._json({"error": "file tidak ditemukan"}, 404)
            return self._send_media(target)
        if u.path == "/api/stream":
            # SSE realtime: butuh sesi login (401, bukan redirect — EventSource
            # tidak bisa login lewat redirect ke halaman HTML).
            if not authed(self):
                return self._json({"error": "unauthorized"}, 401)
            return self._handle_stream()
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
                            # Epoch detik (angka), BUKAN string jam: server di
                            # UTC, jadi pemformatan jam dilakukan browser
                            # (zona waktu lokal, sama seperti jam chat).
                            # 0 = tidak ada -> tampil '-'.
                            "last_seen": (s["last_seen"] if s["last_seen"] else 0),
                            "handshake": (h if h else 0)})
            return self._json({"mqtt": mqtt_connected, "muses": out})
        if u.path == "/api/contacts":
            # Kontak Muse (no. 1): status live dari /api/muses + email
            # Meta tertaut dari contacts.json (kosong sampai Wahyu isi).
            # Email HANYA tampil di panel (butuh sesi login) — tidak
            # pernah disebar via MQTT.
            hs = wg_handshakes()
            stored = read_contacts()
            out = []
            for m in MUSES:
                with status_lock:
                    s = dict(status[m["id"]])
                h = hs.get(m["ip"])
                ent = stored.get(m["id"]) or {}
                out.append({"id": m["id"], "name": m["name"], "ip": m["ip"],
                            "online": s["online"],
                            "last_seen": (s["last_seen"] if s["last_seen"] else 0),
                            "handshake": (h if h else 0),
                            "email": (ent.get("email") or "") if isinstance(ent, dict) else ""})
            return self._json({"contacts": out})
        if u.path.startswith("/api/chat/"):
            mid = unquote(u.path.split("/")[-1])
            if mid not in MUSE_IDS:
                return self._json({"error": "muse tidak dikenal"}, 404)
            limit, before_id, after_id = _page_params(parse_qs(u.query))
            msgs, has_more, oldest_id = get_history(mid, limit, before_id, after_id)
            return self._json({"messages": msgs, "has_more": has_more, "oldest_id": oldest_id})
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
                limit, before_id, after_id = _page_params(parse_qs(u.query))
                msgs, has_more, oldest_id = get_group_history(gid, limit, before_id, after_id)
                return self._json({"messages": msgs, "has_more": has_more, "oldest_id": oldest_id})
            if len(parts) == 2 and parts[1] == "brief":
                return self._json({"brief": group})
            if len(parts) == 2 and parts[1] == "state":
                return self._json({"state": read_group_state(gid)})
            if len(parts) == 2 and parts[1] == "files":
                return self._json({"files": list_group_files(gid)})
            if len(parts) == 2 and parts[1] == "polls":
                return self._json({"polls": get_polls(gid)})
            if len(parts) == 2 and parts[1] == "acks":
                # Ack per-anggota (no. 10): ?ids=msg1,msg2 -> {msg: [muse...]}.
                qs = parse_qs(u.query)
                ids = [i for i in (qs.get("ids", [""])[0].split(",")) if i]
                return self._json({"acks": get_group_acks(gid, ids)})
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
            # Bersihkan status hold retained di MQTT supaya client
            # tidak menyimpan state grup yang sudah tidak ada.
            if mqtt_client and mqtt_connected:
                mqtt_client.publish(f"{TOPIC_PREFIX}/group/{gid}/status",
                                    "", qos=1, retain=True)
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        refresh_muses()
        u = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if u.path == "/api/upload" and length > MEDIA_MAX_BYTES + 1024 * 1024:
            # Tolak sebelum membaca body supaya upload raksasa tidak
            # memenuhi memori panel.
            return self._json({"error": "file maksimal 25 MB"}, 413)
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
        if u.path == "/api/upload":
            if not authed_or_mqtt(self):
                return self._json({"error": "unauthorized"}, 401)
            return self._handle_upload(raw)
        # Ack per-anggota (no. 10): client Muse menandai otomatis dengan
        # MQTT Basic auth (tidak punya sesi panel). Diletakkan SEBELUM
        # gerbang sesi di bawah — endpoint ini memakai authed_or_mqtt
        # sendiri, seperti /api/upload.
        m_acks = re.fullmatch(r"/api/groups/(grp-[0-9a-f]{8})/acks", u.path)
        if m_acks:
            if not authed_or_mqtt(self):
                return self._json({"error": "unauthorized"}, 401)
            try:
                data = json.loads(raw.decode() or "{}")
            except ValueError:
                return self._json({"error": "JSON tidak valid"}, 400)
            gid = m_acks.group(1)
            group = get_group(gid)
            if not group:
                return self._json({"error": "group tidak ditemukan"}, 404)
            msg_id = (data.get("msg_id") or "").strip()
            muse_id = (data.get("muse_id") or "").strip()
            if not msg_id or muse_id not in (group.get("members") or []):
                return self._json({"error": "msg_id/muse_id tidak valid"}, 400)
            n = ack_group_message(gid, msg_id, muse_id)
            if n is None:
                return self._json({"error": "gagal mencatat ack"}, 400)
            return self._json({"ok": True, "count": n})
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
        if u.path == "/api/credentials":
            # Lihat kredensial (modal Settings di menu Account, bagian Key): butuh sesi
            # login (dicek di atas) + password panel sekali lagi. Throttle:
            # maks 5 percobaan gagal per 5 menit. Error generik, tanpa
            # petunjuk. Nilai kredensial tidak pernah di-log.
            now = time.time()
            cred_failures[:] = [t for t in cred_failures if now - t < 300]
            if len(cred_failures) >= 5:
                return self._json({"error": "Terlalu banyak percobaan. Coba lagi nanti."}, 429)
            pw = data.get("password") or ""
            if not isinstance(pw, str):
                pw = ""
            if not check_password(pw):
                cred_failures.append(time.time())
                return self._json({"error": "Password salah."}, 401)
            cred_failures.clear()
            items = read_cred_txt()
            if items is None:
                return self._json({"error": "Kredensial tidak tersedia."}, 500)
            return self._json({"credentials": items})
        if u.path == "/api/contacts":
            # Simpan email Meta tertaut satu Muse (no. 1). Email TIDAK
            # ditebak/diisi otomatis — Wahyu yang mengisi; kosong = hapus.
            mid = (data.get("muse_id") or "").strip()
            email = (data.get("email") or "").strip()
            if mid not in MUSE_IDS:
                return self._json({"error": "muse tidak dikenal"}, 400)
            if not valid_email(email):
                return self._json({"error": "format email tidak valid"}, 400)
            stored = read_contacts()
            if email:
                stored[mid] = {"email": email}
            else:
                stored.pop(mid, None)
            write_contacts(stored)
            return self._json({"ok": True, "muse_id": mid, "email": email})
        if u.path.startswith("/api/chat/"):
            mid = unquote(u.path.split("/")[-1])
            text = (data.get("text") or "").strip()
            meta = valid_media_meta(data.get("meta")) if data.get("meta") else None
            if mid not in MUSE_IDS or (not text and not meta):
                return self._json({"error": "muse/text tidak valid"}, 400)
            if data.get("meta") and not meta:
                return self._json({"error": "media tidak valid"}, 400)
            return self._json({"msg_id": publish(mid, text, meta)})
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
                meta = valid_media_meta(data.get("meta")) if data.get("meta") else None
                if not text and not meta:
                    return self._json({"error": "text kosong"}, 400)
                if data.get("meta") and not meta:
                    return self._json({"error": "media tidak valid"}, 400)
                try:
                    return self._json({"msg_id": publish_group(group, text, meta)})
                except ValueError as e:
                    return self._json({"error": str(e)}, 403)
            if len(parts) == 2 and parts[1] == "hold":
                group = set_group_hold(gid, True, by="panel")
                publish_hold_status(group)
                publish_group(group, "Grup di-hold", meta={"kind": "system"})
                return self._json({"ok": True, "group": group})
            if len(parts) == 2 and parts[1] == "lead":
                new_lead = (data.get("lead") or "").strip()
                if not new_lead or new_lead not in (group.get("members") or []):
                    return self._json({"error": "lead harus salah satu anggota grup"}, 400)
                group = set_group_lead(gid, new_lead)
                if not group:
                    return self._json({"error": "gagal mengganti lead"}, 400)
                return self._json({"ok": True, "group": group})
            if len(parts) == 2 and parts[1] == "state":
                # Wahyu (panel) memperbarui state grup: gabungkan bagian
                # yang dikirim (items/keys/files digabung per kunci,
                # resolutions diganti utuh bila dikirim). Lead (Muse)
                # memperbarui state.json langsung via SSH — bukan lewat
                # endpoint ini (Muse tidak punya password panel).
                if not isinstance(data, dict):
                    return self._json({"error": "state harus objek JSON"}, 400)
                st = read_group_state(gid)
                for k in ("items", "keys", "files"):
                    v = data.get(k)
                    if isinstance(v, dict):
                        st[k].update(v)
                if isinstance(data.get("resolutions"), list):
                    st["resolutions"] = data["resolutions"]
                st["group_id"] = gid
                st["updated_at"] = time.time()
                st["updated_by"] = "panel"
                write_group_state(gid, st)
                sse_broadcast({"type": "group_state", "group_id": gid})
                return self._json({"ok": True, "state": st})
            if len(parts) == 2 and parts[1] == "unhold":
                group = set_group_hold(gid, False, by="panel")
                publish_hold_status(group)
                publish_group(group, "Grup dibuka kembali", meta={"kind": "system"})
                return self._json({"ok": True, "group": group})
            if len(parts) == 2 and parts[1] == "polls":
                question = (data.get("question") or "").strip()
                options = [(o or "").strip() for o in (data.get("options") or [])]
                options = [o for o in options if o]
                if not question or len(options) < 2 or len(options) > 10:
                    return self._json({"error": "pertanyaan + minimal 2 opsi (maks 10) wajib diisi"}, 400)
                if group.get("held"):
                    return self._json({"error": "Grup sedang di-hold — polling tidak dibuat"}, 403)
                poll = create_poll(gid, question, options, created_by="panel")
                publish_group(group, question, meta={"kind": "poll", "poll_id": poll["id"],
                                                     "question": question, "options": options})
                return self._json({"poll": poll})
            if len(parts) == 4 and parts[1] == "polls" and parts[3] == "vote":
                poll = get_poll(parts[2])
                if not poll or poll["group_id"] != gid:
                    return self._json({"error": "polling tidak ditemukan"}, 404)
                if not record_vote(poll["id"], "panel", data.get("option_index")):
                    return self._json({"error": "suara tidak valid atau polling sudah ditutup"}, 400)
                return self._json({"ok": True})
            if len(parts) == 4 and parts[1] == "polls" and parts[3] == "close":
                poll = get_poll(parts[2])
                if not poll or poll["group_id"] != gid:
                    return self._json({"error": "polling tidak ditemukan"}, 404)
                poll, was_open = close_poll(poll["id"])
                if was_open:
                    publish_group(group, "Polling ditutup: " + poll["question"],
                                  meta={"kind": "system"})
                return self._json({"ok": True, "poll": poll})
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
            meta = valid_media_meta(data.get("meta")) if data.get("meta") else None
            if not text and not meta:
                return self._json({"error": "text kosong"}, 400)
            if data.get("meta") and not meta:
                return self._json({"error": "media tidak valid"}, 400)
            ids = [publish(m["id"], text, meta) for m in MUSES]
            if mqtt_client and mqtt_connected:
                payload = {"text": text, "ts": time.time()}
                if meta:
                    payload["meta"] = meta
                mqtt_client.publish(f"{TOPIC_PREFIX}/broadcast/in",
                                    json.dumps(payload, ensure_ascii=False), qos=1)
            return self._json({"msg_ids": ids})
        return self._json({"error": "not found"}, 404)

def serve(host):
    srv = ThreadingHTTPServer((host, HTTP_PORT), Handler)
    print(f"WGuard-MQTT panel listen {host}:{HTTP_PORT}", flush=True)
    srv.serve_forever()

if __name__ == "__main__":
    threading.Thread(target=mqtt_thread, daemon=True).start()
    threading.Thread(target=muse_refresh_thread, daemon=True).start()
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
