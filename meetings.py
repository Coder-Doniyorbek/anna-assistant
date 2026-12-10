"""📅 Uchrashuv belgilash: kimdir uchrashuv yoki qo'ng'iroq vaqtini so'rasa, Anna kalendardan bo'sh vaqtlarni
taklif qiladi. Suhbatdosh vaqtni tanlasa — egasiga tasdiq kartasi keladi ([✅ Tasdiqlash] [❌ Rad etish]).
Tasdiqlansa — Anna suhbatdoshga yozadi va egasiga uchrashuvdan oldin eslatma qo'yiladi.
"""
import logging
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import config

log = logging.getLogger("meetings")

MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr",
          "dekabr"]
WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]

_MEETING_RE = re.compile(
    r"uchrash|ko['ʻ’`]?rish(?:sak|amiz|aylik|ib)|qachon\s+(?:bo['ʻ’`]?sh|vaqt|gaplash|kelsam|borsam)|"
    r"vaqtingiz\s+bor|vaqti\s+bor|bo['ʻ’`]?sh\s+vaqt|qo['ʻ’`]?ng['ʻ’`]?iroq\s+qil(?:sam|ay|sak)|"
    r"zoom|google\s*meet|созвон|встрет|встреч|увидимся|когда\s+(?:свобод|удобно|можно)|"
    r"\bmeet(?:ing)?\b|\bcall\b|when\s+(?:are\s+you\s+free|can\s+we)",
    re.IGNORECASE)


def tz() -> ZoneInfo:
    return ZoneInfo(config.TIMEZONE)


def looks_like_meeting(texts: list[str]) -> bool:
    """Oxirgi xabarlarda uchrashuv/qo'ng'iroq vaqti so'ralganmi."""
    return any(_MEETING_RE.search(t or "") for t in texts)


def day_label(d: date, today: date) -> str:
    diff = (d - today).days
    base = f"{d.day}-{MONTHS[d.month - 1]}, {WEEKDAYS[d.weekday()]}"
    return {0: f"bugun ({base})", 1: f"ertaga ({base})", 2: f"indinga ({base})"}.get(diff, base)


def when_label(when: datetime, now: datetime) -> str:
    return f"{day_label(when.date(), now.date())} {when:%H:%M}"


def _hours() -> tuple[int, int]:
    try:
        a, b = config.MEETING_HOURS.split("-")
        return int(a.split(":")[0]), int(b.split(":")[0])
    except (ValueError, AttributeError):
        return 10, 19


def free_slots(now: datetime, busy_by_day: dict[date, list[tuple[datetime, datetime]]], days: int = 3,
               per_day: int = 2, total: int = 5) -> list[datetime]:
    """Bo'sh vaqtlar: ish soatlari ichida, kalendardagi band vaqtlarga to'qnashmaydigan, kamida 2 soat keyin.
    Har kunga ko'pi bilan per_day ta (ertalab va tushdan keyin)."""
    start_h, end_h = _hours()
    length = timedelta(minutes=config.MEETING_MINUTES)
    earliest = now + timedelta(hours=2)
    out: list[datetime] = []
    d = now.date()
    checked = 0
    while checked < days + 4 and len(out) < total:
        checked += 1
        if d.isoweekday() in config.MEETING_DAYS_OFF:
            d += timedelta(days=1)
            continue
        busy = busy_by_day.get(d, [])
        picked = []
        for anchor in (start_h, max(start_h, 14)):
            t = datetime(d.year, d.month, d.day, anchor, 0, tzinfo=now.tzinfo)
            while t + length <= datetime(d.year, d.month, d.day, end_h, 0, tzinfo=now.tzinfo):
                ok = t >= earliest and not any(t < e and s < t + length for s, e in busy)
                if ok and all(abs((t - p).total_seconds()) >= 2 * 3600 for p in picked):
                    picked.append(t)
                    break
                t += timedelta(minutes=30)
            if len(picked) >= per_day:
                break
        out.extend(picked)
        d += timedelta(days=1)
        if len({x.date() for x in out}) >= days:
            break
    return sorted(out)[:total]


async def slots(now: datetime | None = None) -> list[datetime]:
    import calendar_ics

    now = now or datetime.now(tz())
    days = await calendar_ics.events_days(now.date(), 7) or {}
    busy: dict[date, list[tuple[datetime, datetime]]] = {}
    for d, events in days.items():
        start_of_day = datetime(d.year, d.month, d.day, tzinfo=now.tzinfo)
        busy[d] = [(ev.start, ev.end) if ev.start else (start_of_day, start_of_day + timedelta(days=1))
                   for ev in events]   # butun kunlik tadbir — kun band
    return free_slots(now, busy)


def context(slot_list: list[datetime], now: datetime) -> str:
    """ai.generate uchun «Joriy holat» qismi."""
    name = config.OWNER_CALL_NAME
    if not slot_list:
        return (f"\nUchrashuv: {name}ning yaqin kunlardagi bo'sh vaqtini bilmaysan. Suhbatdosh uchrashuv so'rasa — "
                f"o'ziga qulay vaqtni so'ra va {name}ga yetkazishga va'da ber.")
    by_day: dict[date, list[str]] = {}
    for s in slot_list:
        by_day.setdefault(s.date(), []).append(f"{s:%H:%M}")
    lines = "; ".join(f"{day_label(d, now.date())}: {', '.join(ts)}" for d, ts in by_day.items())
    return (f"\nUchrashuv belgilash: {name}ning bo'sh vaqtlari ({config.MEETING_MINUTES} daqiqalik): {lines}.\n"
            "Suhbatdosh uchrashuv, qo'ng'iroq yoki ko'rishish vaqtini so'rasa — shu vaqtlardan 2-3 tasini taklif qil "
            "(sanasi va soati bilan). Band vaqtlar sababini aytma. Suhbatdosh aniq bir vaqtni tanlasa yoki "
            "o'zi vaqt aytsa — \"meeting\" maydoniga o'sha vaqtni \"YYYY-MM-DD HH:MM\" ko'rinishida yoz va "
            f"\"{name}ga yetkazdim, tasdiqlasa darhol xabar beraman\" mazmunida javob ber. O'zing tasdiqlama.")


def parse_meeting(value, now: datetime) -> datetime | None:
    """AI qaytargan "meeting" maydoni -> kelajakdagi vaqt (ko'pi bilan 60 kun keyin)."""
    value = str(value or "").strip().replace("T", " ")[:16]
    if not value:
        return None
    try:
        when = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=now.tzinfo)
    except ValueError:
        return None
    if when <= now or when - now > timedelta(days=60):
        return None
    return when


def confirmed_text(when: datetime, now: datetime) -> str:
    return (f"✅ {config.OWNER_CALL_NAME} tasdiqladi: {when_label(when, now)} da kelishdik! 🤝 "
            "Biror narsa o'zgarsa, shu yerga yozing.")


def declined_text() -> str:
    return (f"😔 Kechirasiz, {config.OWNER_CALL_NAME} bu vaqtda bo'sha olmas ekan. "
            "Boshqa qulay vaqtingizni yozing — yana kelishib olamiz 🙏")
