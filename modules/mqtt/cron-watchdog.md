# WGuard-MQTT — watchdog client {MUSE_ID}
# File definisi tugas watchdog client. Dipasang oleh modules/mqtt/install.sh
# ke ~/workspace/wguard-mqtt/cron-watchdog.md (dengan {MUSE_ID} sudah
# diganti id Muse ini). install.sh (shell) TIDAK BISA membuat runtime
# cron — Muse yang menjalankan install WAJIB membuat tugas ini sendiri
# dari file ini, sekali saja, saat install pertama.
#
# id tugas       : wguard-mqtt-client-watchdog
# jadwal         : interval 5 menit
# timeout        : 600 detik
# judul          : WGuard-MQTT — watchdog client {MUSE_ID}
#
# Isi tugas (body) — salin apa adanya saat membuat cron:
# ---------------------------------------------------------------------
Kamu adalah {MUSE_ID}. Tugas rutin ini memicu supervise WGuard-MQTT tiap 5 menit supaya client MQTT tetap hidup. Semua logika self-heal ada di supervise.sh — tugas ini hanya memicu dan melapor.

Cara kerja:
1. Jalankan: bash /home/hatch/workspace/wguard-mqtt/supervise.sh (tunggu sampai selesai, cek exit code).
2. Baca /home/hatch/workspace/wguard-mqtt/.supervise-status — satu baris: OK / REPAIRED <aksi> / WAITING <alasan> / FAILED <alasan> / OFF.
3. Diam kalau OK atau OFF (modul tidak terdaftar). Diam juga kalau WAITING karena tunnel wgtcp belum up — itu urusan watchdog tunnel.
4. Kalau REPAIRED, kirim laporan singkat ke chat ini: apa yang diperbaiki supervise.
5. Kalau FAILED, atau WAITING karena mqtt-cred.json belum ada, laporkan kegagalannya beserta 5 baris terakhir /home/hatch/workspace/wguard-mqtt/supervise.log — jangan diam.

Jangan pernah menulis password atau isi kredensial di laporan. Jangan ubah broker Mosquitto, panel, panel-auth.json, atau riwayat chat.
