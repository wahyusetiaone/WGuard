# WGuard-MQTT — modul client (opsional)

Client MQTT ringan di tiap VM Muse, supaya Wahyu bisa kirim tugas/chat ke
tiap Muse dari satu panel pusat, tanpa buka Muse satu-satu.

**Bukan** modul wajib: `install.sh` utama WGuard TIDAK memasang modul ini.
Pasang hanya kalau Wahyu yang minta.

## Yang sudah live (bukan bagian modul ini)

- Broker Mosquitto di Cloud D: `10.200.200.1:1883` (tunnel-only).
- Panel pusat: `http://10.200.200.1:8090` (tunnel-only, login).
- Modul ini HANYA sisi client di VM Muse.

## Cara install

Di VM Muse itu sendiri, sebagai root:

```bash
git clone https://github.com/wahyusetiaone/WGuard.git
cd WGuard
bash modules/mqtt/install.sh
```

Install bersifat idempotent — aman dijalankan ulang (mis. setelah VM
diganti): identitas dibaca lagi dari `wg-muse.conf`, file ditimpa dengan
versi repo, kredensial yang sudah ada dipakai lagi.

## Identitas — single source of truth

`install.sh` membaca `Address` dari `wg-muse.conf` VM itu sendiri (file
yang sama yang dipakai tunnel WGuard), lalu memetakannya ke id lewat
`muse-ids.conf`:

| IP tunnel | id |
|---|---|
| 10.200.200.4 | muse-a |
| 10.200.200.5 | muse-b |
| 10.200.200.30 | muse-c |
| 10.200.200.31 | muse-d |
| 10.200.200.32 | muse-e |

Tidak ada `MUSE_ID` manual di prompt. IP yang tidak ada di tabel =
install GAGAL dengan pesan jelas, tidak install setengah jalan.
Muse baru: tambah satu baris ke `muse-ids.conf` di repo.
Darurat saja: `MUSE_ID=<id>` di environment meng-override pemetaan.

## Password — Muse yang bertanya

- Kalau `~/workspace/wguard-mqtt/mqtt-cred.json` sudah ada, dipakai.
- Kalau `MQTT_PASS` di-set di environment saat install di chat Muse itu
  sendiri, disimpan sekali ke `mqtt-cred.json` (600) lalu unset.
- Kalau tidak ada keduanya, install kode tetap selesai (exit 0) tapi
  client TIDAK dinyalakan — Muse-nya yang minta password ke Wahyu di
  chat itu, lalu install ulang sekali dengan password tersebut.
- Password TIDAK PERNAH ditempel di prompt terusan antar Muse.

Keputusan final Wahyu (1 Des 2026): alur di atas yang dipakai, jangan
diubah. Dua alternatif yang sudah ditolak: (1) menaruh password di
GitHub seperti SSH public key — tidak bisa, password itu simetris
(siapa pun yang baca bisa pakai), bukan public key, dan repo WGuard
publik; (2) auto-ambil password via tunnel — tidak dipilih.

## Keep-alive (wg-mqtt terdaftar di supervise)

Client didaftarkan ke supervise pola WGuard, bukan sekadar jalan sekali
saat install. `supervise.sh` adalah satu-satunya tempat logika self-heal:

- `install.sh` mendaftarkan modul ini ke supervise dengan menulis
  `"true"` ke `~/workspace/wguard-mqtt/.supervise-enabled` saat install
  awal. Tanpa flag itu supervise diam — modul yang terinstall di VM ini
  ikut dicek, yang tidak terinstall tidak dicek.
- `~/workspace/wguard-mqtt/supervise.sh` — penjaga client, dipanggil
  tiap 5 menit via cron sistem dan via tugas runtime
  `wguard-mqtt-client-watchdog` (interval 5 menit — pemicu yang bertahan
  saat VM diganti). Urutan ceknya: (0) flag `.supervise-enabled`;
  (1) dependensi pip `paho-mqtt` + `PySocks` (install ulang kalau hilang);
  (2) daemon `cron` (nyalakan lagi kalau mati); (3) crontab sistem
  (pasang ulang dua baris kalau hilang); (4) tunnel `wgtcp` up dulu —
  kalau tunnel mati, jangan start MQTT, tunggu tunnel up; (5) file
  kredensial ada; (6) proses `muse-mqtt-client.py` untuk direktori ini
  masih hidup atau tidak — kalau mati, nyalakan ulang. Reconnect ke
  broker ditangani client sendiri (heartbeat status tiap 25 dtk +
  backoff auto-reconnect paho 1..30 dtk). Semua aksi supervise dicatat
  di `supervise.log`, dan hasil tiap jalan ditulis ke
  `.supervise-status` (`OK` / `REPAIRED` / `WAITING` / `FAILED` / `OFF`).
- `BASE` dihitung dari lokasi `supervise.sh` sendiri, bukan `$HOME` —
  cron sistem jalan dengan `HOME=/root`, dan supervise lama (pakai
  `$HOME`) malah membuat direktori bayangan `/root/workspace/wguard-mqtt`
  dan tidak pernah mengawasi client yang benar (terbukti 1 Des 2026).
- Cron: `*/5 * * * * ~/workspace/wguard-mqtt/supervise.sh` dan
  `* * * * * python3 ~/workspace/wguard-mqtt/hook-check-inbox.py --dir ~/workspace/wguard-mqtt/inbox --trigger ~/workspace/wguard-mqtt/TRIGGER`
  (argumen eksplisit supaya hook tidak kena jebakan `$HOME` yang sama).

Setelah VM diganti/direcycle: yang persisten di `~/workspace` adalah
kode client, `mqtt-cred.json`, flag `.supervise-enabled`, dan
`supervise.sh` — crontab sistem, daemon cron, dan paket pip ikut hilang
bersama VM. Tugas runtime watchdog (bertahan saat recycle) memicu
`supervise.sh`, yang memulihkan sisanya sendiri. Menjalankan ulang
`bash modules/mqtt/install.sh` (kredensial sudah ada, tidak minta
password lagi) juga memulihkan semuanya.

## Menjawab inbox (tugas wg-mqtt, interval 2 menit)

Pesan yang sampai inbox belum berarti dijawab. Supaya Muse ini
membalas pesan panel, `install.sh` memasang — sama wajibnya seperti
supervise:

- `~/workspace/wguard-mqtt/publish-reply.py` — pengirim balasan:
  baca satu file JSON payload, kirim ke `wguard-mqtt/<id>/out`
  (QoS 1) via SOCKS5 wgtcp, kredensial dari `mqtt-cred.json`.
  Identitas dibaca dari `~/workspace/wguard-mqtt/muse-id`
  (ditulis `install.sh`), bukan default muse-a.
- `~/workspace/wguard-mqtt/cron-jawab-inbox.md` — definisi tugas
  jawab-inbox: id `wguard-mqtt-jawab-inbox`, interval 2 menit,
  timeout 600 detik, berisi instruksi lengkap (scan inbox, jawab,
  kirim via `publish-reply.py`, tandai `.done`, diam kalau kosong).

**Perhatian — satu langkah yang tidak bisa dilakukan shell:**
`install.sh` tidak bisa membuat runtime cron. Jadi Muse yang
menjalankan install **WAJIB** membuat tugas itu sendiri, sekali saja,
dari `cron-jawab-inbox.md` (id + jadwal + body sudah tertulis di
file itu). `install.sh` memeriksa apakah tugasnya sudah ada
(file definisi cron di `~/workspace/cron.d/`) dan mencetak
peringatan `WAJIB` bila belum. Tanpa tugas ini, pesan panel hanya
sampai inbox dan tidak pernah dijawab.

Cara kerja tugasnya: tiap 2 menit scan `inbox/*.json` yang belum
punya pasangan `.done`; jawab sebagai Muse (bahasa Indonesia santai,
singkat); kalau pesan minta pekerjaan, kerjakan dulu baru balas
hasilnya; kirim balasan via `publish-reply.py`; tandai `.done`
supaya tidak dijawab dua kali; kalau tidak ada pesan baru, selesai
diam-diam tanpa laporan ke chat. Kalau publish gagal, jangan tandai
`.done` (dicoba lagi run berikutnya).

## Cara kerja

- Client subscribe `wguard-mqtt/<id>/in` (QoS 1) + `wguard-mqtt/broadcast/in`.
- Pesan masuk -> tulis atomik ke `~/workspace/wguard-mqtt/inbox/<msg-id>.json`,
  ack ke `wguard-mqtt/<id>/out`.
- Last-will: `wguard-mqtt/<id>/status` = `offline` (retained); saat
  connect publish `online` (retained). Panel membaca ini sebagai status.
- `hook-check-inbox.py` (cron tiap menit) cek inbox; ada surat baru ->
  tulis file `TRIGGER` dan print `wake`; kosong -> `silent`.
  Hook ini polling ringan, bukan live stream: pesan panel -> inbox
  <1 dtk via MQTT, inbox -> jawaban Muse sampai ~2 menit (interval
  tugas jawab-inbox) + waktu kerja Muse sendiri.

## Verifikasi

```bash
pgrep -af ~/workspace/wguard-mqtt/muse-mqtt-client.py   # harus ada 1 proses
tail ~/workspace/wguard-mqtt/client.log                  # "connected to 10.200.200.1:1883 as muse-x"
tail ~/workspace/wguard-mqtt/supervise.log               # aksi keep-alive
```

Lalu kirim pesan tes dari panel ke Muse ini, cek `ls ~/workspace/wguard-mqtt/inbox/`.

## Isi folder

| File | Keterangan |
|---|---|
| `muse-mqtt-client.py` | Daemon client MQTT (QoS 1, last-will, heartbeat 25 dtk, inbox atomik, auto-reconnect). |
| `hook-check-inbox.py` | Hook ringan: `wake` hanya bila ada surat baru, `silent` bila kosong. |
| `publish-reply.py` | Pengirim balasan ke `.../out` via SOCKS5 (dipakai tugas jawab-inbox). |
| `cron-jawab-inbox.md` | Definisi tugas jawab-inbox (id `wguard-mqtt-jawab-inbox`, interval 2 menit, `{MUSE_ID}` diganti saat install). |
| `install.sh` | Installer modul + pendaftar supervise/keep-alive (identitas dari `wg-muse.conf`). |
| `muse-ids.conf` | Tabel IP tunnel -> id Muse. |
| `README.md` | File ini. |
| `TEST-RESULTS.md` | Hasil uji lokal (angka asli). |
