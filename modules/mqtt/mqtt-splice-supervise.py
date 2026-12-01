#!/usr/bin/env python3
"""Sisipkan blok supervise MQTT (mqtt-supervise-block.sh) ke supervise.sh
WGuard (~/wg-userspace/supervise.sh) di antara marker
'# BEGIN WGUARD-MQTT' dan '# END WGUARD-MQTT'. Idempotent: kalau marker
sudah ada, blok lama diganti blok baru; kalau belum ada, blok ditempel
di akhir file. Dipakai modules/mqtt/install.sh.
Pemakaian: python3 mqtt-splice-supervise.py <block-file> <target-file>
"""
import sys

BEGIN = "# BEGIN WGUARD-MQTT"
END = "# END WGUARD-MQTT"


def main():
    block_file, target_file = sys.argv[1], sys.argv[2]
    with open(block_file, "r", encoding="utf-8") as f:
        block = f.read().rstrip("\n") + "\n"
    if BEGIN not in block or END not in block:
        print(f"block file {block_file} tidak berisi marker {BEGIN}/{END}", file=sys.stderr)
        return 1
    with open(target_file, "r", encoding="utf-8") as f:
        target = f.read()
    if BEGIN in target and END in target:
        start = target.index(BEGIN)
        # Mundur ke awal blok komentar header di atas BEGIN (baris-baris
        # "#" yang bersambung tepat sebelum marker) supaya splice ulang
        # mengganti komentar lama juga, bukan menggandakannya.
        lines = target[:start].splitlines(keepends=True)
        i = len(lines) - 1
        while i >= 0 and lines[i].strip() == "":
            i -= 1
        while i >= 0 and lines[i].startswith("#"):
            i -= 1
        start = sum(len(l) for l in lines[:i + 1])
        end = target.index(END) + len(END)
        # Sertakan newline akhir baris END.
        if end < len(target) and target[end] == "\n":
            end += 1
        new = target[:start] + block + target[end:]
        action = "diganti"
    else:
        new = target.rstrip("\n") + "\n\n" + block
        action = "ditempel"
    with open(target_file, "w", encoding="utf-8") as f:
        f.write(new)
    # Verifikasi: baca ulang, blok harus ada utuh sekali.
    with open(target_file, "r", encoding="utf-8") as f:
        check = f.read()
    if check.count(BEGIN) != 1 or check.count(END) != 1 or block.strip() not in check:
        print("VERIFIKASI GAGAL: blok tidak utuh di target", file=sys.stderr)
        return 1
    print(f"blok MQTT {action} di {target_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
