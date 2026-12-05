# WGuard

**WireGuard-over-TCP untuk VPS Muse** — klien WireGuard userspace yang jalan
di atas TCP, untuk VPS yang UDP-nya diblokir total dan tidak bisa membuat
perangkat TUN.

Dibangun dan diuji di VPS Muse pertama (Cloud A): peer `10.200.200.4`,
handshake jalan, panel WireGuard kebuka lewat terowongan, ADB ke HP tembus,
SSH masuk lewat terowongan tembus (v1.2.0).

> **v1.2.2 (5 Des 2026): install sshd dari cache .deb, tanpa apt.**
> `apt-get update` lewat egress proxy bisa 4–13 menit, dan lock dpkg
> sehabis ganti VM sering dipegang proses replay apt runtime — sshd jadi
> lama hidup. v1.2.2 menyimpan `.deb` `openssh-server` +
> `openssh-sftp-server` (~550 KB) di `$BASE/apt-cache/` (persisten di
> home); `supervise.sh` kini install dari cache dulu pakai `dpkg -i`
> (detik, tanpa jaringan), retry ~90 detik bila dpkg terkunci, baru
> fallback ke apt bila cache kosong; cache diisi ulang dari
> `/var/cache/apt/archives` sehabis install apt yang sukses, dan
> `install.sh` ikut men-seed cache saat install. Binary `wgtcp` tidak
> berubah dari v1.2.0/v1.2.1 (`main.go` sama), jadi asset rilis v1.2.2
> adalah binary yang sama.

> **v1.2.1 (1 Des 2026): sshd otomatis + kunci SSH auto-insert.**
> `install.sh` dan `supervise.sh` kini memastikan sshd ada dan jalan:
> install `openssh-server` bila paket hilang (VM baru), perbaiki
> `sshd_config` (key-only, `AuthorizedKeysFile` dua path), start sshd
> bila mati — dan masukkan kunci publik SSH otomatis dari
> `github.com/<user>.keys` (default `wahyusetiaone`, bisa di-override
> lewat env `WGUARD_GITHUB_USER`) ke `/root/.ssh/authorized_keys` dan
> `~/.ssh/authorized_keys`, dengan salinan persisten di
> `~/workspace/ssh-keys/github-<user>.pub` supaya selamat dari ganti VM.
> Binary `wgtcp` tidak berubah dari v1.2.0 (`main.go` sama), jadi asset
> rilis v1.2.1 adalah binary yang sama.

> **v1.2.0 (1 Des 2026): reverse forward + flag configurable.** `wgtcp` kini
> bisa menerima koneksi MASUK dari tunnel: listen di dalam netstack pada IP
> tunnel sendiri, lalu forward ke service localhost di VM. Bawaan:
> `<IP-tunnel-sendiri>:22` → `127.0.0.1:22`, jadi tunnel peer bisa SSH ke
> Muse ini tanpa perangkat TUN — terbukti 1 Des 2026 09:10 WIB, SSH laptop
> → `10.200.200.4:22` masuk sebagai root. Tambah port tidak perlu rebuild
> lagi: flag repeatable `-forward` (keluar) dan `-reverse` (masuk), lihat
> bagian Forward configurable.

> **v1.1.0 (29 Nov 2026): mode DIRECT — tanpa SSH.** `wgtcp` dial langsung
> ke relay Cloud D di port publik `48213` (TCP). Versi lama (v1.0.0) nebeng
> di dalam sesi SSH (`ssh -L` ke `127.0.0.1:51822`); cara itu sudah tidak
> dipakai lagi. Semua trafik tetap WireGuard terenkripsi, dan hanya peer
> dengan private key yang bisa handshake.

> **Satu Muse = satu peer.** Tiap Muse butuh `.conf` sendiri (private key +
> IP unik) dari panel WireGuard. Jangan pernah pakai ulang `.conf` Muse lain.

## Masalah yang diselesaikan

VPS Muse (container) tidak bisa jadi peer WireGuard biasa:

- `sendto`/`recvfrom` UDP **diblokir di level syscall**
  (`Operation not permitted`), bahkan ke localhost, bahkan di dalam user
  namespace.
- Perangkat TUN tidak bisa dibuat di namespace utama.
- Satu-satunya jalan keluar yang bebas: **TCP** — langsung ke relay
  Cloud D di port publik `48213` (dulu sempat lewat SSH, sudah ditinggalkan
  di v1.1.0 karena SSH-nya sering putus dan tunnel ikut mati).

WGuard menjalankan WireGuard sepenuhnya di userspace, di atas TCP:

```
Muse VPS                          Cloud D (217.216.146.111)
┌──────────────────────┐          ┌───────────────────────────────────┐
│ wgtcp (Go, statis)   │          │ wg-tcp-relay.py (systemd)         │
│  - wireguard-go      │  TCP     │  TCP 0.0.0.0:48213 (publik)       │
│  - Bind TCP khusus   │◄────────►│    ↕ framing 4-byte length        │
│  - netstack (TUN     │ langsung │  UDP 127.0.0.1:51821 → wg0        │
│    userspace)        │          │    (server WireGuard asli)        │
│  - forward lokal:    │          │                                   │
│    15555 → HP :5555  │          │ wg0 peers:                        │
│    18088 → panel     │          │  .2 MikroTik  .3 HP  .4 Muse-A…  │
│    18000 → SOCKS5    │          │                                   │
│  - reverse masuk:    │          │                                   │
│    :22 → sshd lokal  │          │                                   │
└──────────────────────┘          └───────────────────────────────────┘
```

## Isi repo

| File | Keterangan |
|---|---|
| `install.sh` | Installer: ambil binary (release / build dari source), pasang, tes relay, nyalakan klien, tunggu handshake. Sekaligus install sshd + kunci SSH (v1.2.1). |
| `src/` | Source Go `wgtcp` (`main.go`, `go.mod`, `go.sum`) — untuk build dari source / audit. |
| `supervise.sh` | Watchdog lokal: nyalakan ulang wgtcp bila mati; juga jaga sshd + kunci SSH tetap ada (v1.2.1). Dipakai cron 5 menit. |
| `wg-relay.py` | Relay TCP→UDP untuk Cloud D (**sudah terpasang sekali di Cloud D, dipakai bersama**). |
| `wg-tcp-relay.service` | Unit systemd relay Cloud D (**sudah terpasang sekali**). |
| `wg-muse.conf.example` | Template config — JANGAN dipakai apa adanya. |

Binary `wgtcp` yang sudah jadi (statis, x86-64) ada di
[Releases](https://github.com/wahyusetiaone/WGuard/releases) — installer
mengunduhnya dulu; bila gagal, ia build dari source secara otomatis.

## Modules

Modul opsional di `modules/` — TIDAK terpasang oleh `install.sh` utama.
Pasang hanya kalau diminta, satu modul satu installer sendiri.

| Modul | Keterangan |
|---|---|
| `modules/mqtt/` | **WGuard-MQTT** — client MQTT di tiap VM Muse, supaya panel pusat di Cloud D (`10.200.200.1:8090`) bisa kirim tugas/chat ke tiap Muse tanpa buka Muse satu-satu. Identitas dibaca dari `wg-muse.conf` VM itu sendiri (single source of truth); password MQTT diminta Muse saat install, tidak ditempel di prompt. Client terdaftar di supervise pola WGuard (cron 5 menit + hidup lagi sendiri setelah VM diganti). Lihat `modules/mqtt/README.md`. |

## Prasyarat (sebelum install)

1. **Peer WireGuard sendiri di Cloud D.** Buat di panel WireGuard
   (`http://10.200.200.1:8088`, menu Tambah Device — akses via terowongan).
   Panel memberi `.conf` berisi private key + IP unik (mis. `10.200.200.5/32`).
   **Satu Muse = satu peer.** Dua klien dengan private key yang sama akan
   saling rebut sesi.
2. **Linux x86-64.** `wgtcp` sendiri jalan sebagai user biasa; Go hanya
   dibutuhkan bila build dari source. SSH ke Cloud D TIDAK dibutuhkan
   lagi untuk terowongan (v1.1.0 direct). Root (atau sudo) dibutuhkan
   untuk langkah sshd di v1.2.1 (install `openssh-server` + config
   `sshd_config` + tulis `/root/.ssh/authorized_keys`); tanpa root,
   langkah itu dilewati dengan warning dan tunnel tetap terpasang.

## Cara pakai (tutorial)

```bash
# 1. Salin repo ini
git clone https://github.com/wahyusetiaone/WGuard.git
cd WGuard

# 2. Siapkan .conf sendiri dari panel (langkah prasyarat no. 1),
#    simpan sebagai wg-muse.conf, lalu install:
./install.sh --config /path/to/wg-muse.conf
```

Installer memasang ke `~/wg-tcp/` (binary, `supervise.sh`, `wg-muse.conf`
chmod 600, folder `logs/`), mengetes relay Cloud D di `217.216.146.111:48213`,
menyalakan wgtcp, lalu menunggu handshake (maks ~30 detik). Sukses bila status
menunjukkan `last_handshake_time_sec` bukan 0.

Tanpa `--config`, installer memakai `wg-muse.conf` di folder repo bila ada.

## Verifikasi

```bash
# Handshake + trafik (tunggu last_handshake_time_sec != 0)
curl -s http://127.0.0.1:18080/status

# Panel WireGuard lewat terowongan (harus HTTP 302 = halaman login)
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:18088/

# ADB ke HP (hanya bila Wireless debugging NYALA di HP;
# bila mati, jawabannya "connection refused" — jalurnya sampai, portnya tutup)
adb connect 127.0.0.1:15555
```

Forward lokal yang disediakan wgtcp:

| Lokal | Tujuan | Keterangan |
|---|---|---|
| `127.0.0.1:15555` | `10.200.200.3:5555` | ADB HP (Wireless debugging) |
| `127.0.0.1:18088` | `10.200.200.1:8088` | Panel WireGuard |
| `127.0.0.1:18080/status` | — | Status WG (tanpa private key) |
| `127.0.0.1:18000` | alamat apa pun di `10.200.200.0/24` | SOCKS5 gateway (lihat bawah) |
| `<IP-tunnel-sendiri>:22` | `127.0.0.1:22` | Reverse forward (v1.2.0): SSH masuk ke Muse ini |

## SOCKS5 gateway (tanpa forward per port)

Sejak 24 Nov 2026, `wgtcp` juga melayani proxy SOCKS5 di
`127.0.0.1:18000` — satu pintu umum ke seluruh jaringan tunnel. Alamat
TCP apa pun di `10.200.200.0/24` bisa dijangkau lewat proxy ini, tanpa
menambah forward per port. Contoh yang paling penting: SSH ke Cloud D
lewat tunnel (bukan IP publik):

```bash
ssh -o ProxyCommand="nc -X 5 -x 127.0.0.1:18000 %h %p" root@10.200.200.1
```

Atau simpan sebagai alias di `~/.ssh/config`:

```
Host cloudd-tunnel
    HostName 10.200.200.1
    User root
    ProxyCommand nc -X 5 -x 127.0.0.1:18000 %h %p
```

> **Aturan: SSH ke Cloud D hanya lewat tunnel ini — jangan pakai IP
> publik.** (Sejak v1.1.0 terowongan tidak lagi memakai SSH, jadi tidak
> ada lagi pengecualian: semua SSH admin lewat SOCKS ini.)

Batasan proxy ini: hanya alamat IP langsung (tidak ada nama domain —
tidak ada klien DNS di netstack, dan nama publik memang tidak lewat
tunnel), hanya TCP CONNECT, tanpa autentikasi (hanya listen di
localhost, sama seperti forward lainnya).

## Forward configurable (v1.2.0)

Ada dua arah forward di `wgtcp`, dan sejak v1.2.0 keduanya bisa ditambah
lewat flag repeatable — tanpa rebuild, cukup restart `wgtcp` dengan flag
baru. Flag bersifat **tambahan** di atas default bawaan, bukan pengganti.
Format salah ditolak saat start dengan pesan jelas (fail fast).

```bash
# Keluar (outbound): listen di localhost VM, dial ke tunnel.
# Contoh: port lokal 18089 -> service di 10.200.200.31:8080
-forward 127.0.0.1:18089=10.200.200.31:8080

# Masuk (inbound / reverse): listen di dalam netstack pada IP tunnel
# sendiri, forward ke service localhost di VM.
# Contoh: 10.200.200.4:8080 -> service lokal di 127.0.0.1:8080
-reverse 10.200.200.4:8080=127.0.0.1:8080
```

Default bawaan (selalu aktif, tanpa flag):

| Arah | Forward | Keterangan |
|---|---|---|
| Keluar | `127.0.0.1:15555` → `10.200.200.3:5555` | ADB HP |
| Keluar | `127.0.0.1:18088` → `10.200.200.1:8088` | Panel WireGuard |
| Masuk | `<IP-tunnel-sendiri>:22` → `127.0.0.1:22` | SSH masuk ke Muse ini |
| — | `127.0.0.1:18000` | SOCKS5 gateway (lihat atas) |

### Reverse forward: kenapa harus di netstack

v1.1.0 hanya punya arah keluar (`forwardTCP`): listen di localhost, dial
ke tunnel. Arah masuk tidak bisa begitu saja, karena VM Muse tidak punya
perangkat TUN kernel — tidak ada interface `10.200.200.x` di kernel yang
bisa di-listen.

`forwardReverse` (pola dari Muse D, peer `10.200.200.31`) menyelesaikannya
di userspace: `tnet.ListenTCPAddrPort()` listen **di dalam netstack**
(gVisor) pada IP tunnel sendiri, lalu tiap koneksi di-proxy ke
`127.0.0.1:<port>` di loopback host, byte disalin dua arah. Paket inbound
tidak pernah menyentuh kernel sebagai `10.200.200.x` — diterima di
userspace lalu diteruskan ke localhost. Contoh yang sudah terbukti jalan:
game server Muse D di `10.200.200.31:18082` → `127.0.0.1:18082`.

Percobaan pendekatan lain (30 Nov–1 Des 2026, stack TUN di dalam user
namespace `unshare -Urn` + sshd di dalam namespace) menunjukkan ping
masuk tapi SYN TCP ke `:22` tidak pernah sampai ke sshd — jadi pendekatan
namespace ditinggalkan, netstack yang dipakai.

**Bukti v1.2.0:** 1 Des 2026 09:10 WIB, SSH dari laptop
(`ssh root@10.200.200.4`) masuk sebagai root via reverse forward `:22`.
Sebelumnya diuji dua jalur: via SOCKS (`nc` ke `10.200.200.4:22` mengembalikan
banner `SSH-2.0-OpenSSH_9.6p1`) dan dari Cloud D
(`/dev/tcp/10.200.200.4/22` CONNECT-OK + banner yang sama).

Catatan: reverse forward listen pada IP tunnel **milik peer ini sendiri**
(diambil dari `Address` di `.conf`), jadi binary yang sama bekerja di Muse
mana pun — tiap peer otomatis dapat IP-nya sendiri. Jangan pakai IP peer
lain di `-reverse`: paketnya tidak akan pernah sampai ke VM ini.

## SSHD otomatis (v1.2.1)

Reverse forward `:22` (v1.2.0) tidak ada gunanya bila VM tidak punya sshd:
VM Muse yang baru diganti tidak membawa `openssh-server`, dan `supervise.sh`
lama tidak pernah mengecek sshd. v1.2.1 menutup bolong itu.

**Yang dilakukan `install.sh` (sekali, saat install) dan `supervise.sh`
(tiap 5 menit, lewat cron watchdog):**

1. **Install `openssh-server` bila belum ada** — dicek dari binary `sshd`;
   bila hilang, `apt-get install -y openssh-server` lalu
   `systemctl enable --now ssh` (fallback `service ssh start`).
2. **Perbaiki `sshd_config`** — pastikan berisi `PubkeyAuthentication yes`,
   `PasswordAuthentication no`, dan
   `AuthorizedKeysFile /root/.ssh/authorized_keys /home/hatch/.ssh/authorized_keys`
   (path kedua mengikuti `$HOME` saat install). Bila berubah, dicek dulu
   dengan `sshd -t` baru di-reload; bila `sshd -t` gagal, config dibiarkan
   apa adanya.
3. **Start sshd bila mati** — `systemctl is-active ssh`, bila bukan active
   maka `systemctl start ssh`.
4. **Masukkan kunci SSH publik otomatis** — dari endpoint publik
   `https://github.com/<user>.keys` (tanpa token, tanpa login), default
   user `wahyusetiaone`, override lewat env `WGUARD_GITHUB_USER`:
   `WGUARD_GITHUB_USER=wahyusetiaone ./install.sh` (atau export sebelum
   cron `supervise.sh` jalan). Kunci dipasang idempotent (tidak duplikat)
   ke `/root/.ssh/authorized_keys` DAN `$HOME/.ssh/authorized_keys`
   (dir 700, file 600), dan salinannya disimpan persisten di
   `~/workspace/ssh-keys/github-<user>.pub` supaya selamat dari ganti VM.
   Bila fetch gagal (offline), dipakai salinan persisten bila ada; bila
   tidak ada keduanya, hanya warning — install tetap lanjut.

Semua langkah sshd bersifat best-effort: gagal di satu langkah tidak
menggagalkan install maupun supervisi `wgtcp`, hanya dicatat (install:
warning ke stderr; supervise: baris log di `logs/supervise.log`).

**v1.2.2 — cache .deb (5 Des 2026):** langkah install di atas kini coba
cache dulu: bila `$BASE/apt-cache/` berisi `.deb` `openssh-server` dan
`openssh-sftp-server`, install pakai `dpkg -i` (tanpa `apt-get update`,
tanpa jaringan — detik, bukan menit). Bila `dpkg` terkunci proses lain
(replay apt runtime sehabis ganti VM), dicoba ulang sampai ~90 detik;
bila cache kosong atau install gagal, fallback ke apt seperti biasa.
Cache diisi ulang otomatis dari `/var/cache/apt/archives` sehabis
install apt yang sukses, dan `install.sh` men-seed cache saat install
pertama.

Catatan: kunci yang dimasukkan adalah kunci **publik** — aman dibagikan,
dan sumbernya (`github.com/<user>.keys`) memang halaman publik GitHub.
Yang masuk ke VM hanyalah kunci publik; private key tidak pernah keluar
dari laptop pemiliknya.

## Watchdog (cron 5 menit, di VPS Muse)

Supervise script sudah ikut terpasang (`~/wg-tcp/supervise.sh`). Supaya
tunnel hidup lagi sesudah VM diganti / proses mati, pasang cron interval
5 menit di Muse. Sejak v1.2.1 `supervise.sh` tidak hanya menjaga `wgtcp`,
tapi juga sshd (install bila hilang, perbaiki config, start bila mati)
dan kunci SSH (lihat bagian "SSHD otomatis" di atas) — jadi satu cron
ini cukup untuk keduanya.

- **id:** `wg-tunnel-watchdog`
- **jadwal:** interval, tiap `5m`
- **isi tugas:** jalankan `~/wg-tcp/supervise.sh`, lalu baca 10 baris
  terakhir `~/wg-tcp/logs/supervise.log`. Bila tidak ada baris baru soal
  restart/kegagalan, diam (jangan kirim apa-apa). Bila ada komponen yang
  di-restart atau gagal start, kirim pesan singkat ke chat utama
  (komponen apa, jam berapa, apakah sekarang sudah hidup lagi).

## Recovery pasca-replace VM

VM Muse diganti berkali-kali (container baru, semua isi `/root` dan `/etc`
hilang, yang selamat hanya file di `/home`). WGuard dirancang supaya
hidup lagi sendiri sesudah replace:

**Otomatis — tidak perlu diapa-apakan:**

- Semua yang dibutuhkan `wgtcp` untuk start ada di `~/workspace`
  (persisten): binary `wgtcp` (statis, tanpa dependensi sistem),
  `supervise.sh`, dan `wg-muse-a.conf` (private key). Tidak ada dependensi
  di `/root` atau `/etc`.
- Cron `wg-tunnel-watchdog` (tiap 5 menit, dikelola runtime, bukan
  crontab sistem) menjalankan `supervise.sh`, yang memeriksa healthz dan
  menyalakan ulang `wgtcp` bila mati. Jadi tunnel pulih sendiri dalam
  hitungan menit sesudah VM diganti.
- Reverse forward ikut hidup bersama `wgtcp` — listener `:22` (dan
  flag `-reverse` lain) adalah bagian dari proses `wgtcp` sendiri, bukan
  service terpisah. Begitu tunnel handshake lagi, port reverse terbuka
  lagi tanpa langkah tambahan.
- `forwardReverse` tidak bergantung pada sshd yang sudah jalan saat
  `wgtcp` start: listener dibuka di netstack terlepas dari sshd, dan
  tiap koneksi masuk baru dial ke `127.0.0.1:22` secara terpisah. Kalau
  sshd telat naik, koneksi saat itu gagal tapi koneksi berikutnya tetap
  bisa masuk tanpa restart `wgtcp`.
- sshd host dipulihkan `supervise.sh` (tiap 5 menit, lewat cron
  `wg-tunnel-watchdog`): install ulang `openssh-server` bila paket hilang,
  start sshd bila mati, perbaiki `sshd_config` (`PasswordAuthentication no`
  + `AuthorizedKeysFile` kedua path), dan pastikan kunci publik dari
  `github.com/<user>.keys` ada di kedua `authorized_keys` (salinan
  persisten di `~/workspace/ssh-keys/github-<user>.pub`). Dulu tugas ini
  dipegang cron terpisah `reverse-tunnel-5222-watchdog` di Muse A; sejak
  v1.2.1 logikanya sudah masuk repo, cron lama itu tidak lagi dibutuhkan
  untuk sshd (tapi tetap jalan untuk terowongan 5222-nya).

**Manual / yang perlu diketahui:**

- **Host key berubah tiap replace.** `/etc/ssh/ssh_host_*` dibuat ulang
  saat VM diganti, jadi fingerprint SSH berubah — SSH pertama sesudah
  replace akan minta accept-new. Itu normal; cocokkan fingerprint yang
  tampil dengan yang dicatat, lalu terima. (Usulan: backup host key ke
  `~/workspace` supaya fingerprint stabil — belum diterapkan.)
- Pesan `System is booting up. Unprivileged users are not permitted to
  log in yet` (file `/run/nologin` yang tertinggal sesudah boot) bisa
  muncul saat login — untuk root tidak menghalangi masuk.
- Bila tunnel tidak pulih sendiri dalam ~10 menit sesudah replace, cek
  `~/wg-tcp/logs/supervise.log` dan `curl -s
  http://127.0.0.1:18080/status` — bila `last_handshake_time_sec` tetap
  0, cek relay Cloud D (`systemctl status wg-tcp-relay.service`).

## Relay Cloud D (SUDAH terpasang — hanya bila perlu pasang ulang)

Relay ini **satu untuk semua Muse**. Jangan install per Muse. Sejak
perbaikan 23 Nov 2026, relay melayani banyak Muse bersamaan di port yang
sama (satu thread + satu socket UDP per koneksi TCP) — tidak perlu relay
kedua per Muse.

```bash
# di Cloud D sebagai root:
cp wg-relay.py /usr/local/bin/wg-relay.py
cp wg-tcp-relay.service /etc/systemd/system/wg-tcp-relay.service
systemctl daemon-reload
systemctl enable --now wg-tcp-relay.service
systemctl status wg-tcp-relay.service
ss -ltn | grep 48213   # harus LISTEN 0.0.0.0:48213
```

Sejak v1.1.0 relay mendengarkan di port publik `48213` (bukan
`127.0.0.1:51822` lagi). Port itu dijaga dua lapis: handshake WireGuard
hanya berhasil untuk peer yang punya private key, dan firewall membatasi
koneksi baru per IP (hashlimit ~10/menit, burst 20) supaya tidak gampang
di-DoS:

```bash
# di Cloud D sebagai root (sekali saja; simpan agar tahan reboot):
iptables -A INPUT -p tcp --dport 48213 -m conntrack --ctstate NEW \
  -m hashlimit --hashlimit-name wguard-relay --hashlimit-mode srcip \
  --hashlimit-above 10/min --hashlimit-burst 20 -j DROP
iptables-save > /etc/iptables/rules.v4   # bila iptables-persistent terpasang
```

Cek log relay: `journalctl -u wg-tcp-relay.service -f`

## Troubleshooting

| Gejala | Kemungkinan penyebab |
|---|---|
| `tcpBind: not connected` berulang | Koneksi TCP ke relay putus — cek `curl -s http://127.0.0.1:18080/status` dan log wgtcp; jalankan `supervise.sh`. |
| Handshake tidak selesai, `tx_bytes=0` | Relay Cloud D mati — cek `systemctl status wg-tcp-relay.service` di Cloud D. |
| `Failed to send handshake initiation` di awal lalu sembuh | Normal: peer sempat kirim sebelum TCP tersambung; retry ke-2 berhasil. |
| `adb connect` → `connection refused` | Jalur sampai, tapi Wireless debugging di HP belum nyala. |
| `adb connect` → timeout | Tunnel/peer belum handshake — cek `/status` dan log wgtcp. |
| Dua Muse pakai `.conf` yang sama | Jangan. Buat peer baru di panel untuk Muse kedua. |
| `install.sh` bilang relay tidak terjangkau | Relay Cloud D mati atau port 48213 terblokir — cek `systemctl status wg-tcp-relay.service` di Cloud D dan `ss -ltn \| grep 48213`. |
| `install.sh` gagal unduh binary + gagal build | Cek akses internet ke github.com / go.dev dari VPS. |

## Keamanan

- Private key tiap peer **hanya ada di `.conf` Muse itu** (`wg-muse.conf`,
  chmod 600). Jangan taruh di repo, jangan kirim lewat chat umum.
- Public key server (`3oC/jW09…`) boleh disebar — itu kunci publik.
- Relay di Cloud D listen di `0.0.0.0:48213` (publik, v1.1.0). Yang bisa
  *masuk* tetap hanya peer WireGuard dengan private key — orang luar bisa
  mengetok portnya, tapi handshake gagal dan koneksi baru dibatasi
  hashlimit di firewall (lihat bagian Relay Cloud D).
- Repo ini **tidak berisi kredensial apa pun** — config contoh hanya
  placeholder.

## Build dari source (manual)

```bash
# butuh Go 1.22+; modul diambil dari proxy Go (butuh akses internet)
cd src
go mod tidy
CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o wgtcp .
```

Catatan: `gvisor.dev/gvisor` harus versi yang dipin wireguard-go
(`v0.0.0-20250503011706-39ed1f5ac29c`) — versi terbaru saat penulisan
paket ini rusak (file `bridge_test.go` nyasar ke package `stack`).

Juga perlu diingat dari pembangunan awal: `Bind.Close()` dipanggil
`wireguard-go` SEBELUM `Open()` (saat `IpcSet`) — stop channel harus
per-generasi, kalau tidak reader mati diam-diam dan handshake gagal
dengan pesan `not connected`.
