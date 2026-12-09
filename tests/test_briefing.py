"""🌅 Ertalabki brifing: matn yig'ilishi (tarmoq va AI ishlatilmaydi)."""
import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

import briefing
import calendar_ics

TZ = ZoneInfo("Asia/Tashkent")
DAY = datetime(2026, 12, 10, 7, 0, tzinfo=TZ)   # payshanba


def test_build_full():
    fc = briefing.Forecast(tmin=-2, tmax=6, icon="☁️", desc="bulutli", rain=60)
    events = [calendar_ics.Event(None, None, "Bayram"),
              calendar_ics.Event(DAY.replace(hour=12), DAY.replace(hour=13), "Uchrashuv <mijoz>")]
    reminders = [{"kind": "reminder", "at": DAY.replace(hour=11).timestamp(), "text": "Uchrashuvga 1 soat"}]
    stats = {"chats": [1, 2, 3], "messages": 9, "urgent": 1}
    text, spoken = briefing.build(DAY, "Doniyorbek aka", fc, events, reminders, stats, "Harakat — hayot belgisi")

    assert "Xayrli tong, Doniyorbek aka" in text
    assert "10-dekabr, payshanba" in text
    assert "-2°…6°" in text and "60%" in text
    assert "kun bo'yi — Bayram" in text
    assert "12:00–13:00 — Uchrashuv &lt;mijoz&gt;" in text       # HTML xavfsiz
    assert "11:00 — Uchrashuvga 1 soat" in text
    assert "3 kishi yozdi (9 ta xabar)" in text and "muhim: 1" in text
    assert "Harakat — hayot belgisi" in text
    assert "soyabon" in spoken and "soat 12:00 da: Uchrashuv" in spoken


def test_build_minimal():
    text, spoken = briefing.build(DAY, "Ali aka", None, None, [], {}, None)
    assert "Xayrli tong, Ali aka" in text
    assert "Ob-havo" not in text and "rejalar" not in text and "Kecha" not in text
    assert spoken.startswith("Xayrli tong, Ali aka")


def test_build_empty_calendar():
    text, spoken = briefing.build(DAY, "A", None, [], [], {}, None)
    assert "reja yo'q" in text and "reja yo'q" in spoken


ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1
DTSTART:20261210T070000Z
DTEND:20261210T080000Z
SUMMARY:Dars
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;VALUE=DATE:20261210
DTEND;VALUE=DATE:20261211
SUMMARY:Tug'ilgan kun
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART:20261211T070000Z
DTEND:20261211T080000Z
SUMMARY:Ertangi
END:VEVENT
END:VCALENDAR
"""


def test_parse_events_today_only():
    events = calendar_ics._parse_events(ICS, date(2026, 12, 10))
    assert [e.title for e in events] == ["Tug'ilgan kun", "Dars"]
    assert events[0].start is None
    assert events[1].start.hour == 12 and events[1].end.hour == 13     # UTC 07:00 -> Toshkent 12:00


def test_make_uses_sources(monkeypatch, fake_storage):
    async def fc():
        return briefing.Forecast(1, 5, "☀️", "ochiq", None)

    async def ev(day):
        return []
    monkeypatch.setattr(briefing, "_forecast", fc)
    monkeypatch.setattr(calendar_ics, "events_on", ev)
    text, _ = asyncio.run(briefing.make(None))
    assert "1°…5°" in text and "reja yo'q" in text
