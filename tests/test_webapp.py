"""📱 Mini App: Telegram initData imzosi, ruxsat va API yo'llari (tarmoq ishlatilmaydi)."""
import asyncio
import hashlib
import hmac
import json
import time
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import assistant
import config
import webapp

TOKEN = "1:testtoken"
OWNER = 1001


def sign(user_id: int = OWNER, auth_date: int | None = None, token: str = TOKEN) -> str:
    fields = {"auth_date": str(auth_date or int(time.time())), "query_id": "AAE",
              "user": json.dumps({"id": user_id, "first_name": "D"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(fields)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fresh(fake_storage, monkeypatch):
    monkeypatch.setattr(config, "BOT_TOKEN", TOKEN)
    monkeypatch.setattr(assistant, "_items", None)
    monkeypatch.setattr(assistant, "_lock", asyncio.Lock())
    return fake_storage


def allowed(uid):
    return uid == OWNER


def call(method, path, body=None, init=None):
    raw = run(webapp.handle(method, path, {"x-init-data": sign() if init is None else init},
                            json.dumps(body).encode() if body is not None else b"", allowed))
    head, _, payload = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, (json.loads(payload) if b"application/json" in head else payload)


def test_verify_ok():
    assert webapp.verify_init_data(sign(), TOKEN)["id"] == OWNER


def test_verify_rejects_bad_signature_and_old_data():
    with pytest.raises(webapp.HttpError):
        webapp.verify_init_data(sign(token="2:other"), TOKEN)
    with pytest.raises(webapp.HttpError):
        webapp.verify_init_data(sign() .replace("D", "X"), TOKEN)     # o'zgartirilgan ma'lumot
    with pytest.raises(webapp.HttpError):
        webapp.verify_init_data(sign(auth_date=int(time.time()) - 3 * 86400), TOKEN)
    with pytest.raises(webapp.HttpError):
        webapp.verify_init_data("", TOKEN)


def test_api_requires_owner():
    assert call("GET", "/api/state", init="")[0] == 401
    assert call("GET", "/api/state", init=sign(user_id=999))[0] == 403


def test_state_and_mode():
    status, data = call("GET", "/api/state")
    assert status == 200
    assert data["mode"] in ("auto", "on", "off") and "today" in data and data["reminders"] == []
    assert call("POST", "/api/mode", {"mode": "off"}) == (200, {"mode": "off"})
    assert call("GET", "/api/state")[1]["mode"] == "off"
    assert call("POST", "/api/mode", {"mode": "nonsense"})[0] == 400


def test_reminder_add_list_delete():
    when = (datetime.now(ZoneInfo(config.TIMEZONE)) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
    status, data = call("POST", "/api/reminders", {"kind": "reminder", "text": "Test", "at": when})
    assert status == 200
    items = call("GET", "/api/state")[1]["reminders"]
    assert [i["text"] for i in items] == ["Test"]
    assert call("POST", "/api/reminders/delete", {"id": data["id"]}) == (200, {"ok": True})
    assert call("POST", "/api/reminders/delete", {"id": data["id"]})[0] == 404
    assert call("GET", "/api/state")[1]["reminders"] == []


def test_reminder_validation():
    past = (datetime.now(ZoneInfo(config.TIMEZONE)) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert call("POST", "/api/reminders", {"text": "x", "at": past})[0] == 400
    assert call("POST", "/api/reminders", {"text": "x", "at": "ertaga"})[0] == 400
    future = (datetime.now(ZoneInfo(config.TIMEZONE)) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert call("POST", "/api/reminders", {"text": "", "at": future})[0] == 400          # eslatma matnsiz
    assert call("POST", "/api/reminders", {"kind": "alarm", "text": "", "at": future})[0] == 200  # budilnik — mumkin


def test_page_and_unknown_routes():
    status, page = call("GET", "/app")
    assert status == 200 and b"telegram-web-app.js" in page
    assert call("GET", "/api/nothing")[0] == 404
    assert webapp.handles("/app") and webapp.handles("/api/state") and not webapp.handles("/")


def test_read_request_parses_body():
    async def go():
        reader = asyncio.StreamReader()
        reader.feed_data(b'POST /api/mode?x=1 HTTP/1.1\r\nHost: a\r\nX-Init-Data: abc\r\n'
                         b'Content-Length: 15\r\n\r\n{"mode": "on"}\n')
        reader.feed_eof()
        return await webapp.read_request(reader)
    method, path, headers, body = run(go())
    assert (method, path, headers["x-init-data"]) == ("POST", "/api/mode", "abc")
    assert json.loads(body) == {"mode": "on"}
