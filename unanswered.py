"""🔁 Javobsiz qolganlar: kechqurun egasiga — bugun kimga javob bermagani ro'yxati.

Ikki guruh:
- siz ham, Anna ham javob bermagan (oxirgi xabar suhbatdoshniki);
- faqat Anna javob bergan, siz o'zingiz hali yozmagansiz.
Faqat shaxsiy chatlar (botlar, Telegram xizmati va o'zingiz bilan chat hisobga olinmaydi).
"""
import html
import logging
import time
from dataclasses import dataclass

import ai
import config
import storage

log = logging.getLogger("unanswered")

DIALOG_LIMIT = 200
WINDOW = 24 * 3600
SHOW = 15


@dataclass
class Item:
    chat_id: int
    name: str
    username: str | None
    text: str
    ts: float
    anna: bool   # True — faqat Anna javob bergan


def _ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 60:
        return f"{m} daqiqa oldin"
    h = m // 60
    return f"{h} soat oldin"


def anna_only(history: list[dict]) -> str | None:
    """Oxirgi xabaridan keyin faqat Anna javob bergan bo'lsa — suhbatdoshning o'sha xabari, aks holda None."""
    last_user = max((i for i, h in enumerate(history) if h["role"] == "user"), default=None)
    if last_user is None:
        return None
    after = history[last_user + 1:]
    if not after or any(ai._is_owner_msg(h) for h in after):
        return None
    return history[last_user]["content"]


async def collect(client, now: float | None = None) -> list[Item]:
    now = now or time.time()
    me = await client.get_me()
    out: list[Item] = []
    async for d in client.iter_dialogs(limit=DIALOG_LIMIT):
        msg = d.message
        if msg is None or msg.date is None:
            continue
        ts = msg.date.timestamp()
        if now - ts > WINDOW:
            if not d.pinned:
                break   # dialoglar vaqt bo'yicha tartiblangan — qolganlari eskiroq
            continue
        ent = d.entity
        if not d.is_user or getattr(ent, "bot", False) or getattr(ent, "deleted", False) \
                or ent.id in (me.id, 777000) or getattr(ent, "support", False):
            continue
        name = " ".join(p for p in (ent.first_name, ent.last_name) if p) or "Nomaʼlum"
        if not msg.out:
            if now - ts >= config.UNANSWERED_MIN_MINUTES * 60:
                out.append(Item(ent.id, name, ent.username, msg.message or "[media]", ts, False))
            continue
        text = anna_only(await storage.get_history(ent.id, limit=10))
        if text is not None:
            out.append(Item(ent.id, name, ent.username, text, ts, True))
    out.sort(key=lambda i: i.ts)
    return out


def _line(item: Item, now: float) -> str:
    who = html.escape(item.name)
    if item.username:
        who = f'<a href="https://t.me/{html.escape(item.username)}">{who}</a>'
    text = " ".join(item.text.split())
    text = text[:90] + ("…" if len(text) > 90 else "")
    return f"• <b>{who}</b> · {_ago(now - item.ts)}\n   <i>{html.escape(text)}</i>"


def build(items: list[Item], now: float | None = None) -> str:
    now = now or time.time()
    if not items:
        return "✅ <b>Javobsiz qolgan hech kim yo'q</b> — bugun hammaga javob berilgan 👏"
    none = [i for i in items if not i.anna]
    anna = [i for i in items if i.anna]
    parts = [f"🔁 <b>Javobsiz qolganlar</b> — {len(items)} kishi"]
    if none:
        parts.append(f"\n<b>Hech kim javob bermagan ({len(none)}):</b>")
        parts += [_line(i, now) for i in none[:SHOW]]
    if anna:
        parts.append(f"\n<b>Faqat {html.escape(config.ASSISTANT_NAME)} javob bergan ({len(anna)}):</b>")
        parts += [_line(i, now) for i in anna[:SHOW]]
    hidden = max(0, len(none) - SHOW) + max(0, len(anna) - SHOW)
    if hidden:
        parts.append(f"\n…va yana {hidden} kishi")
    return "\n".join(parts)


async def run(send_html, get_client) -> None:
    import schedule

    async def job():
        client = get_client()
        if client is None:
            return
        items = await collect(client)
        if items:   # hammaga javob berilgan bo'lsa — bezovta qilmaymiz
            await send_html(build(items))

    await schedule.daily("Javobsiz qolganlar", config.UNANSWERED_TIME, "last_unanswered", job,
                         enabled=lambda: config.UNANSWERED_ENABLED)
