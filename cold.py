"""«Sovuq» arxiv: eski chat xabarlari RAM'da emas, Google Drive'da turadi.

Butun baza ishlayotganda xotirada (memdb) turadi — arxiv xabarlari ko'paygani sari RAM ham o'sadi va server
chegarasidan (Render bepul — 512 MB) oshib ketadi. Shuning uchun HOT_DAYS kundan eski xabarlar
har chat uchun alohida faylga ko'chiriladi va xotiradan olib tashlanadi:

    <GOOGLE_DRIVE_ROOT_FOLDER_ID>/Anna DB/cold/
        archive_<chat_id>.jsonl.gz     1-akkaunt chatining eski xabarlari (archive2_... — 2-akkaunt)
        archive.index.gz               msg_id -> chat_id (shaxsiy chat/oddiy guruhda o'chirilgan xabarni
                                       topish uchun: Telegram qaysi chatligini aytmaydi)

RAM'da qoladi: oxirgi ARCHIVE_HOT_DAYS kun, o'chirilgan va tahrirlangan xabarlar (qidiruv va hisobotlar
ular bilan ishlaydi) hamda Drive'ga yuklanishi kutilayotgan media. Eski xabar o'chirilsa yoki tahrirlansa —
u Drive'dan avtomatik qaytariladi, ogohlantirish matni bilan keladi. Chat ko'rish, HTML eksport va AI
xulosasi eski xabarlarni Drive'dan qo'shib oladi (mahalliy disk keshi orqali — har safar yuklanmaydi).
"""
import asyncio
import gzip
import logging
import os
import shutil
import sys
import tempfile
import time
from array import array
from bisect import bisect_left, bisect_right

import config
import drivedb
import gdrive
import storage

log = logging.getLogger("cold")

HOT_DAYS = 30              # shu kundan eski xabarlar RAM'dan Drive'ga ko'chiriladi (0 = hammasi RAM'da)
COLD_HOURS = 6             # ko'chirish har necha soatda
COLD_MIN = 20              # chatda kamida shuncha eski xabar bo'lsa ko'chadi
FIRST_RUN_DELAY = 300      # ishga tushgandan keyin (baza yuklanib, hamma narsa joyiga tushgach)
BATCH_CHATS = 25           # shuncha chatdan keyin indeks yoziladi va xabarlar xotiradan o'chiriladi
_folder: str | None = None
_locks: dict[tuple[str, int], asyncio.Lock] = {}
_index: dict[str, "_Index"] = {}
stats = {"last_run": 0.0, "moved": 0, "chats": 0, "error": ""}


def enabled() -> bool:
    return HOT_DAYS > 0 and gdrive.enabled()


def names(slot: int | None = None) -> tuple[str, str]:
    """(xabarlar, chatlar) kolleksiyalari nomi shu akkaunt uchun."""
    slot = slot or storage.arc_slot()
    return ("archive", "archive_chats") if slot == 1 else (f"archive{slot}", f"archive_chats{slot}")


def _db():
    return storage._real_db()


def _lock(coll: str, chat_id: int) -> asyncio.Lock:
    return _locks.setdefault((coll, chat_id), asyncio.Lock())


def cold_query(cutoff: float) -> dict:
    """Drive'ga ko'chsa bo'ladigan xabarlar: eski, o'chirilmagan, tahrirlanmagan, media navbatida emas."""
    return {"date": {"$lt": cutoff}, "deleted": {"$ne": True}, "edits.0": {"$exists": False},
            "drive_media": {"$nin": ["pending", "history"]}}


# ---------- Drive va mahalliy kesh ----------
async def _cold_folder() -> str:
    global _folder
    if _folder is None:
        _folder = await gdrive.ensure_folder("cold", parent=(await drivedb.folders())["root"])
    return _folder


def _cache_path(name: str) -> str:
    return os.path.join(config.COLD_CACHE_DIR, name)


def _cache_store(name: str, src: str) -> None:
    try:
        os.makedirs(config.COLD_CACHE_DIR, exist_ok=True)
        shutil.copyfile(src, _cache_path(name))
    except OSError:
        pass


async def _download(name: str, file_id: str) -> str:
    """Faylning mahalliy nusxasi (keshda bo'lmasa Drive'dan yuklab olinadi). Yo'li."""
    path = _cache_path(name)
    if os.path.exists(path):
        return path
    os.makedirs(config.COLD_CACHE_DIR, exist_ok=True)
    tmp = path + ".part"
    await gdrive.download_to(file_id, tmp)
    os.replace(tmp, path)
    return path


async def _upload(name: str, write, file_id: str | None) -> str:
    """write(path) faylni yozadi; Drive'ga yuklaydi (file_id bo'lsa — o'sha fayl yangilanadi). Fayl id si."""
    fd, path = tempfile.mkstemp(prefix="anna_cold_", suffix=".gz")
    os.close(fd)
    try:
        await write(path)
        res = await gdrive.upload(name, mime="application/gzip", parent=await _cold_folder(),
                                  path=path, file_id=file_id)
        _cache_store(name, path)
        return res["id"]
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _file_name(coll: str, chat_id: int) -> str:
    return f"{coll}_{chat_id}.jsonl.gz"


async def read_docs(coll: str, chat_id: int, file_id: str) -> list[dict]:
    """Chatning Drive'dagi eski xabarlari."""
    path = await _download(_file_name(coll, chat_id), file_id)
    docs = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for i, line in enumerate(f):
            if line.strip():
                docs.append(drivedb.loads(line))
            if i % drivedb.YIELD_EVERY == drivedb.YIELD_EVERY - 1:
                await asyncio.sleep(0)
    return docs


async def _write_docs(coll: str, chat_id: int, docs: list[dict], file_id: str | None) -> str:
    async def write(path):
        with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as f:
            for i, d in enumerate(docs):
                f.write(drivedb.dumps(d))
                f.write("\n")
                if i % drivedb.YIELD_EVERY == drivedb.YIELD_EVERY - 1:
                    await asyncio.sleep(0)
    return await _upload(_file_name(coll, chat_id), write, file_id)


# ---------- msg_id -> chat_id indeksi (ixcham: bitta juftlik 16 bayt) ----------
class _Index:
    def __init__(self, msg_ids: array | None = None, chat_ids: array | None = None):
        self.msg_ids = msg_ids if msg_ids is not None else array("q")
        self.chat_ids = chat_ids if chat_ids is not None else array("q")

    def __len__(self) -> int:
        return len(self.msg_ids)

    def lookup(self, msg_ids) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for m in msg_ids:
            lo, hi = bisect_left(self.msg_ids, m), bisect_right(self.msg_ids, m)
            for i in range(lo, hi):
                out.setdefault(self.chat_ids[i], []).append(m)
        return out

    def merged(self, pairs: list[tuple[int, int]]) -> "_Index":
        allp = sorted(set(zip(self.msg_ids, self.chat_ids)) | set(pairs))
        return _Index(array("q", (p[0] for p in allp)), array("q", (p[1] for p in allp)))

    def to_bytes(self) -> bytes:
        a, b = array("q", self.msg_ids), array("q", self.chat_ids)
        if sys.byteorder != "little":
            a.byteswap()
            b.byteswap()
        return len(a).to_bytes(8, "little") + a.tobytes() + b.tobytes()

    @classmethod
    def from_bytes(cls, raw: bytes) -> "_Index":
        n = int.from_bytes(raw[:8], "little")
        a, b = array("q"), array("q")
        a.frombytes(raw[8:8 + 8 * n])
        b.frombytes(raw[8 + 8 * n:8 + 16 * n])
        if sys.byteorder != "little":
            a.byteswap()
            b.byteswap()
        return cls(a, b)


def _index_key(coll: str) -> str:
    return f"cold_{coll}"


async def _get_index(coll: str) -> _Index:
    if coll not in _index:
        meta = await _db().settings.find_one({"_id": _index_key(coll)}) or {}
        idx = _Index()
        if meta.get("index_file"):
            path = await _download(f"{coll}.index.gz", meta["index_file"])
            with gzip.open(path, "rb") as f:
                idx = _Index.from_bytes(f.read())
        _index[coll] = idx
    return _index[coll]


async def _save_index(coll: str, idx: _Index) -> None:
    meta = await _db().settings.find_one({"_id": _index_key(coll)}) or {}

    async def write(path):
        with gzip.open(path, "wb", compresslevel=6) as f:
            f.write(idx.to_bytes())

    fid = await _upload(f"{coll}.index.gz", write, meta.get("index_file"))
    await _db().settings.update_one({"_id": _index_key(coll)},
                                    {"$set": {"index_file": fid, "pairs": len(idx), "ts": time.time()}},
                                    upsert=True)
    _index[coll] = idx


# ---------- o'qish (storage.py chaqiradi) ----------
async def chat_info(chat_id: int, slot: int | None = None) -> dict:
    return await _db()[names(slot)[1]].find_one({"_id": chat_id}) or {}


async def merge(chat_id: int, hot: list[dict], info: dict | None = None) -> list[dict]:
    """Xotiradagi (hot) + Drive'dagi xabarlar, msg_id bo'yicha takrorlanmasdan (xotiradagisi ustun).
    Sana bo'yicha o'sish tartibida. Drive'dan o'qib bo'lmasa — faqat xotiradagilar."""
    coll = names()[0]
    info = info if info is not None else await chat_info(chat_id)
    if not info.get("cold_file"):
        return hot
    try:
        cold = await read_docs(coll, chat_id, info["cold_file"])
    except Exception as e:
        log.warning("Chat %s ning eski xabarlari Drive'dan o'qilmadi (%s)", chat_id, gdrive.explain(e))
        return hot
    seen = {d.get("msg_id") for d in hot}
    for d in cold:
        d.pop("_id", None)
    rows = hot + [d for d in cold if d.get("msg_id") not in seen]
    rows.sort(key=lambda d: (d.get("date") or 0, d.get("msg_id") or 0))
    return rows


async def restore(chat_id: int | None, msg_ids: list[int]) -> int:
    """O'chirilgan/tahrirlangan eski xabarlarni Drive'dan xotiraga qaytaradi (keyin odatdagidek belgilanadi).
    chat_id=None — shaxsiy chat/oddiy guruh: chat indeks orqali topiladi. Qaytarilganlar soni."""
    if not msg_ids or HOT_DAYS <= 0:
        return 0
    coll, chats = names()
    db = _db()
    try:
        if chat_id is None:
            if not (await db.settings.find_one({"_id": _index_key(coll)})):
                return 0
            targets = (await _get_index(coll)).lookup(msg_ids)
        else:
            targets = {chat_id: list(msg_ids)}
        restored = 0
        for cid, want in targets.items():
            info = await db[chats].find_one({"_id": cid}) or {}
            if not info.get("cold_file") or min(want) > int(info.get("cold_max_id") or 0):
                continue
            async with _lock(coll, cid):
                hot = await db[coll].find({"chat_id": cid, "msg_id": {"$in": list(want)}}, {"msg_id": 1}).to_list()
                need = set(want) - {d["msg_id"] for d in hot}
                if not need:
                    continue
                for d in await read_docs(coll, cid, info["cold_file"]):
                    if d.get("msg_id") in need:
                        d.pop("_id", None)
                        need.discard(d["msg_id"])
                        await db[coll].update_one({"chat_id": cid, "msg_id": d["msg_id"]},
                                                  {"$setOnInsert": d}, upsert=True)
                        restored += 1
        if restored:
            log.info("Drive'dagi eski arxivdan %d ta xabar qaytarildi (o'chirildi/tahrirlandi)", restored)
        return restored
    except Exception as e:
        log.warning("Eski xabarlar Drive'dan qaytarilmadi (%s)", gdrive.explain(e))
        return 0


# ---------- ko'chirish ----------
async def move_old(slot: int) -> tuple[int, int]:
    """Shu akkauntning eski xabarlarini Drive'ga ko'chiradi va xotiradan o'chiradi. (chatlar, xabarlar)."""
    coll, chats = names(slot)
    db = _db()
    if coll not in db.names() or not await db[coll].estimated_document_count():
        return 0, 0
    cutoff = time.time() - HOT_DAYS * 86400
    q = cold_query(cutoff)
    cursor = await db[coll].aggregate([{"$match": q}, {"$group": {"_id": "$chat_id", "n": {"$sum": 1}}}])
    groups = [r for r in await cursor.to_list() if r["n"] >= COLD_MIN]
    if not groups:
        return 0, 0
    groups.sort(key=lambda r: -r["n"])
    idx = await _get_index(coll)
    done_chats = done_msgs = 0
    for start in range(0, len(groups), BATCH_CHATS):
        pairs: list[tuple[int, int]] = []
        to_delete: list = []
        for g in groups[start:start + BATCH_CHATS]:
            cid = g["_id"]
            async with _lock(coll, cid):
                docs = await db[coll].find({**q, "chat_id": cid}).to_list()
                if not docs:
                    continue
                info = await db[chats].find_one({"_id": cid}) or {}
                by_id: dict = {}
                if info.get("cold_file"):
                    for d in await read_docs(coll, cid, info["cold_file"]):
                        by_id[d.get("msg_id")] = d
                for d in docs:
                    by_id[d.get("msg_id")] = d
                rows = sorted(by_id.values(), key=lambda d: (d.get("date") or 0, d.get("msg_id") or 0))
                fid = await _write_docs(coll, cid, rows, info.get("cold_file"))
                await db[chats].update_one({"_id": cid}, {
                    "$set": {"cold_file": fid, "cold_count": len(rows),
                             "cold_max_id": max(int(d.get("msg_id") or 0) for d in rows),
                             "cold_max_date": max(float(d.get("date") or 0) for d in rows)},
                    "$setOnInsert": {"title": str(cid), "count": 0, "last": 0}}, upsert=True)
                pairs += [(int(d["msg_id"]), int(cid)) for d in docs if d.get("channel") is False]
                to_delete += [d["_id"] for d in docs]
                done_chats += 1
                del by_id, rows
            await asyncio.sleep(0)
        if pairs:
            idx = idx.merged(pairs)
            await _save_index(coll, idx)
        # Drive'ga yozib bo'lingach — xotiradan. Shu orada o'chirilgan/tahrirlanganlari xotirada qoladi.
        for i in range(0, len(to_delete), 1000):
            res = await db[coll].delete_many({"_id": {"$in": to_delete[i:i + 1000]},
                                              "deleted": {"$ne": True}, "edits.0": {"$exists": False}})
            done_msgs += res.deleted_count
            await asyncio.sleep(0)
    return done_chats, done_msgs


async def run_once() -> tuple[int, int]:
    total_chats = total_msgs = 0
    for slot in (1, 2):
        chats, msgs = await move_old(slot)
        total_chats += chats
        total_msgs += msgs
    stats.update(last_run=time.time(), moved=stats["moved"] + total_msgs, chats=total_chats, error="")
    if total_msgs:
        import health
        before = health.memory_note()
        await storage.save_now(full=False)
        health.trim_memory()
        log.info("Eski arxiv Drive'ga ko'chirildi: %d ta chat, %d ta xabar (xotira %s -> %s)",
                 total_chats, total_msgs, before, health.memory_note())
    return total_chats, total_msgs


async def run() -> None:
    """Fon vazifasi: har COLD_HOURS soatda eski xabarlarni Drive'ga ko'chiradi."""
    if not enabled():
        log.info("Sovuq arxiv o'chiq (HOT_DAYS=0 yoki Drive ulanmagan)")
        return
    await asyncio.sleep(FIRST_RUN_DELAY)
    while True:
        try:
            await run_once()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            stats["error"] = gdrive.explain(e)
            log.warning("Eski arxivni Drive'ga ko'chirib bo'lmadi (%s) — keyingi safar", stats["error"])
        await asyncio.sleep(COLD_HOURS * 3600)
