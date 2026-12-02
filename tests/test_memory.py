"""🧠 Xotira tejash: bazani bittadan nusxalab o'qish, glibc arenalari, yt-dlp'ni kechiktirib yuklash."""
import asyncio
import importlib
import subprocess
import sys

import health
import memdb
from conftest import run


def make_coll(n: int):
    db = memdb.Database()
    coll = db["archive"]
    run(coll.insert_many([{"_id": i, "chat_id": 1, "text": f"x{i}"} for i in range(n)]))
    return coll


def test_async_iteration_copies_one_by_one(monkeypatch):
    coll = make_coll(5)
    copied = []
    real = memdb._project
    monkeypatch.setattr(memdb, "_project", lambda d, p: copied.append(d["_id"]) or real(d, p))

    async def first():
        async for doc in coll.find({}):
            return doc

    doc = run(first())
    assert doc["_id"] == 0 and copied == [0]          # butun kolleksiya birdaniga nusxalanmadi
    doc["text"] = "o'zgardi"                            # qaytgan nusxa — bazaga ta'sir qilmaydi
    assert run(coll.find_one({"_id": 0}))["text"] == "x0"


def test_async_iteration_yields_to_event_loop(monkeypatch):
    monkeypatch.setattr(memdb, "ITER_YIELD", 10)
    coll = make_coll(35)
    ticks = []

    async def main():
        async def other():
            while True:
                ticks.append(1)
                await asyncio.sleep(0)
        task = asyncio.create_task(other())
        seen = [d["_id"] async for d in coll.find({}).sort("_id", 1)]
        task.cancel()
        return seen

    assert run(main()) == list(range(35))
    assert len(ticks) >= 3                              # bot boshqa ishlarga ham ulgurdi


def test_to_list_length_copies_only_needed():
    coll = make_coll(50)
    rows = run(coll.find({}).sort("_id", -1).to_list(3))
    assert [r["_id"] for r in rows] == [49, 48, 47]


def test_malloc_arenas_respects_manual_env(monkeypatch):
    monkeypatch.setenv("MALLOC_ARENA_MAX", "4")
    assert health.limit_malloc_arenas() is False


def test_malloc_arenas_quiet_without_glibc(monkeypatch):
    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)
    if sys.platform.startswith("linux"):
        return                                          # glibc bor — haqiqiy chaqiruv, natija muhim emas
    assert health.limit_malloc_arenas() is False        # Windows/macOS — jim o'tadi


def test_youtube_does_not_import_ytdlp_until_needed():
    code = "import sys, youtube; print('yt_dlp' in sys.modules, youtube.available())"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=str(importlib.import_module("youtube").__file__).rsplit("youtube.py", 1)[0])
    loaded, available = out.stdout.split()
    assert loaded == "False"
    assert available == str(importlib.util.find_spec("yt_dlp") is not None)


def test_biggest_collections_reports_heaviest_first(monkeypatch):
    import storage
    db = memdb.Database()
    run(db.small.insert_one({"x": 1}))
    run(db.big.insert_many([{"text": "a" * 500, "n": i} for i in range(300)]))
    monkeypatch.setattr(storage, "_real_db", lambda: db)
    rows = health.biggest_collections()
    assert [r[0] for r in rows] == ["big", "small"]
    assert rows[0][1] == 300 and rows[0][2] > 0.1
    note = health.collections_note()
    assert "big: 300 ta" in note and "\n" in note
