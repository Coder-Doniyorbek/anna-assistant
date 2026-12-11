"""🛡 scam.py, 🧠 people.py, 🎂 birthdays.py va ai.generate yangi maydonlari."""
from datetime import date
from types import SimpleNamespace

import pytest

import ai
import birthdays
import memdb
import people
import scam
import storage
from conftest import run


# ---------- 🛡 scam ----------
@pytest.mark.parametrize("text", [
    "SMS kodni ayting iltimos",
    "Sizga kelgan tasdiqlash kodi kerak",
    "Скажите код из смс пожалуйста",
    "Karta raqami va CVV ni yuboring",
    "Sizga kompensatsiya puli o'tkazildi, olish uchun havolaga kiring https://x.com/a",
    "Tabriklaymiz, siz iPhone yutdingiz!",
    "Iltimos menga ovoz bering https://vote-best.ru/x",
    "Mana havola: https://bit.ly/3abc",
    "https://telegram-premium.com/gift oling",
    "Bu ilovani o'rnating: app.apk",
])
def test_scam_detected(text):
    assert scam.check(text)


@pytest.mark.parametrize("text", [
    "kodni tashlab ber, ko'rib chiqaman",
    "Salom, ertaga uchrashamizmi?",
    "https://telegram.org/blog yangiligini o'qidingmi",
    "Click orqali to'ladim: https://my.click.uz/pay",
    "Python kodida xato bor ekan",
    "https://github.com/user/premium-tools sahifasini ko'r",
    "",
])
def test_scam_not_detected(text):
    assert scam.check(text) is None


# ---------- 🧠 people ----------
@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(storage, "_db", memdb.Database())


def test_people_add_dedupe_find_forget(db):
    assert run(people.add_facts(1, "Sardor Aliyev", "sardor_a", ["Samarqanddan", "  ", "Dizayner"])) == 2
    assert run(people.add_facts(1, "Sardor Aliyev", "sardor_a", ["samarqanddan!", "500$ qarz bergan"])) == 1
    assert run(people.facts(1)) == ["Samarqanddan", "Dizayner", "500$ qarz bergan"]
    run(people.add_facts(2, "Sardorbek", None, []))
    hits = run(people.find("sardor"))
    assert [h["_id"] for h in hits] == [1, 2]                 # faktlari borlar oldin
    assert run(people.find("@sardor_a"))[0]["_id"] == 1
    assert "Dizayner" in people.card(hits[0]) and "Hali hech narsa" in people.card(hits[1])
    assert run(people.forget(1)) and run(people.facts(1)) == []
    assert not run(people.forget(1))


def test_people_caps_facts(db, monkeypatch):
    monkeypatch.setattr(people, "MAX_FACTS", 3)
    run(people.add_facts(5, "A", None, ["f1 bir", "f2 ikki", "f3 uch", "f4 to'rt"]))
    assert run(people.facts(5)) == ["f2 ikki", "f3 uch", "f4 to'rt"]


def test_people_context():
    assert people.context([]) == ""
    assert "- Samarqanddan" in people.context(["Samarqanddan"])


# ---------- ai.generate: scam / facts ----------
def test_generate_parses_scam_and_facts(monkeypatch):
    async def fake(system, history, **kw):
        return {"reply": "Salom", "scam": True, "facts": ["Fakt 1", 5, "Fakt 2"]}, 10
    monkeypatch.setattr(ai, "chat_json", fake)
    r = run(ai.generate([{"role": "user", "content": "x"}]))
    assert r["scam"] is True and r["facts"] == ["Fakt 1", "Fakt 2"]


def test_generate_tolerates_bad_facts(monkeypatch):
    async def fake(system, history, **kw):
        return {"reply": "Salom", "facts": "noto'g'ri"}, 10
    monkeypatch.setattr(ai, "chat_json", fake)
    r = run(ai.generate([{"role": "user", "content": "x"}]))
    assert r["scam"] is False and r["facts"] == []


# ---------- 🎂 birthdays ----------
def _p(day, month, year=None, uid=7, name="Ali Valiyev"):
    return birthdays.Person(uid, name, "ali", day, month, year)


def test_today_and_leap_day():
    assert birthdays.today_list([_p(11, 12), _p(12, 12)], date(2026, 12, 11)) == [_p(11, 12)]
    feb29 = _p(29, 2)
    assert birthdays.today_list([feb29], date(2027, 2, 28)) == [feb29]       # kabisa emas
    assert birthdays.today_list([feb29], date(2028, 2, 28)) == []
    assert birthdays.today_list([feb29], date(2028, 2, 29)) == [feb29]


def test_upcoming_text():
    d = date(2026, 12, 11)
    rows = birthdays.upcoming([_p(11, 12, 2000), _p(12, 12, name="Vali"), _p(1, 3)], d)
    text = birthdays.upcoming_text(rows, d)
    assert "bugun" in text and "26 yosh" in text and "ertaga" in text and "Vali" in text
    assert "01.03" not in text                                 # 30 kundan keyin
    assert "yo'q" in birthdays.upcoming_text([], d)


def test_greeting_uses_ai_and_facts(db, monkeypatch):
    run(people.add_facts(7, "Ali", None, ["Yaqinda o'g'il ko'rgan"]))
    seen = {}

    async def fake(system, user, **kw):
        seen["user"] = user
        return {"text": "Ali, tabriklayman! 🎉"}, 5
    monkeypatch.setattr(ai, "chat_json", fake)
    assert run(birthdays.greeting(_p(11, 12, 1996), date(2026, 12, 11))) == "Ali, tabriklayman! 🎉"
    assert "o'g'il ko'rgan" in seen["user"] and "30" in seen["user"]


def test_greeting_falls_back_when_ai_fails(db, monkeypatch):
    async def broken(*a, **kw):
        raise RuntimeError("AI yo'q")
    monkeypatch.setattr(ai, "chat_json", broken)
    assert run(birthdays.greeting(_p(11, 12), date(2026, 12, 11))).startswith("Ali, tug'ilgan kuning")


def test_fetch_and_check_today(db, monkeypatch):
    from telethon.tl import types as t

    class FakeClient:
        async def __call__(self, req):
            return SimpleNamespace(
                contacts=[t.ContactBirthday(contact_id=7, birthday=t.Birthday(day=11, month=12, year=2000)),
                          t.ContactBirthday(contact_id=8, birthday=t.Birthday(day=1, month=1)),
                          t.ContactBirthday(contact_id=9, birthday=t.Birthday(day=11, month=12))],
                users=[t.User(id=7, first_name="Ali", username="ali"), t.User(id=8, first_name="Vali"),
                       t.User(id=9, first_name="Bot", bot=True)])

    async def no_ai(*a, **kw):
        raise RuntimeError
    monkeypatch.setattr(ai, "chat_json", no_ai)
    monkeypatch.setattr(birthdays.schedule, "now", lambda: SimpleNamespace(date=lambda: date(2026, 12, 11)))
    cards = []

    async def send_card(p, d, text):
        cards.append((p.user_id, text))
    assert run(birthdays.check_today(FakeClient(), send_card)) == 1
    assert cards[0][0] == 7 and "Ali" in cards[0][1]
    assert "26 yosh" in birthdays.card_text(_p(11, 12, 2000), date(2026, 12, 11), "x")
