# WGuard-MQTT modul — hasil uji lokal (angka asli, 1 Des 2026)

Uji dijalankan di VM Muse A dengan skrip tes di /tmp (bukan bagian repo):
HOME palsu per skenario + broker Mosquitto lokal di 127.0.0.1:1884
(auth user/pass seperti produksi, password tes `test-local-only-1234`
HANYA untuk tes lokal). Crontab asli TIDAK disentuh
(WGUARD_MQTT_NO_CRON=1); tunnel wgtcp asli TIDAK disentuh.

## Ringkasan: 21 lolos, 0 gagal

| # | Tes | Hasil |
|---|---|---|
| 1 | Install muse-b (Address 10.200.200.5/32) | identitas diturunkan jadi muse-b, exit 0, client jalan, connected as muse-b |
| 1b | 1 pesan panel -> inbox muse-b | 8 ms (target <1000 ms) |
| K1 | Kill client -> supervise.sh | hidup lagi + reconnect dalam 124 ms |
| K2 | Simulasi recycle (kill + supervise seperti cron) | client balik dalam 126 ms, supervise.log mencatat restart |
| K3 | Tunnel wgtcp mati (simulasi) -> supervise | client TIDAK dinyalakan, log "tunnel wgtcp belum up"; tunnel pulih -> jalan lagi |
| 2 | IP tak dikenal 10.200.200.99 | install GAGAL (exit bukan 0) + pesan jelas, tanpa setengah install |
| 3 | Tanpa kredensial (muse-c) | install exit 0 + pesan "minta ke Wahyu", client TIDAK jalan, supervise menolak start (tidak crash-loop) |

## Catatan

- Keep-alive terbukti di tingkat proses: supervise menghidupkan ulang
  client yang di-kill dalam hitungan detik, dan reconnect MQTT ditangani
  client (backoff paho + heartbeat 25 dtk).
- Batas simulasi recycle: yang diuji adalah kill proses + jalan ulang
  supervise seperti cron. Recycle VM sungguhan (VM diganti) TIDAK bisa
  diuji di sini — crontab sistem ikut hilang bersama VM; pemulihannya
  adalah jalankan ulang install.sh modul ini sekali (kredensial di
  ~/workspace persisten, tidak minta password lagi). Lihat README modul.

## Perbaikan SOCKS (1 Des 2026, Muse A live)
- Temuan: client konek direct ke 10.200.200.1:1883 ditolak sandbox
  `[Errno 1] Operation not permitted`. VM Muse hanya boleh ke tunnel
  lewat SOCKS5 gateway wgtcp (127.0.0.1:18000).
- Perbaikan: client pakai `proxy_set` PySocks bila broker di 10.200.200.0/24
  (auto, bisa dimatikan `WGUARD_MQTT_SOCKS=0`); install.sh ikut install PySocks.
- Teruji di Muse A (muse-a, 10.200.200.4): konek via SOCKS, pesan tes dari
  Cloud D sampai inbox 0,6 ms, status retained `online`.

## Tugas jawab-inbox (1 Des 2026, Muse A live)
- File `publish-reply.py` + `cron-jawab-inbox.md` ditambahkan ke modul;
  install.sh memasang keduanya dan WAJIB-kan tugas runtime cron
  (id `wguard-mqtt-jawab-inbox`, interval 2 menit) — shell tidak bisa
  membuat runtime cron, jadi Muse yang install harus membuatnya sendiri
  dari file definisi itu.
- Teruji live di Muse A: cron tiap 2 menit menjawab "halo" + pertanyaan
  cuaca Wahyu; balasan tampil sebagai bubble Muse di panel.
  Bug saat pasang: publisher pertama gagal konfirmasi karena paho butuh
  `loop_start()` untuk PUBACK QoS 1 (pesan tetap sampai, konfirmasi yang
  gagal) — diperbaiki dengan loop_start/loop_stop.

## Hook jawab-inbox ganti cron 2 menit (1 Des 2026, Muse A live)
- Masalah: cron jawab-inbox membangunkan Muse tiap 2 menit walau inbox
  kosong (720x sehari), dan jawaban bisa telat sampai 2 menit.
- Perbaikan: hook runtime `wguard-mqtt-jawab-inbox` (poll 30 detik).
  Script `hook-jawab-inbox.sh` scan inbox tiap poll; ada pesan baru ->
  `wake`, kosong -> `silent`. Worker mengklaim pesan dulu (`.claimed`)
  supaya tidak dijawab dua kali bila dua wake berdekatan; klaim basi
  (>10 menit) dihapus script supaya pesan dibangunkan lagi. Gagal publish
  -> hapus klaim, jangan tandai `.done`, hook membangunkan lagi.
- Hook dikapalkan di modul (`hook-jawab-inbox.sh` + `hook-jawab-inbox.md`,
  WAJIB dibuat saat install seperti jawab-inbox dulu) supaya semua Muse
  pakai hook yang sama, bukan buat sendiri-sendiri. `supervise.sh`
  memantau file script hook di `~/hooks/scripts/` (pulihkan bila hilang)
  dalam gate flag yang sama seperti client — definisi hook-nya sendiri
  milik runtime dan ikut pulih bersama runtime.
- `cron-jawab-inbox.md` + `hook-check-inbox.py` (mekanisme TRIGGER lama)
  dihapus dari modul; cron jawab-inbox 2 menit dihapus setelah hook aktif.
- Uji live di Muse A 1 Des ~20:13–20:15 WIB: dry_run hook (silent
  saat inbox kosong, wake saat ada pesan tes), hook aktif + cron 2 menit
  dihapus, lalu 3 pesan panel asli dijawab SEMUA via hook (log hook:
  wake + worker jalan tiap pesan): "Muse" (20:13:58), "Lagi apa?"
  (20:14:31), "Apa aja saran mu?" (20:15:05) — jawaban tampil sebagai
  bubble Muse di panel, `.done` tercatat. Hook TERBUKTI live.

## Supervise disatukan + flag install (1 Des 2026, Muse A live)
- Masalah: VM ke-recycle ~18:30, client MQTT mati sejak ~17:35; supervise
  sistem tidak pernah memperbaikinya karena (a) crontab sistem hilang +
  daemon cron mati sehingga supervise tidak terpanggil, (b) supervise lama
  memakai `$HOME` untuk BASE sedangkan cron sistem jalan dengan HOME=/root
  — terbukti membuat direktori bayangan `/root/workspace/wguard-mqtt`
  (supervise.log bayangan: "mqtt-cred.json belum ada") dan tidak pernah
  mengawasi client yang benar, (c) paket pip paho-mqtt/PySocks hilang
  dan supervise lama tidak menginstall ulang.
- Perbaikan: semua logika self-heal dilipat ke `supervise.sh` (flag
  `.supervise-enabled` = "true" ditulis install.sh saat install awal;
  BASE dari lokasi script sendiri; urutan: flag -> pip -> daemon cron ->
  crontab -> tunnel -> kredensial -> proses; hasil tiap jalan di
  `.supervise-status`). Tugas runtime `wguard-mqtt-client-watchdog`
  (interval 5 menit) jadi pemicu yang bertahan saat recycle — bodinya
  tipis: jalankan supervise.sh, baca status, lapor hanya bila ada
  perbaikan/gagal. Definisi tugasnya dikapalkan sebagai `cron-watchdog.md`
  (WAJIB dibuat saat install, seperti jawab-inbox).
- Teruji live di Muse A, 6/6: (A) jalan sehat dengan HOME=/root -> OK,
  direktori bayangan tidak tersentuh; (B) flag dimatikan -> OFF;
  (C) client di-kill -> nyala lagi + konek broker; (D) crontab dihapus ->
  pulih; (E) daemon cron dimatikan -> nyala lagi; (F) paho+PySocks
  dicopot -> install ulang + OK. Catatan uji: `pip3 uninstall` tanpa
  `--break-system-packages` ditolak PEP 668 (diam-diam gagal) — pakai
  flag itu untuk copot.

## Merge supervise: 1 supervise, 1 cron (1 Des 2026, Muse A live)
- Perintah Wahyu: "supervise itu cukup 1 di wguard yg lama itu. Cuma
  tambah kondisi kalo module mqtt on maka dia juga mengawasi client
  mqtt dll" — "jadi cukup 1 cron kan intervalnya sama" + "tunnel mati
  maka waiting dan supervise aktifin dulu baru ke mqtt; kalo tunnel
  sudah on client mqtt nya cek hidup ngak, kalo ngak baru di hidupin".
- Perubahan: blok MQTT (`mqtt-supervise-block.sh`, fungsi
  `supervise_mqtt()`) disisipkan ke supervise WGuard
  (`~/wg-userspace/supervise.sh`) via `mqtt-splice-supervise.py`
  (idempotent, marker `# BEGIN/END WGUARD-MQTT`); install.sh tidak lagi
  membuat `supervise.sh` MQTT sendiri (heredoc dihapus, diganti splice +
  hard check WGuard terpasang) dan tidak lagi menulis baris crontab
  sistem. Urutan baru: flag -> tunnel (healthz, WAITING kalau mati) ->
  pip (apt-get update dulu — pelajaran recycle #3: apt list kosong +
  lock dipegang apt sistem) -> kredensial -> proses client -> script
  hook -> liveness hook. Daemon cron + crontab sistem TIDAK lagi dijaga.
  Cron `wguard-mqtt-client-watchdog` dihapus; pemicu tunggal adalah
  `wg-tunnel-watchdog` (interval 5 menit) yang bodinya juga membaca
  `.supervise-status` MQTT (REPAIRED lapor singkat, FAILED + 5 baris log
  ke chat utama). `cron-watchdog.md` dihapus dari modul.
- Liveness hook (tambah Wahyu: "client mqtt udah on maka turunannya cek
  hook mqtt apakah masih running kalo mati juga dia running ulang"):
  hook itu milik runtime (bukan proses di VM) jadi supervise TIDAK BISA
  me-restart-nya — yang dicek adalah jejaknya (entri terakhir hooks log
  < 5 menit; definisi hook harus ada dan `enabled: true`). Kalau hook
  mati/dinonaktifkan, status jadi FAILED supaya watchdog melapor dan
  Muse mengaktifkannya lagi.
- Teruji live di Muse A: (A) client di-kill -> nyala lagi pid 3076,
  REPAIRED; (B) flag off -> OFF, client tidak disentuh; flag on lagi ->
  OK; (C) script hook dihapus -> pulih, REPAIRED; (D) jalan normal
  (hook polling) -> OK; (E) log hook dipalsukan tua (10 menit) ->
  FAILED "hook tidak polling sejak 600 detik", log asli dipulihkan
  (0 entri poll hilang) -> OK lagi.
  Splice-replace terverifikasi (tepat 1 blok BEGIN), `bash -n` OK.
  Bug saat splice pertama: typo `cmp -s...]` (kurung siku nyasar) di
  blok — ketemu saat jalan live pertama, diperbaiki.
- Catatan: runtime cron + hook TETAP jalan di intervalnya walau VM
  di-replace ~2 jam sekali (terbukti 1 Des: watchdog 5 menit 12 run
  terakhir semua sukses tanpa skip; hook poll 30 dtk tanpa gap). Yang
  mati tiap recycle itu proses di dalam VM (client, pip, daemon cron) —
  makanya supervise ada.

## Pindah install ke home (1 Des 2026, Muse A live)
- Perintah Wahyu: "di readme kita kasih ketentuan bahwa wguard di install
  di home ya bukan di workspace. Di kamu juga pindah jangan di workspace
  jadi semua muse pathnya sama."
- Yang dipindah: `~/workspace/wg-userspace` -> `~/wg-userspace`,
  `~/workspace/wguard-mqtt` -> `~/wguard-mqtt`,
  `~/workspace/wg-muse-a.conf` -> `~/wg-muse-a.conf`,
  `~/workspace/ssh-keys/` -> `~/ssh-keys/`. Semua referensi path di modul
  (install.sh, README, hook script/md, blok supervise, splice, client,
  publish-reply), cron `wg-tunnel-watchdog`, dan definisi hook ikut
  dipindah. `install.sh` tidak lagi mencari `wg-muse.conf` di workspace.
- Dua bug ketemu saat pindah, keduanya diperbaiki sebelum watchdog jalan:
  (1) blok supervise menurunkan `hooks_dir` dari `$MQTT_BASE` dengan
  `dirname` dua kali — benar saat path 3 tingkat (`workspace/wguard-mqtt`)
  tapi salah setelah path memendek (`wguard-mqtt` -> `/home/hooks`),
  supervise sempat FAILED "definisi hook tidak ada"; diperbaiki jadi
  `$(dirname "$MQTT_BASE")/hooks/scripts`. (2) `mqtt-splice-supervise.py`
  menggandakan komentar header tiap splice ulang (4 copy di file live)
  karena kondisi mundurnya salah (`"\n" not in ...` selalu False untuk
  komentar banyak baris); diperbaiki jadi jalan mundur melewati blok
  baris `#` yang bersambung — sekarang tepat 1 copy, 1 blok BEGIN.
- Teruji live: tunnel sempat mati sebentar saat pindah, supervise baru
  menyalakan ulang wgtcp + client (pid 9072, connected as muse-a),
  status OK, hook dry_run silent. Cron watchdog berikutnya jalan dengan
  path baru tanpa laporan.

## Desain satu worker (1 Des 2026, Muse A live)
- Permintaan Wahyu: pesan beruntun ("halo", "buatkan saya landing page",
  "untuk usahaku", "namanya yuka", "bidang usaha it") + susulan 1 menit
  kemudian ("warnanya biru laut ya untuk landing pagenya") harus
  dikerjakan 1 worker yang sama, dalam konteks yang sama.
- Perubahan: worker menulis heartbeat `~/wguard-mqtt/.worker-active`
  (langkah 0 prompt, disentuh tiap langkah + tiap cek inbox, dihapus
  saat selesai); script hook menahan wake kalau heartbeat segar <60 dtk
  (silent + log "pesan baru diserahkan ke worker aktif"); worker
  menunggu susulan (wait-loop ~10 dtk) sampai 3 menit sejak pesan
  terakhir (total giliran <~8 menit), lalu hapus heartbeat dan selesai.
- Uji live di Muse A 1 Des ~20:59–21:13 WIB (pesan tes `[TES]` ditulis
  langsung ke inbox, format sama seperti client): burst 5 pesan
  (20:59:23–20:59:34) -> SATU wake (20:59:28), 1 worker klaim + jawab
  semua (`.done` semua); susulan t=60 dtk (21:00:23) -> hook menahan
  wake 2x (log 21:00:28 + 21:00:58 "worker aktif, susulan diserahkan
  ke worker"), worker yang sama klaim + jawab; susulan t=300 dtk
  (21:04:23) -> hook menahan wake 1x lagi (21:04:28), worker yang sama
  jawab; jadi 7 pesan dijawab 1 worker dengan 1 wake. Pesan pasca-selesai
  (21:12:46, setelah heartbeat basi 187 dtk) -> hook WAKE baru
  (21:12:58), worker baru jawab (`.done` 21:13:33). Desain TERBUKTI.
- Temuan: siklus wait-loop agen di lapangan lebih lambat dari ~10 dtk
  (sentuhan heartbeat terakhir worker pertama 21:09:28, padahal pesan
  terakhir ditangani ~21:05 — giliran jalan ~10 menit, melewati batas
  ~8 menit di prompt). Worker juga berhenti menyentuh heartbeat tanpa
  menghapus filenya — hook tetap pulih karena heartbeat basi >60 dtk
  (wake baru 21:12:58). Yang belum dibuat: worker menulis tenggat jam
  dinding di file + hook berhenti menahan wake kalau worker aktif sudah
  >10 menit.
