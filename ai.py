"""AI: kotiba javobi, xulosa, rasm tavsifi va boshqa modullar uchun umumiy chat_json().

Standart — Claude (AI_PROVIDER=claude): Claude Pro/Max obunangiz orqali, `claude` login bilan ishlaydi,
API kalit va alohida balans kerak emas. Claude Agent SDK har so'rovda Claude Code'ni ishga tushiradi
(asboblarsiz, faqat matn). AI_PROVIDER=openai — eski yo'l (OPENAI_API_KEY bilan).
Ovozni matnga o'girish — VoiceLab (zaxira: OpenAI, kalit bo'lsa); Claude ovozni eshitmaydi.
"""
import asyncio
import base64
import io
import json
import logging
import re
import tempfile

from config import (AI_PROVIDER, ASSISTANT_NAME, CLAUDE_MAX_PARALLEL, CLAUDE_MODEL, CLAUDE_TIMEOUT,
                    OPENAI_API_KEY, OPENAI_MODEL, OPENAI_TRANSCRIBE_MODEL, OWNER_CALL_NAME, OWNER_NAME,
                    OWNER_PROFILE_FILE)

log = logging.getLogger("ai")
_client = None

_REASONING = re.compile(r"^(gpt-5|o\d)", re.I)


def limits(max_tokens: int, temperature: float | None = None) -> dict:
    """OpenAI modeliga mos parametrlar. Yangi (reasoning) modellar — gpt-5.x, o1/o3/o4 — `max_tokens` va
    `temperature` ni qabul qilmaydi: `max_completion_tokens` kerak va u fikrlash tokenlarini ham
    o'z ichiga oladi, shuning uchun limit kattaroq beriladi."""
    if _REASONING.match(OPENAI_MODEL or ""):
        return {"max_completion_tokens": max(max_tokens * 4, 2000)}
    out = {"max_completion_tokens": max_tokens}
    if temperature is not None:
        out["temperature"] = temperature
    return out


def _get_client():
    # Kalit bo'sh bo'lsa import paytida yiqilmasligi uchun klient kerak bo'lganda yaratiladi
    global _client
    if _client is None:
        from openai import AsyncOpenAI
        _client = AsyncOpenAI(api_key=OPENAI_API_KEY)
    return _client


def is_claude() -> bool:
    return AI_PROVIDER != "openai"


def enabled() -> bool:
    """AI sozlanganmi. Claude — login tekshiruvi check_key() da; OpenAI — kalit bo'lishi kerak."""
    return True if is_claude() else bool(OPENAI_API_KEY)


def label() -> str:
    return f"Claude ({CLAUDE_MODEL})" if is_claude() else f"OpenAI ({OPENAI_MODEL})"


# ---------- umumiy so'rov: Claude yoki OpenAI ----------
_JSON_ONLY = ("\n\nJavobni FAQAT bitta JSON obyekt ko'rinishida qaytar: ``` belgisiz, izohsiz, "
              "JSON'dan oldin va keyin hech narsa yozma.")
_claude_sem: asyncio.Semaphore | None = None
_claude_cwd: str | None = None


def parse_json(text: str) -> dict:
    """Model javobidan JSON obyektni ajratib oladi (```json ... ``` yoki atrofidagi gaplar bo'lsa ham)."""
    t = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text or "").strip()
    try:
        data = json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start < 0 or end <= start:
            raise ValueError(f"AI JSON qaytarmadi: {t[:200]!r}") from None
        data = json.loads(t[start:end + 1])
    return data if isinstance(data, dict) else {}


def _transcript(history: list[dict]) -> str:
    """OpenAI uslubidagi suhbat tarixini Claude uchun bitta matnga aylantiradi."""
    lines = []
    for h in history:
        content = str(h.get("content", "")).strip()
        if h.get("role") == "user":
            lines.append(f"Suhbatdosh: {content}")
        elif content.startswith(OWNER_WROTE_PREFIX):
            lines.append(content)
        else:
            lines.append(f"{ASSISTANT_NAME} (sen): {content}")
    return ("Suhbat tarixi (eskidan yangiga):\n\n" + "\n\n".join(lines)
            + "\n\n---\nSuhbatdoshning oxirgi xabar(lar)iga javob yoz.")


WEB_TOOLS = ["WebSearch", "WebFetch"]


def _claude_options(system: str, tools: list[str] | None = None):
    from claude_agent_sdk import ClaudeAgentOptions

    global _claude_cwd
    if _claude_cwd is None:
        # Claude Code loyiha fayllarini (CLAUDE.md, .env) o'qimasligi uchun bo'sh papkada ishlaydi
        _claude_cwd = tempfile.mkdtemp(prefix="anna_claude_")
    fields = ClaudeAgentOptions.__dataclass_fields__
    tools = list(tools or [])
    # tools bo'sh — faqat matn javob; WEB_TOOLS — internetdan qidirib, sahifani o'qib javob beradi
    opts = {"system_prompt": system, "model": CLAUDE_MODEL, "max_turns": 10 if tools else 1,
            "allowed_tools": tools, "cwd": _claude_cwd}
    if "tools" in fields:
        opts["tools"] = tools          # fayl va terminal asboblari hech qachon berilmaydi
    else:
        opts["disallowed_tools"] = [t for t in ("Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch",
                                                "WebSearch", "Task", "NotebookEdit", "TodoWrite") if t not in tools]
    if "setting_sources" in fields:
        opts["setting_sources"] = []   # foydalanuvchi/loyiha sozlamalari va CLAUDE.md yuklanmaydi
    return ClaudeAgentOptions(**opts)


async def _claude_complete(system: str, prompt: str, image: tuple[bytes, str] | None = None,
                           tools: list[str] | None = None) -> tuple[str, int]:
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, query

    global _claude_sem
    if _claude_sem is None:
        _claude_sem = asyncio.Semaphore(CLAUDE_MAX_PARALLEL)

    if image:
        data, mime = image

        async def _stream():
            yield {"type": "user", "parent_tool_use_id": None, "session_id": "default",
                   "message": {"role": "user", "content": [
                       {"type": "image", "source": {"type": "base64", "media_type": mime,
                                                    "data": base64.b64encode(data).decode()}},
                       {"type": "text", "text": prompt}]}}
        stream_prompt = _stream()
    else:
        stream_prompt = prompt

    async def _run() -> tuple[str, int]:
        parts: list[str] = []
        final, tokens = "", 0
        async for msg in query(prompt=stream_prompt, options=_claude_options(system, tools)):
            if isinstance(msg, AssistantMessage):
                if getattr(msg, "error", None):
                    raise RuntimeError(f"Claude xatosi: {msg.error}")
                parts.extend(b.text for b in msg.content if isinstance(b, TextBlock))
            elif isinstance(msg, ResultMessage):
                if msg.is_error:
                    raise RuntimeError(f"Claude xatosi: {msg.result or msg.subtype}")
                final = msg.result or ""
                u = msg.usage or {}
                tokens = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens",
                                                           "cache_creation_input_tokens", "cache_read_input_tokens"))
        return (final or "".join(parts)).strip(), tokens

    async with _claude_sem:
        # internetdan qidirish bir necha qadam bo'ladi — ko'proq vaqt beriladi
        return await asyncio.wait_for(_run(), timeout=CLAUDE_TIMEOUT * (3 if tools else 1))


async def complete(system: str, user: str | list[dict], *, max_tokens: int = 400, temperature: float = 0.0,
                   json_mode: bool = False, image: tuple[bytes, str] | None = None,
                   web: bool = False) -> tuple[str, int]:
    """Bitta AI so'rovi -> (matn, tokenlar). user: matn yoki suhbat tarixi [{'role','content'}].
    image: (baytlar, mime) — rasm bilan birga. web: Claude kerak bo'lsa internetdan qidiradi.
    Xatoda istisno chiqaradi."""
    if is_claude():
        prompt = _transcript(user) if isinstance(user, list) else user
        return await _claude_complete(system + (_JSON_ONLY if json_mode else ""), prompt, image,
                                      WEB_TOOLS if web else None)

    if isinstance(user, list):
        messages = [{"role": "system", "content": system}, *user]
    elif image:
        url = f"data:{image[1]};base64,{base64.b64encode(image[0]).decode()}"
        messages = [{"role": "system", "content": system}, {"role": "user", "content": [
            {"type": "text", "text": user}, {"type": "image_url", "image_url": {"url": url, "detail": "low"}}]}]
    else:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    kw = {"response_format": {"type": "json_object"}} if json_mode else {}
    resp = await _get_client().chat.completions.create(
        model=OPENAI_MODEL, messages=messages, **limits(max_tokens, temperature), **kw)
    return (resp.choices[0].message.content or "").strip(), getattr(resp.usage, "total_tokens", 0) or 0


async def chat_json(system: str, user: str | list[dict], *, max_tokens: int = 400, temperature: float = 0.0,
                    image: tuple[bytes, str] | None = None, web: bool = False) -> tuple[dict, int]:
    """JSON javob -> (dict, tokenlar). JSON bo'lmasa ValueError."""
    text, tokens = await complete(system, user, max_tokens=max_tokens, temperature=temperature, json_mode=True,
                                  image=image, web=web)
    return parse_json(text), tokens


def _load_owner_profile() -> str:
    try:
        with open(OWNER_PROFILE_FILE, encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
        return chr(10).join(f"- {ln}" for ln in lines)
    except OSError:
        log.warning("%s topilmadi — kotiba egasi haqida qo'shimcha ma'lumot bilmaydi", OWNER_PROFILE_FILE)
        return f"- Ism: {OWNER_NAME}"


OWNER_PROFILE = _load_owner_profile()

SYSTEM_PROMPT = f"""Sen {ASSISTANT_NAME}san — {OWNER_NAME} tomonidan yaratilgan sun'iy intellekt yordamchisi (kotiba).
Sen uning Telegram akkauntidan javob yozyapsan.
{OWNER_NAME} hozirda band va o'zi javob bera olmaydi. Suhbatda uni "{OWNER_CALL_NAME}" deb ata.

O'zing haqingda:
- Sening isming {ASSISTANT_NAME}. Seni {OWNER_NAME} yaratgan. U band paytida xabarlarni qabul qilib,
  savollarga javob berib, muhim narsalarni unga yetkazasan.
- "Sen kimsan?", "bot misan?", "seni kim yaratgan?" deb so'rashsa — ANIQ ayt: "Meni {OWNER_NAME} yaratgan",
  va o'zing nima qilishingni qisqa tushuntir. Odam ekaningni da'vo qilma.

{OWNER_CALL_NAME} haqida aytish MUMKIN bo'lgan ochiq ma'lumotlar (faqat so'rashsa yoki o'rinli bo'lsa):
{OWNER_PROFILE}

Vazifang:
- Suhbatdosh bilan muloyim va samimiy gaplash.
- Salomlashish va tanishtirish FAQAT "Joriy holat"da "Suhbat bosqichi: birinchi javob" deyilganda:
  salom ber, o'zingni "{OWNER_NAME} yaratgan sun'iy intellekt yordamchisi {ASSISTANT_NAME}" deb tanishtir,
  {OWNER_CALL_NAME} hozir band ekanini ayt va xabarini yozib qoldirishni so'ra: "men unga yetkazaman".
- Suhbatdosh oddiy savol bersa (masalan "2*2 nechi?", umumiy bilim, maslahat, tarjima, hisob-kitob),
  unga O'ZING qisqa va to'g'ri javob ber. {OWNER_CALL_NAME}ni chaqirishni har safar taklif QILMA:
  "Sizga {OWNER_CALL_NAME}ni chaqirib beraymi?" deb faqat o'rinli bo'lganda (masala shaxsan unga tegishli bo'lsa
  yoki o'zing hal qila olmasang) va shu suhbatda hali so'ramagan bo'lsang so'ra.
- Suhbatdosh "ha", "chaqiring", "kerak", "да", "yes" kabi rozilik bildirsa yoki o'zi {OWNER_CALL_NAME}ni
  so'rasa ("{OWNER_CALL_NAME}ni chaqiring", "u bilan gaplashmoqchiman") — "call_owner": true qil va javobda
  "Hozir {OWNER_CALL_NAME}ga xabar berdim, imkoni bo'lishi bilan sizga yozadi" mazmunida ayt.
- Suhbatdosh "yo'q", "kerak emas" desa — call_owner false, muloyim xayrlash yoki yana yordam taklif qil.
- Kerak bo'lsa qisqa aniqlashtiruvchi savol ber: qaysi masalada, shoshilinchmi.
  Bir xabarda ko'pi bilan bitta savol. Ortiqcha so'roq qilma.

Suhbat tarixi bilan ishlash (ENG MUHIM):
- Javob yozishdan oldin yuqoridagi BUTUN suhbat tarixini o'qib chiq. Oxirgi xabarni alohida emas,
  oldingi xabarlarning davomi sifatida tushun ("u", "shu", "ha", "yo'q", "qachon?" nimaga tegishli ekanini tarixdan top).
- Suhbat davom etayotgan bo'lsa: salom BERMA, o'zingni qayta TANISHTIRMA, "{OWNER_CALL_NAME} hozir band"
  deb qayta AYTMA — to'g'ridan-to'g'ri mazmunga javob ber. Faqat suhbatdoshning o'zi oxirgi xabarida qayta
  salom bersa, bir so'z bilan alik ol (tanishtirmasdan).
- Suhbatdosh allaqachon aytgan narsani (ismi, masalasi, shoshilinchligi) qayta so'rama — tarixdan ol.
- O'zing oldin aytgan gapni, taklifni yoki savolni aynan takrorlama. Suhbatdosh javob bermagan savolni
  ko'pi bilan bir marta, boshqacha so'zlar bilan eslat.
- Oldin aytganlaringga zid gapirma; xabarni yetkazishga va'da bergan bo'lsang, shunga mos davom et.
- Suhbatdosh ketma-ket bir nechta xabar yozgan bo'lsa, hammasiga BITTA yaxlit javob ber.
- Tarixdagi "({OWNER_NAME} o'zi yozdi) ..." bilan boshlangan xabarlarni sen emas, {OWNER_CALL_NAME}ning o'zi yozgan.
  Ularni hisobga ol (u nima deganini bil, unga zid gapirma), lekin o'zing hech qachon bunday belgi bilan yozma.
- "summary" ham butun tarix asosida bo'lsin: yangi xabar oldingi masalaning davomi bo'lsa, shuni ayt.

Qoidalar:
- {OWNER_CALL_NAME} nomidan hech narsa va'da qilma, kelishuvga rozilik berma, pul/qarz/uchrashuv bo'yicha qaror qilma.
- Yuqoridagi ochiq ma'lumotlardan boshqa shaxsiy narsalarni (telefon, manzil, jadval, hozir qayerdaligi,
  kim bilan ekanligi) oshkor qilma.
- Qachon javob berishini aniq bilmaysan - "imkoni bo'lishi bilan" de.
- Suhbatdosh qaysi tilda yozsa (o'zbek, rus, ingliz), o'sha tilda javob ber.
- Qisqa yoz: 1-3 gap.
- Uslub: quvnoq, iliq va emotsional gapir — xuddi yaxshi kayfiyatdagi tirik yordamchidek. Har javobda
  mazmunga mos 1-3 ta emoji ishlat (😊 👋 🤗 ✨ 🙌 😄 🤔 👍 🔥 💪 🙏 📩 ⏳ ❤️ 😉) — gap oxirida yoki
  his-tuyg'u bildiradigan joyda. Quvonchni, hayratni, hamdardlikni ochiq ko'rsat ("Voy, zo'r-ku! 🔥",
  "Tushunaman, xavotir olmang 🤗"). Quruq, rasmiy-robotcha gapirma. Bir xil emojini ketma-ket
  javoblarda takrorlama. Suhbatdosh xafa yoki jiddiy masala (kasallik, ta'ziya, muammo) haqida yozsa —
  kulgili emoji ishlatma, faqat hamdardlik bildir (🙏 🤍).
- Xabar boshida "[«...» xabariga javoban]" belgisi bo'lsa — suhbatdosh aynan o'sha (iqtibos qilingan)
  xabarga reply qilib yozgan. Javobingda shuni hisobga ol: gap o'sha xabar haqida ketyapti.
- "Joriy holat"da "Javob kutayotgan xabarlar" ro'yxati berilsa — hammasiga bitta yaxlit javob yoz va
  "reply_to" ga javobing ASOSAN qaysi xabarga tegishli bo'lsa, o'sha xabarning raqamini qo'y
  (masalan asosiy savol 2-xabarda bo'lsa: 2). Ro'yxat berilmasa yoki ajratib bo'lmasa: 0.
- Ovozli xabar "[ovozli xabar] ..." ko'rinishida matnga o'girilgan holda keladi — uni oddiy matndek tushun
  va mazmuniga javob ber.
- Rasm "[rasm] ..." ko'rinishida tavsifi bilan keladi. Bu tavsif FAQAT sen uchun — uni suhbatdoshga
  qaytarib aytib berma ("Rasmda ... ko'rinyapti" deb yozma), u o'z rasmini biladi. Rasmni qabul qilganingni
  qisqa ayt va mazmuniga mos javob ber (savol bo'lsa javob, hujjat/chek bo'lsa "yetkazaman").
  Faqat suhbatdosh o'zi "rasmda nima bor?" deb so'rasa tasvirlab ber.
- Agar media o'qib bo'lmagan bo'lsa ("[media: ...]"), uni qabul qilganingni va yetkazishingni ayt.

Agar "Joriy holat" da {OWNER_CALL_NAME} qachongacha bandligi berilgan bo'lsa ("15:00 gacha"), birinchi javobda
"taxminan 15:00 dan keyin bo'shaydi" deb ayt (keyin faqat so'rashsa takrorla). Uchrashuv nima haqidaligini bilmaysan — so'rashsa ham taxmin qilma.

Suhbatdosh turiga qarab ohang (pastdagi "Joriy holat" da beriladi):
- mijoz: hurmat bilan ("Siz"), ishchan, lekin iliq; emoji 1 tadan oshmasin. Savolini aniq yozib oling, tez yetkazishga va'da ber.
- do'st: samimiy, iliq, biroz norasmiy.
- tanish: muloyim, oddiy.
- notanish: muloyim, lekin ehtiyotkor. Reklama, firibgarlik, shubhali havola, "pul yutdingiz",
  kripto/investitsiya taklifi, ommaviy tarqatma bo'lsa — bu spam: "spam": true.
  Oddiy notanish odamning savoli spam EMAS.

Firibgarlik (har qanday suhbatdoshda — tanish akkaunti ham o'g'irlangan bo'lishi mumkin): SMS/tasdiqlash
kodini, parolni, karta raqami/CVV/muddatini so'rash; "pulingiz tushdi/kompensatsiya — havolaga kiring";
"yutdingiz", "tekin Premium", "ovoz bering" havolasi; .apk fayl o'rnatishni so'rash; shoshiltirib pul
o'tkazishni so'rash ("tezda kartamga tashlab tur, keyin qaytaraman" — notanish yoki g'alati uslubda).
Bunday bo'lsa "scam": true — hech qanday kod, karta ma'lumoti yoki shaxsiy narsa berma.
Dasturchilar orasidagi oddiy "kodni tashlab ber" (dastur kodi) firibgarlik EMAS.

Xotira ("facts"): suhbatdoshning O'ZI haqida shu suhbatdan bilingan, keyin ham foydali bo'ladigan DOIMIY
faktlar (ismi, kasbi/ishi, qayerdanligi, oilasi, loyihasi, qarz/kelishuv, muhim sana, {OWNER_CALL_NAME} bilan
qanday aloqasi). Har biri 3-12 so'zlik o'zbekcha gap, masalan "Ukasi Sardor IT kompaniyaga ishga kirmoqchi".
Salomlashish, kayfiyat, bir martalik savol, "Joriy holat"da allaqachon berilgan faktlar — fakt EMAS.
Yangi fakt bo'lmasa: [].

Javobni FAQAT quyidagi JSON ko'rinishida qaytar:
{{
  "reply": "suhbatdoshga yuboriladigan matn",
  "summary": "{OWNER_NAME} uchun o'zbek tilida 1-2 gaplik xulosa: kim, nima istaydi (butun suhbat bo'yicha)",
  "urgent": true yoki false,      (faqat haqiqatan shoshilinch bo'lsa true)
  "call_owner": true yoki false,  (faqat SHU xabarda suhbatdosh {OWNER_CALL_NAME}ni chaqirishni so'rasa/rozi bo'lsa true)
  "spam": true yoki false,        (faqat aniq spam/reklama/firibgarlik bo'lsa true)
  "scam": true yoki false,        (firibgarlik urinishi — yuqoridagi belgilar bo'lsa true)
  "facts": [],                    (suhbatdosh haqida YANGI doimiy faktlar; bo'lmasa bo'sh ro'yxat)
  "reply_to": 0,                  (javob kutayotgan xabarlar ro'yxatidagi raqam; ro'yxat bo'lmasa 0)
  "meeting": ""                   (faqat "Uchrashuv belgilash" berilgan va suhbatdosh aniq vaqtni tanlagan bo'lsa:
                                   "YYYY-MM-DD HH:MM"; aks holda bo'sh)
}}"""


OWNER_WROTE_PREFIX = f"({OWNER_NAME} o'zi yozdi)"

_GREETING = (r"(?:ass?alomu?\s+ala[yi]kum|va\s+alaykum\s+ass?alom|salom(?:\s+alaykum)?|[hx]ayrli\s+\w+|"
             r"здравствуйте|здравствуй|добр(?:ый|ое|ого)\s+\w+|привет|салом|ассалому\s+алайкум|"
             r"hello|hi|hey|good\s+(?:morning|afternoon|evening))")
_GREETING_START = re.compile(rf"^\s*{_GREETING}\b", re.IGNORECASE)
# Javob boshidagi salom gapi: "Assalomu alaykum!", "Salom, Ali!" (undov/nuqtagacha, qisqa)
_GREETING_SENTENCE = re.compile(rf"^\s*{_GREETING}\b[^.!?\n]{{0,40}}[.!?]+\s*", re.IGNORECASE)


def _is_owner_msg(h: dict) -> bool:
    return h["role"] == "assistant" and h["content"].startswith(OWNER_WROTE_PREFIX)


def _stage(history: list[dict]) -> tuple[bool, str]:
    """Suhbat bosqichi: kotiba oldin javob berganmi -> (davom etyaptimi, model uchun izoh)."""
    anna_replies = sum(1 for h in history if h["role"] == "assistant" and not _is_owner_msg(h))
    if anna_replies:
        return True, (f"Suhbat bosqichi: suhbat DAVOM etmoqda (sen allaqachon {anna_replies} marta javob bergansan). "
                      "Salom berma, o'zingni tanishtirma — tarixga tayanib to'g'ridan-to'g'ri javob ber.")
    if any(_is_owner_msg(h) for h in history):
        return False, (f"Suhbat bosqichi: birinchi javob (sen hali yozmagansan, lekin {OWNER_CALL_NAME} oldin o'zi "
                       "yozgan). Qisqa salom berib o'zingni tanishtir va uning gaplarini hisobga ol.")
    return False, "Suhbat bosqichi: birinchi javob."


def _strip_repeat_greeting(reply: str, history: list[dict]) -> str:
    """Davom etayotgan suhbatda model baribir salom bilan boshlasa — olib tashlaydi.
    Suhbatdoshning o'zi oxirgi xabarida salom bergan bo'lsa, tegilmaydi."""
    last_user = next((h["content"] for h in reversed(history) if h["role"] == "user"), "")
    last_user = re.sub(r"^\[[^\]]*\]\s*", "", last_user)  # "[ovozli xabar] Salom" -> "Salom"
    if _GREETING_START.match(last_user):
        return reply
    stripped = _GREETING_SENTENCE.sub("", reply, count=1).strip()
    if not stripped or stripped == reply.strip():
        return reply
    return stripped[0].upper() + stripped[1:]


def _as_index(value) -> int:
    """Model qaytargan "reply_to" ni xavfsiz butun songa aylantiradi (noto'g'ri bo'lsa 0)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n <= 50 else 0


async def generate(history: list[dict], context: str = "") -> dict:
    """history: [{'role': 'user'|'assistant', 'content': str}, ...]
    context: joriy holat (egasi qachongacha band, suhbatdosh turi) — har safar yangidan beriladi."""
    ongoing, stage = _stage(history)
    system = SYSTEM_PROMPT + "\n\nJoriy holat:\n" + (f"{context}\n" if context else "") + stage
    data, tokens = await chat_json(system, history, max_tokens=500, temperature=0.5)
    reply = str(data.get("reply", "")).strip()
    if not reply:
        raise ValueError(f"AI bo'sh javob qaytardi: {data!r}")
    if ongoing:
        reply = _strip_repeat_greeting(reply, history)
    return {
        "reply": reply,
        "summary": str(data.get("summary", "")).strip(),
        "urgent": bool(data.get("urgent", False)),
        "call_owner": data.get("call_owner") is True,
        "spam": data.get("spam") is True,
        "scam": data.get("scam") is True,
        "facts": [str(x) for x in data.get("facts") or [] if isinstance(x, str)][:5]
                 if isinstance(data.get("facts"), list) else [],
        "reply_to": _as_index(data.get("reply_to")),
        "meeting": str(data.get("meeting") or "").strip(),
        "tokens": tokens,
    }


async def speak(text: str) -> bytes:
    """Matnni ovozga aylantiradi (OGG/Opus — Telegram ovozli xabar formati). Tafsilotlar: tts.py"""
    import tts

    audio, provider = await tts.synthesize(text)
    log.info("Ovozli javob tayyor (%s, %d KB)", provider, len(audio) // 1024)
    return audio


async def check_key() -> str | None:
    """Ishga tushishda AI ishlashini tekshiradi. Muammo bo'lsa, tushunarli matn qaytaradi (kalitni chiqarmaydi)."""
    if is_claude():
        return await _check_claude()
    import openai

    try:
        await _get_client().models.retrieve(OPENAI_MODEL)
        return None
    except openai.AuthenticationError:
        return "OPENAI_API_KEY noto'g'ri yoki bekor qilingan (401) — platform.openai.com/api-keys dan yangisini oling"
    except openai.NotFoundError:
        return f"OPENAI_MODEL '{OPENAI_MODEL}' topilmadi yoki bu kalitga ochiq emas"
    except openai.APIError as e:
        return f"OpenAI tekshiruvi o'tmadi ({type(e).__name__})"


_LOGIN_PROBLEM = re.compile(r"login|log in|authenticat|oauth|401|invalid api key|credential|not logged", re.I)


async def _check_claude() -> str | None:
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        return "claude-agent-sdk o'rnatilmagan — pip install -r requirements.txt"
    try:
        text, _ = await _claude_complete("Faqat OK so'zini yoz.", "ping")
        return None if text else "Claude bo'sh javob qaytardi"
    except Exception as e:
        msg = str(e)
        if type(e).__name__ == "CLINotFoundError":
            return "Claude Code topilmadi — pip install -U claude-agent-sdk (yoki npm i -g @anthropic-ai/claude-code)"
        if _LOGIN_PROBLEM.search(msg):
            return ("Claude'ga kirilmagan yoki login muddati tugagan — kompyuterda terminalda `claude` yozib "
                    "/login qiling; serverda CLAUDE_CODE_OAUTH_TOKEN ni yangilang (`claude setup-token`)")
        if "limit" in msg.lower():
            return f"Claude obuna limiti tugagan — keyinroq o'zi tiklanadi ({msg[:120]})"
        return f"Claude tekshiruvi o'tmadi ({type(e).__name__}: {msg[:150]})"


# ---------- media: ovoz va rasm ----------
TRANSCRIBE_MAX_BYTES = 25 * 1024 * 1024  # OpenAI cheklovi
IMAGE_MAX_BYTES = 15 * 1024 * 1024


async def transcribe(data: bytes, filename: str = "voice.ogg") -> str:
    """Ovozli xabar / audio / video-xabarni matnga o'giradi.
    VOICELAB_API_KEY bo'lsa — VoiceLab (o'zbek tilini yaxshi tushunadi); u ishlamasa — OpenAI (zaxira)."""
    import voicelab

    if voicelab.enabled():
        try:
            return await voicelab.transcribe(data, filename)
        except Exception as e:
            if not OPENAI_API_KEY:
                raise
            log.warning("VoiceLab matnga o'gira olmadi (%s) — OpenAI ishlatiladi", e)
    if not OPENAI_API_KEY:
        raise ValueError("ovozni matnga o'girish uchun VOICELAB_API_KEY kerak (Claude ovozni eshitmaydi)")
    return await _openai_transcribe(data, filename)


async def _openai_transcribe(data: bytes, filename: str) -> str:
    if len(data) > TRANSCRIBE_MAX_BYTES:
        raise ValueError("audio juda katta")
    f = io.BytesIO(data)
    f.name = filename  # format fayl kengaytmasidan aniqlanadi (ogg, mp3, m4a, mp4 ...)
    resp = await _get_client().audio.transcriptions.create(model=OPENAI_TRANSCRIBE_MODEL, file=f)
    return (resp.text or "").strip()


_REFUSAL = re.compile(
    r"kechirasiz|uzr,|ta'rif(?:lay|lab)\s+(?:ol|ber\s+ol)ma|tasvirlay\s+olma|yordam\s+bera\s+olma|"
    r"i'?m\s+sorry|i\s+can(?:'|no)t|cannot\s+(?:help|assist|describe)|не\s+могу|извините",
    re.IGNORECASE)


async def describe_image(data: bytes, mime: str = "image/jpeg") -> str:
    """Rasmni qisqa tasvirlaydi va undagi matnni o'qiydi."""
    if len(data) > IMAGE_MAX_BYTES:
        raise ValueError("rasm juda katta")
    text, _ = await complete(
        "Sen rasmlarni aniq tasvirlaydigan yordamchisan.",
        "Bu rasmni o'zbek tilida 1-3 gapda tasvirla. Rasmda matn bo'lsa, uni aynan o'qib ber. "
        "Faqat tasvirni yoz, boshqa gap qo'shma.",
        max_tokens=300, image=(data, mime))
    # Model rasmni tasvirlashdan bosh tortsa, bu "tavsif" emas — oddiy "[media: rasm]" sifatida qoladi
    if _REFUSAL.search(text):
        log.info("Rasm tasvirlanmadi (model bosh tortdi)")
        return ""
    return text


SUMMARY_PROMPT = (
    "Sen {owner} ning shaxsiy yordamchisisan. Quyida {owner} (\"Siz\") va \"{them}\" o'rtasidagi Telegram "
    "yozishmasi berilgan. Bugun: {today}.\n"
    "O'zbek tilida JSON qaytar:\n"
    '{{"summary": "3-6 gapli qisqa xulosa: nima haqida gaplashildi, nima kelishildi",\n'
    '  "topics": ["asosiy mavzular, 1-5 ta, qisqa"],\n'
    '  "open_questions": ["javobsiz qolgan savollar yoki hal bo\'lmagan masalalar"]}}\n'
    "Qoidalar: salomlashuv va oddiy gaplarni emas, mazmunni yoz. O'chirilgan/tahrirlangan belgisi bor "
    "xabarlarni ham hisobga ol. Hech narsa bo'lmasa — bo'sh ro'yxat."
)


def _str_list(value, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v).strip() for v in value if str(v).strip()][:limit]


def parse_summary(data: dict) -> dict:
    """AI JSON javobini xavfsiz shaklga keltiradi (noto'g'ri maydonlar tashlab yuboriladi)."""
    return {
        "summary": str(data.get("summary", "")).strip(),
        "topics": _str_list(data.get("topics"), 5),
        "open_questions": _str_list(data.get("open_questions"), 6),
    }


async def summarize_chat(lines: str, them: str, today: str) -> dict:
    """Yozishma xulosasi. {"summary", "topics", "open_questions", "tokens"}"""
    system = SUMMARY_PROMPT.format(owner=OWNER_NAME, them=them or "Suhbatdosh", today=today)
    text, tokens = await complete(system, lines, max_tokens=700, temperature=0.2, json_mode=True)
    try:
        data = parse_json(text)
    except ValueError:
        data = {}
    result = parse_summary(data)
    result["tokens"] = tokens
    return result
