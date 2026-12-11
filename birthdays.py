"""🎂 Tug'ilgan kunlar: Telegram kontaktlaringizning tug'ilgan kunini biladi (ular profilida ko'rsatgan bo'lsa).
Har kuni BIRTHDAY_TIME da bugun tug'ilganlar uchun botga karta keladi: tayyor shaxsiy tabrik matni va
«🎉 Yuborish» / «🔄 Boshqa matn» / «❌ Kerak emas» tugmalari. Tabrik SIZNING nomingizdan ketadi.
/tugilgan — yaqin 30 kun ichidagi tug'ilgan kunlar ro'yxati.
"""
import html
import logging
from dataclasses import dataclass
from datetime import date, timedelta

from telethon import TelegramClient, functions, utils

import ai
import config
import people
import schedule

log = logging.getLogger("birthdays")


@dataclass
class Person:
    user_id: int
    name: str
    username: str | None
    day: int
    month: int
    year: int | None


def _on(d: date, p: Person) -> bool:
    if (p.month, p.day) == (d.month, d.day):
        return True
    # 29-fevral — kabisa bo'lmagan yili 28-fevralda tabriklanadi
    leap = d.year % 4 == 0 and (d.year % 100 != 0 or d.year % 400 == 0)
    return (p.month, p.day) == (2, 29) and not leap and (d.month, d.day) == (2, 28)


def age(p: Person, d: date) -> int | None:
    return d.year - p.year if p.year else None


async def fetch(user: TelegramClient) -> list[Person]:
    """Kontaktlarning tug'ilgan kunlari (Telegram faqat yaqin kunlardagilarni emas — hammasini beradi)."""
    res = await user(functions.contacts.GetBirthdaysRequest())
    users = {u.id: u for u in res.users}
    out = []
    for c in res.contacts:
        u = users.get(c.contact_id)
        if u is None or getattr(u, "bot", False) or getattr(u, "deleted", False):
            continue
        b = c.birthday
        out.append(Person(c.contact_id, utils.get_display_name(u) or str(c.contact_id), u.username,
                          b.day, b.month, getattr(b, "year", None)))
    return out


def today_list(items: list[Person], d: date) -> list[Person]:
    return [p for p in items if _on(d, p)]


def upcoming(items: list[Person], d: date, days: int = 30) -> list[tuple[date, Person]]:
    out = []
    for i in range(days + 1):
        day = d + timedelta(days=i)
        out += [(day, p) for p in items if _on(day, p)]
    return out


def fallback_text(p: Person) -> str:
    first = p.name.split()[0] if p.name else ""
    return (f"{first}, tug'ilgan kuning bilan chin dildan tabriklayman! 🎉 Sog'lik, omad va barcha orzularing "
            "ushalishini tilayman! 🤗")


async def greeting(p: Person, d: date, variant: int = 0) -> str:
    """AI yozgan shaxsiy tabrik (egasi nomidan). AI ishlamasa — tayyor shablon."""
    facts = await people.facts(p.user_id) if config.PEOPLE_MEMORY else []
    a = age(p, d)
    system = (f"Sen {config.OWNER_NAME} nomidan uning Telegram kontaktiga tug'ilgan kun tabrigi yozasan. "
              "Tabrik shu odamning O'ZIGA, {owner} o'zi yozgandek (birinchi shaxsda) bo'lsin: iliq, samimiy, "
              "2-3 gap, 1-3 emoji, o'zbek tilida (agar odam ismi ruscha bo'lsa ham o'zbekcha). Shablon va "
              "rasmiy gaplardan qoch. Ma'lum faktlar bo'lsa — bittasini tabiiy ishlat. Yoshini faqat yubiley "
              "(18, 20, 25, 30, 40, 50...) bo'lsa ayt. "
              'Javob JSON: {"text": "..."}').replace("{owner}", config.OWNER_NAME)
    info = [f"Ism: {p.name}"]
    if a:
        info.append(f"Yoshi: {a}")
    if facts:
        info.append("U haqida ma'lum: " + "; ".join(facts[-8:]))
    if variant:
        info.append(f"Bu {variant + 1}-variant — oldingisidan boshqacha uslubda yoz.")
    try:
        data, _ = await ai.chat_json(system, "\n".join(info), max_tokens=300, temperature=0.9)
        text = str(data.get("text") or "").strip()
        if text:
            return text
    except Exception as e:
        log.warning("Tabrik matni AI bilan yozilmadi (%s) — shablon", type(e).__name__)
    return fallback_text(p)


def card_text(p: Person, d: date, text: str) -> str:
    a = age(p, d)
    who = html.escape(p.name) + (f" (@{html.escape(p.username)})" if p.username else "")
    head = f"🎂 <b>Bugun {who}ning tug'ilgan kuni!</b>" + (f" {a} yosh 🎉" if a else "")
    return f"{head}\n\n✍️ Tayyor tabrik (sizning nomingizdan ketadi):\n<i>{html.escape(text)}</i>"


def upcoming_text(rows: list[tuple[date, Person]], d: date) -> str:
    if not rows:
        return ("🎂 Yaqin 30 kunda tug'ilgan kun yo'q.\n\nTelegram faqat kontaktlaringiz profilida ko'rsatgan "
                "tug'ilgan kunlarni beradi.")
    lines = []
    for day, p in rows:
        when = "bugun" if day == d else "ertaga" if day == d + timedelta(days=1) else f"{day:%d.%m}"
        a = day.year - p.year if p.year else None
        lines.append(f"• <b>{when}</b> — {html.escape(p.name)}" + (f" ({a} yosh)" if a else ""))
    return "🎂 <b>Yaqin 30 kundagi tug'ilgan kunlar</b>\n\n" + "\n".join(lines)


async def check_today(user: TelegramClient, send_card) -> int:
    """Bugun tug'ilganlar uchun botga karta yuboradi. send_card(person, date, text)."""
    d = schedule.now().date()
    items = today_list(await fetch(user), d)
    for p in items:
        await send_card(p, d, await greeting(p, d))
    log.info("Bugungi tug'ilgan kunlar: %d ta", len(items))
    return len(items)


async def run(user: TelegramClient, send_card) -> None:
    async def job():
        await check_today(user, send_card)
    await schedule.daily("Tug'ilgan kunlar", config.BIRTHDAY_TIME, "birthdays_day", job)
