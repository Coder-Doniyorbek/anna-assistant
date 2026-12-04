"""Drive'dagi kunlik zaxiradan bazani tiklash.

1. Google Drive -> «Anna zaxira» -> kerakli sana papkasini kompyuterga yuklab oling (zip bo'lsa — oching).
2. Anna'ni to'xtating (ishlab turgan nusxa o'zgarishlarni ustidan yozib yuboradi).
3. python restore_backup.py <papka> --yes             # barcha kolleksiyalar
   python restore_backup.py <papka> --yes --only archive,history

Hujjatlar _id bo'yicha yoziladi (bor bo'lsa — zaxiradagi bilan almashtiriladi, yo'q bo'lsa — qo'shiladi).
Bazadagi zaxirada yo'q yozuvlar O'CHIRILMAYDI. Oxirida baza Drive'ga ("Anna DB") to'liq qayta yoziladi.
"""
import argparse
import asyncio
import gzip
import os
import sys

from bson import json_util
from pymongo import ReplaceOne

import instance
import storage

BATCH = 500


async def restore_file(path: str, name: str) -> int:
    coll = storage.raw_collection(name)
    ops, n = [], 0
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            doc = json_util.loads(line)
            if "data" in doc and "drive_id" not in doc:
                continue   # eski (MongoDB davridagi) zaxira: fayl bazaning ichida — endi media Drive'da alohida
            ops.append(ReplaceOne({"_id": doc["_id"]}, doc, upsert=True))
            if len(ops) >= BATCH:
                await coll.bulk_write(ops, ordered=False)
                n += len(ops)
                ops = []
    if ops:
        await coll.bulk_write(ops, ordered=False)
        n += len(ops)
    return n


def find_files(folder: str, only: set[str] | None) -> list[tuple[str, str]]:
    out = []
    for fname in sorted(os.listdir(folder)):
        if fname.endswith(".jsonl.gz"):
            name = fname[: -len(".jsonl.gz")]
            if name != "locks" and (not only or name in only):
                out.append((os.path.join(folder, fname), name))
    return out


async def main(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(description="Anna: Drive zaxirasidan bazani tiklash")
    ap.add_argument("folder", help="yuklab olingan zaxira papkasi (ichida *.jsonl.gz)")
    ap.add_argument("--yes", action="store_true", help="tasdiqlash — busiz hech narsa yozilmaydi")
    ap.add_argument("--only", default="", help="faqat shu kolleksiyalar, vergul bilan: archive,history")
    args = ap.parse_args(argv)
    only = {s.strip() for s in args.only.split(",") if s.strip()} or None
    files = find_files(args.folder, only)
    if not files:
        sys.exit("Papkada .jsonl.gz fayl topilmadi")
    print("Tiklanadi:", ", ".join(n for _, n in files))
    if not args.yes:
        sys.exit("Tasdiqlash uchun --yes qo'shing (bazadagi bir xil _id li yozuvlar almashtiriladi).")
    if not await storage.init(retry_forever=False, load_db=False):
        sys.exit("Google Drive'ga ulanib bo'lmadi (.env dagi GOOGLE_OAUTH_* va GOOGLE_DRIVE_ROOT_FOLDER_ID)")
    if not await storage.acquire_lock(instance.INSTANCE_ID, instance.TTL):
        sys.exit("Anna hozir ishlab turibdi — avval uni to'xtating (yoki 1 daqiqa kuting), keyin qayta urining.")
    try:
        if not await storage.load(retry_forever=False):
            sys.exit("Baza Drive'dan yuklanmadi")
        for path, name in files:
            print(f"{name}: {await restore_file(path, name)} ta yozuv tiklandi")
        print("Drive'ga yozilyapti...")
        await storage.save_now(full=True)
        print("Tayyor.")
    finally:
        await storage.release_lock(instance.INSTANCE_ID)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
