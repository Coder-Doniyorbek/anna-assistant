"""📱 Telegram Mini App: Anna boshqaruv paneli (webapp/index.html) va uning JSON API'si.

main.py dagi health-check serveri /app va /api/* so'rovlarini shu yerga yuboradi.
Har bir API so'rovi Telegram initData imzosi bilan tekshiriladi (BOT_TOKEN bilan HMAC):
faqat egasi va /ruxsat berilganlar kira oladi. Boshqa hech qanday parol kerak emas.
"""
import hashlib
import hmac
import json
import logging
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config

log = logging.getLogger("webapp")

INDEX = Path(__file__).resolve().parent / "webapp" / "index.html"
MAX_AGE = 24 * 3600          # initData shu muddatdan eski bo'lsa — rad etiladi
MAX_BODY = 16 * 1024
MODES = ("auto", "on", "off")


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


# ---------- Telegram initData tekshiruvi ----------
def verify_init_data(init_data: str, bot_token: str, now: float | None = None) -> dict:
    """Telegram WebApp initData imzosini tekshiradi va foydalanuvchini qaytaradi.
    https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    if not init_data or not bot_token:
        raise HttpError(401, "initData yo'q")
    pairs = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not received or not hmac.compare_digest(expected, received):
        raise HttpError(401, "imzo noto'g'ri")
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        auth_date = 0
    if (now or time.time()) - auth_date > MAX_AGE:
        raise HttpError(401, "sessiya eskirgan — ilovani qayta oching")
    try:
        user = json.loads(pairs.get("user") or "{}")
    except json.JSONDecodeError:
        user = {}
    if not isinstance(user.get("id"), int):
        raise HttpError(401, "foydalanuvchi yo'q")
    return user


def _tz() -> ZoneInfo:
    return ZoneInfo(config.TIMEZONE)


# ---------- API ----------
async def _state(uid: int) -> dict:
    import ai
    import assistant
    import health
    import storage
    import voicelab

    stats = await storage.get_stats()
    try:
        import instagram
        ig = bool(instagram.connected())
    except Exception:
        ig = False
    items = await assistant.mine(uid)
    return {
        "name": config.OWNER_CALL_NAME,
        "assistant": config.ASSISTANT_NAME,
        "mode": await storage.get_mode(),
        "today": {
            "people": len(stats.get("chats") or []),
            "messages": stats.get("messages", 0),
            "urgent": stats.get("urgent", 0),
            "calls": stats.get("calls", 0),
            "spam": stats.get("spam", 0),
            "ai": stats.get("ai_requests", 0),
            "ai_limit": config.AI_DAILY_LIMIT,
            "voice": stats.get("ai_voice", 0),
        },
        "services": [
            {"name": "AI", "ok": ai.enabled(),
             "note": f"Claude ({config.CLAUDE_MODEL})" if ai.is_claude() else "OpenAI"},
            {"name": "Ovoz", "ok": voicelab.enabled(), "note": "VoiceLab" if voicelab.enabled() else "kalit yo'q"},
            {"name": "Kalendar", "ok": bool(config.CALENDAR_ICS_URL),
             "note": "Google Calendar" if config.CALENDAR_ICS_URL else "ulanmagan"},
            {"name": "Instagram", "ok": ig, "note": "ulangan" if ig else "ulanmagan"},
        ],
        "memory": health.memory_note(),
        "reminders": [{"id": a["id"], "kind": a["kind"], "at": a["at"], "text": a.get("text") or "",
                       "repeat": a.get("repeat", "once")} for a in items],
        "rules": {"active_minutes": config.OWNER_ACTIVE_MINUTES, "takeover_minutes": config.OWNER_TAKEOVER_MINUTES,
                  "briefing_time": config.BRIEFING_TIME},
    }


async def _set_mode(body: dict) -> dict:
    import storage

    mode = body.get("mode")
    if mode not in MODES:
        raise HttpError(400, "rejim noto'g'ri")
    await storage.set_mode(mode)
    log.info("Mini App: rejim -> %s", mode)
    return {"mode": mode}


async def _add_reminder(uid: int, body: dict) -> dict:
    import assistant

    text = " ".join(str(body.get("text") or "").split())[:300]
    kind = "alarm" if body.get("kind") == "alarm" else "reminder"
    repeat = "daily" if body.get("repeat") == "daily" else "once"
    try:
        when = datetime.strptime(str(body.get("at") or ""), "%Y-%m-%dT%H:%M").replace(tzinfo=_tz())
    except ValueError:
        raise HttpError(400, "vaqt noto'g'ri") from None
    if when.timestamp() <= time.time():
        raise HttpError(400, "bu vaqt o'tib ketgan")
    if kind == "reminder" and not text:
        raise HttpError(400, "eslatma matnini yozing")
    item = await assistant.add(uid, kind, when, text, repeat)
    return {"id": item["id"]}


async def _del_reminder(body: dict) -> dict:
    import assistant

    if not await assistant.remove(str(body.get("id") or "")):
        raise HttpError(404, "topilmadi")
    return {"ok": True}


async def _briefing(uid: int) -> dict:
    import briefing

    text, _ = await briefing.make(uid)
    return {"html": text}


async def api(method: str, path: str, init_data: str, body: bytes, allowed) -> dict:
    """allowed(uid) -> bool. Natija JSON-ga aylanadigan dict; xatoda HttpError."""
    user = verify_init_data(init_data, config.BOT_TOKEN)
    uid = user["id"]
    if not allowed(uid):
        raise HttpError(403, "ruxsat yo'q")
    try:
        data = json.loads(body or b"{}") if method == "POST" else {}
    except json.JSONDecodeError:
        raise HttpError(400, "JSON noto'g'ri") from None
    if not isinstance(data, dict):
        raise HttpError(400, "JSON obyekt kutilgan")
    route = (method, path)
    if route == ("GET", "/api/state"):
        return await _state(uid)
    if route == ("POST", "/api/mode"):
        return await _set_mode(data)
    if route == ("POST", "/api/reminders"):
        return await _add_reminder(uid, data)
    if route == ("POST", "/api/reminders/delete"):
        return await _del_reminder(data)
    if route == ("GET", "/api/briefing"):
        return await _briefing(uid)
    raise HttpError(404, "bunday manzil yo'q")


# ---------- oddiy HTTP (main.py dagi asyncio serveri uchun) ----------
def _response(status: int, body: bytes, ctype: str, extra: str = "") -> bytes:
    reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
              413: "Payload Too Large", 500: "Internal Server Error"}.get(status, "OK")
    head = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
            f"Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n{extra}Connection: close\r\n\r\n")
    return head.encode() + body


def _json(status: int, data: dict) -> bytes:
    return _response(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")


def handles(path: str) -> bool:
    return path in ("/app", "/app/") or path.startswith("/api/")


async def handle(method: str, path: str, headers: dict, body: bytes, allowed) -> bytes:
    if path in ("/app", "/app/"):
        try:
            page = INDEX.read_bytes()
        except OSError:
            return _response(404, b"Mini App fayli yo'q", "text/plain; charset=utf-8")
        return _response(200, page, "text/html; charset=utf-8",
                         "Content-Security-Policy: frame-ancestors https://web.telegram.org https://*.telegram.org;\r\n")
    if len(body) > MAX_BODY:
        return _json(413, {"error": "so'rov juda katta"})
    try:
        return _json(200, await api(method, path, headers.get("x-init-data", ""), body, allowed))
    except HttpError as e:
        return _json(e.status, {"error": e.message})
    except Exception:
        log.exception("Mini App API xatosi (%s %s)", method, path)
        return _json(500, {"error": "ichki xato"})


async def read_request(reader) -> tuple[str, str, dict, bytes] | None:
    """HTTP so'rovni o'qiydi: (method, path, headers, body). Buzilgan bo'lsa — None."""
    import asyncio

    raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10)
    lines = raw.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2:
        return None
    method, target = parts[0].upper(), parts[1]
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        length = 0
    body = b""
    if 0 < length <= MAX_BODY:
        body = await asyncio.wait_for(reader.readexactly(length), timeout=10)
    elif length > MAX_BODY:
        body = b"x" * (MAX_BODY + 1)
    return method, urllib.parse.urlsplit(target).path, headers, body
