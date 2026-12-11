"""🧠 Odamlar haqida xotira: Anna yozishmalardan har bir suhbatdosh haqidagi muhim, doimiy faktlarni eslab
qoladi («ukasi ishga kirmoqchi», «500$ qarz bergan», «Samarqanddan»). Ular:
- Anna o'sha odam bilan gaplashganda AI'ga beriladi (qayta so'ramaydi, kontekstni biladi);
- botda /kim <ism> bilan ko'rinadi, /kim <ism> unut — o'chiriladi.

Faktlarni AI javob bilan birga qaytaradi (ai.generate -> "facts") — alohida AI so'rovi yo'q.
"""
import html
import logging
import time

import storage

log = logging.getLogger("people")

MAX_FACTS = 40          # bitta odam uchun (eskilari o'chadi)
MAX_FACT_LEN = 160
PROMPT_FACTS = 15       # AI'ga beriladigan oxirgi faktlar soni


def _db():
    return storage._get_db().people


def _norm(text: str) -> str:
    return " ".join(text.lower().split()).strip(" .!")


async def get(user_id: int) -> dict | None:
    return await _db().find_one({"_id": user_id})


async def facts(user_id: int) -> list[str]:
    doc = await get(user_id)
    return [f["t"] for f in (doc or {}).get("facts", [])]


async def add_facts(user_id: int, name: str, username: str | None, new: list) -> int:
    """Yangi faktlarni qo'shadi (takrorlarini tashlab). Qo'shilganlar sonini qaytaradi."""
    items = [" ".join(str(x).split())[:MAX_FACT_LEN] for x in (new or []) if str(x).strip()]
    doc = await get(user_id) or {}
    old = doc.get("facts", [])
    seen = {_norm(f["t"]) for f in old}
    now = time.time()
    added = []
    for t in items:
        if _norm(t) not in seen and len(_norm(t)) > 3:
            seen.add(_norm(t))
            added.append({"t": t, "ts": now})
    fields = {"name": name, "username": username, "seen": now}
    if added:
        fields["facts"] = (old + added)[-MAX_FACTS:]
        log.info("%s haqida %d ta yangi fakt eslab qolindi", user_id, len(added))
    await _db().update_one({"_id": user_id}, {"$set": fields}, upsert=True)
    return len(added)


async def forget(user_id: int) -> bool:
    doc = await get(user_id)
    if not doc or not doc.get("facts"):
        return False
    await _db().update_one({"_id": user_id}, {"$set": {"facts": []}})
    return True


def context(items: list[str]) -> str:
    """AI uchun «Joriy holat» qatori."""
    if not items:
        return ""
    lines = "\n".join(f"- {t}" for t in items[-PROMPT_FACTS:])
    return ("\nBu suhbatdosh haqida avvalgi yozishmalardan ma'lum (o'zing bilasan, qayta so'rama; "
            "o'rinli bo'lsagina tabiiy foydalan, ro'yxat qilib aytib berma):\n" + lines)


async def find(query: str) -> list[dict]:
    """Ism yoki username bo'yicha (katta-kichik harfsiz, qisman) — faktlari borlar oldin."""
    q = query.lower().lstrip("@").strip()
    if not q:
        return []
    rows = await _db().find().to_list()
    hits = [r for r in rows if q in (r.get("name") or "").lower() or q == (r.get("username") or "").lower()
            or q in (r.get("username") or "").lower()]
    hits.sort(key=lambda r: (-len(r.get("facts", [])), -(r.get("seen") or 0)))
    return hits


def card(doc: dict) -> str:
    """Bot uchun HTML: odam va u haqidagi faktlar."""
    name = html.escape(doc.get("name") or str(doc["_id"]))
    user = f" (@{html.escape(doc['username'])})" if doc.get("username") else ""
    head = f"🧠 <b>{name}</b>{user}\n🆔 <code>{doc['_id']}</code>"
    items = doc.get("facts", [])
    if not items:
        return head + "\n\nHali hech narsa eslab qolinmagan."
    lines = "\n".join(f"• {html.escape(f['t'])}" for f in items)
    return f"{head}\n\n{lines}"
