#!/usr/bin/env bash
# WGuard-MQTT — hook jawab-inbox: bangunkan Muse HANYA bila ada pesan panel baru.
#
# Script polling ringan (bukan agen): tiap dipanggil runtime hook, scan
# inbox dan jawab SATU dari dua: silent (tidak ada pesan baru — Muse
# tetap tidur) atau wake (ada pesan baru — bangunkan Muse untuk menjawab).
# Dipasang oleh modules/mqtt/install.sh ke ~/hooks/scripts/ dan ke
# ~/workspace/wguard-mqtt/ (salinan kanonis); supervise.sh memastikan
# file di ~/hooks/scripts/ tetap ada.
#
# Pesan baru = file *.json tanpa pasangan *.done dan tanpa *.claimed.
# Klaim (.claimed) dibuat worker SEBELUM menjawab supaya pesan tidak
# dijawab dua kali bila dua wake berdekatan; klaim basi (>10 menit:
# worker-nya mati/timeout) dihapus supaya pesan dibangunkan lagi.
# Abaikan *.tmp (file sedang ditulis client) dan file JSON tidak valid.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"
INBOX_DIR="/home/hatch/workspace/wguard-mqtt/inbox"
STALE_MIN=10
MAX_IDS=20

# Bersihkan klaim basi supaya pesan bisa dibangunkan lagi (jangan di dry-run).
if [[ "${HATCH_HOOK_DRY_RUN-0}" != "1" ]]; then
  find "$INBOX_DIR" -maxdepth 1 -name "*.claimed" -mmin +"$STALE_MIN" -delete 2>/dev/null || true
fi

new_ids=()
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
done
shopt -u nullglob

if [[ "${#new_ids[@]}" -eq 0 ]]; then
  silent "tidak ada pesan panel baru"
fi

count="${#new_ids[@]}"
shown_ids=("${new_ids[@]:0:$MAX_IDS}")
ids_json="$(printf '%s\n' "${shown_ids[@]}" | jq -R . | jq -s .)"
payload="$(jq -cn --argjson ids "$ids_json" --argjson count "$count" '{count: $count, msg_ids: $ids}')"
log "pesan panel baru di inbox" "$payload"
wake "pesan panel baru di inbox" "$payload"
