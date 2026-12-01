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
