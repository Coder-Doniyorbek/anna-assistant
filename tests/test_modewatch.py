"""🔔 Rejim nazorati: o'zgarish xabari va uzoq o'chiq qolganda eslatma."""
import asyncio
import time

import pytest

import config
import memdb
import modewatch
import storage


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    db = memdb.Database()
    monkeypatch.setattr(storage, "_real_db", lambda: db)   # haqiqiy storage.set_mode, xotiradagi baza
    monkeypatch.setattr(storage, "_mode_listeners", [])
    monkeypatch.setattr(modewatch, "_last_reminder", 0.0)
    monkeypatch.setattr(config, "MODE_OFF_REMIND_HOURS", 3)
    return db


class Inbox:
    def __init__(self):
        self.items = []

    async def __call__(self, text, slot=1, offer_auto=False, silent=False):
        self.items.append((text, slot, offer_auto))


def test_change_notifies_once_and_offers_auto():
    inbox = Inbox()

    async def go():
        modewatch.setup(inbox)
        await storage.set_mode("auto")
        await storage.set_mode("off")
        await storage.set_mode("off")          # o'zgarmadi — xabar yo'q
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(go())
    texts = [t for t, _, _ in inbox.items]
    assert len(texts) == 2
    assert "O'chiq" in texts[1] and "javob bermaydi" in texts[1]
    assert inbox.items[1][2] is True and inbox.items[0][2] is False


def test_reminder_after_hours_then_waits():
    inbox = Inbox()

    async def go():
        await storage.set_mode("off")
        t0 = await storage.get_mode_since()
        assert not await modewatch.check(inbox, now=t0 + 2 * 3600)      # hali erta
        assert await modewatch.check(inbox, now=t0 + 3 * 3600 + 1)      # 3 soat o'tdi
        assert not await modewatch.check(inbox, now=t0 + 4 * 3600)      # takror — 3 soatdan keyin
        assert await modewatch.check(inbox, now=t0 + 6 * 3600 + 2)
        await storage.set_mode("auto")
        assert not await modewatch.check(inbox, now=t0 + 20 * 3600)     # yoqilgan — eslatma yo'q
    asyncio.run(go())
    assert len(inbox.items) == 2 and "3 soatdan beri" in inbox.items[0][0]


def test_disabled_by_zero(monkeypatch):
    monkeypatch.setattr(config, "MODE_OFF_REMIND_HOURS", 0)
    inbox = Inbox()

    async def go():
        await storage.set_mode("off")
        return await modewatch.check(inbox, now=time.time() + 99 * 3600)
    assert asyncio.run(go()) is False
