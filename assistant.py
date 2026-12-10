"""🧠 Shaxsiy yordamchi: botga oddiy tilda yozilgan (yoki aytilgan) topshiriqni Claude bajaradi.

Claude chatidagidek: savolga javob (kerak bo'lsa internetdan qidiradi), matn yozish, tarjima, hisob, reja,
rasmni tushunish — va qo'shimcha amallar:
  ⏰ budilnik  — belgilangan vaqtda «✅ Uyg'ondim» bosilmaguncha har daqiqada jiringlaydi
                 (2-akkaunt ulangan bo'lsa — asosiy akkauntga haqiqiy Telegram qo'ng'iroq ham qiladi)
  🔔 eslatma   — belgilangan vaqtda bir marta xabar
  🎨 rasm      — pollinations.ai orqali chizadi
Budilnik va eslatmalar bazada saqlanadi — dastur qayta ishga tushsa ham yo'qolmaydi.
"""
import asyncio
import logging
import random
import re
import secrets
import time
import urllib.parse
from collections import deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import ai
import config
import storage

log = logging.getLogger("assistant")
_TZ = ZoneInfo(config.TIMEZONE)
WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]
TICK_SECONDS = 10
HISTORY_TURNS = 6

_items: list[dict] | None = None   # budilnik/eslatmalar (bazadan bir marta yuklanadi)
_lock = asyncio.Lock()
_history: dict[int, deque] = {}    # egasi -> oxirgi suhbat (qisqa), "yana bittasini chiz" kabilar uchun
_last_ring_msg: dict[str, object] = {}  # budilnik id -> oxirgi jiringlash xabari (yangisi kelganda o'chadi)


def now() -> datetime:
    return datetime.now(_TZ)


# Aniq topshiriq belgilari: kirim-chiqim (buxgalter) tahlilidan OLDIN yordamchiga beriladi
_TASK_RE = re.compile(
    r"uy[gģ][`'ʻ’‘]?o?t|budilnik|turg[`'ʻ’‘]?az|eslat|rasm|surat|chiz(?:ib|ing|gin|sang|a\b)|logo|tasvir|"
    r"разбуди|будильник|напомни|нарисуй|картин|wake\s+me|remind|alarm|draw|image|picture|"
    r"\w+(?:ga|ka|qa)\s+(?:yoz|ayt|yubor|xabar|jo[`'ʻ’‘]?nat)|\b(?:yoz|ayt)(?:ib\s+qo[`'ʻ’‘]?y|gin)\b|"
    r"напиши|скажи|передай|отправь|\b(?:tell|text|message)\s+\w+|"
    r"\breja(?:m|lar)|jadval|uchrashuv|расписан|планы|agenda|schedule|"
    r"\?\s*$|^(?:nima|qanday|qachon|qayer|nega|kim|qancha|necha|qaysi|что|как|почему|кто|what|how|why|who)\b",
    re.IGNORECASE)


def looks_like_task(text: str) -> bool:
    return bool(_TASK_RE.search((text or "").strip()))


# ---------- Claude: topshiriqni tushunish va bajarish ----------
PROMPT = """Sen {assistant}san — {owner}ning shaxsiy yordamchisi. U senga Telegram bot orqali yozadi yoki
ovozli xabar yuboradi (ovoz matnga o'girilgan). Sen Claude chatidagidek aqlli va foydali ishlaysan.
Hozir: {now:%Y-%m-%d %H:%M}, {weekday} ({tz} vaqti).

Amallar ("action"):
- "answer" — savolga javob, matn/xat/post yozish, tarjima, hisob-kitob, maslahat, reja, kod, rasmni tahlil
  qilish va boshqa hamma narsa. O'zing to'liq bajar, natija "text" da.{web}
- "alarm" — budilnik: "uyg'ot", "budilnik qo'y", "turg'az", "разбуди", "wake me up". Belgilangan vaqtda
  egasi "✅ Uyg'ondim" bosmaguncha har daqiqada jiringlaydi.
- "reminder" — bir martalik eslatma: "soat 3 da Aliga qo'ng'iroq qilishni eslat", "10 daqiqadan keyin eslat".
- "image" — rasm chizish/yaratish/generatsiya: "rasm chizib ber", "logotip yasa", "нарисуй".
- "list" — budilnik va eslatmalar ro'yxati.
- "cancel" — budilnik/eslatmani bekor qilish.
- "send" — egasining Telegram akkauntidan kimgadir xabar yuborish: "Alisherga yoz: 10 daqiqa kechikaman",
  "onamga ayt, kechqurun boraman", "напиши Саше что опоздаю". "to" — kimga (ism, familiya yoki @username,
  qanday aytilgan bo'lsa), "text" — yuboriladigan TAYYOR xabar: egasi nomidan, birinchi shaxsda, o'sha odamga
  murojaat qilib, tabiiy ohangda ("Alisherga ayt kechikaman" -> "Alisher, 10 daqiqa kechikaman"). Yuborishdan
  oldin egasi tasdiqlaydi.
- "agenda" — kun rejasi: "bugun nima rejam bor", "ertaga qanaqa uchrashuvlar bor", "jadvalim". "day": "YYYY-MM-DD".

JSON maydonlari:
{{"action": "answer|alarm|reminder|image|list|cancel|send|agenda",
  "to": "",                          (send: kimga)
  "day": "",                         (agenda: qaysi kun, YYYY-MM-DD)
  "text": "answer: to'liq javob; alarm/reminder: nima uchun (qisqa, masalan 'Ishga turish'); image: rasm ostiga qisqa izoh",
  "at": "YYYY-MM-DD HH:MM",          (alarm/reminder: {tz} vaqti, albatta KELAJAKDA)
  "repeat": "once|daily",            ("har kuni" deyilsa daily)
  "image_prompt": "",                (image: INGLIZ tilida batafsil prompt — uslub, kompozitsiya, yorug'lik, ranglar)
  "cancel": ""}}                     (cancel: "all" yoki ro'yxatdagi raqam, masalan "2")

Qoidalar:
- Vaqt: "7 da" deyilsa va hozir 7:00 dan o'tgan bo'lsa — ertaga 07:00. "ertalab 6" — 06:00, "kechqurun 9" — 21:00.
  "30 daqiqadan keyin" — hozirgi vaqtga qo'sh. Vaqt umuman aytilmagan bo'lsa — "answer" bilan so'ra.
- Egasi qaysi tilda yozsa, o'sha tilda javob ber. Formatlashsiz oddiy matn yoz (markdown **, #, jadval yo'q);
  ro'yxat uchun "•" yoki raqam ishlat.
- Video yaratish, qo'ng'iroq qilish kabi QILA OLMAYDIGAN ishni qilgandek ko'rsatma —
  rostini ayt va qo'lingdan keladigan yaqin yechimni taklif qil (masalan, video uchun ssenariy yoki rasm).
- Budilnik QANDAY uyg'otadi (so'rashsa aniq tushuntir): vaqti kelganda bot Telegramda "⏰ UYG'ONING!" xabarini
  yuboradi va "✅ Uyg'ondim" bosilmaguncha HAR DAQIQADA yangi xabar yuboradi — har biri telefonda bildirishnoma
  ovozi bilan jiringlaydi ({max_min} daqiqagacha; "😴 5 daqiqa" — keyinga surish). 2-akkaunt (/tglogin2) ulangan
  bo'lsa, har 2 daqiqada telefoningizga haqiqiy Telegram QO'NG'IROG'I ham keladi (bot o'zi qo'ng'iroq qila olmaydi —
  Telegram botlarga ruxsat bermaydi). Ishonchli uyg'onish uchun: telefonda shu bot bildirishnomalari yoqilgan va
  ovozi baland bo'lsin, telefon ovozsiz/"Bezovta qilmang" rejimida bo'lmasin (yoki Telegram istisnoga qo'shilsin),
  internet yoqiq bo'lsin. Muhim ish bo'lsa — telefonning oddiy budilnigini ham zaxira sifatida qo'yishni maslahat ber.
- Botning boshqa bo'limlari ham bor: chatlardan qidirish («Ali yuborgan manzilni top»), kirim-chiqim hisobi
  («nonga 25 ming ishlatdim»), YouTube/Instagram/TikTok havolasidan yuklash. So'rashsa shuni ayt."""

WEB_NOTE = ("\n  Yangi ma'lumot kerak bo'lsa (yangiliklar, kurs, ob-havo, narx, sport, sana) — WebSearch bilan "
            "internetdan qidir, keyin javob ber va oxirida 1-2 manba havolasini yoz.")


def _system() -> str:
    t = now()
    return PROMPT.format(assistant=config.ASSISTANT_NAME, owner=config.OWNER_NAME, now=t,
                         weekday=WEEKDAYS[t.weekday()], tz=config.TIMEZONE, max_min=config.ALARM_MAX_MINUTES,
                         web=WEB_NOTE if config.ASSISTANT_WEB and ai.is_claude() else "")


def _prompt(uid: int, text: str, has_image: bool) -> str:
    hist = _history.get(uid)
    lines = []
    if hist:
        lines.append("Oldingi suhbat (eskidan yangiga):")
        lines.extend(f"{who}: {msg}" for who, msg in hist)
        lines.append("")
    if has_image:
        lines.append("Egasi rasm yubordi (rasm ilova qilingan).")
    lines.append(f"Yangi topshiriq: {text or '(matnsiz — rasmga qarab nima qilish kerakligini tushun)'}")
    return "\n".join(lines)


def _remember(uid: int, who: str, text: str) -> None:
    _history.setdefault(uid, deque(maxlen=HISTORY_TURNS * 2)).append((who, " ".join(text.split())[:600]))


def parse_at(value: str, ref: datetime | None = None) -> datetime | None:
    """'YYYY-MM-DD HH:MM' (yoki 'HH:MM') -> kelajakdagi vaqt. O'tib ketgan bo'lsa (24 soat ichida) — ertaga."""
    ref = ref or now()
    value = (value or "").strip().replace("T", " ")
    try:
        if len(value) <= 5:
            hh, mm = value.split(":")
            when = ref.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        else:
            when = datetime.strptime(value[:16], "%Y-%m-%d %H:%M").replace(tzinfo=_TZ)
    except (ValueError, TypeError):
        return None
    if when <= ref - timedelta(seconds=30):
        if ref - when > timedelta(hours=24):
            return None
        when += timedelta(days=1)
    return when


async def handle(uid: int, text: str, image: tuple[bytes, str] | None = None) -> dict:
    """Topshiriqni bajaradi. Natija: {"text": str, "image": bytes|None, "alarm": dict|None, "tokens": int}."""
    data, tokens = await ai.chat_json(_system(), _prompt(uid, text, bool(image)), max_tokens=1500,
                                      image=image, web=config.ASSISTANT_WEB)
    action = str(data.get("action") or "answer").lower()
    reply = str(data.get("text") or "").strip()
    _remember(uid, "Egasi", text or "[rasm]")
    out = {"text": reply, "image": None, "alarm": None, "tokens": tokens, "action": action}

    if action in ("alarm", "reminder"):
        when = parse_at(str(data.get("at") or ""))
        if when is None:
            out["text"] = "🤔 Vaqtni tushunmadim. Masalan: «ertaga soat 7:00 da uyg'ot» yoki «20 daqiqadan keyin eslat»."
        else:
            item = await add(uid, action, when, reply, "daily" if data.get("repeat") == "daily" else "once")
            out["alarm"] = item
            out["text"] = describe_new(item)
    elif action == "image":
        prompt = str(data.get("image_prompt") or text).strip()
        try:
            out["image"] = await draw(prompt)
            out["text"] = reply or "🎨 Tayyor"
        except Exception as e:
            log.warning("Rasm chizilmadi (%s: %s)", type(e).__name__, e)
            out["text"] = ("❌ Rasm servisi hozir javob bermadi. Birozdan keyin qayta urinib ko'ring."
                           + ("" if config.POLLINATIONS_KEY else
                              "\nℹ️ Barqaror ishlashi uchun enter.pollinations.ai dan bepul kalit olib, "
                              ".env ga POLLINATIONS_KEY=... qo'shing."))
    elif action == "list":
        out["text"] = await list_text(uid)
    elif action == "cancel":
        out["text"] = await cancel(uid, str(data.get("cancel") or ""))
    elif action == "send":
        to = " ".join(str(data.get("to") or "").split())[:80]
        if not to or not reply:
            out["text"] = "🤔 Kimga va nima yozishni tushunmadim. Masalan: «Alisherga yoz: 10 daqiqa kechikaman»."
            out["action"] = "answer"
        else:
            out["send"] = {"to": to, "text": reply[:2000]}
            out["text"] = f"📤 {to}: {reply}"
    elif action == "agenda":
        out["text"] = await agenda_text(uid, str(data.get("day") or ""))
    elif not reply:
        raise ValueError(f"AI bo'sh javob qaytardi: {data!r}")
    _remember(uid, config.ASSISTANT_NAME, out["text"])
    return out


# ---------- 🎨 rasm ----------
async def draw(prompt: str) -> bytes:
    """pollinations.ai orqali rasm (JPEG/PNG baytlari). Kalit bo'lsa — yangi API, bo'lmasa — kalitsiz eski API."""
    import httpx

    q = urllib.parse.quote(prompt[:900], safe="")
    seed = random.randint(1, 10**9)
    attempts = []
    if config.POLLINATIONS_KEY:
        attempts.append((f"https://gen.pollinations.ai/image/{q}?model=flux&width=1024&height=1024&nologo=true"
                         f"&seed={seed}", {"Authorization": f"Bearer {config.POLLINATIONS_KEY}"}))
    attempts.append((f"https://image.pollinations.ai/prompt/{q}?width=1024&height=1024&nologo=true&seed={seed}", {}))
    last = "?"
    async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
        for url, headers in attempts:
            try:
                r = await client.get(url, headers=headers)
            except httpx.HTTPError as e:
                last = type(e).__name__
                continue
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") and r.content:
                return r.content
            last = f"HTTP {r.status_code}"
    raise RuntimeError(f"rasm servisi: {last}")


# ---------- ⏰ budilnik va eslatmalar ----------
async def _load() -> list[dict]:
    global _items
    if _items is None:
        try:
            _items = await storage.get_alarms()
        except Exception as e:
            log.warning("Budilniklar o'qilmadi (%s)", type(e).__name__)
            _items = []
    return _items


async def _save() -> None:
    try:
        await storage.save_alarms(list(_items or []))
    except Exception as e:
        log.warning("Budilniklar saqlanmadi (%s)", type(e).__name__)


def _fmt(ts: float) -> str:
    when = datetime.fromtimestamp(ts, _TZ)
    today = now().date()
    day = ("bugun" if when.date() == today else "ertaga" if when.date() == today + timedelta(days=1)
           else f"{when:%d.%m}")
    return f"{day} {when:%H:%M}"


def describe_new(item: dict) -> str:
    rep = " (har kuni)" if item["repeat"] == "daily" else ""
    note = f" — {item['text']}" if item.get("text") else ""
    if item["kind"] == "alarm":
        return (f"⏰ Budilnik qo'yildi: {_fmt(item['at'])}{rep}{note}\n"
                f"«✅ Uyg'ondim» tugmasini bosmaguningizcha har daqiqada shu botdan ovozli bildirishnoma "
                f"bilan xabar yuboraman" + (" va telefoningizga Telegram qo'ng'irog'i qilaman (2-akkauntdan)"
                                            if config.ALARM_CALL else "") + ".\n"
                f"Telefon ovozsiz rejimda bo'lmasin va bu bot bildirishnomalari yoqilgan bo'lsin.")
    return f"🔔 Eslatma qo'yildi: {_fmt(item['at'])}{rep}{note}"


async def add(uid: int, kind: str, when: datetime, text: str, repeat: str = "once") -> dict:
    item = {"id": secrets.token_hex(4), "uid": uid, "kind": kind, "at": when.timestamp(), "text": text[:300],
            "repeat": repeat, "ringing_since": None, "last_ring": 0.0, "last_call": 0.0}
    async with _lock:
        items = await _load()
        items.append(item)
        await _save()
    return item


async def mine(uid: int) -> list[dict]:
    async with _lock:
        return sorted((a for a in await _load() if a["uid"] == uid), key=lambda a: a["at"])


async def list_text(uid: int) -> str:
    items = await mine(uid)
    if not items:
        return "⏰ Budilnik va eslatmalar yo'q. Masalan: «ertaga 7:00 da uyg'ot», «soat 15 da Aliga qo'ng'iroqni eslat»."
    lines = ["⏰ Budilnik va eslatmalar:"]
    for i, a in enumerate(items, 1):
        icon = "⏰" if a["kind"] == "alarm" else "🔔"
        rep = " (har kuni)" if a["repeat"] == "daily" else ""
        lines.append(f"{i}. {icon} {_fmt(a['at'])}{rep}" + (f" — {a['text']}" if a.get("text") else ""))
    return "\n".join(lines)


async def agenda_text(uid: int, day: str) -> str:
    """📅 Kun rejasi: kalendardagi tadbirlar + shu kungi budilnik va eslatmalar (daily ham)."""
    import calendar_ics
    import meetings

    t = now()
    try:
        d = datetime.strptime(day.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        d = t.date()
    label = meetings.day_label(d, t.date())
    rows: list[tuple[str, str]] = []
    events = await calendar_ics.events_on(d)
    for ev in events or []:
        rows.append((f"{ev.start:%H:%M}–{ev.end:%H:%M}" if ev.start else "kun bo'yi", f"📅 {ev.title}"))
    for a in await mine(uid):
        at = datetime.fromtimestamp(a["at"], _TZ)
        if at.date() == d or (a.get("repeat") == "daily" and at.date() <= d):
            icon = "⏰" if a["kind"] == "alarm" else "🔔"
            rows.append((f"{at:%H:%M}", f"{icon} {a.get('text') or ('Uyg‘onish' if a['kind'] == 'alarm' else 'Eslatma')}"))
    rows.sort(key=lambda r: (r[0] != "kun bo'yi", r[0]))
    head = f"🗓 {label[0].upper()}{label[1:]}"
    if not rows:
        note = "" if events is not None else "\n(Kalendar ulanmagan — faqat eslatmalar ko'rildi)"
        return f"{head}: rejada hech narsa yo'q — bo'sh kun ✨{note}"
    return head + ":\n" + "\n".join(f"• {when} — {what}" for when, what in rows)


async def cancel(uid: int, which: str) -> str:
    items = await mine(uid)
    which = which.strip().lower()
    if not items:
        return "Bekor qiladigan budilnik yoki eslatma yo'q."
    if which in ("all", "hammasi", "barchasi", "*"):
        targets = items
    elif which.isdigit() and 1 <= int(which) <= len(items):
        targets = [items[int(which) - 1]]
    elif len(items) == 1:
        targets = items
    else:
        return await list_text(uid) + "\n\nQaysi birini bekor qilay? Raqamini ayting (masalan «2-ni o'chir»)."
    ids = {a["id"] for a in targets}
    async with _lock:
        _items[:] = [a for a in _items if a["id"] not in ids]
        await _save()
    return f"🗑 Bekor qilindi: {len(ids)} ta."


async def remove(item_id: str) -> bool:
    """Budilnik/eslatmani id bo'yicha o'chiradi (masalan, va'da eslatmasidagi «Kerak emas» tugmasi)."""
    async with _lock:
        items = await _load()
        before = len(items)
        items[:] = [a for a in items if a["id"] != item_id]
        if len(items) == before:
            return False
        await _save()
    return True


def _finish(a: dict) -> bool:
    """Budilnik/eslatma tugadi: har kungisi ertangi kunga o'tadi (True), bir martalisi o'chadi (False)."""
    a["ringing_since"], a["last_ring"], a["last_call"] = None, 0.0, 0.0
    if a["repeat"] != "daily":
        return False
    while a["at"] <= time.time():
        a["at"] += 86400
    return True


async def ack(alarm_id: str) -> str:
    """«✅ Uyg'ondim» bosildi."""
    async with _lock:
        items = await _load()
        a = next((x for x in items if x["id"] == alarm_id), None)
        if a is None:
            return "Bu budilnik allaqachon to'xtagan."
        if not _finish(a):
            items.remove(a)
        await _save()
    return "☀️ Xayrli tong! Budilnik to'xtadi." + (f"\nKeyingisi: {_fmt(a['at'])}" if a["repeat"] == "daily" else "")


async def snooze(alarm_id: str, minutes: int = 5) -> str:
    async with _lock:
        a = next((x for x in await _load() if x["id"] == alarm_id), None)
        if a is None:
            return "Bu budilnik allaqachon to'xtagan."
        a["ringing_since"], a["last_ring"] = None, 0.0
        a["at"] = time.time() + minutes * 60
        await _save()
    return f"😴 {minutes} daqiqadan keyin yana uyg'otaman."


async def run(ring, call=None) -> None:
    """Fon sikli. ring(alarm, text, final) — botdan xabar yuboradi; call(alarm) — qo'ng'iroq (ixtiyoriy)."""
    await _load()
    while True:
        try:
            await _tick(ring, call)
        except Exception:
            log.exception("Budilnik siklida xato")
        await asyncio.sleep(TICK_SECONDS)


async def _tick(ring, call) -> None:
    t = time.time()
    jobs = []
    async with _lock:
        items = await _load()
        changed = False
        for a in list(items):
            if a["kind"] == "reminder":
                if a["at"] <= t:
                    late = t - a["at"] > 300
                    jobs.append((a, f"🔔 Eslatma{' (kechikib)' if late else ''}: {a.get('text') or 'vaqt keldi'}",
                                 True))
                    if not _finish(a):
                        items.remove(a)
                    changed = True
                continue
            # budilnik
            if not a.get("ringing_since"):
                if a["at"] > t:
                    continue
                if t - a["at"] > config.ALARM_MAX_MINUTES * 60:   # dastur o'chiq paytida vaqti o'tib ketgan
                    jobs.append((a, f"⚠️ Budilnik vaqti ({_fmt(a['at'])}) dastur ishlamay turganda o'tib ketdi.", True))
                    if not _finish(a):
                        items.remove(a)
                    changed = True
                    continue
                a["ringing_since"] = t
                changed = True
            if t - a["ringing_since"] > config.ALARM_MAX_MINUTES * 60:
                jobs.append((a, f"😴 {config.ALARM_MAX_MINUTES} daqiqa javob bo'lmadi — budilnik to'xtadi.", True))
                if not _finish(a):
                    items.remove(a)
                changed = True
                continue
            if t - a.get("last_ring", 0) >= config.ALARM_RING_SECONDS:
                a["last_ring"] = t
                note = f"\n{a['text']}" if a.get("text") else ""
                jobs.append((a, f"⏰ UYG'ONING! Soat {datetime.now(_TZ):%H:%M}{note}", False))
                if call and config.ALARM_CALL and t - a.get("last_call", 0) >= config.ALARM_CALL_SECONDS:
                    a["last_call"] = t
                    asyncio.create_task(_safe_call(call, dict(a)))
                changed = True
        if changed:
            await _save()
    for a, text, final in jobs:
        try:
            await ring(a, text, final)
        except Exception as e:
            log.warning("Budilnik xabari yuborilmadi (%s)", type(e).__name__)


async def _safe_call(call, a: dict) -> None:
    try:
        await call(a)
    except Exception as e:
        log.warning("Budilnik qo'ng'irog'i bo'lmadi (%s: %s)", type(e).__name__, e)
