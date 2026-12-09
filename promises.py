"""🤝 Va'dalarni eslatish: egasi shaxsiy chatda "ertaga yuboraman", "kechqurun qo'ng'iroq qilaman" kabi
yozsa — AI buni va'da deb tanisa, eslatma qo'yiladi va botga xabar beriladi.

Arzon ishlaydi: avval oddiy so'z tekshiruvi (AI'siz), faqat va'daga o'xshagan xabarlar AI'ga boradi.
"""
import asyncio
import html
import logging
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import config

log = logging.getLogger("promises")

# Kelasi zamon, 1-shaxs: "yuboraman", "qilaman", "beraman", "aytaman", "yozib qo'yaman"; ruscha "сделаю/скину"
_FUTURE_UZ = re.compile(r"\b\w{2,}(?:aman|ayman|yman)\b", re.IGNORECASE)
_FUTURE_RU = re.compile(r"\b(?:сделаю|отправлю|скину|пришлю|позвоню|напишу|приду|верну|переведу|"
                        r"отвечу|посмотрю|проверю|займусь)\b", re.IGNORECASE)
_FUTURE_EN = re.compile(r"\b(?:i'?ll|i will|will send|tomorrow)\b", re.IGNORECASE)
# Va'da emas: "bilmayman", "xohlayman", "tushunaman" kabi hozirgi holat/his-tuyg'u fe'llari
_NOT_PROMISE = re.compile(r"\b(?:bilmayman|bilaman|xohlayman|istayman|tushunaman|tushunmayman|o'ylayman|"
                          r"qo'rqaman|yoqtiraman|sevaman|ishonaman|kutaman|uxlayman|charchayman|"
                          r"rahmat|raxmat)\b", re.IGNORECASE)

PROMPT = """Sen {owner}ning shaxsiy yordamchisisan. U hozirgina Telegram'da "{them}" ga xabar yozdi.
Vazifang: bu xabarda {owner} KELAJAKDA BIROR ISHNI QILISHGA VA'DA BERGANMI — aniqlash
(masalan: "ertaga yuboraman", "kechqurun qo'ng'iroq qilaman", "soat 5 da kelaman", "pulni juma kuni qaytaraman",
"скину вечером", "I'll send it tomorrow").

Va'da EMAS: hozir qilinayotgan ish ("hozir yuboryapman"), savol, his-tuyg'u ("xohlayman", "bilmayman"),
umumiy gap ("qilaman-da"), allaqachon bajarilgan ish, hazil.

Bugun: {now} ({weekday}). Vaqt zonasi: Toshkent.

Eslatma vaqtini ("remind_at") tanla:
- Aniq vaqt aytilgan bo'lsa ("soat 17:00 da", "kechqurun 8 da") — o'sha vaqtdan 15 daqiqa oldin.
- Faqat kun aytilgan bo'lsa ("ertaga", "juma kuni") — o'sha kuni soat 10:00.
- "kechqurun" — o'sha kuni 19:00; "ertalab" — 09:00; "tushdan keyin" — 14:00.
- "keyinroq", "birozdan keyin" yoki vaqt aytilmagan bo'lsa — hozirdan 2 soat keyin
  (agar bu 23:00 dan keyinga to'g'ri kelsa — ertasi kuni 09:00).
- remind_at hech qachon hozirgi vaqtdan oldin bo'lmasin.

Faqat JSON qaytar:
{{"promise": true yoki false,
  "what": "nima va'da qilingani, qisqa, o'zbekcha buyruq shaklida (masalan: 'Faylni yuborish')",
  "remind_at": "YYYY-MM-DD HH:MM" yoki null}}"""

WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]
DEDUP_SECONDS = 15 * 60
_recent: dict[int, float] = {}     # chat_id -> oxirgi va'da eslatmasi qo'yilgan vaqt


def looks_like_promise(text: str) -> bool:
    """AI'ga yuborishga arziydimi (tez, AI'siz tekshiruv)."""
    t = (text or "").strip()
    if not 4 <= len(t) <= 600 or t.startswith("/") or t.endswith("?"):
        return False
    if _FUTURE_RU.search(t) or _FUTURE_EN.search(t):
        return True
    cleaned = _NOT_PROMISE.sub(" ", t)
    return bool(_FUTURE_UZ.search(cleaned))


def parse_when(value, now: datetime) -> datetime | None:
    """AI bergan "YYYY-MM-DD HH:MM" -> datetime (o'tgan vaqt bo'lsa — None)."""
    if not value:
        return None
    try:
        when = datetime.strptime(str(value).strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=now.tzinfo)
    except ValueError:
        return None
    if when <= now:
        return None
    if when - now > timedelta(days=60):   # juda uzoq — xato bo'lishi mumkin
        return None
    return when


async def detect(text: str, them: str, now: datetime) -> tuple[dict | None, int]:
    """({"what", "when"} yoki None, tokenlar). AI xatosida istisno chiqaradi."""
    import ai

    system = PROMPT.format(owner=config.OWNER_NAME, them=them or "suhbatdosh",
                           now=f"{now:%Y-%m-%d %H:%M}", weekday=WEEKDAYS[now.weekday()])
    data, tokens = await ai.chat_json(system, text[:600], max_tokens=150)
    if data.get("promise") is not True:
        return None, tokens
    what = " ".join(str(data.get("what") or "").split())[:120]
    when = parse_when(data.get("remind_at"), now)
    if not what:
        return None, tokens
    if when is None:   # vaqt tushunilmadi — 2 soatdan keyin
        when = now + timedelta(hours=2)
    return {"what": what, "when": when}, tokens


async def check(chat_id: int, them: str, text: str, owner_id: int, notify) -> dict | None:
    """Egasining chiquvchi xabarini tekshiradi; va'da bo'lsa — eslatma qo'yadi va notify(html, item_id) chaqiradi.
    Hech qachon istisno chiqarmaydi."""
    if not config.PROMISES_ENABLED or not owner_id or not looks_like_promise(text):
        return None
    if time.time() - _recent.get(chat_id, 0) < DEDUP_SECONDS:
        return None   # shu chatda yaqinda eslatma qo'yildi — bitta va'da bir necha xabarda yozilgan bo'lishi mumkin
    import assistant
    import usage

    try:
        ok, _ = await usage.owner_ok()
        if not ok:
            return None
        now = datetime.now(ZoneInfo(config.TIMEZONE))
        found, tokens = await detect(text, them, now)
        await usage.record_owner("promise", tokens)
        if not found:
            return None
        _recent[chat_id] = time.time()
        item = await assistant.add(owner_id, "reminder", found["when"], f"🤝 {them}: {found['what']}")
        log.info("Va'da eslatmasi qo'yildi (%s): %s", chat_id, assistant._fmt(item["at"]))
        await notify(f"🤝 <b>Va'da eslatmasi qo'yildi</b>\n"
                     f"<b>{html.escape(them)}</b>ga: {html.escape(found['what'])}\n"
                     f"⏰ {assistant._fmt(item['at'])} da eslataman.", item["id"])
        return item
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("Va'da tekshirilmadi (%s)", type(e).__name__)
        return None
