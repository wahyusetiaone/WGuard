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

## Lokasi install — aturan: di home, bukan di workspace

WGuard diinstall di home (`~`), BUKAN di `~/workspace`, supaya path-nya
sama di semua Muse:

| Isi | Path |
|---|---|
| WGuard core (wgtcp + supervise) | `~/wg-userspace/` |
| Modul MQTT (client, kredensial, inbox) | `~/wguard-mqtt/` |
| Identitas tunnel | `~/wg-muse-<id>.conf` |
| Kunci SSH persisten (supervise) | `~/ssh-keys/` |

`~/workspace` itu workspace kerja (goals, file, clone repo) — bukan tempat
install. `install.sh` modul ini mencari `wg-muse.conf` hanya di
`./wg-muse.conf`, `~/wg-muse.conf`, dan `~/wg-muse-*.conf`; kalau tidak
ketemu di situ, install gagal bersih. (Dipindah dari `~/workspace` ke
home 1 Des 2026 — perintah Wahyu: "pindah jangan di workspace jadi
semua muse pathnya sama".)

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

- Kalau `~/wguard-mqtt/mqtt-cred.json` sudah ada, dipakai.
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

## Keep-alive (blok MQTT di supervise WGuard — SATU supervise, SATU cron)

Client didaftarkan ke supervise pola WGuard, bukan sekadar jalan sekali
saat install. Supervise WGuard (`~/wg-userspace/supervise.sh`)
adalah satu-satunya tempat logika self-heal — blok MQTT disisipkan ke
dalamnya (di antara marker `# BEGIN/END WGUARD-MQTT`), bukan file
supervise sendiri. TIDAK ADA lagi `supervise.sh` MQTT sendiri dan TIDAK
ADA cron watchdog MQTT sendiri (dihapus 1 Des 2026 — perintah Wahyu:
"cukup 1 di wguard yg lama itu", intervalnya sama, 5 menit).

- `install.sh` mendaftarkan modul ini ke supervise dengan menulis
  `"true"` ke `~/wguard-mqtt/.supervise-enabled` saat install
  awal, lalu menyisipkan blok MQTT ke supervise WGuard dengan
  `mqtt-splice-supervise.py` (idempotent — ganti blok lama kalau marker
  sudah ada, tambah kalau belum). Tanpa flag itu blok MQTT diam — modul
  yang terinstall di VM ini ikut dicek, yang tidak terinstall tidak
  dicek. WGuard wajib sudah terpasang; kalau file supervise-nya tidak
  ada, install gagal bersih.
- Blok MQTT, dipanggil tiap 5 menit via cron runtime `wg-tunnel-watchdog`
  (interval 5 menit — pemicu yang bertahan saat VM diganti; pemicu
  tunggal, bukan lagi cron sistem + cron watchdog MQTT). Urutan ceknya,
  rantai berurutan tunnel dulu baru MQTT: (0) flag `.supervise-enabled`;
  (1) tunnel `wgtcp` up dulu (healthz `127.0.0.1:18080`) — kalau tunnel
  mati, jangan start MQTT, tunggu tunnel up; (2) dependensi pip
  `paho-mqtt` + `PySocks` (install ulang kalau hilang — `apt-get update`
  dulu, pelajaran recycle 1 Des 2026); (3) file kredensial ada; (4) proses
  `muse-mqtt-client.py` untuk direktori ini masih hidup atau tidak —
  kalau mati, nyalakan ulang; (5) script hook jawab-inbox di
  `~/hooks/scripts/` — kalau hilang/diubah, pulihkan dari
  `~/wguard-mqtt/hook-jawab-inbox.sh`; (6) hook jawab-inbox
  masih polling — dicek dari jejaknya (entri terakhir hooks log < 5
  menit). Hook itu milik runtime, jadi supervise TIDAK BISA me-restart-nya
  sendiri: kalau hook mati atau dinonaktifkan, status jadi `FAILED`
  supaya cron watchdog melapor dan Muse mengaktifkannya lagi. Reconnect
  ke broker ditangani client sendiri (heartbeat status tiap 25 dtk +
  backoff auto-reconnect paho 1..30 dtk). Semua aksi blok MQTT dicatat
  di `~/wguard-mqtt/supervise.log`, dan hasil tiap jalan
  ditulis ke `.supervise-status` (`OK` / `REPAIRED` / `WAITING` /
  `FAILED` / `OFF`). Laporan MQTT (REPAIRED singkat, FAILED + 5 baris
  log) kini dibaca dan dikirim cron `wg-tunnel-watchdog` ke chat utama —
  bukan lagi ke side chat modul.
- `BASE` dihitung dari lokasi blok ini, bukan `$HOME` — cron sistem jalan
  dengan `HOME=/root`, dan supervise lama (pakai `$HOME`) malah membuat
  direktori bayangan `/root/workspace/wguard-mqtt` dan tidak pernah
  mengawasi client yang benar (terbukti 1 Des 2026).
- Daemon cron + crontab sistem TIDAK lagi dijaga: keduanya hilang tiap
  VM diganti dan pemicu runtime sudah cukup.

Setelah VM diganti/direcycle: yang persisten di home (`~`) adalah
kode client, `mqtt-cred.json`, flag `.supervise-enabled`, dan blok MQTT
di supervise WGuard — crontab sistem, daemon cron, dan paket pip ikut
hilang bersama VM. Cron runtime `wg-tunnel-watchdog` (bertahan saat
recycle) memicu supervise WGuard, yang memulihkan sisanya sendiri.
Menjalankan ulang `bash modules/mqtt/install.sh` (kredensial sudah ada,
tidak minta password lagi) juga memulihkan semuanya.

## Menjawab inbox (hook, poll 30 detik)

Pesan yang sampai inbox belum berarti dijawab. Supaya Muse ini
membalas pesan panel, `install.sh` memasang — sama wajibnya seperti
supervise:

- `~/wguard-mqtt/publish-reply.py` — pengirim balasan:
  baca satu file JSON payload, kirim ke `wguard-mqtt/<id>/out`
  (QoS 1) via SOCKS5 wgtcp, kredensial dari `mqtt-cred.json`.
  Identitas dibaca dari `~/wguard-mqtt/muse-id`
  (ditulis `install.sh`), bukan default muse-a.
- `~/hooks/scripts/wguard-mqtt-jawab-inbox.sh` — script polling hook:
  scan `inbox/*.json` tiap 30 detik; ada pesan baru -> `wake`
  (bangunkan Muse), kosong -> `silent` (Muse tetap tidur).
  Salinan kanonisnya di `~/wguard-mqtt/hook-jawab-inbox.sh`;
  `supervise.sh` memastikan file di `~/hooks/scripts/` tetap ada
  (pulihkan bila hilang — blok pantau hook, dalam gate flag yang sama
  seperti client).
- `~/wguard-mqtt/hook-jawab-inbox.md` — definisi hook
  jawab-inbox: id `wguard-mqtt-jawab-inbox`, poll 30 detik,
  berisi instruksi worker lengkap (scan inbox, klaim `.claimed` dulu
  supaya tidak dijawab dua kali, jawab, kirim via `publish-reply.py`,
  tandai `.done` + hapus klaim, diam kalau kosong).

**Perhatian — satu langkah yang tidak bisa dilakukan shell:**
`install.sh` tidak bisa membuat runtime hook. Jadi Muse yang
menjalankan install **WAJIB** membuat hook itu sendiri, sekali saja,
dari `hook-jawab-inbox.md` (id + poll + prompt sudah tertulis di
file itu). Tanpa hook ini, pesan panel hanya sampai inbox dan tidak
pernah dijawab.

Hook ini MENGGANTIKAN cron jawab-inbox 2 menit (dihapus 1 Des 2026):
cron membangunkan Muse tiap 2 menit walau inbox kosong (720x sehari);
hook hanya membangunkan bila ada pesan baru, dan jawabannya sampai
~30 detik + waktu kerja Muse sendiri. File `cron-jawab-inbox.md` dan
`hook-check-inbox.py` (mekanisme TRIGGER lama) sudah dihapus dari modul.

Cara kerja hook-nya: script scan `inbox/*.json` yang belum punya
pasangan `.done` dan `.claimed`; jawab sebagai Muse (bahasa Indonesia
santai, singkat); kalau pesan minta pekerjaan, kerjakan dulu baru balas
hasilnya; kirim balasan via `publish-reply.py`; tandai `.done` + hapus
`.claimed` supaya tidak dijawab dua kali; kalau publish gagal, hapus
klaim (jangan tandai `.done`) supaya hook membangunkan lagi di poll
berikutnya. Klaim basi (>10 menit: worker-nya mati/timeout) dihapus
script supaya pesan dibangunkan lagi.

### Desain satu worker (heartbeat + wait-loop)

Satu giliran worker menangani pesan beruntun dan susulan yang datang
selagi ia bekerja — bukan satu worker per pesan:

- Worker yang bangun PERTAMA menulis heartbeat
  `~/wguard-mqtt/.worker-active` (disentuh tiap langkah + tiap cek
  inbox, dihapus saat giliran selesai).
- Script hook menahan `wake` kalau heartbeat masih segar (<60 detik):
  pesan baru diserahkan ke worker yang sedang aktif (`silent` + log
  "pesan baru diserahkan ke worker aktif"). Kalau heartbeat basi
  (>60 detik) atau tidak ada, hook bangunkan worker baru seperti biasa.
- Worker sesudah batch selesai TIDAK langsung selesai: ia menunggu
  susulan (wait-loop, cek inbox tiap ~10 detik) sampai 3 menit sejak
  pesan terakhir ditangani (total giliran di bawah ~8 menit), lalu hapus
  heartbeat dan selesai. Pesan sesudah itu membangunkan worker baru
  (dengan riwayat chat, jadi konteks tidak hilang).
- Klaim `.claimed` tetap jadi penengah kalau dua wake berdekatan.

Catatan uji 1 Des 2026: siklus wait-loop agen di lapangan lebih lambat
dari ~10 detik yang tertulis di prompt, jadi jendela tunggu di jam
dinding bisa lebih panjang dari 3 menit — worker pertama pada uji live
aktif ~10 menit (20:59–21:09) dan berhenti menyentuh heartbeat tanpa
menghapus filenya. Batas kerasnya: heartbeat basi >60 detik membuat
hook berhenti menahan wake, jadi pesan tidak pernah macet menunggu
worker yang sudah tidak aktif. (Perbaikan lanjutan yang belum dibuat:
worker menulis tenggat jam dinding di file + hook berhenti menahan wake
kalau worker aktif sudah >10 menit — lihat TEST-RESULTS.)

## Cara kerja

- Client subscribe `wguard-mqtt/<id>/in` (QoS 1) + `wguard-mqtt/broadcast/in`.
- Pesan masuk -> tulis atomik ke `~/wguard-mqtt/inbox/<msg-id>.json`,
  ack ke `wguard-mqtt/<id>/out`.
- Last-will: `wguard-mqtt/<id>/status` = `offline` (retained); saat
  connect publish `online` (retained). Panel membaca ini sebagai status.
- `hook-jawab-inbox.sh` (hook runtime) cek inbox tiap 30 detik;
  ada surat baru -> `wake` (bangunkan Muse), kosong -> `silent`.
  Hook ini polling ringan, bukan live stream: pesan panel -> inbox
  <1 dtk via MQTT, inbox -> jawaban Muse sampai ~30 detik (interval
  poll hook) + waktu kerja Muse sendiri.

## Verifikasi

```bash
pgrep -af ~/wguard-mqtt/muse-mqtt-client.py   # harus ada 1 proses
tail ~/wguard-mqtt/client.log                  # "connected to 10.200.200.1:1883 as muse-x"
tail ~/wguard-mqtt/supervise.log               # aksi keep-alive
```

Lalu kirim pesan tes dari panel ke Muse ini, cek `ls ~/wguard-mqtt/inbox/`.

## Isi folder

| File | Keterangan |
|---|---|
| `muse-mqtt-client.py` | Daemon client MQTT (QoS 1, last-will, heartbeat 25 dtk, inbox atomik, auto-reconnect). |
| `hook-jawab-inbox.sh` | Script polling hook: `wake` hanya bila ada surat baru, `silent` bila kosong (poll 30 dtk). |
| `publish-reply.py` | Pengirim balasan ke `.../out` via SOCKS5 (dipakai hook jawab-inbox). |
| `hook-jawab-inbox.md` | Definisi hook jawab-inbox (id `wguard-mqtt-jawab-inbox`, poll 30 detik, `{MUSE_ID}` diganti saat install). |
| `mqtt-supervise-block.sh` | Blok MQTT untuk supervise WGuard (fungsi `supervise_mqtt()`, gate flag, rantai tunnel → client → hook). |
| `mqtt-splice-supervise.py` | Penyisip idempotent blok MQTT ke `~/wg-userspace/supervise.sh` (marker `# BEGIN/END WGUARD-MQTT`). |
| `install.sh` | Installer modul + pendaftar supervise/keep-alive (identitas dari `wg-muse.conf`, splice blok MQTT). |
| `muse-ids.conf` | Tabel IP tunnel -> id Muse. |
| `README.md` | File ini. |
| `TEST-RESULTS.md` | Hasil uji lokal (angka asli). |
