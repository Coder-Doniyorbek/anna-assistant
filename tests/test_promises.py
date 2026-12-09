"""🤝 Va'dalarni eslatish: oddiy so'z filtri, vaqtni tushunish, eslatma qo'yish (AI va Telegram soxta)."""
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import ai
import assistant
import promises
import usage

TZ = ZoneInfo("Asia/Tashkent")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fresh(fake_storage, monkeypatch):
    monkeypatch.setattr(assistant, "_items", None)
    monkeypatch.setattr(assistant, "_lock", asyncio.Lock())
    promises._recent.clear()

    async def ok():
        return True, None

    async def rec(*a, **k):
        return None
    monkeypatch.setattr(usage, "owner_ok", ok)
    monkeypatch.setattr(usage, "record_owner", rec)
    return fake_storage


@pytest.mark.parametrize("text", [
    "Ertaga faylni yuboraman", "kechqurun qo'ng'iroq qilaman", "pulni juma kuni qaytaraman",
    "ok, скину вечером", "I'll send it tomorrow",
])
def test_looks_like_promise_yes(text):
    assert promises.looks_like_promise(text)


@pytest.mark.parametrize("text", [
    "bilmayman", "rahmat", "ertaga kelasanmi?", "ok", "/start", "xohlayman", "Salom, qalesan",
])
def test_looks_like_promise_no(text):
    assert not promises.looks_like_promise(text)


def test_parse_when():
    now = datetime(2026, 12, 10, 12, 0, tzinfo=TZ)
    assert promises.parse_when("2026-12-11 10:00", now) == datetime(2026, 12, 11, 10, 0, tzinfo=TZ)
    assert promises.parse_when("2026-12-10 11:00", now) is None      # o'tib ketgan
    assert promises.parse_when("2027-06-01 10:00", now) is None      # juda uzoq
    assert promises.parse_when("ertaga", now) is None
    assert promises.parse_when(None, now) is None


def _fake_ai(monkeypatch, payload):
    seen = {}

    async def chat_json(system, user, **kw):
        seen.update(system=system, user=user)
        return payload, 42
    monkeypatch.setattr(ai, "chat_json", chat_json)
    return seen


def test_check_sets_reminder_and_notifies(monkeypatch):
    when = (datetime.now(TZ) + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    seen = _fake_ai(monkeypatch, {"promise": True, "what": "Faylni yuborish",
                                  "remind_at": f"{when:%Y-%m-%d %H:%M}"})
    sent = []

    async def notify(text, item_id):
        sent.append((text, item_id))

    item = run(promises.check(555, "Alisher", "Ertaga faylni yuboraman", 1001, notify))
    assert item is not None
    assert item["uid"] == 1001 and item["kind"] == "reminder"
    assert item["at"] == when.timestamp()
    assert "Alisher" in item["text"] and "Faylni yuborish" in item["text"]
    assert len(sent) == 1 and sent[0][1] == item["id"] and "Alisher" in sent[0][0]
    assert "Alisher" in seen["system"]
    items = run(assistant.mine(1001))
    assert [a["id"] for a in items] == [item["id"]]

    # Shu chatda darhol yana va'da — takror eslatma qo'yilmaydi
    assert run(promises.check(555, "Alisher", "ha yuboraman albatta", 1001, notify)) is None
    assert len(run(assistant.mine(1001))) == 1


def test_check_not_promise(monkeypatch):
    _fake_ai(monkeypatch, {"promise": False})

    async def notify(*a):
        raise AssertionError("chaqirilmasligi kerak")

    assert run(promises.check(1, "X", "Ertaga yuboraman", 1001, notify)) is None
    assert run(assistant.mine(1001)) == []


def test_check_without_time_defaults_to_two_hours(monkeypatch):
    _fake_ai(monkeypatch, {"promise": True, "what": "Qo'ng'iroq qilish", "remind_at": None})

    async def notify(*a):
        pass

    item = run(promises.check(2, "Sardor", "keyinroq qo'ng'iroq qilaman", 1001, notify))
    delta = item["at"] - datetime.now(TZ).timestamp()
    assert 7000 < delta < 7300


def test_check_ai_error_is_swallowed(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("AI ishlamadi")
    monkeypatch.setattr(ai, "chat_json", boom)

    async def notify(*a):
        raise AssertionError

    assert run(promises.check(3, "Y", "ertaga yuboraman", 1001, notify)) is None


def test_remove_by_id():
    item = run(assistant.add(1001, "reminder", datetime.now(TZ) + timedelta(hours=1), "x"))
    assert run(assistant.remove(item["id"])) is True
    assert run(assistant.remove(item["id"])) is False
    assert run(assistant.mine(1001)) == []
