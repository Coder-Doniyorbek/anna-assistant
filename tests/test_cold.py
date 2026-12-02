"""Sovuq arxiv: eski xabarlar RAM'dan Drive'ga ko'chadi, kerak bo'lganda qaytadi."""
import time

import pytest

import cold
import config
import storage
from conftest import run
from test_drivedb import _reset_drivedb, db, drive  # noqa: F401 — fixture'lar


@pytest.fixture
def cold_env(monkeypatch, tmp_path, drive, db):  # noqa: F811
    monkeypatch.setattr(config, "COLD_CACHE_DIR", str(tmp_path / "cold"))
    monkeypatch.setattr(config, "ARCHIVE_HOT_DAYS", 30)
    monkeypatch.setattr(config, "ARCHIVE_COLD_MIN", 1)
    monkeypatch.setattr(cold, "_folder", None)
    monkeypatch.setattr(cold, "_index", {})
    monkeypatch.setattr(cold, "_locks", {})
    return drive, db


OLD = time.time() - 90 * 86400
NEW = time.time() - 86400


def _msg(chat_id, msg_id, date, **kw):
    return {"chat_id": chat_id, "msg_id": msg_id, "date": date, "out": False, "channel": False,
            "text": f"xabar {msg_id}", **kw}


async def _seed():
    await storage.archive_add_many([_msg(5, i, OLD + i) for i in range(1, 11)]
                                   + [_msg(5, i, NEW + i) for i in range(11, 14)]
                                   + [_msg(5, 20, OLD, deleted=True), _msg(5, 21, OLD, drive_media="pending")]
                                   + [_msg(-100, i, OLD + i, channel=True) for i in range(1, 4)])
    await storage.archive_touch_chat(5, "Ali", "ali", "user", NEW)


def test_move_and_read_back(cold_env):
    drive, db = cold_env

    async def go():
        await _seed()
        chats, moved = await cold.move_old(1)
        assert (chats, moved) == (2, 13)
        # RAM'da faqat yangi, o'chirilgan va media navbatidagilar qoldi
        left = sorted(d["msg_id"] for d in await db.archive.find({"chat_id": 5}).to_list())
        assert left == [11, 12, 13, 20, 21]
        info = await storage.archive_chat(5)
        assert info["cold_count"] == 10 and info["cold_max_id"] == 10 and info["title"] == "Ali"
        # o'qish: Drive'dagilar ham qo'shiladi, tartib bilan, takrorlanmasdan
        msgs = await storage.archive_messages(5)
        assert sorted(d["msg_id"] for d in msgs) == list(range(1, 14)) + [20, 21]
        assert [d["date"] for d in msgs] == sorted(d["date"] for d in msgs)
        assert all("_id" not in d for d in msgs)
        last3 = await storage.archive_messages(5, limit=3)
        assert [d["msg_id"] for d in last3] == [11, 12, 13]
        assert await storage.archive_last_msg_id(5) == 21
        await db.archive.delete_many({"chat_id": 5, "msg_id": {"$gt": 10}})
        assert await storage.archive_last_msg_id(5) == 10   # qayta nusxalash boshidan boshlanmaydi
        st = await storage.archive_stats()
        assert st["in_drive"] == 13
        # ikkinchi marta — ko'chadigan narsa yo'q
        assert await cold.move_old(1) == (0, 0)
    run(go())


def test_deleted_old_message_restored(cold_env):
    drive, db = cold_env

    async def go():
        await _seed()
        await cold.move_old(1)
        cold._index.clear()          # qayta ishga tushgandek — indeks Drive'dan o'qiladi
        # shaxsiy chat: Telegram chat_id bermaydi — indeks orqali topiladi
        docs = await storage.archive_mark_deleted(None, [3, 999], time.time())
        assert [(d["chat_id"], d["msg_id"], d["text"]) for d in docs] == [(5, 3, "xabar 3")]
        assert (await db.archive.find_one({"chat_id": 5, "msg_id": 3}))["deleted"] is True
        # kanal: chat_id ma'lum
        docs = await storage.archive_mark_deleted(-100, [2], time.time())
        assert [d["msg_id"] for d in docs] == [2]
        # tahrir
        old = await storage.archive_edit(5, 4, "yangi matn", time.time())
        assert old["text"] == "xabar 4"
        doc = await db.archive.find_one({"chat_id": 5, "msg_id": 4})
        assert doc["text"] == "yangi matn" and doc["edits"][0]["text"] == "xabar 4"
        # ko'rishda takrorlanmaydi (xotiradagi nusxa ustun)
        msgs = await storage.archive_messages(5)
        ids = [d["msg_id"] for d in msgs]
        assert len(ids) == len(set(ids))
        assert next(d for d in msgs if d["msg_id"] == 3)["deleted"] is True
        # keyingi ko'chirishda o'chirilgan/tahrirlangan RAM'da qoladi
        await cold.move_old(1)
        assert await db.archive.count_documents({"chat_id": 5, "msg_id": {"$in": [3, 4]}}) == 2
    run(go())


def test_search_everything_includes_drive(cold_env):
    drive, db = cold_env

    async def go():
        await _seed()
        await cold.move_old(1)
        rows = await storage.archive_search(5, ["xabar 7"], everything=True)
        assert [d["msg_id"] for d in rows] == [7]
        assert await storage.archive_search(5, ["xabar 7"]) == []   # faqat o'chirilgan/tahrirlanganlar
    run(go())


def test_drive_unavailable_falls_back_to_ram(cold_env, monkeypatch):
    drive, db = cold_env

    async def go():
        await _seed()
        await cold.move_old(1)
        import shutil
        shutil.rmtree(config.COLD_CACHE_DIR)
        drive.items.clear()
        msgs = await storage.archive_messages(5)
        assert sorted(d["msg_id"] for d in msgs) == [11, 12, 13, 20, 21]
        assert await storage.archive_mark_deleted(5, [3], time.time()) == []
    run(go())


def test_index_roundtrip():
    idx = cold._Index().merged([(5, 1), (3, 2), (5, 7), (3, 2)])
    back = cold._Index.from_bytes(idx.to_bytes())
    assert list(back.msg_ids) == [3, 5, 5] and back.lookup([5, 4]) == {1: [5], 7: [5]}
