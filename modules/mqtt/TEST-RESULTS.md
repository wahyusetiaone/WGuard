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

## Pesan media + polling grup V1 (3 Des 2026 ~23:51–00:10 WIB)

Permintaan Wahyu 3 Des 06:38: chat bisa kirim gambar/video/audio (1:1 dan
grup), dan grup bisa polling. Desain: media TIDAK dikirim biner lewat
MQTT — file di-upload dulu ke panel via HTTP, disimpan di Cloud D, lalu
yang lewat MQTT hanya referensi (URL + metadata). Batas ukuran **25 MB
per file** (didokumentasikan di UI + di sini); file lebih besar ditolak
dengan pesan jelas.

Perubahan (repo `modules/mqtt/`, 4 file, +849/-48 terhadap `13831cc`):
- Panel `panel/panel-mqtt.py`:
  - Backend: `MEDIA_DIR` (`/var/www/wguard-mqtt/media`, env
    `WGUARD_MQTT_MEDIA_DIR`), `MEDIA_MAX_BYTES` 25 MB, `MEDIA_BASE_URL`
    (`http://10.200.200.1:8090`, env `WGUARD_MQTT_PANEL_URL`),
    `MEDIA_EXTS` (gambar jpg/jpeg/png/gif/webp/bmp/svg; video
    mp4/webm/mov/mkv/avi; audio mp3/wav/ogg/oga/m4a/flac/opus).
    Kolom baru `messages.meta` (JSON) + tabel `polls` (id, group_id,
    question, options JSON, created_by, created_at, closed) +
    `poll_votes` (poll_id, voter, option_index, ts, PK poll_id+voter).
    `save_msg(..., meta=)`, history menyertakan meta; `delete_group`
    ikut menghapus polls/votes.
  - Helper media: `media_kind_for`, `safe_media_name` (anti path
    traversal), `save_media_bytes` → `MEDIA_DIR/<id>/<nama-aman>/`,
    `media_file_path` (tolak traversal), `valid_media_meta`
    (validasi ulang ke disk — meta palsu/file hilang → 400).
  - Helper polling: `create_poll`, `get_poll`, `get_polls`
    (counts/votes/total), `record_vote` (INSERT OR REPLACE — satu
    suara per voter, bisa diubah; tolak closed/invalid/bukan anggota),
    `close_poll` (tutup sekali saja yang mengumumkan).
  - Auth: `mqtt_basic_authed` (HTTP Basic kredensial MQTT dari
    mqtt-cred.json) + `authed_or_mqtt` untuk endpoint media saja.
  - `publish`/`publish_group` menerima `meta` dan menyertakannya di
    payload MQTT; `on_message` membaca `meta.kind` (`text`/`media`/
    `poll`/`vote`): 1:1 simpan meta; grup `vote` → `record_vote` saja
    (tanpa bubble chat), `poll` dari Muse diabaikan, media/teks disimpan
    dengan meta.
  - Route: `GET /media/<id>/<file>` (sesi panel ATAU MQTT Basic, 401
    bila tidak ada; dukung satu Range `bytes=` untuk seek);
    `POST /api/upload` (multipart field `file`, 413 bila Content-Length
    > 26 MB, balas `{"ok": true, "media": meta}`);
    `GET/POST /api/groups/<gid>/polls`;
    `POST /api/groups/<gid>/polls/<poll_id>/vote` (voter 'panel');
    `POST .../close` (closed=1, umumkan "Polling ditutup: <pertanyaan>"
    ke grup hanya saat pertama kali ditutup); `POST /api/chat/<id>`,
    grup `/messages`, `/api/broadcast` menerima `meta` opsional
    (divalidasi `valid_media_meta`, 400 bila palsu; teks boleh kosong
    bila ada media).
  - UI: tombol lampiran (ikon penjepit SVG) + file input tersembunyi
    (`accept="image/*,video/*,audio/*"`) + bar lampiran (nama + ukuran
    + error + X) di baris input; tombol "Polling" (grup saja); modal
    polling (pertanyaan + opsi dinamis tambah/hapus, min 2 maks 10);
    JS `pendingFile`/`pendingMedia`, `uploadPending()` (FormData →
    /api/upload), `send()`/`sendBroadcast()` upload dulu baru kirim
    `{text, meta}`; `loadLog` me-render media (gambar thumbnail +
    link buka penuh, `<video controls>`, `<audio controls>`, nama +
    ukuran via `mediaEl`) dan kartu polling (`pollCardEl`: pertanyaan,
    per-opsi jumlah + nama voter + tombol vote (yang sudah dipilih
    panel bertanda "Dipilih"), bar, total, badge tertutup, tombol
    "Tutup polling"; polling diambil per loadLog grup);
    `votePoll`/`closePoll` POST lalu `loadLog()`; Escape + klik-di-luar
    menutup modal polling.
  - Perbaikan MIME (ketemu saat E2E): `mimetypes` di Cloud D tidak
    kenal `.wav`/`.mp4` dan curl `-F` mengirim `application/octet-stream`
    — helper baru `mime_for` + peta `MEDIA_MIME` (ekstensi yang
    didukung selalu punya MIME benar); dipakai di `save_media_bytes`,
    `valid_media_meta`, dan penyajian `/media/*` (Content-Type).
- Client `muse-mqtt-client.py`: `download_media()` (HTTP lewat SOCKS5
  wgtcp untuk 10.200.200.1, langsung untuk 127.0.0.1, Basic auth kredensial
  MQTT, allowlist host hanya 10.200.200.1:8090 / 127.0.0.1:8090, cap
  25 MB); `_handle_media()` download di thread latar (supaya download
  25 MB ~20 detik lewat tunnel tidak memblokir loop MQTT) lalu tulis
  inbox JSON dengan `local_path` (ke `inbox/<msg_id>.<ext>`) atau
  `download_error` (pesan TETAP ditulis, tidak pernah dibuang), lalu ack
  1:1; `on_message` membaca `meta.kind`: grup `vote` diabaikan (panel
  yang merekam), grup `poll` + media masuk inbox, 1:1 media juga lewat
  thread.
- `publish-reply.py`: dukung `"media_file"` di JSON balasan — upload file
  lokal ke panel `/api/upload` via SOCKS multipart + MQTT Basic auth
  (cek 25 MB, exit 1 bila gagal), set `payload["meta"]`, caption default
  nama file; docstring diperbarui.
- `hook-jawab-inbox.md`: langkah 3 — sadar `meta.kind` (media: buka
  `local_path` — lihat gambar, dengar/transkripsi audio, tonton/baca
  frame video — baru jawab; tanpa `local_path` sebutkan dan jawab dari
  metadata/URL; poll: baca poll_id + pertanyaan + opsi di `meta`);
  langkah 5 — vote (JSON `meta: {kind: vote, poll_id, option_index}` +
  group_id/members/brief, tanpa text) dan kirim media balik
  (`"media_file": "<path lokal>"`, 25 MB, gagal upload → JANGAN tandai
  `.done`); protokol grup butir h — Polling grup (vote SATU kali dengan
  preferensi asli, boleh abstain, jangan vote dua kali, ubah suara =
  satu vote baru pengganti, jangan buat polling kecuali diminta).
  Header md dikoreksi: poll interval 30 → 5 detik (sesuai keputusan
  Wahyu 3 Des pagi — hook live tetap `poll_interval_secs: 5`).

Verifikasi:
- `python3 -m py_compile` ketiga file Python lolos; `node --check` JS
  yang diekstrak dari PAGE lolos; HTML seimbang (0 error, 0 tag tak
  tertutup); id kunci (`fileInput`, `attachBtn`, `attachBar`, `pollBtn`,
  `pollModal`, `pollQ`, `pollOpts`, `pollErr`, `newMsgBtn`, ...) 1x.
  Skrip cek: `~/workspace/wg-panel/check-panel.py` (persisten).
- Uji fungsional state machine JS (node, stub DOM minimal, kode asli
  panel, `~/workspace/wg-panel/test-media-poll.js`): **46 assert lolos,
  0 gagal** — attach (nama/ukuran tampil, >25 MB ditolak + pesan error),
  kirim media 1:1 (upload FormData → POST chat dengan meta), render
  gambar (img src=media_path + link buka penuh), audio/video element
  (+ controls), kartu polling grup (pertanyaan, jumlah suara, nama
  voter, total, tombol Pilih/Dipilih, vote → POST, tutup → POST,
  video grup), modal buat polling (2 opsi awal, tambah opsi, submit
  2 opsi (yang kosong dibuang), error bila 1 opsi + modal tetap
  terbuka), tombol Polling sembunyi di 1:1, broadcast media.
- Deploy panel: backup live dulu
  (`/root/wguard-mqtt-backup-20261203-media-poll/`, panel lama md5
  `35c8f66297c0cd045afbc8a2385d7bca`), scp, `systemctl restart
  wguard-mqtt-panel` → active, `/login` 200, md5 live
  `b19cd56b5fc662e907a7d97206b711cf` sama dengan repo, listener tetap
  hanya 127.0.0.1:8090 + 10.200.200.1:8090. Skema DB terverifikasi:
  tabel `polls` + `poll_votes` terbentuk, kolom `messages.meta` ada.
  Redeploy kedua untuk perbaikan MIME (backup
  `/root/wguard-mqtt-backup-20261203-mime/`): md5 live
  `718a37a36dc0b087d338f9a557f327f8` sama dengan repo.
- Client Muse A di-restart dengan kode baru (pid 49628, connected as
  muse-a 23:51 WIB); definisi hook live di-update via `hooks.update`
  (prompt baru byte-identik dengan md kecuali newline akhir,
  `poll_interval_secs: 5` TETAP, enabled, script + delivery sama),
  `dry_run` silent ("tidak ada pesan panel baru").
- E2E live (grup tes terpisah `grp-2abe0485`, anggota hanya muse-a,
  dibuat 23:54 WIB, dihapus sesudah tes):
  - Upload gambar (2.909 byte, `tes-gambar.png` — latar biru, lingkaran
    merah, teks kuning "TES MEDIA 123"), audio WAV 176.478 byte (nada
    440 Hz, 2 detik), video MP4 10.904 byte (testsrc 320x240, 2 detik)
    via `/api/upload` (MQTT Basic auth) → meta lengkap (media_id,
    media_path, media_url). File 26 MB → **413** ditolak.
  - Pesan media sampai ke inbox Muse A dengan file ter-download dan
    md5 SAMA PERSIS dengan aslinya (gambar `.png`, audio `.wav`,
    video `.mp4`, gambar grup `.png`); `local_path` terisi, tanpa
    `download_error`. Pesan polling sampai ke inbox grup dengan meta
    lengkap (poll_id, question, options).
  - Worker menjawab SEMUA (`.done` semua): kontrol teks 1:1 → "kontrol
    ok"; gambar 1:1 → "latar belakang biru, ada lingkaran merah besar
    di tengah, dan di bawahnya ada tulisan kuning 'TES MEDIA 123'"
    (BENAR melihat gambar); audio 1:1 → "nada murni 440 Hz (nada A)
    yang konstan selama 2 detik — bukan suara orang bicara" (BENAR
    mendengar); video 1:1 → "pola test color bars ... 2 detik, 320x240
    ... angka penghitung ... 0 lalu 1" (BENAR menonton); gambar grup →
    deskripsi yang sama benarnya.
  - Polling "Warna apa yang paling cocok untuk logo toko roti?"
    (Merah/Biru/Hijau): panel vote Biru (index 1) → tercatat; worker
    muse-a vote Merah (index 0) — counts [1,1,0], total 2, nama voter
    tampil. Ubah suara panel Biru → Hijau → counts [1,0,1], total
    tetap 2 (suara lama digantikan). Tutup polling → vote API sesudah
    tutup **400**; vote MQTT sesudah tutup (via publish-reply.py,
    muse-a option 2) → counts tetap [1,0,1] (ditolak panel).
  - Media Muse → panel: `publish-reply.py` dengan
    `"media_file": "<path lokal>"` → upload (media_id baru
    `771031102abd`) + publish → panel merekam pesan media di history
    1:1 dengan meta lengkap.
  - Perbaikan MIME terverifikasi: upload WAV sesudah redeploy →
    mime `audio/wav` (sebelumnya `application/octet-stream`); GET
    Range `/media/.../tes-nada.wav` → 206, `Content-Type: audio/wav`,
    `Accept-Ranges: bytes`; media tanpa auth → **401**.
  - Bersih-bersih: grup tes dihapus (DELETE → `{"ok": true}`; polls 0,
    pesan grup 0, grup 0, folder grup hilang); 8 direktori media tes
    dihapus dari `/var/www/wguard-mqtt/media/`.
- Insiden saat E2E (bukan bug fitur — VM ke-recycle ~23:55 WIB):
  tunnel wgtcp + client mati + `/tmp` terhapus (skrip tes/check di
  `/tmp` hilang; skrip yang penting sudah dipindah ke `~/workspace/`).
  `supervise.sh` memulihkan wgtcp (socks 200) + client (pid 3091,
  connected). Worker yang sedang menangani batch tetap menyelesaikan
  semua balasan (`.done` semua) — tidak ada pesan yang hilang karena
  client sudah menerima semuanya sebelum recycle. Pelajaran: simpan
  skrip tes di `~/workspace/`, bukan `/tmp`.

Yang BELUM terverifikasi (butuh browser/HP sungguhan):
- Rasa pemutar media (thumbnail, video/audio controls) dan tampilan
  kartu polling persis di layar Wahyu — yang teruji adalah struktur
  HTML, sintaks JS, state machine (46 assert), dan E2E API + worker.
- Polling di grup multi-anggota live (muse-d/e masih modul lama;
  vote mereka belum teruji ujung-ke-ujung).

Hal terbuka:
- Tidak ada expiry polling (polling hanya bisa ditutup manual).
- Tidak ada garbage collection media: file upload yang tidak pernah
  dipakai (mis. upload gagal kirim) tetap di `/var/www/wguard-mqtt/media/`.
- Polling hanya di grup (bukan 1:1) — by design.

Status repo: working tree berisi media + polling ini (4 file di atas),
BELUM ter-commit — push dilakukan parent (README tidak disentuh).

## Group hold + @-mentions V1 (3 Des 2026 ~07:05–07:27 WIB)
Fitur: (A) grup bisa di-hold (chat dijeda; status retained di MQTT);
(B) @-mention (@all / @muse-a..e, underscore → hyphen, case-insensitive)
— hanya Muse yang disebut yang dibangunkan.

### Yang dibangun
- Panel (`panel/panel-mqtt.py`):
  - DB: kolom `held` (0/1) + `held_by`/`held_at` di `groups` (migrasi
    saat start, pola PRAGMA seperti sebelumnya); `create_group` kini
    mengembalikan field hold (grup baru held=False).
  - `parse_mentions(text)` → (mentions, has_all); @all menang atas
    mention spesifik; mention ke id tak dikenal diabaikan.
  - `set_group_hold(gid, held, by)` + `publish_hold_status(group)`
    (retained ke `wguard-mqtt/group/<id>/status` {held, by, ts}).
  - `publish_group`: pesan biasa ke grup di-hold → `ValueError`
    ("Grup sedang di-hold — pesan tidak dikirim"); pengumuman sistem
    (kind system) tetap lolos; @mention di-parse → field `mentions`
    di payload + meta (disaring ke anggota grup; kosong → kirim normal).
  - `on_connect`: publish ulang semua status hold (retained) saat
    (re)connect. `on_message`: backstop — pesan Muse ke grup di-hold
    TIDAK direkam di thread (vote tetap direkam); pengumuman hold/unhold
    dari panel tidak sampai ke cabang ini (sender panel di-skip).
  - API: `POST /api/groups/<id>/hold` dan `/unhold` (set hold +
    publish retained + pengumuman sistem "Grup di-hold" / "Grup dibuka
    kembali" ke thread). `POST .../messages` saat hold → **403** dengan
    error jelas; `POST .../polls` saat hold → **403**; vote panel saat
    hold tetap **200**. Tutup polling kini mengumumkan sebagai sistem
    (kind system). `DELETE` grup membersihkan retained status hold.
  - UI: tombol Hold/Unhold di header grup (label berubah), badge
    "DI-HOLD", notice "Grup sedang di-hold" + tombol "Buka hold", input
    nonaktif + placeholder "Grup sedang di-hold" saat hold; status
    "DI-HOLD"/"Aktif" di halaman Details Explorer. Pesan sistem di-render
    sebagai baris tengah abu (`.sysmsg`), bukan bubble. @mention di teks
    thread disorot sebagai chip (`.mention`, tebal + latar beda).
    Autocomplete @ saat mengetik di kotak pesan grup: dropdown @all +
    anggota (filter saat ketik; klik / ArrowDown+Enter / Tab menyisipkan
    "@muse-x ").
  - `send()`: guard hold sebelum kirim (tidak panggil API, teks tidak
    hilang, `#sendErr` tampil); bila API mengembalikan 403 (hold di
    antara refresh dan kirim), teks dikembalikan + alasan tampil.
  - Mention di 1:1 tidak dipakai (dikirim normal) — by design.
- Client (`muse-mqtt-client.py`): subscribe `wguard-mqtt/group/+/status`
  (retained); cache hold per grup di memori + file `group-hold.json`
  (ditulis atomik; dimuat saat start → state pulih sesudah restart).
  Pesan grup saat hold DIBUANG (log "di-hold — pesan ... dibuang"),
  kecuali pengumuman hold/unhold dari panel (kind system, sender panel).
  @mention: payload `mentions` tanpa "all" dan tanpa id sendiri →
  pesan TIDAK ditulis ke inbox (log keputusan filtering). Docstring
  diperbaiki (poll hook 30 → 5 dtk; path home, bukan ~/workspace).
- `publish-reply.py`: `parse_mentions` dari teks balasan (otomatis,
  worker cukup menulis "@muse-e ..." natural); `mentions` di-inject ke
  payload (disaring ke members; @all → ["all"]; kosong → tanpa field).
  Cek hold dari cache `group-hold.json` SEBELUM connect: grup di-hold
  → TOLAK exit 2 ("group ... sedang di-hold — balasan tidak dikirim").
  Pengecualian: vote + pengumuman sistem tetap boleh.
- Prompt hook (`hook-jawab-inbox.md`): langkah 3 (saat hold hanya
  pengumuman sistem yang masuk — baca saja, jangan balas), langkah 5
  (@mention + penolakan exit 2 saat hold), protokol grup butir i (hold)
  dan j (@mention). Interval di header sudah 5 dtk (benar).
- Cek statis diperbarui: `check-panel.py` kini memeriksa id baru
  (holdBtn, holdBadge, holdNotice, sendErr, mentionBox, inputWrap)
  + string baru (DI-HOLD, Buka hold, Grup sedang di-hold,
  appendTextWithMentions, applyHoldUI, toggleHold, showMentionBox,
  insertMention, mentionCandidates, sysmsg, parse_mentions,
  set_group_hold, publish_hold_status).

### Tes (semua lolos)
- Cek statis: `py_compile` 3 file Python + `node --check` JS PAGE +
  HTML seimbang (0 error, 0 unclosed) — `check-panel.py` SEMUA LOLOS.
  (Satu peringatan SyntaxWarning `\-`/`\s` di PAGE dibersihkan: regex JS
  kini tanpa backslash — `[_-]` dan `.trim()`/`.trimStart()`.)
- Tes fungsi Python `test-hold-mention.py`: **47/47** — parse_mentions
  (6), hold + publish_group (12), on_message backstop (5, termasuk vote
  saat hold tetap direkam), client hold state + filtering (17, termasuk
  state pulih dari file), publish-reply parse + group_hold_state (7).
- Tes state machine JS `test-hold-mention.js`: **61/61** — highlight
  mention (6), applyHoldUI (14), toggleHold API (7), render thread
  sistem + mention (7), guard send() saat hold + 403 (9), autocomplete
  @ (13), Details status hold (2).
- Tes HTTP instans panel lokal `test-hold-mention-http.py` (panel di
  127.0.0.1:18099, DB/auth tes, tanpa broker): **26/26** — login, buat
  grup, hold → 403 kirim + 403 buat polling, vote saat hold 200,
  unhold → kirim 200 + meta mentions tersimpan (@all, @muse_d
  ternormalisasi), hold grup tak dikenal 404, 1:1 tidak terpengaruh.
- E2E live `test-hold-mention-e2e.py` (broker asli + client asli, grup
  tes `grp-b68b58b3` anggota hanya muse-a, pesan `[TES]`): **19/19** —
  status retained held=True/False diterima client (log DI-HOLD/dibuka);
  pesan grup saat hold TIDAK masuk inbox; pengumuman sistem masuk;
  pesan sesudah unhold masuk; @muse-d saja TIDAK masuk inbox muse-a;
  @muse-a / @all / tanpa mention masuk; publish-reply saat hold exit 2
  + stderr "di-hold"; vote saat hold exit 0; publish-reply normal exit 0
  + subscriber menangkap payload dengan mentions ["muse-b"]
  (dari "@muse_b") + sender muse-a.
- Backstop panel live: held=1 di DB → pesan Muse (reply-tes-backstop2)
  TIDAK direkam (0); held=0 → pesan (reply-tes-backstop3) direkam (1).
- Pemulihan state sesudah restart client: retained held=True →
  restart client (pid 36808 → 40408) → `group-hold.json` tetap
  `{"grp-2c6bbe7c": false, "grp-b68b58b3": true}` + log sesudah connect
  menunjukkan retained ter-kirim ulang ("grp-2c6bbe7c status hold:
  dibuka", "grp-b68b58b3 status hold: DI-HOLD", 00:21:06).
- Deploy: backup `/root/wguard-mqtt-backup-20261203-0718/`; panel live
  md5 `cd3197e4150f14279af38f819f26dbe8` = file repo; service
  wguard-mqtt-panel + mosquitto active; /login 200; migrasi kolom
  held/held_by/held_at jalan; grup roti held=0. Client baru pid 40408
  connected sebagai muse-a; supervise OK 07:26:01. Hook definition
  di-update (prompt hold+mention, poll 5 dtk, enabled, delivery tetap
  side chat ini); dry_run silent "tidak ada pesan panel baru".
- Worker hook menjawab semua pesan tes yang masuk inbox (`.done`
  semua, lalu heartbeat dihapus — giliran selesai normal).
- Bersih-bersih: grup tes dihapus (DELETE groups/messages/polls,
  folder grup hilang, retained status dikosongkan → entri grup tes
  hilang dari `group-hold.json` client); file inbox tes dihapus.
  Grup live `grp-2c6bbe7c` TIDAK tersentuh: tetap 62 pesan grup,
  held=0.

### Catatan / efek samping yang perlu diketahui
- Selama E2E, muse-b MEMBALAS pesan tes "[TES] @muse_b tolong
  lanjutkan" (msg_id `reply-9fa6c0e06b09`, 00:20:35 WIB, di chat 1:1
  muse-b — bukan di grup): "Lanjut, saya di sini. Tes diterima — mau
  dilanjutkan ke apa?" Ini bukti mention @muse-b sampai ke muse-b dan
  membangunkannya (modul muse-b masih lama, tanpa filter mention, dan
  balasannya lewat 1:1 bukan grup). Pesan itu DIBIARKAN (balasan asli
  Muse, bukan data tes) — total pesan DB jadi 174 (sebelumnya 173).
- Selama tes, `pkill -f "panel-mqtt.py"` sempat membunuh shell sendiri
  (pola literal di perintah — gotcha yang sudah didokumentasikan);
  sesudah itu kill selalu via PID.

Yang BELUM terverifikasi (butuh browser/HP sungguhan atau muse-d/e):
- Rasa klik tombol Hold/Unhold, badge DI-HOLD, notice, dropdown @
  autocomplete, dan chip mention persis di layar Wahyu — yang teruji
  adalah struktur HTML, sintaks JS, state machine (61 assert), dan
  E2E API + MQTT.
- Pengiriman mention positif ke muse-d live (muse-d/e masih modul lama;
  muse-b terbukti menerima @muse-b dan membalas, tapi lewat 1:1).

Hal terbuka:
- Autocomplete @ TIDAK ditunda — sudah termasuk (klik/ArrowDown+Enter/Tab).
- Tidak ada expiry hold (hold hanya dibuka manual).
- Hold hanya untuk grup (bukan 1:1) — by design.

Status repo: working tree berisi hold + @mention ini (4 file di atas)
+ menu lampiran (di bawah), BELUM ter-commit — push dilakukan parent
(README tidak disentuh).

## Menu lampiran (Image/Video/Audio/Doc/Polling) + dukungan dokumen (3 Des 2026 ~07:38–00:47 WIB)

Permintaan Wahyu 3 Des 07:38: tombol Polling jangan berdiri sendiri —
pindah ke dalam menu lampiran. Tombol lampiran jangan langsung membuka
file picker — buka dulu menu pilihan (Image, Video, Doc, Polling);
ketiganya membuka file picker (explorer/gallery) dengan filter yang
sesuai; Polling membuka popup polling. Tambahan Wahyu sesudahnya: Audio
JUGA masuk menu (jadi 5 opsi: Image, Video, Audio, Doc, Polling).

Perubahan (repo `modules/mqtt/`, 2 file, +79/-14 terhadap `4bd0eab`):
- Panel `panel/panel-mqtt.py`:
  - Tombol "Polling" terpisah dihapus (HTML + CSS `#pollBtn` + baris
    `pollBtn` di `applyFilesPanel` + fungsi `onAttachClick` lama).
  - Tombol penjepit kini membuka menu/popover `#attachMenu`
    (`toggleAttachMenu` / `closeAttachMenu` / `updateAttachMenu` /
    `attachMenuPick`): 5 opsi berikon SVG (Image, Video, Audio, Doc,
    Polling). Polling hanya tampil di grup (`updateAttachMenu`, dipanggil
    dari `applyFilesPanel`); disembunyikan di 1:1. Menu tertutup saat opsi
    dipilih, klik di luar menu (listener `document` + `closest`
    `#attachWrap`), atau Escape (masuk ke handler keydown global).
  - `ATTACH_ACCEPT`: image → `image/*`, video → `video/*`,
    audio → `audio/*`, doc → `.pdf,.doc,.docx,.txt,.xls,.xlsx,.ppt,.pptx`
    (satu `input[type=file]` tersembunyi, `accept` diatur dinamis per
    pilihan; default HTML = gabungan keempatnya). Sesudah file dipilih,
    bar lampiran (nama+ukuran+error+X) dan alur kirim tidak berubah.
  - Dokumen (`media_kind` baru `"doc"`): `MEDIA_EXTS["doc"]` (pdf/doc/
    docx/txt/xls/xlsx/ppt/pptx), entri MIME di `MEDIA_MIME` (pdf, msword,
    openxml word/excel/powerpoint, text/plain), fallback MIME di
    `media_kind_for` (pdf/msword/ms-*/openxml/text-plain); `save_media_bytes`
    dan `valid_media_meta` menerima doc tanpa perubahan lain; batas 25 MB
    tetap (pesan error kini menyebut dokumen). `GET /media/<id>/<file>`
    menyajikan doc dengan Content-Type benar + Range (tidak diubah —
    sudah generik via `mime_for`).
  - Render thread (`mediaEl`): doc tampil sebagai kartu file (`.docCard`:
    ikon dokumen SVG + nama + ukuran, link `download` + `target=_blank`)
    — bukan preview inline; tanpa caption ganda (nama+ukuran sudah di
    kartu). Image/video/audio tidak berubah.
  - Modal polling tidak berubah (pertanyaan + opsi, min 2 maks 10).
- Hook `hook-jawab-inbox.md` (+ definisi live via `hooks.update`,
  `poll_interval_secs` tetap 5, enabled, script + delivery sama):
  langkah 3 dan 5 kini menyebut "gambar/video/audio/dokumen" (dokumen
  dibuka/dibaca isinya dari `local_path`); md lokal
  `~/wguard-mqtt/hook-jawab-inbox.md` disinkronkan (substitusi muse-a).
- Client (`muse-mqtt-client.py`) TIDAK diubah: `download_media` generik
  per ekstensi — doc/audio sampai ke `inbox/<msg_id>.<ext>` apa adanya.

### Bukti tes (3 Des 2026, WIB)
- Statis: `check-panel.py` SEMUA LOLOS (py_compile, node --check, HTML
  0 error/0 tak tertutup, id kunci 1x — termasuk `attachWrap`,
  `attachMenu`, `attachMenuPoll` — string menu + `ATTACH_ACCEPT` +
  `docCard`, TIDAK ADA `id="pollBtn"` / `onAttachClick`, MIME .pdf/.docx).
- JS state machine `test-attach-menu.js` (kode asli PAGE, stub DOM +
  `closest()` + perekam listener document): **46/46 assert, 0 gagal** —
  struktur menu (5 opsi, tanpa pollBtn/onAttachClick), buka/tutup,
  `accept` benar per opsi (image/video/audio/doc), klik luar menutup /
  klik dalam tidak, Escape menutup, opsi Polling tampil di grup +
  sembunyi di 1:1, Polling dari menu membuka modal (grup) / tidak (1:1),
  bar lampiran tetap jalan sesudah pilih Doc/Audio, kartu doc (link +
  `download` + nama + ukuran, tanpa caption ganda), regresi gambar.
- Regresi JS: `test-media-poll.js` **46/46** (2 assert pollBtn diperbarui
  ke `attachMenuPoll`), `test-hold-mention.js` **61/61**,
  `test-hold-mention.py` **47/47**.
- HTTP panel lokal `test-attach-menu-http.py` (127.0.0.1:18099, DB/auth
  tes): **42/42 assert, 0 gagal** — upload PDF/DOCX/TXT → 200 +
  `media_kind` doc + MIME benar; WAV → audio/audio/wav; PNG → image;
  EXE → 400 "tidak didukung"; doc 26 MB → 413 (via curl — server
  menutup koneksi sebelum baca body, `http.client` kena BrokenPipe);
  GET media PDF → 200 + Content-Type application/pdf + isi sama persis;
  Range → 206 + Content-Range; tanpa auth → 401 (GET media + upload);
  PAGE berisi menu 5 opsi, tanpa `id="pollBtn"`; pesan grup meta doc
  tersimpan; buat polling via API 200.
- E2E live `test-attach-menu-e2e.py` (grup tes `grp-d3535a76`, hanya
  muse-a; panel via curl + SOCKS5 wgtcp): **28/28 assert, 0 gagal** —
  login 302; upload PDF → doc, WAV 440 Hz 2 detik → audio; pesan doc +
  audio sampai ke inbox muse-a dengan **md5 sama persis**
  (PDF `ca59bc33faf8efb0c45ddfae7a21a65b`, WAV `e9d540c9f319214c9b9f338909bc44ab`);
  polling via API 200 + tampil di GET polls; worker menjawab ketiganya
  (`.done`): balasan menyebut isi dokumen ("789") dan nada 440 Hz,
  vote tercatat (total 1).
- Deploy: backup `/root/wguard-mqtt-backup-20261203-attach-menu/`;
  panel live md5 `16bcca56e10ecf0a3e29272fe516b1d5` = file repo,
  `wguard-mqtt-panel` active, `/login` 200; client Muse A tidak diubah
  (pid 40408, tetap terhubung — log mencatat status hold `grp-2c6bbe7c`
  dibuka sesudah restart panel). Hook `dry_run` silent ("tidak ada pesan
  panel baru").
- Bersih-bersih: grup tes dihapus (grup/pesan/polls/folder, media
  `29b9a3290b9e` + `88bfda2dbdaf` dihapus, file inbox tes dihapus).
  Grup live `grp-2c6bbe7c` TIDAK tersentuh: tetap 62 pesan grup, held=0,
  0 polls. (2 pesan 1:1 muse-c di 00:41–00:42 WIB — "Halo muse" — adalah
  chat Wahyu, bukan dari tes.)

Yang BELUM terverifikasi (butuh browser/HP sungguhan):
- Rasa menu lampiran (popover di atas tombol, ikon tiap opsi) dan kartu
  dokumen persis di layar Wahyu — yang teruji adalah struktur HTML,
  sintaks JS, state machine (46 assert), HTTP (42 assert), dan E2E
  API + MQTT (28 assert).

Hal terbuka:
- Audio kini ADA di menu (5 opsi) — sesuai tambahan Wahyu; endpoint
  upload tidak berubah untuk audio (sudah didukung sejak V1 media).
- Tidak ada perubahan perilaku lain: modal polling, hold, @mention,
  batas 25 MB, dan alur kirim media tidak berubah.

## Hold dipindah ke Explorer > Settings (3 Des 2026 ~08:16–08:21 WIB)

Permintaan Wahyu: kontrol Hold grup masuk ke Explorer, menu Settings.

### Yang diubah (panel saja, fungsi hold TIDAK berubah)
- Menu baru **Settings** di Explorer, sejajar Details / File / Anggota (ikon gear
  SVG `SVG_GEAR`, label "Settings"). Halaman baru `#expSettings` (`renderExpSettings`).
- Halaman Settings V1 berisi kontrol Hold/Unhold (toggle `#holdToggle`, satu-satunya
  kontrol hold) + penjelasan: "Saat di-hold, tidak ada yang bisa chat di grup ini
  sampai dibuka kembali." Label toggle mengikuti status ("Hold" saat aktif,
  "Buka hold" saat di-hold); `applyHoldUI()` me-render ulang halaman Settings
  bila sedang dibuka, dan `renderExplorerCurrent()` menyegarkannya tiap refresh.
- **Tombol Hold/Unhold di header grup DIHAPUS** — tidak ada lagi `holdBtn` di PAGE
  (grep: 0 kemunculan). Badge "DI-HOLD" tetap di header (indikator status).
- Notice saat hold: tombol "Buka hold" diganti "Buka pengaturan" (`openHoldSettings()`)
  — membuka Explorer di halaman Settings, bukan tombol unhold kedua.
- Status hold di halaman Details Explorer tetap tampil (DI-HOLD / Aktif).
- API hold/unhold, retained MQTT `wguard-mqtt/group/<id>/status`, penegakan
  panel/client, pengumuman sistem "Grup di-hold"/"Grup dibuka kembali" TIDAK berubah.

### Bukti tes (3 Des 2026, WIB)
- Statis: `check-panel.py` SEMUA LOLOS (py_compile, node --check, HTML 0 error/
  0 tak tertutup, id kunci 1x termasuk `expSettings`; string Settings/holdToggle/
  SVG_GEAR/renderExpSettings/openHoldSettings/Buka pengaturan/setRow/setNote ada;
  `id="holdBtn"` dan `holdBtn` TIDAK ada).
- JS state machine `test-hold-mention.js` (diperbarui): **75/75 assert, 0 gagal** —
  menu Explorer 4 item (Details, File, Anggota, Settings); klik Settings membuka
  halaman; toggle label Hold/Buka hold mengikuti status; klik toggle memanggil
  POST /hold (wiring onclick teruji); `openHoldSettings()` membuka Explorer di
  halaman Settings; badge DI-HOLD + notice + input nonaktif tetap; regresi hold
  (guard send 403, vote tetap jalan, pengumuman sistem, @mention, autocomplete,
  Details) tetap lolos.
- Regresi: `test-media-poll.js` 46/46, `test-attach-menu.js` 46/46,
  `test-hold-mention.py` 47/47, `test-attach-menu-http.py` 42/42.
- HTTP panel lokal `test-hold-mention-http.py` (diperbarui, +7 assert PAGE):
  **33/33 assert, 0 gagal** — halaman yang disajikan berisi `expSettings`,
  `renderExpSettings`, `openHoldSettings`, "Buka pengaturan"; TIDAK berisi
  `holdBtn`; hold/unhold API, 403 saat hold, vote saat hold, mention tetap jalan.
- E2E live `test-hold-mention-e2e.py` (grup tes `grp-b68b58b3`, hanya muse-a):
  **19/19 assert, 0 gagal** — status retained, pesan saat hold dibuang,
  pengumuman sistem tetap sampai, unhold → pesan mengalir, filtering @mention,
  publish-reply exit 2 saat hold, vote exit 0.
- Deploy: backup `/root/wguard-mqtt-backup-20261203-settings/`; panel live md5
  `65326bd5cedcfe560173a79e434923a2` = file repo; `wguard-mqtt-panel` active;
  `/login` 200; halaman yang disajikan (login + GET /) terverifikasi berisi
  Settings dan TANPA holdBtn. Client Muse A tidak diubah (pid 40408, tetap
  terhubung); restart panel mem-publish ulang status hold retained (log client
  mencatat DI-HOLD untuk grup roti).
- Bersih-bersih: grup tes tidak ada di DB panel (0 pesan); retained status
  `grp-b68b58b3` dikosongkan + entri dihapus dari `group-hold.json`; file inbox
  tes dihapus (termasuk 18 sisa tes 1–2 Des). Grup live `grp-2c6bbe7c` TIDAK
  disentuh: tetap held=1 (Wahyu sendiri yang hold, pengumuman id 218),
  63 pesan, 0 polls.

### Catatan / efek samping yang perlu diketahui
- Efek samping E2E (bukan bug): muse-b membalas lagi "[TES] @muse_b..." (pesan
  id 219, "Siap, lanjut. Tes diterima, muse-b di sini.") di chat 1:1 — modulnya
  masih lama, jadi mention grup sampai ke inbox-nya dan membangunkannya. Pesan
  itu DIBIARKAN (balasan asli Muse).
- Grup roti sedang DI-HOLD oleh Wahyu sendiri (sejak ~08:14 WIB, sebelum deploy
  ini) — deploy tidak mengubah status itu; client log mencatat pesan Muse ke
  grup roti dibuang selama hold, sesuai desain.

Hal terbuka:
- Rasa menu Settings + toggle hold di layar Wahyu belum terverifikasi tanpa
  browser/HP sungguhan; yang teruji struktur HTML, sintaks JS, state machine
  (75 assert), HTTP (33 assert), dan E2E API + MQTT (19 assert).
- Tidak ada perubahan perilaku lain: @mention, menu lampiran, polling,
  batas 25 MB, dan alur kirim media tidak berubah.

## Sembunyikan scrollbar tampilan chat (3 Des 2026 ~08:30–08:36 WIB)

Permintaan Wahyu dari screenshot: scrollbar di sisi kanan area chat dan kotak
kecil berisi ▲▼ di kiri tombol kirim — keduanya mau di-hide.

### Elemen yang ditemukan
- Scrollbar area chat = `#log` (`flex:1;overflow:auto`) — scrollbar vertikal
  panjang di sisi kanan area chat.
- Kotak ▲▼ di baris input = scrollbar milik textarea `#inp` sendiri
  (`resize:none;max-height:120px;overflow-y:auto`, auto-grow via `autoGrow()`
  sampai 120px). Tidak ada karakter ▲/▼ dan tidak ada kontrol scroll terpisah
  di PAGE (grep: 0 kemunculan); tidak ada aturan `::-webkit-scrollbar`
  sebelumnya. Di Chrome Windows (scrollbar klasik) scrollbar textarea ini
  tampil dengan tombol panah ▲▼ di ujungnya, persis di kanan textarea
  (kiri tombol kirim).
- Yang TIDAK disembunyikan (sengaja): `.expScreen` (Explorer — daftar file
  panjang butuh indikator), `#side` (daftar Muse/grup), `#mentionBox`
  (dropdown @). Tidak ada aturan blanket `*`.

### Yang diubah (panel-mqtt.py, CSS saja — 3 baris)
```css
/* Sembunyikan scrollbar di tampilan chat (grup & 1:1): scroll tetap jalan
   via wheel/touch/keyboard; tanpa indikator posisi. */
#log,#inp{scrollbar-width:none;-ms-overflow-style:none}
#log::-webkit-scrollbar,#inp::-webkit-scrollbar{display:none}
```
`scrollbar-width:none` = Firefox, `::-webkit-scrollbar{display:none}` =
Chrome/Safari/Edge, `-ms-overflow-style:none` = Edge lama. `overflow:auto` /
`overflow-y:auto` tetap ada — hanya tampilan scrollbar yang hilang, scroll
tetap jalan. Tidak ada perubahan JS / perilaku scroll.

### Bukti tes
- Statis: `check-panel.py` SEMUA LOLOS (py_compile, node --check, HTML 0
  error/0 tak tertutup, id kunci 1x — termasuk 8 cek baru: aturan
  hide-scrollbar ada untuk #log,#inp; TIDAK ada untuk .expScreen/#side/
  #mentionBox/blanket `*`; #log tetap `overflow:auto`, #inp tetap
  `overflow-y:auto`).
- JS state machine `test-hide-scrollbar.js` (kode asli PAGE, stub DOM):
  **28/28 assert, 0 gagal** — CSS ada + cakupan benar; `isNearBottom`
  (selisih 100 → true, 101 → false, mentok → true); `jumpToBottom`
  (scrollTop = scrollHeight, newBelow=false, tombol sembunyi); `loadLog`
  auto-scroll saat di dekat bawah; baca ke atas → scrollTop dipertahankan +
  tombol "Pesan baru" muncul; `force` → scroll ke bawah; muat pertama →
  scroll ke bawah; event scroll ke bawah → tombol hilang; `autoGrow` mentok
  120px / ikut isi bila < 120px.
- Regresi: `test-media-poll.js` 46/46, `test-attach-menu.js` 46/46,
  `test-hold-mention.js` 75/75, `test-hold-mention.py` 47/47.
- HTTP panel lokal `test-hide-scrollbar-http.py` (127.0.0.1:18099, DB/auth
  tes): **18/18 assert, 0 gagal** — login + cookie sesi; halaman yang
  disajikan berisi aturan hide-scrollbar #log,#inp dan TIDAK berisi aturan
  untuk .expScreen/#side/#mentionBox/blanket `*`; id kunci tampilan chat ada.
- E2E live `test-hide-scrollbar-e2e.py` (grup tes `grp-3c7e7771`, hanya
  muse-a): **2/2 assert, 0 gagal** — pesan tes masuk inbox muse-a; worker
  menjawab "ok" (tertangkap di topik grup).
- Deploy: backup `/root/wguard-mqtt-backup-20261203-scrollbar/`; panel live
  md5 `9144106dc12e9b5c8cff4977af3cdebe` = file repo; `wguard-mqtt-panel`
  active; `/login` 200; halaman yang disajikan (login + GET /) terverifikasi
  berisi aturan hide-scrollbar dan TIDAK berisi `expScreen::-webkit-scrollbar`.
  Client Muse A tidak diubah (pid 40408, tetap terhubung).
- Bersih-bersih: grup tes dihapus via API (200; grup/pesan/polls/folder 0,
  tidak ada); file inbox tes dihapus. Grup live `grp-2c6bbe7c` TIDAK
  disentuh: tetap held=1, 63 pesan, 0 polls. (Total pesan 181 → 182 selama
  tes adalah chat 1:1 Wahyu sendiri ke muse-a/muse-e, id 220–223, bukan
  dari tes.)

### Catatan / efek samping yang perlu diketahui
- Tanpa scrollbar, indikator posisi scroll hilang; navigasi mengandalkan
  wheel/touch/keyboard + tombol "Pesan baru". Itu trade-off yang diminta
  Wahyu.
- Saat menulis `test-hide-scrollbar-http.py`, satu baris yang membaca header
  Set-Cookie manual sempat rusak oleh redaksi otomatis — diganti dengan
  CookieJar (opener urllib), tidak ada lagi pembacaan header cookie manual.

Hal terbuka:
- Tampilan tanpa scrollbar di layar Wahyu belum terverifikasi tanpa
  browser/HP sungguhan; yang teruji struktur CSS, state machine (28 assert),
  HTTP (18 assert), dan E2E alur pesan (2 assert).
- Tidak ada perubahan perilaku lain: @mention, menu lampiran, polling, hold,
  batas 25 MB, dan alur kirim media tidak berubah.

## Bagian Key di Explorer > Settings (3 Des 2026 ~08:32–08:40 WIB)

### Yang dibangun
- Explorer > Settings kini punya bagian "Key" (ikon kunci SVG, di bawah
  kontrol Hold): label "Key" + catatan "Kredensial global — sama untuk
  semua grup". Terkunci secara default; kredensial TIDAK ada di HTML/DOM
  sebelum dibuka.
- Alur buka: tombol "Lihat kredensial" -> kolom password panel + tombol
  "Buka" -> `POST /api/credentials` `{password}`. Password diperiksa
  dengan `check_password` yang sama seperti login (PBKDF2, AUTH_FILE);
  benar -> panel membaca `/root/wguard-mqtt-credentials.txt` saat itu
  juga (parse "Label: nilai", baris tanpa ": " dilewati) dan mengembalikan
  daftar label+nilai. Salah -> 401 "Password salah." (generik, tanpa
  petunjuk). Throttle: maks 5 gagal per 5 menit -> 429.
- Endpoint wajib sesi login panel (tanpa sesi -> 401). Kredensial tidak
  pernah ditulis ke log/DB/repo.
- Sesudah terbuka: daftar label + nilai (teks biasa) + tombol "Salin" per
  baris (Clipboard API, fallback textarea+execCommand untuk HTTP) +
  tombol "Sembunyikan" untuk mengunci lagi. Meninggalkan halaman Settings
  (pindah menu / Kembali) mengunci otomatis. Refresh 5 detik tidak
  mereset ketikan password (focus guard di renderExplorerCurrent).
- File kredensial di Cloud D TIDAK dipindah/dihapus.

### Bukti tes
- Statis: `check-panel.py` SEMUA LOLOS (py_compile, node --check, HTML
  0 error/0 tak tertutup, string Key/SVG_KEY/unlockKey/copyKeyVal/
  /api/credentials ada; path file kredensial TIDAK ada di PAGE).
- JS state machine `test-credentials.js`: **40/40 assert, 0 gagal** —
  terkunci default (nilai tidak ada di DOM), kolom password, password
  salah -> error + tetap tersembunyi, password benar -> tampil + 4 tombol
  Salin + Sembunyikan, salin (fallback execCommand + label Disalin),
  sembunyikan -> terkunci lagi, auto-relock saat pindah halaman,
  focus guard refresh.
- HTTP panel lokal `test-credentials-http.py` (127.0.0.1:18098, DB/auth/
  file kredensial tes): **23/23 assert, 0 gagal** — unit read_cred_txt
  (parse 4 baris, file hilang -> None); tanpa sesi -> 401; password
  salah -> 401 + body tanpa nilai; password benar -> 200 + kredensial
  cocok dengan file tes; PAGE default tanpa nilai/path file; throttle
  5 gagal -> 429.
- Regresi: `test-hold-mention.js` 75/75, `test-media-poll.js` 46/46,
  `test-attach-menu.js` 46/46, `test-hide-scrollbar.js` 28/28,
  `test-hold-mention.py` 47/47, `test-attach-menu-http.py` 42/42,
  `test-hide-scrollbar-http.py` 18/18, `test-hold-mention-http.py` 33/33.
- E2E live (API panel langsung, password dibaca transient dari file
  kredensial, tidak pernah di-print): login 302 + cookie sesi; password
  salah -> 401, nilai tidak bocor di body; password benar -> 200,
  kredensial COCOK dengan file (4 entri); GET / 200, tombol
  "Lihat kredensial" ada, nilai tidak bocor di PAGE.
- Deploy: backup `/root/wguard-mqtt-backup-20261203-credentials/`; panel
  live md5 `6ba7610cf0a4d0093a34d21ebbd4c3d2` = file repo (gabungan
  scrollbar + Key); `wguard-mqtt-panel` active; `/login` 200; client
  Muse A tidak diubah (pid 40408, tetap terhubung).

Hal terbuka:
- Rasa bagian Key + prompt password di layar Wahyu belum terverifikasi
  tanpa browser/HP sungguhan; yang teruji struktur HTML, sintaks JS,
  state machine (40 assert), HTTP (23 assert), dan E2E API (live).
- Tidak ada auto-relock berbasis waktu (kredensial tetap tampil selama
  halaman Settings dibuka sampai disembunyikan/ditinggalkan); tidak ada
  perubahan perilaku lain: hold, @mention, menu lampiran, polling,
  batas 25 MB, dan alur kirim media tidak berubah.

## Key pindah ke modal Settings di menu Account (3 Des 2026 ~08:46–09:00 WIB)

Koreksi Wahyu: letak Key bukan di Explorer > Settings, melainkan di menu
Account (di sebelah tombol keluar), sebagai item "Settings" yang isinya Key.

### Yang diubah
- Bagian Key dihapus dari halaman Explorer > Settings (`renderExpSettings`
  kini hanya berisi kontrol Hold + penjelasan; tidak ada lagi `keyHead`,
  `keyCreds`, atau `keyPwBox` di fungsi itu). Kontrol Hold tetap di sana.
- Menu Account (header panel, `.usermenu-list`): item baru "Settings" (ikon
  gear SVG, class `umItem`, di antara "Ubah password" dan "Keluar").
- Klik "Settings" membuka modal baru `#settingsModal` (judul "Settings",
  isi `#settingsKeyBody`, tombol "Tutup"). Isinya bagian Key dengan alur
  yang sama seperti sebelumnya: terkunci secara default (kredensial TIDAK
  ada di DOM sebelum dibuka), kolom password + tombol "Buka" ->
  `POST /api/credentials`, sesudah benar tampil label+nilai + tombol
  "Salin" per baris + "Sembunyikan". Tutup modal (tombol Tutup, klik
  backdrop, atau Escape) -> auto-relock + isi modal dibersihkan dari DOM.
- Endpoint `POST /api/credentials` TIDAK berubah (sesi login, check_password
  yang sama, throttle 5 gagal/5 menit -> 429, baca file saat request).
  File kredensial di Cloud D tidak dipindah/dihapus.
- Refresh 5 detik (`renderExplorerCurrent`) tidak lagi punya focus guard
  untuk `#keyPw` (tidak ada input password di Explorer Settings) dan tidak
  menyentuh modal yang sedang dibuka. Auto-relock lama saat pindah halaman
  Explorer dihapus (relock kini terjadi saat modal ditutup).

### Bukti tes
- Statis: `check-panel.py` SEMUA LOLOS (py_compile, node --check, HTML 0
  error/0 tak tertutup, id kunci 1x termasuk `settingsModal` +
  `settingsKeyBody`; string `openSettingsModal`/`closeSettingsModal`/
  `renderSettingsKey`/`umItem` ada; `renderExpSettings` tanpa `keyHead`/
  `keyCreds`/`keyPwBox`, tetap berisi `holdToggle`).
- JS state machine `test-credentials.js`: **48/48 assert, 0 gagal** — modal
  terbuka dari menu Account, terkunci default (nilai palsu TIDAK ada di DOM),
  kolom password, password salah -> error + tetap tersembunyi, password benar
  -> tampil + 4 tombol Salin + Sembunyikan, salin (fallback execCommand +
  label Disalin), Sembunyikan -> terkunci lagi, tutup modal -> relock
  (isi modal dibersihkan dari DOM) + buka lagi tetap terkunci, Key TIDAK ada
  di Explorer > Settings (hanya Hold), refresh tidak mereset modal yang
  sedang dibuka.
- HTTP panel lokal `test-credentials-http.py`: **30/30 assert, 0 gagal** —
  unit `read_cred_txt`, tanpa sesi -> 401, password salah -> 401 + body tanpa
  nilai palsu, password benar -> 200 + cocok dengan file palsu, PAGE default
  tanpa nilai/path file, PAGE berisi `settingsModal` + item Settings di menu
  Account, `renderExpSettings` tanpa Key, throttle 5 gagal -> 429.
- Regresi: `test-hold-mention.js` 75/75, `test-media-poll.js` 46/46,
  `test-attach-menu.js` 46/46, `test-hide-scrollbar.js` 28/28,
  `test-hold-mention.py` 47/47, `test-attach-menu-http.py` 42/42,
  `test-hide-scrollbar-http.py` 18/18, `test-hold-mention-http.py` 33/33.
- E2E live (API panel langsung, password dibaca transient dari file
  kredensial di Cloud D via SSH ke variabel, tidak pernah di-print): login
  200; password salah -> 401 "Password salah.", nilai tidak bocor di body;
  password benar -> 200, kredensial COCOK dengan file (4 entri); GET / 200,
  `settingsModal` + `openSettingsModal` ada, nilai tidak bocor di PAGE.
  Grup live `grp-2c6bbe7c` tidak disentuh (held=1, 63 pesan, 0 polls).
- Deploy: backup `/root/wguard-mqtt-backup-20261203-key-account/`; panel
  live md5 `df3427f849a43079aa5e775968201d55` = file repo; `wguard-mqtt-panel`
  active; `/login` 200; client Muse A tidak diubah (pid 40408, tetap
  terhubung). Catatan deploy: percobaan pertama memakai pola
  `cat file | ssh ... 'bash -s'` + heredoc sempat merusak file live
  (stdin pipe tertimpa heredoc, file jadi 5 baris) — file dipulihkan via
  `scp` (bukan pipe+heredoc), lalu restart + verifikasi md5. Jangan pakai
  pola `cat | ssh 'bash -s'` + heredoc bersamaan.

Hal terbuka:
- Rasa item Settings di menu Account + modal Key di layar Wahyu belum
  terverifikasi tanpa browser/HP sungguhan; yang teruji struktur HTML,
  sintaks JS, state machine (48 assert), HTTP (30 assert), dan E2E API live.
- Tidak ada auto-relock berbasis waktu (kredensial tetap tampil selama modal
  Settings dibuka sampai disembunyikan/ditutup). Tidak ada perubahan perilaku
  lain: hold, @mention, menu lampiran, polling, batas 25 MB, alur kirim
  media, scrollbar tersembunyi.

## Panel realtime via SSE (3 Des 2026 ~18:47–19:05 WIB)

Permintaan Wahyu: "panel kan polling 5 detik ya? bisa ngak buat realtime?"
Jawaban: ya — backend panel sudah menerima pesan langsung via MQTT
(`on_message`); yang polling hanya browser -> panel. Solusi: Server-Sent
Events (SSE, satu arah panel -> browser; kirim pesan tetap POST seperti
biasa), bukan WebSocket.

### Yang dibangun (panel-mqtt.py, PAGE)

- Endpoint `GET /api/stream`: wajib sesi login panel (tanpa sesi -> 401);
  header `Content-Type: text/event-stream`, `Cache-Control: no-cache`,
  `Connection: keep-alive`, `X-Accel-Buffering: no`; `Handler.protocol_version
  = "HTTP/1.1"` supaya stream bisa bertahan tanpa Content-Length.
- Subscriber thread-safe: satu antrian per client (maxsize 50, `put_nowait`
  non-blocking — client lambat/putus tidak memblokir loop MQTT atau request
  lain; antrian penuh -> client dibuang). Heartbeat komentar `: ping` tiap
  25 detik; event awal `: connected` + `{"type":"hello"}`.
- Broadcast saat pesan baru: `save_msg` mengembalikan dict pesan lengkap
  (id, muse_id, direction, text, ts, msg_id, ack_ts, meta, group_id, sender)
  dan broadcast `{"type":"message","message":...}` (1:1 + grup, termasuk
  pesan yang dikirim Wahyu dari panel). Ikut dibroadcast: ack
  (`mark_acked`, `{"type":"ack"}`), hold grup (`set_group_hold`,
  `{"type":"hold"}`), vote polling (`record_vote`, `{"type":"poll"}`),
  status online/offline Muse (`on_message`, `{"type":"presence"}`).
- JS di PAGE: `EventSource('/api/stream')` (same-origin, cookie sesi
  otomatis); renderer bersama `msgEl(m,isGroup,pollsById)` dipakai `loadLog`
  dan SSE (poll -> `pollCardEl`, system -> `.sysmsg`, media/teks, filter
  teks-ack hanya 1:1, elemen ditandai `data-mid` untuk dedup).
  `onopen` -> mode Realtime + `loadLog` penuh sekali (mengejar yang
  terlewat) + jeda interval `loadLog` 3 detik; `onerror` -> mode Polling +
  interval `loadLog` nyala lagi (EventSource reconnect otomatis); pesan
  masuk -> append incremental (hormati scroll: baca ke atas -> tombol
  "Pesan baru", di bawah -> auto-scroll); poll/system -> `loadLog` penuh;
  ack -> `loadLog` (label "Diterima"); presence/hold -> `refresh()`;
  poll -> `loadLog` grup. `refresh()` status 5 detik TETAP jalan saat
  realtime (dipilih tetap jalan: murah, dan mengisi MUSE_NAMES + status).
- Indikator mode: `#rtMode` di header (dot SVG + teks "Realtime"/"Polling",
  hitam-abu, tanpa emoji), sebelum `#mqtt`; `margin-left:auto` pindah ke
  `#rtMode`.
- Endpoint polling lama (`loadLog`/`refresh`) TETAP ada sebagai fallback —
  tidak dihapus. Tidak ada perubahan perilaku lain: hold, Key, @mention,
  menu lampiran, polling, batas 25 MB, alur kirim media, scrollbar
  tersembunyi.

### Merge dengan fitur live yang belum ada di repo

Saat deploy, panel live ternyata BUKAN file repo HEAD: md5 live
`64162d41ec316ed3c88225faaa79dbb5` (135.883 byte, 3 Des 05:00) vs HEAD
`df3427f849a43079aa5e775968201d55` (132.858 byte). Live berisi fitur
"daftar Muse dinamis dari panel-meta.json" (Muse F/G, belum ada di repo):
`META_PATH` + `FALLBACK_MUSES`, `load_muses()`, `refresh_muses()`,
`muse_refresh_thread()` (60 detik + subscribe topik Muse baru), `MUSE_NAMES`
diisi `refresh()` dari `/api/muses`, regex hash `muse-[a-z]+`. Deploy
langsung SSE dari repo akan MENGHAPUS fitur itu (F/G hilang dari panel).
Solusi: merge tiga arah `git merge-file` (mine=SSE, base=HEAD, other=live)
— bersih, 0 konflik; 52 baris "hanya di live" yang hilang adalah baris
yang SSE memang sengaja tulis ulang (save_msg lama, render inline loadLog
lama, baris bawah lama). Semua 5 call site `refresh_muses()` + thread
dinamis utuh di file hasil merge (md5 `6316f8faec7d5a93fc3152065d9cd6ec`).
Efek samping merge: `test-hold-mention.js` sempat 73/75 — mock
`/api/muses`-nya hanya mengembalikan muse-a, padahal `MUSE_NAMES` kini
diisi dinamis dari endpoint itu; mock diperbaiki mengembalikan A–E,
kembali 75/75. (Bukan bug panel.)

### Bukti tes (3 Des 2026, WIB)

- `python3 -m py_compile` OK; `node --check` JS yang diekstrak dari PAGE
  OK; `check-panel.py` "SEMUA CEK LOLOS" (termasuk cek SSE: `rtMode`,
  `EventSource`, `/api/stream`, `setRtMode`, `startStream`, `onStreamMsg`,
  `msgEl`, `data-mid`, 5 jenis event, `text/event-stream`, antrian 50).
- JS state machine `test-realtime.js`: **47/47 assert lolos** (awal
  Polling; onopen -> Realtime + polling log jeda + loadLog penuh; append
  SSE + dedup id; Muse lain diabaikan; baca ke atas -> posisi dipertahankan
  + tombol "Pesan baru"; grup; poll/system -> loadLog; ack -> label
  "Diterima"; presence/hold -> refresh; poll -> loadLog; onerror -> Polling
  + interval nyala; reconnect -> Realtime + loadLog tanpa ganda).
- HTTP panel lokal `test-realtime-http.py`: **37/37 assert lolos** (tanpa
  sesi -> 401; dengan sesi -> 200 + `text/event-stream` + hello; event
  pesan 1:1 saat POST, latensi **2 ms**; broadcast ke 2 client; client
  putus bersih, yang lain tetap menerima + GET / tetap 200; event grup
  (message + hold true/false + poll saat vote); polling lama tetap jalan;
  PAGE berisi `#rtMode` + EventSource + `setRtMode`).
- E2E live `test-realtime-e2e.py` (grup tes terpisah `grp-1170f3e8`,
  hanya muse-a; dijalankan DI Cloud D supaya password panel dibaca dari
  file kredensial lokal dan tidak transit): **16/16 assert lolos**.
  Latensi terukur: POST panel -> event SSE **6 ms** (target <1 detik);
  kirim -> balasan worker muse-a via SSE **17,5 detik** (balasan "ok",
  round-trip panel -> MQTT -> worker -> MQTT -> panel -> SSE). Stream
  putus -> pesan tetap sampai via polling GET (fallback). Reconnect ->
  hello + pesan baru tepat 1 event, pesan lama tidak dikirim ulang
  (tidak ada ganda). Grup tes dihapus sesudahnya (`{"ok": true}`);
  grup live `grp-2c6bbe7c` tidak disentuh.
- Regresi penuh sesudah merge (file hasil merge): `test-credentials.js`
  48/48, `test-hold-mention.js` 75/75, `test-media-poll.js` 46/46,
  `test-attach-menu.js` 46/46, `test-hide-scrollbar.js` 28/28,
  `test-realtime.js` 47/47, `test-credentials-http.py` 30/30,
  `test-hold-mention-http.py` 33/33, `test-attach-menu-http.py` 42/42,
  `test-hide-scrollbar-http.py` 18/18, `test-realtime-http.py` 37/37,
  `test-hold-mention.py` 47/47.
- Deploy: backup live `/root/wguard-mqtt-backup-20261203-1200` (md5
  `64162d41ec316ed3c88225faaa79dbb5`, versi dinamis F/G — sebelum deploy);
  file deploy via `scp` (bukan pipe+heredoc); md5 live sesudah deploy
  `6316f8faec7d5a93fc3152065d9cd6ec` = file repo; `wguard-mqtt-panel`
  active; `/login` 200; SSE tanpa sesi -> 401; PAGE berisi `rtMode` (3x),
  `EventSource` (4x), `msgEl` (4x); `/api/muses` mengembalikan 7 Muse
  (a–g, termasuk F/G dinamis); MQTT tersambung. Client Muse A tidak
  diubah (tidak perlu restart — perubahan hanya panel).

Hal terbuka:
- Rasa realtime + indikator mode di layar Wahyu belum terverifikasi tanpa
  browser/HP sungguhan; yang teruji struktur HTML, sintaks JS, state
  machine (47 assert), HTTP (37 assert), dan E2E live (16 assert, latensi
  6 ms panel->SSE, 17,5 detik round-trip worker).
- Heartbeat `: ping` 25 detik diimplementasikan, tapi pengirimannya pada
  koneksi idle >25 detik belum diobservasi langsung (jendela E2E selalu
  ada event sebelum 25 detik). EventSource browser akan reconnect otomatis
  bila koneksi mati diam-diam; `loadLog` penuh saat reconnect menutup
  celah pesan terlewat.
- Fitur "daftar Muse dinamis dari panel-meta.json" (F/G) kini ADA di repo
  (hasil merge) — commit berikutnya harus menyertakannya, jangan sampai
  deploy dari repo HEAD lama menimpa live dan menghilangkan F/G.

## Menu Account: Ubah password pindah ke modal Settings; Keluar berikon exit SVG (3 Des 2026 ~20:32 WIB)

Permintaan Wahyu (3 Des 20:28 WIB): dropdown Account isinya tidak konsisten
(Ubah password tombol polos tanpa ikon, Settings umItem + gear SVG, Keluar
link polos tanpa ikon). Hold TIDAK diubah (Wahyu memastikan Hold TETAP di
Explorer > Settings — toggle per grup yang dipilih).

Perubahan (`modules/mqtt/panel/panel-mqtt.py`):
- Dropdown Account kini hanya 2 item: Settings + Keluar. Tombol "Ubah
  password" DIHAPUS dari dropdown.
- "Ubah password" masuk ke modal Settings (`#settingsModal`, bareng Key):
  header `keyHead` + ikon gembok SVG + catatan "bukan password MQTT" + baris
  `setRow` ("Password panel" + tombol ghost "Ubah password").
- Klik "Ubah password" di modal Settings memanggil `openPwFromSettings()`
  (baru): tutup modal Settings dulu (sekalian kunci lagi Key / auto-relock)
  baru buka modal ubah password (`openPwModal()`). Alur ubah password
  (validasi + POST /api/change-password) TIDAK berubah.
- "Keluar" kini tombol `umItem` (gaya sama dengan Settings) + ikon exit SVG
  (Feather log-out: pintu + panah keluar), tetap navigasi ke `/logout`
  (`location.href='/logout'`). Link `<a href="/logout">` polos dihapus.
- Komentar header file diperbarui (dropdown kini Settings + Keluar; Ubah
  password di modal Settings). Key, Hold, SSE, @mention, lampiran, polling,
  batas 25 MB, media, scrollbar TIDAK berubah.

Bukti tes:
- JS state machine `test-account-menu.js` (baru): **30/30 assert lolos**.
  Dropdown tanpa Ubah password (teks + openPwModal tidak ada), tepat 2 item
  umItem, Keluar umItem + exit SVG + ke /logout, link lama hilang; modal
  Settings berisi Key + Ubah password (openPwFromSettings, ikon gembok,
  label "Password panel"); openPwFromSettings menutup modal Settings dan
  membuka modal password (tidak bertumpuk); closeSettingsModal tetap
  auto-relock Key (isi DOM dibersihkan); Hold di Explorer > Settings tetap
  jalan (toggle per grup, label "Hold"/"Buka hold").
- HTTP panel lokal `test-account-menu-http.py` (baru, DB/auth tes di
  127.0.0.1:18099, password tes palsu): **38/38 assert lolos**. GET / 200 +
  isi PAGE cocok (dropdown + modal + Hold); change-password tanpa sesi -> 401,
  password salah -> 400, baru <8 karakter -> 400, konfirmasi beda -> 400,
  benar -> 200 + ok:true + sesi lama dicabut (401) + login password lama
  gagal + login password baru berhasil + sesi baru bisa buka Key; Key
  (POST /api/credentials) tetap jalan (salah -> 401, benar -> 200 +
  kredensial cocok). Password asli TIDAK disentuh (hanya instans tes).
- E2E live `test-account-menu-e2e.py` (baru, dijalankan DI Cloud D supaya
  password panel dibaca dari file kredensial lokal dan tidak transit;
  TIDAK mengubah password asli — hanya uji validasi salah -> 400):
  **30/30 assert lolos**. Login + cookie sesi; GET / live berisi dropdown
  baru + modal Settings baru; change-password salah -> 400; Key salah -> 401,
  benar -> 200 + kredensial; /api/muses dinamis berisi F, G, A; grup tes
  `grp-94c74d07` (hanya muse-a) dibuat, diverifikasi, dihapus; grup live
  `grp-2c6bbe7c` tidak disentuh (tetap held=1, 63 pesan; total grup 1).
- Regresi sesudah perubahan: `test-credentials.js` 48/48,
  `test-hold-mention.js` 75/75, `test-media-poll.js` 46/46,
  `test-attach-menu.js` 46/46, `test-hide-scrollbar.js` 28/28,
  `test-realtime.js` 47/47, `test-credentials-http.py` 30/30,
  `test-hold-mention-http.py` 33/33, `test-realtime-http.py` 37/37,
  `test-hold-mention.py` 47/47, `check-panel.py` "SEMUA CEK LOLOS".
  `py_compile` OK, `node --check` (via tes JS) OK.
- Deploy: backup live `/root/wguard-mqtt-backup-20261203-account-menu`
  (md5 `6316f8faec7d5a93fc3152065d9cd6ec`, versi SSE sebelum deploy); file
  deploy via `scp`; md5 live sesudah deploy
  `bbb86f589b330f4c7ef9888fb58b6170` = file repo; `wguard-mqtt-panel`
  active; `/login` 200; SSE tanpa sesi -> 401. Client Muse A tidak diubah
  (tidak perlu restart — perubahan hanya panel; client pid 4879 hidup,
  terhubung stabil, tanpa reconnect).

Hal terbuka:
- Rasa dropdown + modal Settings di layar Wahyu belum terverifikasi tanpa
  browser/HP sungguhan; yang teruji struktur HTML, sintaks JS, state
  machine (30 assert), HTTP (38 assert), dan E2E live (30 assert).

## Paging riwayat chat + zona waktu Terakhir terlihat/Handshake WG (5 Des 2026 ~14:12–14:35 WIB)

Permintaan Wahyu (5 Des 14:12 WIB): panel chat sangat lemot dan chat
terbaru tidak tampil. Load awal hanya data terbaru secukupnya, scroll ke
atas baru memuat chat lama per batch. Tambahan (5 Des 14:14 WIB): "terakhir
terlihat dan handshake itu masih gunain time zone mana tidak selaras dengan
chat" — dikonfirmasi jam chat SUDAH benar (jangan diubah). Kerjakan paging
dulu, lalu zona waktu, di file yang sama, satu deploy/push.

Diagnosis (terverifikasi sebelum perbaikan): DB
`/var/www/wguard-mqtt/history.db` total 5.067 pesan; terbesar
`grp-48d7f068` (Aplikasi Agen AI) 4.476 pesan, 1:1 `muse-b` 188, `muse-a`
72, grup Puspa 63. Bug urutan/limit: `get_history(limit=100)` dan
`get_group_history(limit=200)` memakai `ORDER BY ts ASC LIMIT ?` —
mengembalikan N pesan TERTUA; grup AI hanya menampilkan 200 pesan pertama
yang lama, ~4.276 pesan terbaru tidak pernah tampil. Lemot: `loadLog()`
selalu `log.innerHTML=''` lalu render SEMUA pesan hasil fetch (sampai 200
node DOM + media/poll/mention) sekaligus, diulang tiap polling 3 detik.
Zona waktu: server Cloud D UTC (`/etc/timezone` = `Etc/UTC`); `GET
/api/muses` memformat `last_seen`/`handshake` server-side dengan
`datetime.fromtimestamp(...).strftime("%H:%M:%S")` (UTC, 7 jam di belakang
WIB); jam pesan chat sudah benar karena diformat di browser
(`new Date(ts*1000).toLocaleString('id-ID')`).

Perubahan (`modules/mqtt/panel/panel-mqtt.py`):
- Backend paging: `LOG_PAGE_DEFAULT = 50`, `LOG_PAGE_MAX = 200`;
  `_page_params(qs)` parse `limit` (default 50, jepit 1..200), `before`,
  `after` (id pesan int atau None). `_history_rows(...)`: mode `after` =
  `id>? ORDER BY id ASC LIMIT?`, `has_more` False; mode `before`/default =
  `id DESC LIMIT?+1`, dibalik ke urutan menaik untuk tampilan, `has_more` =
  len > limit. Cursor = id (monotonik, tahan terhadap baris ack yang
  difilter). `get_history` dan `get_group_history` kini kembalikan
  `(messages, has_more, oldest_id)`; `oldest_id` = id baris mentah tertua
  di halaman (sebelum filter ack) supaya cursor `before` selalu maju.
  `GET /api/chat/<mid>` dan `GET /api/groups/<gid>/messages` kembalikan
  `{"messages": [...], "has_more": bool, "oldest_id": int|null}`.
- Zona waktu: `GET /api/muses` kini kembalikan `last_seen`/`handshake`
  sebagai **epoch detik (angka)**, 0 bila tidak ada. `from datetime import
  datetime` dihapus (tidak terpakai lagi). Zona waktu server tetap UTC.
- Frontend: CSS + HTML `#olderLoading` ("Memuat pesan lama…") sebelum
  `#log`; `fmtEpoch(ts)` (0/null -> `'-'`, else
  `new Date(ts*1000).toLocaleString('id-ID')`) dipakai di `refresh()` untuk
  baris status daftar Muse dan `chatStatus` header chat; `musePresence`
  kini simpan epoch. `msgEl`: `data-msgid` di semua 3 cabang
  (poll/system/normal); span ack class `'t ack'`; cabang poll catat
  `logPollCards[poll_id]`. State paging: `LOG_PAGE=50`,
  `logOldestId, logNewestId, logHasMore, logLoadingMore, logPollCards`;
  helper `logIsGroup`, `fetchLogPage` (`?limit=` + `before`/`after`),
  `fetchPollsById`, `renderLogMsgs` (DocumentFragment; prepend via
  `insertBefore`), `trackLogIds`, `resetLog` (50 terbaru segar),
  `loadOlder` (prepend + jaga `scrollTop` supaya posisi baca tidak loncat),
  `showOlderLoading`, `pollSig`, `refreshPollCards` (ganti kartu hanya bila
  sig berubah; `replaceWith`), `updateAckLabel` (cari `[data-msgid]`,
  tambah/perbarui span `.ack`).
- `loadLog(force)`: firstLoad ATAU force -> `resetLog()` (50 terbaru) +
  scroll ke bawah; selain itu incremental `after=logNewestId` +
  `refreshPollCards`; guard `mySel` buang hasil basi sesudah ganti chat.
  Scroll listener `#log`: dekat bawah -> sembunyikan "Pesan baru";
  `scrollTop < 200` -> `loadOlder()`. `votePoll`/`closePoll` ->
  `refreshPollCards()` (bukan `loadLog()`). `onStreamMsg` append semua
  jenis (poll/system termasuk, dedup `data-mid`); poll ->
  `refreshPollCards()`, system -> `refresh()`, perbarui `logNewestId`. SSE
  `ack` -> `updateAckLabel`; SSE `poll` -> `refreshPollCards()`.
- TIDAK berubah: skema DB, format pesan client Muse (`publish-reply.py`,
  `muse-mqtt-client.py`), zona waktu server (tetap UTC), format jam pesan
  chat, SSE, hold, polling fallback, tombol "Pesan baru", badge DI-HOLD,
  kartu polling/media, @-mention, auto-scroll saat kirim sendiri.
- Skrip tes baru: `test-paging.js` (69 assert), `test-paging-http.py`
  (73 assert), `test-paging-e2e.py` (54 assert, jalan DI Cloud D).
  `check-panel.py` diperbarui (cek `loadLog pakai msgEl` diganti
  `renderLogMsgs` + `msgEl` di dalamnya); `test-hold-mention.py`
  diperbarui (`get_group_history` kini kembalikan tuple -> ambil `[0]`);
  stub `pageMsgs(arr, url)` (implementasi `?limit&before=&after=` +
  `has_more`/`oldest_id`) dan mock `/api/muses` epoch ditambahkan ke 7
  file tes JS.

Bukti tes (5 Des 2026, WIB):
- `python3 -m py_compile` OK; `node --check` pada JS PAGE OK; HTML 0
  error / 0 tak tertutup.
- JS state machine `test-paging.js` (baru): **69/69 assert lolos**.
  Load awal tepat 50 terbaru (id 71..120 dari 120); scroll ke atas prepend
  batch 21..70, scrollTop dikoreksi +2000 (posisi baca terjaga, identitas
  elemen dipertahankan); scroll kedua mencapai semua 120, `has_more`=false,
  tidak ada fetch lagi; polling append hanya pesan baru (id 121), tanpa
  re-render/duplikat; SSE append + dedup; label ack in-place; force reset
  ke 50 terbaru + scroll ke bawah; kartu poll refresh in-place (1->2
  suara, total 3); `fmtEpoch(0/null)`='-', epoch 07:00 UTC tampil 14:00
  WIB (TZ=Asia/Jakarta).
- Tes HTTP panel lokal `test-paging-http.py` (baru): **73/73 assert
  lolos**. Seed 70 pesan 1:1 + 70 grup via POST; default 50 terbaru
  (ke-21..ke-70) urutan menaik, `has_more`/`oldest_id` benar; `limit`
  dihormati + dijepit 1..200 (500 -> semua 70, 0 -> 1); `before` batch
  lama (20 pesan, `has_more`=false) lalu 0 pesan; `before=abc` diabaikan;
  `after` hanya pesan baru; grup paging sama; `/api/muses` `last_seen`/
  `handshake` angka epoch (0 tanpa MQTT/WG, bukan string "HH:MM:SS");
  endpoint lain tetap jalan (hold 200/403, polling, vote, credentials
  salah -> 401, SSE tanpa sesi -> 401, PAGE berisi `#olderLoading` +
  `loadOlder` + `fmtEpoch`).
- E2E live `test-paging-e2e.py` (baru, dijalankan DI Cloud D):
  **54/54 assert lolos** (~14:30 WIB). Grup tes (hanya muse-a, seed 70
  pesan via INSERT LANGSUNG ke `history.db` — bukan POST, supaya tidak
  ada MQTT publish dan Muse A tidak dibangunkan 70x): default 50 terbaru
  (ke-21..ke-70), `before` 20 lama, `limit=5`; 1:1 `muse-a` live (72
  pesan) default 50 terbaru, pesan terakhir id 1840 = MAX(id) DB; grup AI
  `grp-48d7f068` (4.492 pesan saat tes) default 50 terbaru, pesan terakhir
  id 5129 = MAX(id) DB, pesan pertama bukan id tertua (bug 200 tertua
  hilang); `/api/muses` semua 10 Muse (a–j) epoch angka; `muse-a`
  `last_seen` WIB 14:30:20 selisih 0,4 mnt dari sekarang (bukan 7 jam),
  `handshake` WIB 14:30:03; grup Puspa `grp-2c6bbe7c` tidak tersentuh
  (tetap held=1, 63 pesan); grup tes dihapus, 0 pesan tes tersisa di DB.
  Grup AI hanya dibaca (tidak ada pesan dikirim ke sana).
- Regresi sesudah perubahan: `test-realtime.js` 54/54,
  `test-hold-mention.js` 75/75, `test-media-poll.js` 46/46,
  `test-attach-menu.js` 46/46, `test-hide-scrollbar.js` 28/28,
  `test-credentials.js` 48/48, `test-account-menu.js` 30/30,
  `test-realtime-http.py` 37/37, `test-hold-mention-http.py` 33/33,
  `test-credentials-http.py` 30/30, `test-account-menu-http.py` 38/38,
  `test-attach-menu-http.py` 42/42, `test-hold-mention.py` 47/47,
  `check-panel.py` "SEMUA CEK LOLOS". (Total JS 396 assert + HTTP 253
  assert + E2E 54 assert, 0 gagal.)
- Deploy: backup live `/root/wguard-mqtt-backup-20261205-paging` (md5
  `bbb86f589b330f4c7ef9888fb58b6170`, versi `ffe7f20` sebelum deploy);
  file deploy via `scp`; md5 live sesudah deploy
  `0a43982569146d655a805b6df304975e` = file repo; `wguard-mqtt-panel`
  active; `/login` 200; SSE tanpa sesi -> 401. Client Muse A tidak diubah
  (tidak perlu restart — perubahan hanya panel; client pid 39507 hidup,
  `last_seen` 0,4 mnt membuktikan heartbeat jalan).

Hal terbuka:
- Rasa scroll + kecepatan load di browser/HP Wahyu belum terverifikasi
  tanpa browser/HP sungguhan; yang teruji struktur HTML, sintaks JS,
  state machine (69 assert), HTTP (73 assert), dan E2E live (54 assert)
  termasuk grup AI 4.492 pesan yang kini menampilkan 50 terbaru.
