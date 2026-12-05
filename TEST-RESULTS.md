# TEST-RESULTS — 10 perbaikan grup multi-Muse (5 Des 2026, perintah Wahyu 15:00 WIB "semua aja")

Repo `~/workspace/wg-panel/wguard-push-v120/` (HEAD `4a8a627` saat mulai; perubahan di
working tree, BELUM di-commit/push — parent yang commit+push).
Panel live Cloud D SUDAH di-deploy (backup `/root/wguard-mqtt-backup-20261205-10item`,
md5 live `f50f48ec118e52e0220a9c01c25a5c2b` = repo). Client Muse A + hook prompt live
SUDAH diperbarui (client restart 08:19 WIB, hook prompt via hooks.update).

**PENTING — Muse lain harus re-run `install.sh` modul** untuk mendapat perilaku baru
(prompt hook, hook script tag, client ack_watcher, publish-reply F–J). muse-d/e masih
modul lama. Wahyu yang memberi tahu mereka sendiri ("Aku sendiri saja", 2 Des 22:45).
JANGAN kirim perintah update ke Muse lain.

Grup `grp-48d7f068` (Aplikasi Agen AI) dan `grp-2c6bbe7c` (Puspa) TETAP DI-HOLD selama
pengerjaan (held=1, diverifikasi sesudah selesai). Grup tes E2E `grp-e2e10abc` sudah
dihapus sesudah selesai (DB + folder + inbox).

## Ringkasan per nomor

### 2. Flag LEAD per grup — SELESAI
- **Panel** (`modules/mqtt/panel/panel-mqtt.py`):
  - Kolom `lead TEXT` di tabel `groups` (CREATE TABLE + migrasi ALTER + backfill
    lead = anggota pertama untuk grup lama — diverifikasi: grup lama
    `["muse-d","muse-a","muse-e"]` -> lead `muse-d`).
  - `list_groups`/`get_group` membawa `lead`; `set_group_lead()` (validasi anggota,
    update DB + `brief.json`, SSE `group_lead`); `create_group` set lead = anggota
    pertama; `group_brief` pakai lead eksplisit.
  - API `POST /api/groups/<gid>/lead` (400 bila lead bukan anggota).
  - UI: badge `LEAD` di daftar anggota grup + nama lead di Details + baris "Lead
    grup" di Explorer > Settings (select anggota + tombol "Ganti lead").
- **Prompt hook** (`hook-jawab-inbox.md`, protokol a): lead = field eksplisit di
  brief (default anggota pertama); HANYA lead/Wahyu yang boleh keluarkan putusan;
  non-lead ditegaskan "kamu BUKAN lead — jangan keluarkan putusan".
- **Tes:** JS `test-lead-contacts-state-acks.js` 30/30 (badge, Details, select,
  POST lead); HTTP `test-lead-contacts-state-acks-http.py` 52/52 (lead default,
  ganti lead, 400 bukan anggota). Regresi JS+HTTP semua lolos (lihat bawah).

### 3. Memory worker — SELESAI
- **Prompt hook** (langkah 0a): worker baca `~/wguard-mqtt/worker-state.json`
  (`confirmed`/`replied_to`/`done_tasks`/`last_summary`) sebelum membalas; kalau
  putusan/status sudah dikonfirmasi -> DIAM (tandai .done saja); kalau ringkasan
  baru sama dengan `last_summary` -> jangan kirim; sesudah bertindak, perbarui
  file atomik; reset dengan `rm ~/wguard-mqtt/worker-state.json`.
- **Tes live E2E (5 Des 08:23–08:30 WIB, grup tes `grp-e2e10abc`):**
  - Pesan putusan Tier 3 ber-tag `@muse-a` (`e2e-tag2`) -> worker membalas sekali,
    `worker-state.json` tercatat `confirmed.putusan-tier3 =
    "Meta-Llama-3.1-405B-Instruct"`, `replied_to = ["e2e-tag2"]`.
  - Pesan DUPLIKAT putusan yang sama (`e2e-tag3`, 08:28:24) -> worker menandai
    `.done` dan DIAM: `replied_to` TETAP `["e2e-tag2"]`, `confirmed` tidak berubah.
    **Badai "Klop" terputus oleh memory — terverifikasi live.**

### 4. State grup bersama (state.json) — SELESAI
- **Panel:** helper `group_state_path`/`read_group_state`/`write_group_state`
  (atomik tmp+replace) di `/var/www/wguard-mqtt/groups/<id>/state.json`, skema
  `{"group_id","updated_at","updated_by","items":{k:{value,ts,by,note}},
  "keys":{nama:{holder,status,ts,note}},"resolutions":[{item,resolution,by,ts,evidence}],
  "files":{nama:{status:"current"|"superseded",superseded_by,ts,by}}}`.
  API `GET /api/groups/<gid>/state` + `POST /api/groups/<gid>/state` (gabung
  items/keys/files per kunci, ganti resolutions bila dikirim, SSE `group_state`).
  UI: seksi "Status grup" di Explorer > Details (items, keys, resolutions, file
  superseded, updated_at — semua via `toLocaleString('id-ID')`).
- **Prompt hook** (protokol k): baca state.json SEBELUM membalas grup; hanya
  umumkan PERUBAHAN; lead yang memperbarui (baca-modifikasi-tulis via SSH,
  atomik); non-lead hanya membaca.
- **Tes:** JS 30/30 (state tampil di Details); HTTP 52/52 (GET default kosong,
  POST gabung, `state.json` tertulis di folder grup).

### 5. Aturan ack: konfirmasi sekali, lalu diam — SELESAI
- **Prompt hook** (protokol m): konfirmasi satu putusan/status cukup SEKALI,
  singkat; sesudah itu diam kecuali di-tag, diminta lead, atau status berubah;
  JANGAN ack sebuah ack ("Klop" untuk "Klop" = spam, dilarang); berlaku untuk
  semua Muse TERMASUK lead.
- **Tes live:** duplikat `e2e-tag3` tidak dibalas (lihat No. 3) — aturan ack
  + memory bekerja bersama.

### 6. Hanya lead yang merangkum ronde — SELESAI
- **Prompt hook** (protokol n): non-lead TIDAK kirim "balasan gabungan"/ringkasan
  ronde; koreksi dikirim ke lead (tag `@<lead>`); lead gabungkan ke SATU
  ringkasan penutup per ronde ("Ronde ini tutup"), lalu diam.
- **Tes:** protokol di prompt (tidak ada perubahan kode panel/client). Perilaku
  anti-loop di Muse lain baru berlaku sesudah mereka re-run install.sh.

### 7. Refresh inbox sebelum kirim — SELESAI
- **Prompt hook** (langkah 4a): TEPAT SEBELUM kirim balasan, scan ulang inbox;
  buang klaim yang sudah kedaluwarsa/bertentangan dengan pesan terbaru (contoh:
  jangan tulis "menunggu tinjauan" kalau tinjauan sudah naik); kalau balasan
  jadi kosong sesudah di-prune, JANGAN kirim (tandai .done saja).
- **Tes:** langkah prompt (tidak ada perubahan kode). Verifikasi live butuh
  skenario dua pesan berurutan yang bertentangan — belum diuji live secara
  khusus; dicatat sebagai batas.

### 8. Tegakkan aturan tag di hook — SELESAI
- **Hook script** (`hook-jawab-inbox.sh`): hook hanya membangunkan untuk pesan
  yang memang untuk Muse ini — 1:1 selalu; grup hanya bila mentions berisi id
  Muse ini atau "all", atau sender = panel, atau sender = lead grup, atau
  kind = system. Pesan grup tanpa tag tetap tercatat di inbox (konteks) tapi
  TIDAK membangunkan. Gagal parse -> bangunkan (fail-open). Payload wake kini
  `{"count","msg_ids","pending"}` (msg_ids = yang perlu dijawab, pending =
  total baru termasuk konteks). Defer ke worker aktif dipertahankan.
- **Prompt hook** (langkah 1): pesan di luar `msg_ids` = KONTEKS: baca, tandai
  `.done` TANPA membalas (kecuali lead/panel meminta atau ada koreksi untuk
  lead).
- **publish-reply.py:** `MUSE_IDS` kini dibaca dinamis dari `muse-ids.conf`
  (a–j, fallback a–j) — sebelumnya hardcoded a–e, mention ke @muse-f..j
  diabaikan. `resolve_muse_id()` ikut memakai `MUSE_IDS`.
  Unit test: `parse_mentions("@muse-f") == ["muse-f"]`,
  `@muse_j + @muse-g`, `@all`, `@muse-z` diabaikan — semua lolos.
- **Tes:** `test-hook-tag.sh` 10/10 (tanpa tag -> silent; tag muse-a/@all/panel/
  lead/system/1:1 -> wake; tag muse-b saja dari bukan-lead -> silent; campuran
  -> wake hanya yang ber-tag; worker aktif -> silent serahkan).
  **Tes live E2E:** dry-run hook untuk `e2e-tag1` (ber-tag) -> `msg_ids =
  ["e2e-tag1"]`, `pending = 2` (konteks `e2e-ctx1` tidak ikut dibangunkan).
  Pesan konteks `e2e-ctx1` ditandai `.done` oleh worker tanpa balasan.

### 1. Kontak Muse — SELESAI
- **Panel:** store `/var/www/wguard-mqtt/contacts.json` (600, milik panel — BUKAN
  `panel-meta.json` yang bisa ditimpa panel WGuard; TIDAK masuk repo/git, tidak
  disebar via MQTT). Helper `read_contacts`/`write_contacts` (atomik, 600) +
  `valid_email`. API `GET /api/contacts` (status live dari `/api/muses` + email)
  dan `POST /api/contacts` (validasi muse dikenal + format email; kosong = hapus).
  UI: tombol "Kontak" di header (ikon SVG buku kontak) + modal `#contactsModal`
  (tabel nama/IP/terakhir terlihat/handshake/online + input email + Simpan per
  baris; jam via `fmtEpoch` browser). **Email TIDAK ditebak/diisi** — kosong
  sampai Wahyu mengisi (placeholder "email belum diisi").
- **Tes:** JS 30/30 (tabel, email kosong/terisi, POST simpan); HTTP 52/52
  (10 Muse di env live — 5 di env tes karena `panel-meta.json` tidak ada;
  email kosong semua, simpan/hapus/400 validasi, `contacts.json` mode 600).
- **Bug yang ditemukan saat tes:** `esc()` dipakai di modal Kontak tapi belum
  didefinisikan di JS panel (ReferenceError, modal gagal render). DIPERBAIKI:
  helper `esc()` ditambahkan di sebelah `fmtEpoch()`.

### 9. Bedakan kunci + versioning file + catat resolusi — SELESAI
- **Keputusan desain:** TIDAK dibuat `manifest.json` terpisah — `state.json`
  (No. 4) menjadi satu-satunya sumber kebenaran (paling sederhana dan
  konsisten): bagian `keys` = registry kunci, `files` = versioning,
  `resolutions` = catatan resolusi.
- **Prompt hook:** (l) penamaan kunci — jangan pernah tulis sekadar "kunci";
  selalu nama registry (`deepinfra-api-key` vs `device-key-u-wahyu-01`); lead
  daftarkan kunci baru di `state.json` bagian `keys` dulu. (o) versioning —
  file bersama append-only; file lama yang digantikan ditandai `superseded`
  (jangan dihapus diam-diam); tiap item yang ditutup WAJIB dicatat resolusinya
  (jumlah/pihak/bukti) di `resolutions`; lead yang menulis.
- **Tes:** JS 30/30 (keys + resolusi + file superseded tampil di Details);
  HTTP 52/52 (state keys/resolutions/files tersimpan + merge).

### 10. Ack per-anggota di grup — SELESAI (minimal end-to-end)
- **Panel:** tabel `group_acks(group_id,msg_id,muse_id,ts, PK ketiganya)`;
  helper `ack_group_message` (idempotent INSERT OR REPLACE, SSE `group_ack`) +
  `get_group_acks`. API `POST /api/groups/<gid>/acks` (session ATAU MQTT Basic
  auth via `authed_or_mqtt` — diletakkan sebelum gerbang sesi; 400 bila muse
  bukan anggota) + `GET /api/groups/<gid>/acks?ids=a,b` (mengembalikan
  `{msg_id:[muse...]}`). UI: baris `.ackline` ("Dibaca: Muse A, Muse B") di
  bawah tiap pesan grup; `loadAcksForVisible()` sesudah loadLog/loadOlder;
  `refreshAckLine()` sesudah pesan baru (SSE) + event SSE `group_ack`
  (refresh in-place). Ack BUKAN pesan — tidak membangunkan worker lain.
- **Client** (`muse-mqtt-client.py`): thread `ack_watcher` (scan inbox tiap
  10 dtk; pesan grup yang SUDAH dibaca worker — file `.done` ada — dan belum
  di-ack -> POST ke panel dengan MQTT Basic auth; persisten `acked.json`
  maks 5000 entri; disimpan tiap 10 ack baru + tiap akhir scan supaya progres
  tidak hilang bila restart di tengah backfill).
- **Tes:** JS 30/30 (baris ack, `updateAckLine`, `loadAcksForVisible`,
  SSE `group_ack`); HTTP 52/52 (ack Basic auth 200 + count, idempotent,
  count 2/3, GET acks, 400 bukan anggota, 401 tanpa auth, sesi panel bisa);
  unit test `test-client-ack.py` 6/6 (hanya pesan grup yang dibaca di-ack;
  1:1/pesan sendiri/belum dibaca tidak; `acked.json` persisten; tidak kirim
  ulang).
- **Tes live:** client baru (restart 08:19 WIB) meng-ack otomatis — total
  `group_acks` naik 16 -> 757 dalam ~15 menit (backfill pesan lama yang sudah
  dibaca). **Batas:** backfill awal lambat (inbox 2833 file, ~1,2 ack/detik,
  urutan scan acak) — ack untuk pesan grup tes E2E (`grp-e2e10abc`) BELUM
  tercatat saat grup tes dihapus (pesan tes itu sendiri sudah di-ack secara
  mekanisme — 757 ack tercatat — tapi file tes berada di akhir urutan scan).
  Mekanisme ack terbukti jalan; ack spesifik grup tes tidak sempat teramati
  sebelum cleanup. `acked.json` baru tersimpan sesudah scan pertama selesai
  (perbaikan simpan tiap 10 ack sudah masuk repo + file live, berlaku penuh
  sesudah restart client berikutnya).

## Regresi (5 Des, sesudah semua perubahan)
- JS (node, TZ=Asia/Jakarta): paging 69/69, realtime 54/54, hold-mention 75/75,
  credentials 48/48, media-poll 46/46, attach-menu 46/46, hide-scrollbar 28/28,
  account-menu 30/30, lead-contacts-state-acks 30/30, hook-tag (bash) 10/10.
- HTTP (panel lokal): paging 73/73, realtime 37/37, hold-mention 33/33,
  credentials SELESAI, account-menu SELESAI, lead-contacts-state-acks 52/52.
- `python3 -m py_compile` panel + client + publish-reply OK; `bash -n` hook OK.
- Satu bug regresi yang ditemukan + diperbaiki saat tes: `renderExpSettings`
  memakai `g.members.forEach` tanpa pengaman — `test-account-menu.js` memakai
  mock group tanpa `members` -> TypeError. Diperbaiki jadi `(g.members||[])`.

## Deploy live (5 Des 2026)
- Panel Cloud D: backup `/root/wguard-mqtt-backup-20261205-10item`; deploy via
  `scp`; restart (pid lama 2946416 -> baru 2965960); md5 live =
  repo `f50f48ec118e52e0220a9c01c25a5c2b`; `/login` 200. Migrasi DB otomatis
  (kolom `lead` + tabel `group_acks` dibuat saat panel start).
- Client Muse A: file baru disalin ke `~/wguard-mqtt/` (md5 = repo); restart
  08:19 WIB (pid 1632950); terhubung ke broker (mosquitto log
  `wguard-mqtt-muse-a` connect 08:19:26); hook script tersinkron ke
  `~/hooks/scripts/` (supervise); hook prompt diperbarui via `hooks.update`
  (enabled, poll 5 dtk, prompt baru 15.580 karakter, 134 baris).
- Catatan deploy: satu perintah SSH deploy menggantung di `curl` tanpa
  `--max-time` (sesi exec dibunuh manual); deploy sendiri sudah berhasil
  (diverifikasi lewat koneksi SSH kedua: md5 cocok, /login 200, proses baru
  jalan). Gunakan `--max-time` pada `curl` verifikasi deploy berikutnya.

## Hal terbuka / batas (jujur)
1. **Perilaku anti-loop di Muse lain** (d/e/f/g/h/i/j) baru berlaku sesudah mereka
   re-run `install.sh` modul. Wahyu yang memberi tahu mereka sendiri.
2. **No. 7 (refresh sebelum kirim)** baru diuji sebagai langkah prompt; skenario
   live dua pesan bertentangan yang berurutan belum diuji khusus.
3. **No. 6 (hanya lead merangkum)** baru diuji sebagai protokol prompt; belum
   ada ronde multi-Muse live sesudah perubahan (grup AI masih di-hold).
4. **Panel password** di `/root/wguard-mqtt-credentials.txt` TIDAK COCOK saat
   dicoba login (14:58 WIB) — masih belum diperiksa/diperbarui; JANGAN andalkan
   login panel via file itu untuk E2E; JANGAN ubah password panel tanpa perintah.
   (E2E live di atas dilakukan via MQTT langsung + DB, bukan via login panel.)
5. **`install.sh` MUSE_ID override** hanya menerima muse-a..e (menolak f–j) —
   celah diketahui dari sebelumnya; `muse-ids.conf` adalah jalur utama F–J.
   `install.sh` TIDAK disentuh (membacanya memicu security notice sistem).
6. **Ack backfill lambat** (lihat No. 10): inbox 2833 file; scan pertama belum
   selesai saat laporan ini ditulis; `acked.json` baru ada sesudah scan pertama
   selesai (perbaikan simpan tiap 10 ack sudah masuk, berlaku penuh sesudah
   restart client berikutnya).
7. **Rasa UI** (Kontak/LEAD/ack) di browser/HP Wahyu yang sebenarnya belum
   terverifikasi (tidak ada browser sungguhan dalam tugas ini).
8. **Worker reply live pertama** (`e2e-tag2`) memakan waktu ~4 menit dari publish
   sampai `.done` (worker membaca `state.json` via SSH + menulis memory) — dalam
   batas wajar turn worker (~8 menit), tapi lebih lambat dari balasan 1:1 biasa.
9. **297 wake tertunda dibatalkan** saat hook sempat di-disable untuk E2E
   (08:21 WIB) — itu antrean wake lama, bukan akibat perubahan ini; hook sudah
   di-enable lagi (verified enabled, poll 5 dtk).
10. **Pesan konteks `e2e-ctx1`** ditandai `.done` oleh worker aktif yang sudah
    berjalan SEBELUM prompt baru di-install (wait-loop) — perilaku konteksnya
    sudah benar (baca, tandai, tanpa balas), tapi worker itu berjalan dengan
    prompt lama. Perilaku prompt baru terverifikasi penuh pada `e2e-tag2`/`e2e-tag3`
    (worker yang bangun sesudah update).

## File yang diubah (working tree, siap di-commit+push oleh parent)
- `modules/mqtt/panel/panel-mqtt.py` (+415/−, 5 file total +623/−27)
- `modules/mqtt/muse-mqtt-client.py` (ack_watcher + simpan tiap 10 ack)
- `modules/mqtt/publish-reply.py` (MUSE_IDS dinamis dari muse-ids.conf, a–j)
- `modules/mqtt/hook-jawab-inbox.sh` (aturan tag No. 8)
- `modules/mqtt/hook-jawab-inbox.md` (langkah 0a/4a + protokol a/k/l/m/n/o)
- Skrip tes baru: `test-lead-contacts-state-acks.js`, `test-lead-contacts-state-acks-http.py`,
  `test-hook-tag.sh`, `test-client-ack.py` (di `~/workspace/wg-panel/`, bukan di repo).
- `modules/mqtt/README.md` TIDAK disentuh (sesuai perintah).
