"""Google Drive'dagi baza: xotiradagi MongoDB-mos baza (memdb) va Drive'ga saqlash (drivedb)."""
import itertools
import time

import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

import config
import drivedb
import gdrive
import memdb
import storage
from conftest import run


class FakeDrive:
    """Google Drive o'rniga: papkalar va fayllar xotirada."""

    def __init__(self):
        self.items: dict[str, dict] = {}     # id -> {"name", "parent", "folder", "data"}
        self.ids = itertools.count(1)
        self.fail_uploads = 0
        self.uploads = 0

    def _new(self, **kw) -> str:
        fid = f"f{next(self.ids)}"
        self.items[fid] = kw
        return fid

    async def ensure_folder(self, name, parent=None):
        parent = parent or "ROOT"
        for fid, it in self.items.items():
            if it["folder"] and it["name"] == name and it["parent"] == parent:
                return fid
        return self._new(name=name, parent=parent, folder=True, data=b"")

    async def list_children(self, parent, folders_only=False):
        mime = "application/vnd.google-apps.folder"
        return [{"id": fid, "name": it["name"], "mimeType": mime if it["folder"] else "x"}
                for fid, it in self.items.items()
                if it["parent"] == parent and (it["folder"] or not folders_only)]

    async def upload(self, name, data=None, mime="", file_id=None, parent=None, path=None):
        if self.fail_uploads:
            self.fail_uploads -= 1
            raise gdrive.DriveError(503, "vaqtincha")
        self.uploads += 1
        if path is not None:
            with open(path, "rb") as f:
                data = f.read()
        if file_id and file_id in self.items:
            self.items[file_id].update(name=name, data=data or b"")
            return {"id": file_id}
        return {"id": self._new(name=name, parent=parent or "ROOT", folder=False, data=data or b"")}

    async def download(self, file_id):
        if file_id not in self.items:
            raise gdrive.DriveError(404, "topilmadi")
        return self.items[file_id]["data"]

    async def download_to(self, file_id, path):
        data = await self.download(file_id)
        with open(path, "wb") as f:
            f.write(data)
        return len(data)

    async def delete(self, file_id):
        self.items.pop(file_id, None)

    def names(self, folder: str) -> list[str]:
        fid = next(f for f, it in self.items.items() if it["folder"] and it["name"] == folder)
        return sorted(it["name"] for it in self.items.values() if it["parent"] == fid)


@pytest.fixture
def drive(monkeypatch, tmp_path):
    fake = FakeDrive()
    for name in ("ensure_folder", "list_children", "upload", "download", "download_to", "delete"):
        monkeypatch.setattr(gdrive, name, getattr(fake, name))
    monkeypatch.setattr(config, "MEDIA_CACHE_DIR", str(tmp_path / "cache"))
    _reset_drivedb(monkeypatch)
    return fake


def _reset_drivedb(monkeypatch):
    monkeypatch.setattr(drivedb, "_ids", {})
    monkeypatch.setattr(drivedb, "_files", {})
    monkeypatch.setattr(drivedb, "_manifest", {"seq": 0, "snapshots": {}})
    monkeypatch.setattr(drivedb, "_seq", 0)
    monkeypatch.setattr(drivedb, "_fenced", False)
    monkeypatch.setattr(drivedb, "_had_lock", False)
    monkeypatch.setattr(drivedb, "state", {"loaded": False, "last_ok": 0.0, "error": "", "docs": 0})


@pytest.fixture
def db(monkeypatch):
    """storage.py haqiqiy funksiyalari xotiradagi bazada."""
    fresh = memdb.Database()
    monkeypatch.setattr(storage, "_db", fresh)
    run(storage._create_indexes(fresh))
    return fresh


# ---------- memdb: MongoDB semantikasi ----------
def test_memdb_basic_ops():
    async def go():
        d = memdb.Database()
        c = d.things
        await c.create_index([("a", 1), ("b", 1)], unique=True)
        r = await c.insert_one({"a": 1, "b": 1, "tags": ["x"], "n": 5})
        assert isinstance(r.inserted_id, ObjectId)
        with pytest.raises(DuplicateKeyError):
            await c.insert_one({"a": 1, "b": 1})
        await c.insert_one({"a": 1, "b": True})            # True va 1 MongoDB'da teng emas
        r = await c.update_one({"a": 2, "b": 2}, {"$setOnInsert": {"z": 1}, "$inc": {"n": 2}}, upsert=True)
        assert r.upserted_id is not None
        assert await c.find_one({"a": 2}, {"_id": 0}) == {"a": 2, "b": 2, "z": 1, "n": 2}
        await c.update_one({"a": 2}, {"$max": {"n": 1}, "$min": {"m": 3}, "$push": {"h": {"t": 1}},
                                      "$addToSet": {"s": 4}, "$set": {"x.y": 1}})
        await c.update_one({"a": 2}, {"$addToSet": {"s": 4}, "$unset": {"z": ""}})
        doc = await c.find_one({"a": 2}, {"_id": 0})
        assert doc == {"a": 2, "b": 2, "n": 2, "m": 3, "h": [{"t": 1}], "s": [4], "x": {"y": 1}}
        assert await c.count_documents({"h.0": {"$exists": True}}) == 1
        assert await c.count_documents({"tags": "x"}) == 1                  # massiv ichidan
        rows = await c.find({}, {"a": 1, "_id": 0}).sort([("a", -1), ("n", 1)]).skip(1).limit(1).to_list()
        assert rows == [{"a": 1}]
        # chaqiruvchi natijani o'zgartirsa — bazadagi hujjat o'zgarmaydi
        got = await c.find_one({"a": 2})
        got["h"].append("buzildi")
        assert (await c.find_one({"a": 2}))["h"] == [{"t": 1}]
        r = await c.delete_many({"a": 1})
        assert r.deleted_count == 2 and await c.estimated_document_count() == 1
    run(go())


def test_memdb_index_lookup_and_bulk_write():
    from pymongo import UpdateOne

    async def go():
        d = memdb.Database()
        a = d.archive
        await a.create_index([("chat_id", 1), ("msg_id", 1)], unique=True)
        await a.create_index("msg_id")
        ops = [UpdateOne({"chat_id": i % 7, "msg_id": i}, {"$setOnInsert": {"chat_id": i % 7, "msg_id": i,
                                                                            "date": i}}, upsert=True)
               for i in range(3000)]
        t = time.monotonic()
        res = await a.bulk_write(ops, ordered=False)
        assert res.upserted_count == 3000
        res = await a.bulk_write(ops[:10], ordered=False)
        assert res.upserted_count == 0                                  # bor bo'lganlari o'zgarmaydi
        rows = await a.find({"msg_id": {"$in": [5, 6, 99999]}}, {"_id": 0}).to_list()
        assert sorted(r["msg_id"] for r in rows) == [5, 6]
        assert time.monotonic() - t < 5
    run(go())


# ---------- storage.py xotiradagi bazada ----------
def test_storage_archive_flow(db):
    async def go():
        doc = {"chat_id": 5, "msg_id": 1, "text": "salom dunyo", "date": time.time(), "out": False,
               "channel": False}
        assert await storage.archive_add(doc) is True
        assert await storage.archive_add(dict(doc)) is False
        assert await storage.archive_add_many([dict(doc, msg_id=i, text=f"x{i}") for i in range(1, 5)]) == 3
        await storage.archive_touch_chat(5, "Ali", "ali", "user", time.time(), added=4)
        old = await storage.archive_edit(5, 2, "yangi", time.time())
        assert old["text"] == "x2"
        found = await storage.archive_search(5, ["x2"])
        assert [d["msg_id"] for d in found] == [2]                       # eski matn bo'yicha topiladi
        gone = await storage.archive_mark_deleted(None, [1, 3], time.time())
        assert sorted(d["msg_id"] for d in gone) == [1, 3]
        assert (await storage.archive_chat(5))["deleted"] == 2
        assert await storage.archive_last_msg_id(5) == 4
        stats = await storage.archive_stats()
        assert stats == {"messages": 4, "deleted": 2, "chats": 1, "in_drive": 0}
        week = await storage.archive_week_stats(time.time() - 86400)
        assert week["active"][0]["_id"] == 5 and week["deleted"][0]["n"] == 2
        with storage.use_slot(2):                                        # 2-akkaunt alohida
            assert await storage.archive_stats() == {"messages": 0, "deleted": 0, "chats": 0, "in_drive": 0}
    run(go())


def test_storage_settings_budget_bio_and_duplicates(db):
    async def go():
        await storage.set_mode("auto")
        assert await storage.get_mode() == "auto"
        await storage.set_budget("ovqat", 100)
        await storage.set_budget("jami", 500)
        await storage.set_budget("ovqat", None)
        assert await storage.get_budget() == {"jami": 500}
        await storage.stat_inc(chat_id=3, **{"ai.chat": 1})
        await storage.stat_inc(chat_id=3, **{"ai.chat": 2})
        st = await storage.get_stats()
        assert st["ai"]["chat"] == 3 and st["chats"] == [3]
        assert await storage.save_original_bio_once("asl", 1.0) is True
        assert await storage.save_original_bio_once("boshqa", 2.0) is False
        assert (await storage.get_bio_state())["original_bio"] == "asl"
        assert await storage.ig_saved_add("i1", {"status": "saved"}) is True
        assert await storage.ig_saved_add("i1", {"status": "saved"}) is False
        batch, ids = await storage.add_transactions([{"day": "2026-01-01", "ts": 1, "sum": 5}])
        assert (await storage.get_transaction(ids[0]))["sum"] == 5
        assert await storage.last_batch() == batch
    run(go())


# ---------- drivedb: Drive'ga yozish va qayta yuklash ----------
def test_journal_snapshot_and_reload(drive, db, monkeypatch):
    async def go():
        assert not await drivedb.exists()
        await drivedb.load(db)                                   # bo'sh baza
        oid = ObjectId()
        await db.archive.insert_one({"_id": oid, "chat_id": 1, "msg_id": 1, "f": 1.5, "b": b"\x00\xff"})
        await db.settings.update_one({"_id": "mode"}, {"$set": {"value": "on"}}, upsert=True)
        assert await drivedb.flush(db) is True                   # 1-jurnal
        assert await drivedb.flush(db) is False                  # o'zgarish yo'q — yuklanmaydi
        await drivedb.snapshot(db)                               # to'liq nusxa, jurnallar o'chadi
        assert drive.names("journal") == []
        await db.settings.update_one({"_id": "mode"}, {"$set": {"value": "off"}})
        await db.archive.delete_one({"_id": oid})
        await db.history.insert_one({"chat_id": 1, "role": "user", "content": "hi", "ts": 1})
        await drivedb.flush(db)                                  # 2-jurnal: o'zgarish + o'chirish
        assert drive.names("journal") == ["0000000002.jsonl.gz"]
        return oid

    run(go())
    # yangi nusxa (qayta ishga tushish): manifest -> snapshot -> jurnallar
    _reset_drivedb(monkeypatch)
    fresh = memdb.Database()
    run(drivedb.load(fresh))
    assert run(fresh.settings.find_one({"_id": "mode"}))["value"] == "off"
    assert run(fresh.archive.count_documents({})) == 0
    assert run(fresh.history.count_documents({"chat_id": 1})) == 1
    assert fresh.pending == {} and {"settings", "archive", "history"} <= fresh.dirty


def test_types_survive_round_trip(drive, monkeypatch):
    d = memdb.Database()
    oid = ObjectId()
    run(d.x.insert_one({"_id": oid, "i": 5, "f": 1.5, "s": "matn", "b": b"\x00\xff", "l": [1, {"a": None}]}))
    run(drivedb.snapshot(d, force=True))
    _reset_drivedb(monkeypatch)
    fresh = memdb.Database()
    run(drivedb.load(fresh))
    doc = run(fresh.x.find_one({"_id": oid}))
    assert doc == {"_id": oid, "i": 5, "f": 1.5, "s": "matn", "b": b"\x00\xff", "l": [1, {"a": None}]}
    assert type(doc["i"]) is int and type(doc["f"]) is float


def test_failed_upload_keeps_changes(drive, db):
    async def go():
        await drivedb.load(db)
        await db.muted.update_one({"_id": 1}, {"$set": {"until": 5}}, upsert=True)
        drive.fail_uploads = 1
        with pytest.raises(gdrive.DriveError):
            await drivedb.flush(db)
        await db.muted.update_one({"_id": 2}, {"$set": {"until": 6}}, upsert=True)  # xato paytida yangisi
        assert set(db.pending["muted"]) == {1, 2}                # hech narsa yo'qolmadi
        assert await drivedb.flush(db) is True
        assert db.pending == {}
    run(go())


def test_snapshot_failure_keeps_old_manifest(drive, db, monkeypatch):
    async def go():
        await drivedb.load(db)
        await db.a.insert_one({"_id": 1})
        await drivedb.snapshot(db)
        man = await drivedb.read_json(drivedb.MANIFEST)
        await db.a.insert_one({"_id": 2})
        await drivedb.flush(db)
        await db.b.insert_one({"_id": 3})
        orig = drive.upload
        calls = {"n": 0}

        async def flaky(name, *a, **k):
            if name.startswith("b."):
                raise gdrive.DriveError(503, "x")
            return await orig(name, *a, **k)
        monkeypatch.setattr(gdrive, "upload", flaky)
        with pytest.raises(gdrive.DriveError):
            await drivedb.snapshot(db)
        assert await drivedb.read_json(drivedb.MANIFEST) == man   # eski holat buzilmadi
        assert {"a", "b"} <= db.dirty
        monkeypatch.setattr(gdrive, "upload", orig)
        return calls
    run(go())
    _reset_drivedb(monkeypatch)
    fresh = memdb.Database()
    run(drivedb.load(fresh))                                     # snapshot + qolgan jurnallar
    assert sorted(fresh.a._docs) == [1, 2] and sorted(fresh.b._docs) == [3]


def test_drive_lock_and_fencing(drive, db):
    async def go():
        assert await drivedb.acquire_lock("A", 45) is True
        assert await drivedb.acquire_lock("A", 45) is True         # yangilash
        assert await drivedb.acquire_lock("B", 45) is False        # A tirik
        await drivedb.write_json(drivedb.LOCK, {"owner": "B", "ts": time.time()})   # B qulfni oldi
        assert await drivedb.acquire_lock("A", 45) is False
        assert drivedb._fenced is True                             # A endi Drive'ga yozmaydi
        await db.x.insert_one({"_id": 1})
        with pytest.raises(RuntimeError):
            await drivedb.flush(db)
    run(go())


def test_lock_released_and_expired(drive, monkeypatch):
    async def go():
        assert await drivedb.acquire_lock("A", 45) is True
        await drivedb.release_lock("A")
        assert await drivedb.acquire_lock("B", 45) is True         # bo'shatilgan
        await drivedb.write_json(drivedb.LOCK, {"owner": "B", "ts": time.time() - 100})
        assert await drivedb.acquire_lock("C", 45) is True         # eskirgan
    monkeypatch.setattr(drivedb.asyncio, "sleep", _no_sleep)
    run(go())


async def _no_sleep(*a, **k):
    return None


def test_media_goes_to_drive_with_cache(drive, db):
    async def go():
        await drivedb.load(db)
        mid = await storage.archive_media_put(b"IMG", "image/jpeg")
        meta = await db.archive_media.find_one({})
        assert "data" not in meta and meta["size"] == 3
        assert drive.items[meta["drive_id"]]["data"] == b"IMG"
        assert await storage.archive_media_get([mid, "yaroqsiz"]) == {mid: (b"IMG", "image/jpeg")}
        drive.items[meta["drive_id"]]["data"] = b"BOSHQA"           # keshdan olinadi
        assert (await storage.archive_media_get([mid]))[mid][0] == b"IMG"
        await storage.ig_media_save("t1", "m1", b"V1", "video/mp4")
        first = (await db.ig_media.find_one({"_id": "t1:m1"}))["drive_id"]
        await storage.ig_media_save("t1", "m1", b"V2", "video/mp4")   # qayta saqlansa — eskisi o'chadi
        assert first not in drive.items
        assert await storage.ig_media_get("t1", ["m1"]) == {"m1": (b"V2", "video/mp4")}
        assert await storage.ig_media_sizes("t1", ["m1"]) == {"m1": 2}
        assert await storage.ig_media_bytes() == 2
    run(go())


def test_ping_reports_stale_drive(drive, db, monkeypatch):
    async def go():
        with pytest.raises(RuntimeError):
            await storage.ping()                                    # hali yuklanmagan
        await drivedb.load(db)
        await storage.ping()
        await db.x.insert_one({"_id": 1})
        drivedb.state["last_ok"] = time.time() - 3600
        with pytest.raises(RuntimeError) as e:
            await storage.ping()
        assert "Drive'ga yozilmayapti" in str(e.value)
    run(go())


def test_drive_token_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DRIVE_TOKEN_FILE", str(tmp_path / ".gdrive_token"))
    assert run(storage.drive_get_token()) is None
    run(storage.drive_set_token("NEW"))
    assert run(storage.drive_get_token()) == "NEW"
