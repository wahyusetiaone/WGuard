#!/usr/bin/env python3
"""WGuard-MQTT — hook ringan: cek inbox, bangunin Muse HANYA bila ada surat baru.

Dipanggil tiap ~15 detik (cron ringan / loop supervise / hook Muse).
JANGAN bangunin Muse kalau inbox kosong — itu boros dan bikin Muse
bangun terus tanpa kerjaan.

Cara kerja:
- Scan INBOX_DIR untuk *.json yang belum punya pasangan *.done.
- Bila ada yang baru: tulis trigger file `TRIGGER` (isi: daftar msg-id +
  waktu), print `wake` + daftar pesan ke stdout, exit 0.
  Pemanggil (cron Muse / supervise / Muse sendiri yang membaca trigger)
  lalu memproses pesan-pesan itu dan menandai *.done.
- Bila tidak ada yang baru: print `silent`, exit 0 (Muse tetap tidur).

CATATAN JUJUR (baca README juga):
- Hook ini POLLING ringan, bukan live stream. Jeda cek ~15 dtk adalah
  harga agar Muse tidak dibangunkan sia-sia.
- Pesan panel -> inbox VM: <1 dtk via MQTT. Inbox -> Muse bangun:
  sampai ~15 dtk (interval hook) + waktu kerja Muse sendiri menjawab.
  Target total panel->inbox 5-15 dtk; jawaban Muse TIDAK dijamin instan,
  tergantung tugasnya.

Penggunaan:
  python3 hook-check-inbox.py [--dir ~/workspace/wguard-mqtt/inbox]
  # keluaran: "silent" (tidak ada pesan baru) atau "wake <msg-id> ..."
"""
import argparse
import json
import os
import sys
import time

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/workspace/wguard-mqtt/inbox"))
    ap.add_argument("--trigger", default=os.path.expanduser("~/workspace/wguard-mqtt/TRIGGER"))
    args = ap.parse_args()

    inbox = args.dir
    os.makedirs(inbox, exist_ok=True)
    new = []
    for name in sorted(os.listdir(inbox)):
        if not name.endswith(".json"):
            continue
        base = name[:-5]
        if os.path.exists(os.path.join(inbox, base + ".done")):
            continue
        if name.endswith(".tmp"):
            continue
        try:
            with open(os.path.join(inbox, name)) as f:
                data = json.load(f)
        except (ValueError, OSError):
            continue
        new.append({"msg_id": data.get("msg_id", base),
                    "text": (data.get("text") or "")[:200],
                    "from": data.get("from", "panel"),
                    "ts": data.get("ts")})
    if not new:
        print("silent")
        return 0
    trigger = {"at": time.time(), "count": len(new), "messages": new}
    tmp = args.trigger + ".tmp"
    with open(tmp, "w") as f:
        json.dump(trigger, f, ensure_ascii=False)
    os.replace(tmp, args.trigger)
    print("wake " + " ".join(m["msg_id"] for m in new))
    return 0

if __name__ == "__main__":
    sys.exit(main())
