"""Bazani Google Drive'da saqlash (MongoDB Atlas o'rniga).

Bot ishlayotganda baza xotirada turadi (memdb.py), Drive'da esa quyidagicha saqlanadi:

    <GOOGLE_DRIVE_ROOT_FOLDER_ID>/Anna DB/
        manifest.json             {"seq": S, "snapshots": {kolleksiya: fayl id}} — qaysi nusxa joriy
        snapshot/<kolleksiya>.<S>.jsonl.gz   to'liq nusxa (S-jurnalgacha bo'lgan holat)
        journal/<seq>.jsonl.gz    har DB_FLUSH_SECONDS dagi o'zgarishlar (hujjatning to'liq yangi holati)
        media/                    arxivdagi rasm/ovozli xabarlar — har biri alohida fayl
        lock.json                 bitta nusxa qulfi (instance.py)

Ishga tushishda: manifest -> snapshot'lar -> S dan keyingi jurnallar tartib bilan. Jurnal yozuvlari hujjatning
to'liq holati bo'lgani uchun qayta qo'llansa ham natija o'zgarmaydi. Har DB_SNAPSHOT_MINUTES da o'zgargan
kolleksiyalarning yangi nusxasi yoziladi, manifest yangilanadi va eski jurnallar o'chiriladi.
Format backup.py dagi bilan bir xil (bson json_util) — ObjectId, Binary, sanalar aynan tiklanadi.
"""
import asyncio
import gzip
import json
import logging
import os
import sys
import tempfile
import time

from bson import json_util

import config
import gdrive

log = logging.getLogger("drivedb")

JSON_OPTS = json_util.CANONICAL_JSON_OPTIONS
MANIFEST = "manifest.json"
LOCK = "lock.json"
YIELD_EVERY = 500          # katta fayl yozilayotganda/o'qilayotganda bot qotib qolmasin
UNHEALTHY_AFTER = 300      # shuncha soniya Drive'ga yozib bo'lmasa — /health ogohlantiradi

_ids: dict[str, str] = {}          # papka id lari: root, snapshot, journal, media
_files: dict[str, str] = {}        # Anna DB papkasidagi fayllar: nom -> id (manifest.json, lock.json)
_manifest: dict = {"seq": 0, "snapshots": {}}
_seq = 0
_io = asyncio.Lock()
_fenced = False                    # qulf boshqa nusxaga o'tdi — bu nusxa endi Drive'ga yozmaydi
_had_lock = False
state = {"loaded": False, "last_ok": 0.0, "error": "", "docs": 0}


# ---------- serializatsiya ----------
def _hook(pairs):
    # kalitlarni intern qilish: 100 minglab hujjatda bir xil "chat_id", "text" ... xotirada bitta bo'ladi
    return json_util.object_pairs_hook([(sys.intern(k), v) for k, v in pairs], JSON_OPTS)


def loads(line: str):
    return json.loads(line, object_pairs_hook=_hook)


def dumps(obj) -> str:
    return json_util.dumps(obj, json_options=JSON_OPTS)


# ---------- Drive papka va fayllar ----------
async def folders() -> dict[str, str]:
    if not _ids:
        root = await gdrive.ensure_folder(config.DRIVE_DB_FOLDER)
        ids = {"root": root}
        for sub in ("snapshot", "journal", "media"):
            ids[sub] = await gdrive.ensure_folder(sub, parent=root)
        _ids.update(ids)
    return _ids


async def _file_id(name: str, refresh: bool = False) -> str | None:
    if refresh or name not in _files:
        root = (await folders())["root"]
        for item in await gdrive.list_children(root):
            if item.get("mimeType") != "application/vnd.google-apps.folder":
                _files.setdefault(item["name"], item["id"])
    return _files.get(name)


async def read_json(name: str):
    fid = await _file_id(name)
    if not fid:
        return None
    try:
        return json.loads(await gdrive.download(fid))
    except gdrive.DriveError as e:
        if e.status == 404:
            _files.pop(name, None)
            return None
        raise


async def write_json(name: str, obj) -> None:
    root = (await folders())["root"]
    fid = await _file_id(name)
    res = await gdrive.upload(name, json.dumps(obj).encode(), mime="application/json", parent=root, file_id=fid)
    _files[name] = res["id"]


async def upload_lines(name: str, parent: str, lines) -> str:
    """Qatorlarni .jsonl.gz qilib (vaqtinchalik fayl orqali) yuklaydi. Fayl id si."""
    fd, path = tempfile.mkstemp(prefix="anna_db_", suffix=".jsonl.gz")
    os.close(fd)
    try:
        with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as f:
            for i, line in enumerate(lines):
                f.write(line)
                f.write("\n")
                if i % YIELD_EVERY == YIELD_EVERY - 1:
                    await asyncio.sleep(0)
        res = await gdrive.upload(name, mime="application/gzip", parent=parent, path=path)
        return res["id"]
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def read_lines(file_id: str, handle) -> int:
    """Drive'dagi .jsonl.gz ni yuklab, har qatorni handle(obj) ga beradi. Qatorlar soni."""
    fd, path = tempfile.mkstemp(prefix="anna_db_", suffix=".jsonl.gz")
    os.close(fd)
    n = 0
    try:
        await gdrive.download_to(file_id, path)
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                handle(loads(line))
                n += 1
                if n % YIELD_EVERY == 0:
                    await asyncio.sleep(0)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return n


def _seq_of(name: str) -> int | None:
    head = name.split(".", 1)[0]
    return int(head) if head.isdigit() else None


async def list_journals() -> list[tuple[int, str]]:
    items = await gdrive.list_children((await folders())["journal"])
    out = [(s, it["id"]) for it in items if (s := _seq_of(it["name"])) is not None]
    return sorted(out)


async def _delete_quiet(file_id: str) -> None:
    try:
        await gdrive.delete(file_id)
    except Exception as e:
        log.info("Eski fayl o'chirilmadi (%s) — keyingi safar", type(e).__name__)


# ---------- yuklash ----------
async def exists() -> bool:
    """Drive'da baza bormi (manifest.json)."""
    return await _file_id(MANIFEST, refresh=True) is not None


async def load(db) -> dict:
    """Drive'dagi bazani xotiraga yuklaydi. {"collections", "docs", "journals"}"""
    global _manifest, _seq
    t0 = time.monotonic()
    await folders()
    man = await read_json(MANIFEST) or {"seq": 0, "snapshots": {}}
    total = 0
    for name, fid in man.get("snapshots", {}).items():
        coll = db[name]
        total += await read_lines(fid, coll._load)
    seq = int(man.get("seq") or 0)
    touched: set[str] = set()

    def apply(entry: dict) -> None:
        coll = db[entry["c"]]
        touched.add(entry["c"])
        if "del" in entry:
            old = coll._docs.get(entry["del"])
            if old is not None:
                coll._remove(old, track=False)
        else:
            coll._load(entry["doc"])

    journals = [(s, fid) for s, fid in await list_journals() if s > seq]
    for s, fid in journals:
        await read_lines(fid, apply)
        seq = s
    _manifest, _seq = man, seq
    db.pending.clear()
    db.dirty.clear()
    db.dirty |= touched   # jurnaldagi o'zgarishlar keyingi to'liq nusxaga kirsin (jurnallar o'chirilishidan oldin)
    state.update(loaded=True, last_ok=time.time(), error="", docs=total)
    log.info("Baza Drive'dan yuklandi: %d ta kolleksiya, %d ta hujjat, %d ta jurnal (%.1f s)",
             len(man.get("snapshots", {})), total, len(journals), time.monotonic() - t0)
    return {"collections": len(man.get("snapshots", {})), "docs": total, "journals": len(journals)}


# ---------- yozish ----------
def _guard() -> None:
    if _fenced:
        raise RuntimeError("bazani boshqa nusxa boshqaryapti — bu nusxa Drive'ga yozmaydi")


async def _flush_journal(db) -> bool:
    global _seq
    _guard()
    pending = db.take_pending()
    if not pending:
        return False
    nxt = _seq + 1

    def lines():
        for coll, items in pending.items():
            for _id, doc in items.items():
                yield dumps({"c": coll, "del": _id} if doc is None else {"c": coll, "doc": doc})

    try:
        await upload_lines(f"{nxt:010d}.jsonl.gz", (await folders())["journal"], lines())
    except BaseException:
        db.restore_pending(pending)
        raise
    _seq = nxt
    state.update(last_ok=time.time(), error="")
    return True


async def flush(db) -> bool:
    """Yozilmagan o'zgarishlarni Drive'ga jurnal qilib yuklaydi. Yuklangan bo'lsa True."""
    async with _io:
        return await _flush_journal(db)


async def snapshot(db, force: bool = False) -> int:
    """O'zgargan (force — barcha) kolleksiyalarning to'liq nusxasi + manifest. Nusxalangan kolleksiyalar soni."""
    global _manifest
    async with _io:
        await _flush_journal(db)
        seq = _seq
        old = dict(_manifest.get("snapshots", {}))
        names = (set(db.names()) | set(old)) if force else set(db.dirty)
        if not names:
            return 0
        db.dirty -= names
        # shu zahotiyoq olingan ro'yxat — hujjatlar joyida o'zgarmaydi, yozish paytidagi o'zgarishlar
        # esa keyingi jurnalga tushadi
        captured = {n: list(db[n]._docs.values()) for n in names}
        new, uploaded = dict(old), []
        try:
            folder = (await folders())["snapshot"]
            for name, docs in captured.items():
                if not docs:
                    new.pop(name, None)
                    continue
                fid = await upload_lines(f"{name}.{seq:010d}.jsonl.gz", folder, (dumps(d) for d in docs))
                uploaded.append(fid)
                new[name] = fid
            man = {"version": 1, "seq": seq, "snapshots": new, "updated": time.time()}
            await write_json(MANIFEST, man)
        except BaseException:
            db.dirty |= names
            for fid in uploaded:
                await _delete_quiet(fid)
            raise
        _manifest = man
        state.update(last_ok=time.time(), error="")
    # eski nusxalar va endi kerak bo'lmagan jurnallar (xato bo'lsa — keyingi safar)
    for name, fid in old.items():
        if new.get(name) != fid:
            await _delete_quiet(fid)
    try:
        for s, fid in await list_journals():
            if s <= seq:
                await _delete_quiet(fid)
    except Exception as e:
        log.info("Eski jurnallar ro'yxati olinmadi (%s)", type(e).__name__)
    count = len(captured)
    log.info("Bazaning to'liq nusxasi Drive'ga yozildi: %d ta kolleksiya (seq %d)", count, seq)
    del captured
    import health
    health.trim_memory()        # hujjatlar JSON qatorlarga aylantirildi — bo'shagan xotira tizimga qaytsin
    return count


async def run(db) -> None:
    """Fon vazifasi: har DB_FLUSH_SECONDS — jurnal, har DB_SNAPSHOT_MINUTES — to'liq nusxa."""
    last_snap = time.monotonic()
    while True:
        await asyncio.sleep(config.DB_FLUSH_SECONDS)
        if _fenced:
            return
        try:
            if time.monotonic() - last_snap >= config.DB_SNAPSHOT_MINUTES * 60:
                await snapshot(db)
                last_snap = time.monotonic()
            else:
                await flush(db)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            state["error"] = gdrive.explain(e)
            log.warning("Baza Drive'ga yozilmadi (%s) — keyingi urinishda qayta yuboriladi", state["error"])


async def close(db, timeout: float = 25) -> None:
    """To'xtashda: qolgan o'zgarishlarni yozib qo'yadi (Render SIGTERM dan keyin ~30 soniya beradi)."""
    if not state["loaded"] or _fenced:
        return
    try:
        await asyncio.wait_for(flush(db), timeout=timeout)
        log.info("Baza Drive'ga saqlandi")
    except Exception as e:
        log.error("To'xtashda baza Drive'ga yozilmadi (%s) — oxirgi %d soniyalik o'zgarishlar yo'qolishi mumkin",
                  gdrive.explain(e) if isinstance(e, Exception) else type(e).__name__, config.DB_FLUSH_SECONDS)


def problem(db) -> str | None:
    """Holat nazorati uchun: muammo bo'lsa — sababi."""
    if not state["loaded"]:
        return "baza Drive'dan yuklanmagan"
    if _fenced:
        return "baza boshqa nusxada"
    if db.pending and time.time() - state["last_ok"] > UNHEALTHY_AFTER:
        mins = (time.time() - state["last_ok"]) / 60
        return f"{mins:.0f} daqiqadan beri Drive'ga yozilmayapti ({state['error'] or 'sabab noma`lum'})"
    return None


# ---------- bitta nusxa qulfi ----------
async def acquire_lock(owner: str, ttl: float) -> bool:
    global _fenced, _had_lock
    data = await read_json(LOCK) or {}
    now = time.time()
    holder = data.get("owner") or ""
    if holder and holder != owner and float(data.get("ts") or 0) > now - ttl:
        if _had_lock:
            _fenced = True   # qulfimizni boshqa nusxa oldi — endi Drive'ga yozmaymiz
        return False
    await write_json(LOCK, {"owner": owner, "ts": now})
    if holder != owner:
        # ikki nusxa bir vaqtda yozgan bo'lishi mumkin — kim oxirgi yozgan bo'lsa, o'shaniki
        await asyncio.sleep(2)
        if ((await read_json(LOCK)) or {}).get("owner") != owner:
            return False
    _had_lock = True
    return True


async def release_lock(owner: str) -> None:
    data = await read_json(LOCK) or {}
    if data.get("owner") == owner:
        await write_json(LOCK, {"owner": "", "ts": 0})


# ---------- media fayllar ----------
_cache_writes = 0


def _cache_path(file_id: str) -> str:
    return os.path.join(config.MEDIA_CACHE_DIR, file_id)


def _cache_put(file_id: str, data: bytes) -> None:
    global _cache_writes
    if config.MEDIA_CACHE_MB <= 0:
        return
    try:
        os.makedirs(config.MEDIA_CACHE_DIR, exist_ok=True)
        with open(_cache_path(file_id), "wb") as f:
            f.write(data)
        _cache_writes += 1
        if _cache_writes % 20 == 1:
            _cache_prune()
    except OSError:
        pass


def _cache_prune() -> None:
    entries = []
    for e in os.scandir(config.MEDIA_CACHE_DIR):
        if e.is_file():
            st = e.stat()
            entries.append((st.st_mtime, st.st_size, e.path))
    total = sum(s for _, s, _ in entries)
    limit = config.MEDIA_CACHE_MB * 1024 * 1024
    for _, size, path in sorted(entries):
        if total <= limit:
            break
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass


async def media_put(name: str, data: bytes, mime: str) -> str:
    """Media faylni Drive'ga yuklaydi. Drive fayl id si."""
    res = await gdrive.upload(name, data, mime=mime or "application/octet-stream",
                              parent=(await folders())["media"])
    _cache_put(res["id"], data)
    return res["id"]


async def media_get(file_id: str) -> bytes:
    path = _cache_path(file_id)
    try:
        with open(path, "rb") as f:
            data = f.read()
        os.utime(path)
        return data
    except OSError:
        pass
    data = await gdrive.download(file_id)
    _cache_put(file_id, data)
    return data


async def media_delete(file_id: str) -> None:
    try:
        os.remove(_cache_path(file_id))
    except OSError:
        pass
    await _delete_quiet(file_id)
