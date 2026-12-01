"""MongoDB Atlas'dagi bazani Google Drive'ga ko'chirish (bir marta, kompyuterda).

    python migrate_mongo_to_drive.py            # ko'chirish
    python migrate_mongo_to_drive.py --force    # Drive'da baza allaqachon bo'lsa ham ustidan yozish

Kerak: .env da MONGODB_URI (eski baza) va GOOGLE_OAUTH_* + GOOGLE_DRIVE_ROOT_FOLDER_ID.
Anna ishlab turgan bo'lsa — avval to'xtating (skript nusxa qulfini tekshiradi).

1. Atlas'dagi barcha kolleksiyalar o'qiladi (locks dan tashqari).
2. Media (archive_media, ig_media) Drive'dagi «Anna DB/media» papkasiga alohida fayl bo'lib yuklanadi,
   bazada faqat havolasi qoladi. Skript uzilib qolsa — qayta ishga tushiring: yuklanganlari o'tkazib yuboriladi.
3. Qolgan hammasi «Anna DB/snapshot» ga yoziladi, manifest.json yaratiladi.
4. Tekshiruv: baza Drive'dan qaytadan o'qilib, har kolleksiyadagi yozuvlar soni Atlas bilan solishtiriladi.

Atlas'dagi ma'lumotlarga TEGILMAYDI — hammasi to'g'ri ekanini ko'rgach, Atlas'ni o'zingiz o'chirasiz.
"""
import argparse
import asyncio
import sys

import config
import drivedb
import gdrive
import health
import instance
import memdb
import storage

SKIP = {"locks"}
MEDIA = {"archive_media", "ig_media"}
PARALLEL = 4
_media_folder = ""


def _transient(e: BaseException) -> bool:
    """Internet uzilishi (Drive yoki Atlas) yoki Google'ning vaqtincha xatosi."""
    import httpx
    from pymongo.errors import AutoReconnect, NetworkTimeout, ServerSelectionTimeoutError
    if isinstance(e, (httpx.TransportError, AutoReconnect, NetworkTimeout, ServerSelectionTimeoutError)):
        return True
    return isinstance(e, gdrive.DriveError) and (e.status in (0, 429) or e.status >= 500)


async def _retry(make, attempts: int = 12):
    """Internet uzilsa yoki Google vaqtincha xato bersa — kutib qayta urinadi (ko'chirish to'xtab qolmasin).
    make() — korutina yoki oddiy qiymat qaytaradi (sinxron pymongo chaqiruvlari ham shu yerdan)."""
    for i in range(attempts):
        try:
            res = make()
            return await res if asyncio.iscoroutine(res) else res
        except Exception as e:
            if not _transient(e) or i == attempts - 1:
                raise
            wait = min(2 ** i, 60)
            print(f"\n  ⚠️ internet uzildi ({type(e).__name__}) — {wait} soniyadan keyin qayta urinaman",
                  flush=True)
            await asyncio.sleep(wait)


def media_name(coll: str, doc: dict) -> str:
    if coll == "archive_media":
        return f"a_{doc['_id']}"
    return f"ig_{doc.get('thread_id')}_{doc.get('msg_id')}"


async def migrate_media(mongo, coll: str, db: memdb.Database, existing: dict[str, str]) -> tuple[int, int, int]:
    """(yuklandi, oldin yuklangan, fayli yo'q). Avval faqat ma'lumotlar (fayllarsiz) o'qiladi; Drive'da hali
    yo'q fayllargina Atlas'dan bittalab olinadi — qayta ishga tushirilganda yuklanganlari qayta tortilmaydi."""
    uploaded = skipped = empty = 0
    target = db[coll]
    sem = asyncio.Semaphore(PARALLEL)
    metas = await _retry(lambda: list(mongo[coll].find({}, {"data": 0})))
    total = len(metas)

    async def one(doc: dict) -> None:
        nonlocal uploaded, skipped, empty
        name = media_name(coll, doc)
        if name in existing:
            doc["drive_id"] = existing[name]
            skipped += 1
            target._load(doc)
            return
        async with sem:
            full = await _retry(lambda: mongo[coll].find_one({"_id": doc["_id"]}, {"data": 1}))
            data = (full or {}).get("data")
            if not data:
                empty += 1
                return
            res = await _retry(lambda: gdrive.upload(
                name, bytes(data), mime=doc.get("mime") or "application/octet-stream", parent=_media_folder))
        doc["drive_id"] = existing[name] = res["id"]
        doc.setdefault("size", len(data))
        uploaded += 1
        target._load(doc)

    step = PARALLEL * 4
    for i in range(0, total, step):
        await asyncio.gather(*(one(d) for d in metas[i:i + step]))
        print(f"\r  {coll}: {min(i + step, total)}/{total}", end="", flush=True)
    print(f"\r  {coll}: {total}/{total} — yangi yuklandi {uploaded}, oldin yuklangan {skipped}, bo'sh {empty}")
    return uploaded, skipped, empty


async def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="MongoDB Atlas -> Google Drive ko'chirish")
    ap.add_argument("--force", action="store_true", help="Drive'da baza bo'lsa ham ustidan yozish")
    args = ap.parse_args(argv)

    if not config.MONGODB_URI:
        print("❌ .env da MONGODB_URI yo'q (eski Atlas bazasi manzili)")
        return 1
    if not await storage.init(retry_forever=False, load_db=False):
        print("❌ Google Drive'ga ulanib bo'lmadi: " + (await gdrive.check() or ", ".join(gdrive.missing())))
        return 1
    if not await storage.acquire_lock(instance.INSTANCE_ID, instance.TTL):
        print("❌ Anna hozir ishlab turibdi — avval to'xtating (yoki 1 daqiqa kuting), keyin qayta ishga tushiring.")
        return 1
    try:
        return await _migrate(args.force)
    finally:
        try:   # internet uzilgan bo'lsa ham asl xato ko'rinsin (qulf 45 soniyada o'zi eskiradi)
            await storage.release_lock(instance.INSTANCE_ID)
        except Exception as e:
            print(f"  (qulf bo'shatilmadi: {type(e).__name__} — 1 daqiqada o'zi bo'shaydi)")


async def _migrate(force: bool) -> int:
    from pymongo import MongoClient

    old_manifest = await _retry(lambda: drivedb.read_json(drivedb.MANIFEST))
    if old_manifest and not force:
        print("❌ Google Drive'da baza allaqachon bor («Anna DB/manifest.json»). Ustidan yozish uchun: --force")
        return 1

    client = MongoClient(config.MONGODB_URI, serverSelectionTimeoutMS=15_000)
    mongo = client[config.MONGODB_DB]
    names = sorted(n for n in await _retry(mongo.list_collection_names) if n not in SKIP)
    print(f"MongoDB Atlas: {len(names)} ta kolleksiya")

    db = storage._real_db()
    counts: dict[str, int] = {}
    for name in names:
        if name in MEDIA:
            continue
        docs = await _retry(lambda n=name: list(mongo[n].find({})))
        for doc in docs:
            db[name]._load(doc)
        counts[name] = n = len(docs)
        del docs
        print(f"  {name}: {n}")
    print(f"Xotira: {health.memory_note()}")

    global _media_folder
    _media_folder = (await drivedb.folders())["media"]
    existing: dict[str, str] = {}
    dupes = []
    for it in await _retry(lambda: gdrive.list_children(_media_folder)):
        if it["name"] in existing:
            dupes.append(it["id"])        # ikki nusxa bir vaqtda ishlagan bo'lsa — ortiqchasi o'chiriladi
        else:
            existing[it["name"]] = it["id"]
    for fid in dupes:
        await _retry(lambda f=fid: gdrive.delete(f))
    if dupes:
        print(f"  {len(dupes)} ta takroriy media fayl o'chirildi")
    print(f"Media Drive'ga yuklanyapti (Drive'da allaqachon {len(existing)} ta fayl bor)...")
    for name in names:
        if name in MEDIA:
            await migrate_media(mongo, name, db, existing)
            counts[name] = len(db[name]._docs)

    await storage._create_indexes(db)   # noyoblik (chat_id+msg_id) buzilmaganini ham tekshiradi
    # eski manifest/jurnallar (--force) — yangi nusxadan keyin o'chiriladi
    journals = await _retry(drivedb.list_journals)
    drivedb._manifest = old_manifest or {"seq": 0, "snapshots": {}}
    drivedb._seq = max([int(drivedb._manifest.get("seq") or 0)] + [s for s, _ in journals])
    db.pending.clear()
    print("Baza Drive'ga yozilyapti...")
    await _retry(lambda: drivedb.snapshot(db, force=True))

    print("Tekshiruv: baza Drive'dan qaytadan o'qilmoqda...")
    check = memdb.Database()
    await _retry(lambda: drivedb.load(check))
    bad = 0
    for name in names:
        want = counts.get(name, 0)
        got = len(check[name]._docs)
        if name in MEDIA:
            want = await _retry(lambda n=name: mongo[n].count_documents({}))
        mark = "✅" if got == want else "⚠️"
        if got != want:
            bad += 1
        print(f"  {mark} {name}: Atlas {want}, Drive {got}")
    client.close()
    if bad:
        print(f"\n⚠️ {bad} ta kolleksiyada son mos emas (media'da — Atlas'da fayli bo'sh yozuvlar bo'lishi mumkin). "
              "Qayta ishga tushirib ko'ring: python migrate_mongo_to_drive.py --force")
        return 2
    print("\n✅ Tayyor. Endi Anna'ni ishga tushiring — baza Google Drive'dan o'qiladi.\n"
          "Hammasi joyida ekanini ko'rgach: .env (va Render Environment) dan MONGODB_URI ni o'chiring,\n"
          "keyin xohlasangiz Atlas'dagi bazani ham o'chirasiz.")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):   # Windows konsoli ⚠️/✅ belgilarida qulamasin
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    from tg_client import setup_logging
    setup_logging()
    sys.exit(asyncio.run(main(sys.argv[1:])))
