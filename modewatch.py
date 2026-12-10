"""🔔 Rejim nazorati: avtojavob rejimi o'zgarsa — egasiga xabar; uzoq o'chiq qolsa — eslatma.

Avtojavob tasodifan «O'chiq» qilinib, Anna soatlab hech kimga javob bermay qolmasligi uchun.
"""
import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import config
import storage

log = logging.getLogger("modewatch")

CHECK_SECONDS = 600
NIGHT = (23, 8)   # shu soatlar orasida eslatma ovozsiz keladi

NAMES = {"auto": "🤖 Aqlli", "on": "🟢 Doim", "off": "⚪️ O'chiq"}
_last_reminder = 0.0


def _now_local() -> datetime:
    return datetime.now(ZoneInfo(config.TIMEZONE))


def _is_night(now: datetime) -> bool:
    start, end = NIGHT
    return now.hour >= start or now.hour < end


def change_text(slot: int, old: str, new: str, now: datetime) -> str:
    acc = "" if slot == 1 else f" ({slot}-akkaunt)"
    text = (f"🔔 <b>Avtojavob rejimi o'zgardi{acc}</b>\n"
            f"{NAMES.get(old, old)} → <b>{NAMES.get(new, new)}</b>  ·  {now:%H:%M}")
    if new == "off":
        text += "\n\nEndi Anna hech kimga javob bermaydi, xabarlarni faqat sizga yetkazadi."
    return text


def reminder_text(hours: float) -> str:
    h = int(hours)
    span = f"{h} soatdan beri" if h >= 1 else "ancha vaqtdan beri"
    return (f"⚪️ <b>Avtojavob {span} o'chiq</b>\n"
            "Anna hozir hech kimga javob bermayapti. Bilib o'chirgan bo'lsangiz — bu xabarga e'tibor bermang.")


def setup(notify) -> None:
    """notify(text, slot=, offer_auto=, silent=) — storage.set_mode har o'zgarishida chaqiriladi."""
    async def on_change(slot, old, new):
        global _last_reminder
        if new == "off":
            _last_reminder = time.time()   # birinchi eslatma — o'chganidan MODE_OFF_REMIND_HOURS keyin
        try:
            await notify(change_text(slot, old, new, _now_local()), slot=slot, offer_auto=new == "off")
        except Exception as e:
            log.warning("Rejim xabari yuborilmadi (%s: %s)", type(e).__name__, e)
    storage.on_mode_change(on_change)


async def check(notify, now: float | None = None) -> bool:
    """Avtojavob uzoq o'chiq tursa — eslatma yuboradi. Yuborgan bo'lsa True."""
    global _last_reminder
    every = config.MODE_OFF_REMIND_HOURS * 3600
    if every <= 0 or await storage.get_mode() != "off":
        return False
    now = now or time.time()
    since = await storage.get_mode_since() or now
    if now - since < every or now - _last_reminder < every:
        return False
    _last_reminder = now
    await notify(reminder_text((now - since) / 3600), slot=1, offer_auto=True, silent=_is_night(_now_local()))
    log.info("Eslatma: avtojavob %.1f soatdan beri o'chiq", (now - since) / 3600)
    return True


async def run(notify) -> None:
    if await storage.get_mode() == "off" and not await storage.get_mode_since():
        await storage.set_mode_since(time.time())   # eski o'rnatma: qachon o'chgani noma'lum — hozirdan sanaymiz
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        try:
            await check(notify)
        except Exception as e:
            log.warning("Rejim nazorati xatosi (%s: %s)", type(e).__name__, e)
