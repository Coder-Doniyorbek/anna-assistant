"""📅 Uchrashuv belgilash, 🔁 javobsiz qolganlar va 📤 buyruq bilan xabar yuborish."""
import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import ai
import assistant
import config
import control_bot
import meetings
import unanswered

TZ = ZoneInfo("Asia/Tashkent")


# ---------- 📅 uchrashuv ----------
def test_looks_like_meeting():
    assert meetings.looks_like_meeting(["Salom, qachon uchrashsak bo'ladi?"])
    assert meetings.looks_like_meeting(["Когда удобно созвониться?"])
    assert meetings.looks_like_meeting(["vaqtingiz bormi ertaga"])
    assert not meetings.looks_like_meeting(["Salom, saytingiz narxi qancha?"])


def test_free_slots_skip_busy_past_and_sunday(monkeypatch):
    monkeypatch.setattr(config, "MEETING_HOURS", "10:00-19:00")
    monkeypatch.setattr(config, "MEETING_MINUTES", 60)
    monkeypatch.setattr(config, "MEETING_DAYS_OFF", {7})
    now = datetime(2026, 12, 11, 15, 0, tzinfo=TZ)            # payshanba 15:00
    fri = now.date() + timedelta(days=1)
    busy = {fri: [(datetime(2026, 12, 12, 9, 0, tzinfo=TZ), datetime(2026, 12, 12, 12, 0, tzinfo=TZ))]}
    slots = meetings.free_slots(now, busy)
    assert slots[0] == datetime(2026, 12, 11, 17, 0, tzinfo=TZ)       # bugun: kamida 2 soat keyin
    assert datetime(2026, 12, 12, 12, 0, tzinfo=TZ) in slots           # juma: band vaqtdan keyin
    assert all(s.isoweekday() != 7 for s in slots)                     # yakshanba — dam olish
    assert all(not (datetime(2026, 12, 12, 9, tzinfo=TZ) <= s < datetime(2026, 12, 12, 12, tzinfo=TZ)) for s in slots)
    assert len(slots) <= 5


def test_parse_meeting_and_context():
    now = datetime(2026, 12, 11, 15, 0, tzinfo=TZ)
    assert meetings.parse_meeting("2026-12-12 14:00", now) == datetime(2026, 12, 12, 14, 0, tzinfo=TZ)
    assert meetings.parse_meeting("2026-12-10 14:00", now) is None     # o'tib ketgan
    assert meetings.parse_meeting("", now) is None and meetings.parse_meeting("ertaga", now) is None
    ctx = meetings.context([datetime(2026, 12, 12, 10, 0, tzinfo=TZ)], now)
    assert "ertaga" in ctx and "10:00" in ctx and "meeting" in ctx
    assert "tasdiqladi" in meetings.confirmed_text(datetime(2026, 12, 12, 10, 0, tzinfo=TZ), now)


# ---------- 🔁 javobsiz qolganlar ----------
OWNER_MSG = {"role": "assistant", "content": f"{ai.OWNER_WROTE_PREFIX} keyin gaplashamiz"}


def test_anna_only():
    assert unanswered.anna_only([{"role": "user", "content": "Salom"},
                                 {"role": "assistant", "content": "Doniyorbek aka band 😊"}]) == "Salom"
    assert unanswered.anna_only([{"role": "user", "content": "Salom"}, OWNER_MSG]) is None
    assert unanswered.anna_only([{"role": "user", "content": "Salom"}]) is None
    assert unanswered.anna_only([]) is None


def _dialog(uid, name, text, ago, out=False, bot=False, username=None):
    ent = SimpleNamespace(id=uid, first_name=name, last_name=None, username=username, bot=bot, deleted=False,
                          support=False)
    msg = SimpleNamespace(date=datetime.fromtimestamp(time.time() - ago, timezone.utc), out=out, message=text)
    return SimpleNamespace(message=msg, entity=ent, is_user=True, pinned=False)


class FakeClient:
    def __init__(self, dialogs):
        self.dialogs = dialogs

    async def get_me(self):
        return SimpleNamespace(id=1)

    async def iter_dialogs(self, limit=100):
        for d in self.dialogs:
            yield d


def test_collect_and_build(fake_storage, monkeypatch):
    monkeypatch.setattr(config, "UNANSWERED_MIN_MINUTES", 60)
    hist = {30: [{"role": "user", "content": "Narxi qancha?"}, {"role": "assistant", "content": "Yetkazaman 😊"}],
            40: [{"role": "user", "content": "Ok"}, OWNER_MSG]}

    async def get_history(chat_id, limit=10):
        return hist.get(chat_id, [])
    monkeypatch.setattr(unanswered.storage, "get_history", get_history)
    client = FakeClient([
        _dialog(10, "Ali", "Salom, ish bormi?", 3 * 3600, username="ali"),   # javobsiz
        _dialog(20, "Vali", "Hozirgina yozdim", 10 * 60),                     # hali erta
        _dialog(30, "Sardor", "Yetkazaman 😊", 2 * 3600, out=True),           # faqat Anna
        _dialog(40, "Aziz", "keyin gaplashamiz", 3600, out=True),            # egasi javob bergan
        _dialog(50, "SomeBot", "hi", 3600, bot=True),                         # bot
        _dialog(60, "Eski", "kecha", 30 * 3600),                              # 24 soatdan eski
    ])
    items = asyncio.run(unanswered.collect(client))
    assert [(i.name, i.anna) for i in items] == [("Ali", False), ("Sardor", True)]
    text = unanswered.build(items)
    assert "Ali" in text and "t.me/ali" in text and "Narxi qancha?" in text and "2 kishi" in text
    assert "hech kim yo'q" in unanswered.build([])


# ---------- 📤 xabar yuborish ----------
PEOPLE = [(1, "Alisher Karimov", "alish"), (2, "Ali Valiyev", None), (3, "Onam", None), (4, "Sardor", "sardor_dev")]


def test_match_people():
    assert [p[0] for p in control_bot.match_people("Alisher", PEOPLE)] == [1]
    assert [p[0] for p in control_bot.match_people("Alisherga", PEOPLE)] == [1]    # qo'shimcha olib tashlanadi
    assert [p[0] for p in control_bot.match_people("onam", PEOPLE)] == [3]
    assert [p[0] for p in control_bot.match_people("@sardor_dev", PEOPLE)] == [4]
    assert control_bot.match_people("Jasur", PEOPLE) == []


def test_assistant_send_and_agenda(monkeypatch, fake_storage):
    monkeypatch.setattr(assistant, "_items", None)
    monkeypatch.setattr(assistant, "_lock", asyncio.Lock())

    async def fake_json(system, prompt, **kw):
        if "jadval" in prompt:
            return {"action": "agenda", "day": assistant.now().strftime("%Y-%m-%d")}, 5
        return {"action": "send", "to": "Alisher", "text": "Alisher, 10 daqiqa kechikaman"}, 5
    monkeypatch.setattr(ai, "chat_json", fake_json)
    monkeypatch.setattr(config, "CALENDAR_ICS_URL", "")
    res = asyncio.run(assistant.handle(1, "Alisherga yoz kechikaman"))
    assert res["send"] == {"to": "Alisher", "text": "Alisher, 10 daqiqa kechikaman"}
    assert assistant.looks_like_task("Alisherga yoz kechikaman") and assistant.looks_like_task("ertangi jadvalim")
    res = asyncio.run(assistant.handle(1, "bugungi jadval"))
    assert "Bugun" in res["text"] and "bo'sh kun" in res["text"]
