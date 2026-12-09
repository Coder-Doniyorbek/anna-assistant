"""🌅 Ertalabki brifing: har kuni BRIEFING_TIME da nazorat botiga qisqa kun rejasi.

Ichida: bugungi ob-havo (Open-Meteo), Google Calendar'dagi bugungi tadbirlar, bugungi eslatma/budilniklar,
kecha kim yozgani va kun iqtibosi. BRIEFING_VOICE=true bo'lsa — Anna ovozida ham (VoiceLab).
Matn AI'siz yig'iladi: limit sarflanmaydi va AI ishlamasa ham brifing keladi.
"""
import asyncio
import html
import json
import logging
import random
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import config
import storage

log = logging.getLogger("briefing")

WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]
MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr",
          "noyabr", "dekabr"]


@dataclass
class Forecast:
    tmin: int
    tmax: int
    icon: str
    desc: str
    rain: int | None   # yog'ingarchilik ehtimoli, %


def _tz() -> ZoneInfo:
    return ZoneInfo(config.TIMEZONE)


def _fetch_forecast_sync() -> Forecast:
    from bio_updater import OPEN_METEO_URL, round_temp, weather_icon

    query = urllib.parse.urlencode({
        "latitude": config.LATITUDE, "longitude": config.LONGITUDE,
        "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_probability_max",
        "timezone": config.TIMEZONE, "forecast_days": 1,
    })
    req = urllib.request.Request(f"{OPEN_METEO_URL}?{query}", headers={"User-Agent": "anna-assistant/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        d = json.load(resp)["daily"]
    icon, desc = weather_icon(int(d["weather_code"][0]))
    rain = d.get("precipitation_probability_max", [None])[0]
    return Forecast(round_temp(float(d["temperature_2m_min"][0])), round_temp(float(d["temperature_2m_max"][0])),
                    icon, desc, int(rain) if rain is not None else None)


async def _forecast() -> Forecast | None:
    try:
        return await asyncio.to_thread(_fetch_forecast_sync)
    except Exception as e:
        log.warning("Ob-havo prognozi olinmadi (%s)", type(e).__name__)
        return None


def _hm(ts: float | datetime) -> str:
    when = ts if isinstance(ts, datetime) else datetime.fromtimestamp(ts, _tz())
    return f"{when:%H:%M}"


def build(day: datetime, name: str, forecast: Forecast | None, events: list | None, reminders: list[dict],
          stats: dict, quote: str | None) -> tuple[str, str]:
    """(HTML matn, ovoz uchun oddiy matn). Sof funksiya — test qilish oson."""
    lines = [f"🌅 <b>Xayrli tong, {html.escape(name)}!</b>",
             f"Bugun {day.day}-{MONTHS[day.month - 1]}, {WEEKDAYS[day.weekday()]}.", ""]
    spoken = [f"Xayrli tong, {name}! Bugun {WEEKDAYS[day.weekday()]}."]

    if forecast:
        rain = f", yog'ingarchilik ehtimoli {forecast.rain}%" if forecast.rain and forecast.rain >= 30 else ""
        lines.append(f"{forecast.icon} <b>Ob-havo:</b> {forecast.tmin}°…{forecast.tmax}°, {forecast.desc}{rain}")
        snow = "qor" in forecast.desc.lower()
        advice = ""
        if snow:
            advice = ", issiq kiyining, yo'llar sirpanchiq bo'lishi mumkin"
            lines.append("🧤 Qor yog'adi — issiq kiyining, yo'lda ehtiyot bo'ling!")
        elif forecast.rain and forecast.rain >= 50:
            advice = ", soyabon olib oling"
            lines.append("☂️ Soyabon olib oling!")
        spoken.append(f"Havo {forecast.tmin} dan {forecast.tmax} darajagacha, {forecast.desc}{advice}.")
        if forecast.tmax <= 0:
            lines.append("🧣 Sovuq — issiq kiyining!")

    if events is not None:
        if events:
            lines += ["", f"📅 <b>Bugungi rejalar ({len(events)}):</b>"]
            for e in events[:8]:
                when = "kun bo'yi" if e.start is None else f"{_hm(e.start)}–{_hm(e.end)}"
                lines.append(f"• {when} — {html.escape(e.title)}")
            timed = [e for e in events if e.start is not None]
            if timed:
                spoken.append(f"Bugun {len(events)} ta rejangiz bor, birinchisi soat {_hm(timed[0].start)} da: "
                              f"{timed[0].title}.")
            else:
                spoken.append(f"Bugun {len(events)} ta rejangiz bor.")
        else:
            lines += ["", "📅 Kalendarda bugun reja yo'q — bo'sh kun 😌"]
            spoken.append("Kalendarda bugun reja yo'q.")

    if reminders:
        lines += ["", f"🔔 <b>Bugungi eslatmalar ({len(reminders)}):</b>"]
        for a in reminders[:8]:
            mark = "⏰" if a.get("kind") == "alarm" else "•"
            lines.append(f"{mark} {_hm(a['at'])} — {html.escape(a.get('text') or 'eslatma')}")
        spoken.append(f"{len(reminders)} ta eslatmangiz bor, birinchisi soat {_hm(reminders[0]['at'])} da.")

    people = len(stats.get("chats") or [])
    if people:
        extra = []
        if stats.get("urgent"):
            extra.append(f"🔴 muhim: {stats['urgent']}")
        if stats.get("calls"):
            extra.append(f"📞 sizni so'rashgan: {stats['calls']}")
        lines += ["", f"💬 <b>Kecha:</b> {people} kishi yozdi ({stats.get('messages', 0)} ta xabar)"
                  + (" — " + ", ".join(extra) if extra else "")]
        spoken.append(f"Kecha {people} kishi yozdi.")

    if quote:
        lines += ["", f"✨ <i>{html.escape(quote)}</i>"]
    lines += ["", "Kuningiz barakali o'tsin! 💪"]
    spoken.append("Kuningiz barakali o'tsin!")
    return "\n".join(lines), " ".join(spoken)


def _quote() -> str | None:
    try:
        from bio_updater import load_quotes
        quotes = load_quotes()
        return random.choice(quotes) if quotes else None
    except Exception:
        return None


async def make(uid: int | None) -> tuple[str, str]:
    import assistant
    import calendar_ics

    now = datetime.now(_tz())
    today: date = now.date()
    forecast, events = await asyncio.gather(_forecast(), calendar_ics.events_on(today))
    reminders = []
    if uid:
        try:
            reminders = [a for a in await assistant.mine(uid)
                         if datetime.fromtimestamp(a["at"], _tz()).date() == today]
        except Exception as e:
            log.warning("Eslatmalar o'qilmadi (%s)", type(e).__name__)
    try:
        stats = await storage.get_stats((today - timedelta(days=1)).isoformat())
    except Exception:
        stats = {}
    return build(now, config.OWNER_CALL_NAME, forecast, events, reminders, stats, _quote())


async def send(send_html, send_voice, uid: int | None) -> None:
    text, spoken = await make(uid)
    await send_html(text)
    if config.BRIEFING_VOICE and send_voice is not None:
        try:
            import ai
            await send_voice(await ai.speak(spoken))
        except Exception as e:
            log.warning("Brifing ovozi yuborilmadi (%s)", type(e).__name__)


async def run(send_html, send_voice, owner_id) -> None:
    """Fon sikli. owner_id() — egasining Telegram id'si (bot ishga tushgach ma'lum bo'ladi)."""
    import schedule

    await schedule.daily("Ertalabki brifing", config.BRIEFING_TIME, "last_briefing",
                         lambda: send(send_html, send_voice, owner_id()),
                         enabled=lambda: config.BRIEFING_ENABLED)
