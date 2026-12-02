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

## Sistem grup multi-Muse V1 — uji live (2 Des 2026 ~18:21–18:30 WIB)

Deploy panel: backup live dulu ke `/root/wguard-mqtt-backup-20261202-112123`,
lalu panel baru (md5 `52a51c09a1052595a005891b49d82cd2`) di-copy ke Cloud D,
`systemctl restart wguard-mqtt-panel` -> active, `/login` 200, listener
tetap hanya 127.0.0.1:8090 + 10.200.200.1:8090. Migrasi DB jalan saat
start: tabel `groups` terbentuk + kolom `group_id`/`sender` di `messages`.
Client di-restart (pid 18840, 18:22 WIB) supaya subscribe `group/+/in`;
`publish-reply.py` baru + definisi hook live di-update (protokol diskusi
grup masuk prompt, poll 30 dtk tetap, delivery side chat tetap).

Insiden saat tes (bukan bug grup — VM ke-recycle): ~18:23 WIB tunnel
wgtcp mati + client mati + paket pip `paho-mqtt` hilang (lagi). Supervise
memulihkan wgtcp 18:23:39 WIB; `pip3 install paho-mqtt PySocks` +
client dinyalakan manual (pid 2885, connected 18:26:18 WIB). Catatan:
supervise yang jalan saat itu tertahan ~2 menit di `apt-get update`
(install openssh-server, bagian WGuard) SEBELUM blok MQTT jalan — jadi
client sempat tidak hidup walau tunnel sudah up. Itu celah pemulihan
yang masih terbuka (lihat bawah).

Hasil tes (grup tes "tes-grup", anggota hanya muse-a, id `grp-344ab076`):
- Buat grup via API panel: OK (id `grp-344ab076`); list menampilkan
  `['tes-grup']`; GET brief mengembalikan goal "tes grup V1";
  `brief.json` tertulis di `/var/www/wguard-mqtt/groups/grp-344ab076/`.
- File bersama via API: tulis `spek.md` -> `{"ok": true}`; baca kembali
  isinya sama; list files -> `[{"path": "spek.md", "size": 25}]`.
- Pesan grup 1 (`panel-33102514d814`, 18:25:19 WIB) HILANG: dikirim saat
  client mati (recycle) — sesi MQTT clean, tidak ada redelivery. Ini
  perilaku MQTT yang diketahui, bukan bug: pesan ke anggota yang sedang
  offline tidak diantre.
- Pesan grup 2 (`panel-cb93d095de03`, 18:26:33 WIB): client recv
  `wguard-mqtt/group/grp-344ab076/in` 2,4 ms, inbox
  `panel-cb93d095de03.json` berisi metadata lengkap (group_id,
  group_name, sender panel, members `["muse-a"]`, brief lengkap dengan
  lead `muse-a`, kind `group`).
- Hook wake 18:27:01 WIB ("pesan panel baru di inbox"); worker klaim
  pesan + tulis heartbeat; balasan masuk thread grup 18:27:40 WIB
  (direction `in`, sender `muse-a`): "Halo! Ini grup tes-grup — saya
  ambil peran riset. Pesan grup sampai dengan baik, siap lanjut kalau
  ada tugas berikutnya." Worker mengenali nama grup + klaim peran
  (riset) sesuai protokol. `.done` terbentuk.
- Kontrol 1:1 (`panel-88d1e3d1191a`, 18:28:19 WIB): inbox 0,6 ms;
  worker yang SAMA menjawab "ok" 18:28:28 WIB (`.done`). Messaging 1:1
  tetap jalan; desain satu worker berlaku lintas pesan grup + 1:1
  (hook tidak membangunkan worker baru — worker aktif yang mengambil
  susulan lewat wait-loop).
- Hapus grup tes: DELETE -> `{"ok": true}`; GET setelah hapus -> 404;
  list grup kosong; folder grup kosong; DB `groups` 0 baris, pesan
  grup 0 baris. Tidak ada grup contoh yang tersisa di panel.

Yang BELUM diuji / terbuka:
- Diskusi multi-Muse live: Muse B–E belum install modul MQTT, jadi
  belum ada Muse kedua untuk diajak diskusi (menunggu instalasi B–E
  oleh Wahyu). Yang teruji di V1: 1 anggota (muse-a) + panel.
- UI Grup di browser sungguhan (daftar grup, form buat grup, thread,
  file bersama) — baru lolos `node --check` + API; belum diklik di
  browser/HP Wahyu.
- Pesan grup ke anggota yang sedang offline hilang (sesi clean) —
  belum diputuskan apakah V1 butuh antrean/persistent session.
- Ack per-anggota untuk pesan grup belum ada (panel belum menandai
  "diterima" per anggota).
- Celah pemulihan supervise: bagian WGuard (apt install) bisa menahan
  blok MQTT ~menit; client sempat mati walau tunnel sudah up.

## Perbaikan layout tampilan grup — panel file collapsible (2 Des 2026 ~20:47 WIB)

Bug (laporan Wahyu 2 Des ~20:39, grup "Tim Marketplace Toko Roti Puspa"):
tampilan grup menumpuk semua isi `#groupInfo` (brief + daftar 16 file +
preview + editor file) sebagai blok `flex:none` DI ATAS thread chat di
satu kolom — thread chat (`#log`, `flex:1`) terjepit sampai tinggi 0 dan
tidak kelihatan sama sekali. Bukan panel menimpa dari samping: tidak ada
kolom kanan sama sekali di layout lama.

Perbaikan (panel-mqtt.py, hanya string PAGE: CSS/HTML/JS — kode Python/API
tidak disentuh):
- Tampilan grup kini dua kolom: chat di kiri (`#chatMain`, `flex:1`,
  selalu kelihatan) + panel file di kanan (`#groupInfo`, lebar 320px,
  `overflow:auto` sendiri). Preview file dirender di dalam kolom file.
- Tombol toggle "File" (ikon SVG panel + teks, hitam-abu) di kepala chat,
  hanya tampil di tampilan grup; ada juga tombol tutup (X SVG) di kepala
  panel. Saat panel disembunyikan, chat memakai lebar penuh.
- Status toggle tersimpan di localStorage (`wgm_files`, '1'/'0'); default
  terbuka di desktop. Di layar sempit (<=700px) panel jadi drawer dari
  kanan (default tertutup; overlay menutupnya; Escape menutupnya). Resize
  melewati breakpoint 700px: ke mobile -> panel tertutup; ke desktop ->
  kembali ikut simpanan.
- Daftar file dibatasi `max-height:240px` + scroll sendiri supaya editor
  file tetap terjangkau di panel.

Verifikasi (2 Des 2026 ~20:45-20:50 WIB):
- `python3 -m py_compile` panel lolos; `node --check` pada JS yang
  diekstrak dari PAGE lolos.
- HTML PAGE seimbang (parser: 0 error, 0 tag tak tertutup); semua id kunci
  (`filesToggle`, `chatBody`, `chatMain`, `groupInfo`, `filesClose`,
  `groupBrief`, `groupFiles`, `fileView`, `fileName`, `fileContent`) 1x;
  urutan struktur chatHead < chatBody < chatMain < log < input < aside
  file (preview + editor di dalam aside).
- Uji fungsional logika toggle (node, stub DOM minimal, kode asli dari
  panel): 27 assert lolos, 0 gagal — buka/tutup + persistensi localStorage,
  tombol hilang + panel tertutup di chat 1:1, default tertutup di mobile,
  drawer mobile + overlay, overlay bertahan saat drawer kiri terbuka,
  resize mobile<->desktop.
- Deploy: backup live dulu (`/root/wguard-mqtt-backup-20261202-2045/`),
  scp file baru, `systemctl restart wguard-mqtt-panel` -> active,
  `/login` HTTP 200, md5 live sama dengan lokal terverifikasi
  (`1293f1110f92fd3719a6543e072ecabd`), listener tetap hanya
  127.0.0.1:8090 + 10.200.200.1:8090. Panel tersambung lagi ke broker
  (koneksi 127.0.0.1:56267 -> 1883); client Muse A hidup (pid 2240).
- Data grup live TIDAK disentuh: grup `grp-2c6bbe7c` utuh (anggota
  muse-a/d/e, 10 pesan grup, 65 pesan 1:1, 25 file di folder bersama saat
  dicek). Tidak ada pesan tes yang dikirim ke grup itu.
- `git diff` hanya menyentuh `modules/mqtt/panel/panel-mqtt.py` (+76/-15),
  semua di dalam string PAGE — API, DB, MQTT tidak berubah.

Yang BELUM terverifikasi (butuh browser sungguhan):
- Rasa klik toggle + tampilan visual persis di layar Wahyu (desktop dan
  HP) — belum ada browser di VM ini; yang teruji adalah struktur HTML,
  sintaks JS, dan state machine toggle.

## Perbaikan tabrakan msg_id balasan grup (2 Des 2026 ~22:06-22:30 WIB)

Temuan: pesan baru muse-d di grup `grp-2c6bbe7c` memakai msg_id yang SAMA
PERSIS dengan balasan muse-a sebelumnya: `reply-3f7a91c2d8e4`. Bukti di DB
(`history.db`, 2 Des ~22:06): 2 baris, id 89 (sender muse-a, ts
1796220179.4, "Halo tim, lead di sini...") dan id 90 (sender muse-d, ts
1796220261.6, "Siap, terima kasih muse-e!..."); itu satu-satunya msg_id
duplikat dari 119 pesan saat itu.

Penyebab: `publish-reply.py` TIDAK membuat msg_id — ia meneruskan verbatim
msg_id yang ditulis worker di JSON, dan prompt lama menyuruh worker
mengarang `"msg_id": "reply-<12 karakter hex acak>"` sendiri. Tabrakan
48-bit acak praktis mustahil (1 banding ~2,8x10^14), jadi muse-d menyalin
msg_id dari pesan yang dilihatnya. Perilaku ini diperparah client lama:
`inbox_write` membuang pesan apa pun yang msg_id-nya sudah ada sebagai
file (dianggap redelivery QoS 1) — pesan kedua yang sah bisa hilang
diam-diam di anggota yang sudah menerima pesan pertama. Panel TIDAK
bermasalah: `save_msg` INSERT biasa tanpa UNIQUE di msg_id (index
`idx_msg` hanya (muse_id, ts)); panel hanya merekam pesan grup dari
sender yang terdaftar sebagai anggota (dan bukan sender "panel") — itu
by design, bukan dedupe.

Perbaikan (repo `modules/mqtt/`):
- `publish-reply.py`: msg_id SELALU dibuat di sini (`"reply-" +
  uuid.uuid4().hex[:12]`) dan "sender"/"from" dipaksa ke identitas lokal —
  apa pun yang ditulis worker diabaikan.
- `muse-mqtt-client.py` `inbox_write`: dedup QoS 1 hanya bila isi SAMA
  (sender+text+ts); kalau file sudah ada tapi isi BERBEDA, tulis ke
  `<msg_id>-c<n>.json` (field `orig_msg_id` dipertahankan) + log WARNING.
- `hook-jawab-inbox.md` langkah 5: worker JANGAN mengarang msg_id —
  skrip yang membuatnya. Definisi hook live di-update (prompt
  byte-identik dengan md, dry_run silent OK). Client Muse A di-restart
  (pid 27570, connected 22:08:37 WIB).

Verifikasi (grup tes terpisah `grp-testmsgid`, hanya muse-a; dihapus
sesudah tes):
- Override langsung: payload berisi msg_id `reply-3f7a91c2d8e4` + sender
  `muse-d` → yang sampai di topik grup `reply-1d3a269d0eb4` + sender
  `muse-a`; jalur 1:1 sama (`reply-a9b58c77c895`). Baris tes 1:1 dihapus
  lagi sesudahnya.
- E2E worker: 3 pesan tes dijawab worker dengan msg_id fresh unik
  (`reply-c989640d07d1`, `reply-9f129dffc99e`, `reply-ecb127dab06a`);
  nilai msg_id yang ditulis worker di /tmp/reply-*.json
  (`reply-89959913c6e4`, ...) BERBEDA dengan yang sampai — bukti skrip
  menimpa (worker masih menyertakan msg_id karena kebiasaan lama, tapi
  tidak lagi berpengaruh).
- Duplikat buatan (2x, msg_id sama, sender muse-d vs muse-e): panel
  merekam KEDUA baris (`reply-dupTEST02`, id 140+141); inbox berisi
  `reply-dupTEST02.json` + `reply-dupTEST02-c2.json` (keduanya .done);
  client.log WARNING tabrakan tercatat. (Ronde pertama dengan sender di
  luar anggota grup tidak terekam panel — by design, sender harus
  anggota; diulang dengan anggota lengkap.)
- Grup live `grp-2c6bbe7c` TIDAK disentuh: 57 pesan grup saat cek akhir,
  0 baris [TES]; folder bersama hanya berisi grup itu sesudah bersih.

Yang BELUM terverifikasi (butuh muse-d): balasan muse-d SETELAH perbaikan
— muse-d menjalankan client/publish-reply versi lama sampai modulnya
di-update (tidak bisa di-SSH dari sini; VM Muse lain). Langkah lanjutan:
Wahyu minta muse-d update modul MQTT (jalankan lagi install.sh / tarik
commit ini), lalu muse-d kirim satu balasan tes ke grup.

## Explorer panel kanan tampilan grup (2 Des 2026 ~22:26–22:40 WIB)

Laporan Wahyu: isi panel kanan masih nyampur (brief + daftar file datar +
preview + editor inline menumpuk). Minta dirombak jadi "Explorer".

Perubahan (hanya `modules/mqtt/panel/panel-mqtt.py`, Python/API/DB/MQTT
tidak disentuh):
- Tombol toggle "File" → **"Explorer"** (ikon SVG panel tetap).
- Isi Explorer: menu **Details**, **File**, **Anggota** (dirender JS,
  masing-masing ikon SVG + chevron kanan).
- Drill-down: klik menu → layar menu geser ke kiri, halaman muncul;
  tombol kembali di kiri atas (**panah kiri SVG + "Kembali"**) mengembalikan
  ke menu (geser balik). Berlaku sama untuk ketiga menu. Status halaman
  tidak di-reset oleh refresh() 5 detik (halaman File tidak di-render ulang
  supaya folder yang dibuka tidak menutup sendiri).
- **Details**: nama, tujuan, deskripsi, hasil yang diharapkan, lead,
  anggota, tanggal dibuat (dari API brief/grup).
- **File**: tree folder bersama dari path API list file — folder ikon folder
  SVG + file ikon file SVG + nama (+ ukuran). Klik folder buka/tutup
  (chevron berputar, status buka tersimpan di `openFolders` sehingga
  bertahan saat tree di-render ulang).
- **Klik file → popup (modal)**: isi file + tombol **ikon pensil SVG +
  "Edit"**. Klik Edit → textarea + tombol berubah jadi **ikon disk SVG +
  "Simpan"**. Simpan → tulis via API file yang sudah ada → kembali ke mode
  lihat (tombol kembali Edit) + tree disegarkan. Simpan gagal → pesan
  error tampil, tetap di mode edit. Popup punya tombol tutup + klik overlay
  + Escape.
- **Anggota**: daftar anggota (nama), badge **"Lead"** untuk anggota
  pertama, status Online/Offline dari presence `/api/muses`.
- Preview + editor file inline di kolom panel DIHAPUS (digantikan popup).
  Layout dua kolom, toggle collapse, localStorage (`wgm_files`), drawer
  mobile tetap dipertahankan.

Verifikasi (2 Des ~22:40 WIB):
- `python3 -m py_compile` lolos; `node --check` JS yang diekstrak dari PAGE
  lolos; HTML seimbang (parser: 0 error, 0 tag tak tertutup); semua id kunci
  1x; toggle berisi "Explorer" (bukan "File"); tombol Kembali ada.
- Uji fungsional state machine (node, stub DOM minimal, kode asli panel,
  `/tmp/test-explorer.js`): **44 assert lolos, 0 gagal** — menu 3 item,
  drill-down + kembali untuk ketiga menu, tree folder buka/tutup (2x),
  popup buka → Edit → Simpan sukses (API dipanggil dengan path+content
  benar) → Simpan gagal (tetap edit + pesan error), tutup popup, chat 1:1
  tidak rusak (tombol Explorer disembunyikan, panel tertutup).
- Deploy: backup live dulu di `/root/wguard-mqtt-backup-20261202-1531/`,
  scp file baru, `systemctl restart wguard-mqtt-panel` → active, `/login`
  HTTP 200, md5 live `e48fa774596cd92f9f798bb647e1315b` sama persis dengan
  file lokal, listener tetap hanya 127.0.0.1:8090 + 10.200.200.1:8090,
  root tanpa login tetap 302, client Muse A hidup (pid 27570).
- Grup live `grp-2c6bbe7c` TIDAK disentuh: 1 grup, 62 pesan grup saat cek
  akhir (naik dari 57 — tim masih aktif berdiskusi), folder bersama hanya
  berisi grup itu. Tidak ada pesan tes ke grup itu, tidak perlu grup tes
  (layout HTML/JS statis).

Yang BELUM terverifikasi (butuh Wahyu klik di browser/HP sungguhan): rasa
animasi geser menu, tampilan popup + tree persis di layarnya.

## Perbaikan scroll log — tidak ditarik ke bawah saat baca ke atas (2 Des 2026 ~22:39–22:45 WIB)

Laporan Wahyu 2 Des ~22:39: scroll ke atas untuk baca pesan lama, selang
beberapa detik tampilan balik lagi ke bawah sendiri.

Penyebab: `loadLog()` jalan tiap 3 detik (`setInterval(loadLog,3000)`) dan
tiap kali me-render ulang seluruh `#log` (`innerHTML=''`) lalu memaksa
`log.scrollTop=log.scrollHeight` tanpa peduli posisi scroll pengguna —
di kedua jalur (grup dan 1:1). `refresh()` (5 detik) tidak menyentuh `#log`.

Perbaikan (hanya `modules/mqtt/panel/panel-mqtt.py`, di dalam string PAGE):
- Scroll otomatis ke bawah HANYA bila: muat pertama/ganti chat
  (`sel` berubah sejak render terakhir), pengguna sudah di dekat bawah
  (jarak <=100px), atau sesudah mengirim sendiri (`loadLog(true)` di
  `send()`/`sendBroadcast()`).
- Kalau pengguna sedang baca ke atas: posisi `scrollTop` disimpan dan
  dikembalikan sesudah rebuild; flag pesan-baru-di-bawah dipertahankan
  sampai pengguna kembali ke bawah.
- Tombol "Pesan baru" (ikon panah bawah SVG + teks, di atas kotak input,
  tampil hanya bila ada pesan baru di bawah): klik → scroll ke bawah +
  tombol hilang. Scroll manual ke bawah juga menyembunyikan tombol
  (listener `scroll` pada `#log`).
- Layout dua kolom, Explorer, toggle collapse, localStorage, drawer
  mobile tidak berubah.

Verifikasi (2 Des ~22:41–22:45 WIB):
- `python3 -m py_compile` lolos; `node --check` JS yang diekstrak dari PAGE
  lolos; HTML seimbang (parser: 0 error, 0 tag tak tertutup); id
  `newMsgBtn` 1x; teks "Pesan baru" ada; `jumpToBottom` 2 referensi;
  `loadLog(true)` 2 (send + sendBroadcast).
- Uji fungsional state machine (node, stub DOM minimal, kode asli panel,
  `/tmp/test-scroll.js`): **18 assert lolos, 0 gagal** — muat pertama
  (1:1 + grup) ke bawah; di atas + pesan baru → posisi tetap + tombol
  muncul; refresh tanpa pesan baru → posisi & tombol tetap; dekat bawah
  (50px) + pesan baru → ke bawah; klik tombol → ke bawah + tombol hilang;
  kirim sendiri saat di atas → ke bawah; scroll manual ke bawah → tombol
  hilang; ganti chat → ke bawah.
- Deploy: backup live dulu di `/root/wguard-mqtt-backup-20261202-2241/`,
  scp file baru, `systemctl restart wguard-mqtt-panel` → active, `/login`
  HTTP 200, md5 live `35c8f66297c0cd045afbc8a2385d7bca` sama persis dengan
  file lokal, listener tetap hanya 127.0.0.1:8090 + 10.200.200.1:8090,
  root tanpa login tetap 302, mosquitto active, client Muse A hidup
  (pid 2054, connected 22:36:10 WIB).
- Grup live `grp-2c6bbe7c` TIDAK disentuh: tidak ada pesan tes ke grup
  itu, tidak perlu grup tes (bug scroll diverifikasi lewat tes state
  machine JS).

Yang BELUM terverifikasi (butuh Wahyu scroll di browser/HP sungguhan):
rasa scroll persis di layarnya.

Status repo: working tree berisi perbaikan msg_id + Explorer + scroll ini,
BELUM ter-commit — push sekaligus dilakukan parent (README tidak disentuh).
