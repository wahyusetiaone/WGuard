#!/usr/bin/env bash
# WGuard-MQTT — hook jawab-inbox: bangunkan Muse HANYA bila ada pesan panel baru.
#
# Script polling ringan (bukan agen): tiap dipanggil runtime hook, scan
# inbox dan jawab SATU dari dua: silent (tidak ada pesan baru — Muse
# tetap tidur) atau wake (ada pesan baru — bangunkan Muse untuk menjawab).
# Dipasang oleh modules/mqtt/install.sh ke ~/hooks/scripts/ dan ke
# ~/wguard-mqtt/ (salinan kanonis); supervise.sh memastikan
# file di ~/hooks/scripts/ tetap ada.
#
# Pesan baru = file *.json tanpa pasangan *.done dan tanpa *.claimed.
# Klaim (.claimed) dibuat worker SEBELUM menjawab supaya pesan tidak
# dijawab dua kali bila dua wake berdekatan; klaim basi (>10 menit:
# worker-nya mati/timeout) dihapus supaya pesan dibangunkan lagi.
# Abaikan *.tmp (file sedang ditulis client) dan file JSON tidak valid.
#
# Desain satu worker: worker yang bangun menulis heartbeat
# $BASE_DIR/.worker-active (disentuh tiap langkah + tiap cek inbox,
# dihapus saat giliran selesai). Kalau heartbeat masih segar (<60 detik),
# hook TIDAK membangunkan worker baru walau ada pesan baru — susulan itu
# diserahkan ke worker yang sedang aktif (wait-loop-nya yang mengambil).
# Kalau heartbeat basi/tidak ada, hook bangunkan worker baru seperti biasa.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
BASE_DIR="/home/hatch/wguard-mqtt"
INBOX_DIR="$BASE_DIR/inbox"
HEARTBEAT="$BASE_DIR/.worker-active"
HEARTBEAT_STALE_SEC=60
STALE_MIN=10
MAX_IDS=20

# Bersihkan klaim basi supaya pesan bisa dibangunkan lagi (jangan di dry-run).
if [[ "${HATCH_HOOK_DRY_RUN-0}" != "1" ]]; then
  find "$INBOX_DIR" -maxdepth 1 -name "*.claimed" -mmin +"$STALE_MIN" -delete 2>/dev/null || true
fi

new_ids=()
wake_ids=()
# Identitas Muse ini (untuk aturan tag): dari file muse-id install.sh.
MY_ID="$(cat "$BASE_DIR/muse-id" 2>/dev/null || true)"
shopt -s nullglob
for f in "$INBOX_DIR"/*.json; do
  base="$(basename "$f" .json)"
  [[ "$base" == *.tmp ]] && continue
  [[ -e "$INBOX_DIR/$base.done" ]] && continue
  [[ -e "$INBOX_DIR/$base.claimed" ]] && continue
  # Hanya file JSON valid berisi msg_id.
  if ! msg_id="$(jq -r '.msg_id // empty' "$f" 2>/dev/null)" || [[ -z "$msg_id" ]]; then
    continue
  fi
  new_ids+=("$msg_id")
  # Aturan tag (no. 8): pesan 1:1/broadcast selalu membangunkan. Pesan
  # grup HANYA membangunkan bila: di-tag (mentions berisi id saya atau
  # "all"), dari panel (Wahyu/pengumuman/polling), dari lead grup, atau
  # kind system. Pesan grup tanpa tag tetap tercatat di inbox (konteks,
  # dibaca worker saat bangun) tapi TIDAK membangunkan worker — ini yang
  # memutus loop ack. Gagal parse -> bangunkan (fail-open, jangan sampai
  # pesan hilang diam-diam).
  wake="1"
  if [[ -n "$(jq -r '.group_id // empty' "$f" 2>/dev/null)" ]]; then
    wake="$(jq -r --arg me "$MY_ID" '
      ((.mentions // []) + (.meta.mentions // [])) as $m
      | if (($m | index($me)) != null) or (($m | index("all")) != null)
           or (.sender // "") == "panel"
           or ((.sender // "") == (.brief.lead // "") and (.brief.lead // "") != "")
           or (.meta.kind // "") == "system"
        then "1" else "0" end' "$f" 2>/dev/null || echo "1")"
  fi
  if [[ "$wake" == "1" ]]; then wake_ids+=("$msg_id"); fi
done
shopt -u nullglob

if [[ "${#new_ids[@]}" -eq 0 ]]; then
  silent "tidak ada pesan panel baru"
fi

# Hanya pesan konteks (grup tanpa tag) -> jangan bangunkan.
if [[ "${#wake_ids[@]}" -eq 0 ]]; then
  log "hanya pesan grup konteks (tanpa tag) — tidak membangunkan" \
    "$(jq -cn --argjson count "${#new_ids[@]}" '{count: $count}')"
  silent "hanya pesan konteks, tidak membangunkan"
fi

# Satu worker: ada pesan baru tapi worker sedang aktif -> serahkan ke dia.
if [[ -f "$HEARTBEAT" ]]; then
  now="$(date +%s)"
  mt="$(stat -c %Y "$HEARTBEAT" 2>/dev/null || echo 0)"
  age=$((now - mt))
  if [[ "$age" -lt "$HEARTBEAT_STALE_SEC" ]]; then
    count="${#wake_ids[@]}"
    shown_ids=("${wake_ids[@]:0:$MAX_IDS}")
    ids_json="$(printf '%s\n' "${shown_ids[@]}" | jq -R . | jq -s .)"
    payload="$(jq -cn --argjson ids "$ids_json" --argjson count "$count" --argjson pending "${#new_ids[@]}" '{count: $count, msg_ids: $ids, pending: $pending}')"
    log "pesan baru diserahkan ke worker aktif" "$payload"
    silent "worker aktif, susulan diserahkan ke worker"
  fi
fi

count="${#wake_ids[@]}"
shown_ids=("${wake_ids[@]:0:$MAX_IDS}")
ids_json="$(printf '%s\n' "${shown_ids[@]}" | jq -R . | jq -s .)"
payload="$(jq -cn --argjson ids "$ids_json" --argjson count "$count" --argjson pending "${#new_ids[@]}" '{count: $count, msg_ids: $ids, pending: $pending}')"
log "pesan panel baru di inbox" "$payload"
wake "pesan panel baru di inbox" "$payload"
