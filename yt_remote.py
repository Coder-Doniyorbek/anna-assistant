"""☁️ YouTube — GitHub Actions orqali (server xotirasi kam bo'lganda: Render bepul tarifi 512 MB).

YouTube har bir video uchun JavaScript tekshiruvini talab qiladi; uni yechadigan Deno ~250 MB xotira oladi va
512 MB'li serverni yiqitadi. Shuning uchun YT_GITHUB_TOKEN berilsa:

  1. Kartochka Deno'siz chiqadi: YouTube oEmbed (nom, kanal, muqova) — bir necha KB, bir zumda.
  2. Sifat tanlanganda bot «⏳» xabarini yuboradi va GitHub'ga buyruq beradi (workflow_dispatch).
  3. GitHub serveri (.github/workflows/youtube.yml → yt_worker.py) videoni yuklaydi, «⏳» xabarini jonli
     yangilab turadi, 49 MB gacha — faylni Telegram'ga, kattasini — Google Drive'ga yuklab havolasini yuboradi.

Render'da hech qanday og'ir ish qilinmaydi — bot yiqilmaydi.
"""
import html
import logging
import re
import time
from datetime import datetime

import httpx

import config
import youtube

log = logging.getLogger("yt_remote")

WORKFLOW = "youtube.yml"
# GitHub'da tayyorlanadigan sifatlar (videoda bo'lmasa — eng yaqin pastrog'i)
QUALITIES = (144, 360, 480, 720, 1080, 1440, 2160)
KEY_RE = re.compile(r"^(?:\d{3,4}|mp3-320|mp3-128|m4a)$")
REPEAT_SECONDS = 90           # bir xil tugma qayta bosilsa — GitHub'da ikkinchi ish ochilmasin
_sent: dict[str, float] = {}


def recently_sent(vid: str, key: str) -> bool:
    return time.time() - _sent.get(f"{vid}:{key}", 0) < REPEAT_SECONDS


def enabled() -> bool:
    # Katta xotirali serverda (config.BIG_MEMORY) standartda o'chiq — YouTube serverning o'zida yuklanadi
    return bool(config.YT_REMOTE and config.YT_GITHUB_TOKEN and config.YT_GITHUB_REPO)


def choices() -> list[youtube.Choice]:
    out = [youtube.Choice(str(q), f"🎬 {youtube.QUALITY_NAMES.get(q, f'{q}p')}", 0, "") for q in QUALITIES]
    out += [youtube.Choice(k, label, 0, "", audio_only=True, kbps=kbps) for k, (label, kbps) in youtube.AUDIO.items()]
    return out


async def probe(vid: str) -> youtube.Video:
    """Yengil kartochka: YouTube oEmbed — Deno ham, yt-dlp ham kerak emas."""
    cached = youtube._cache.get(vid)
    if cached and cached.remote:
        return cached
    title, channel = vid, ""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
            r = await c.get("https://www.youtube.com/oembed",
                            params={"url": youtube.watch_url(vid), "format": "json"})
        if r.status_code == 200:
            data = r.json()
            title, channel = data.get("title") or vid, data.get("author_name") or ""
        elif r.status_code in (400, 404):
            raise RuntimeError("Video topilmadi (o'chirilgan, yopiq yoki havola noto'g'ri)")
        elif r.status_code == 401:
            # embed taqiqlangan videolar oEmbed bermaydi — baribir yuklab ko'rsa bo'ladi
            log.info("YouTube oEmbed 401 (%s) — nomsiz kartochka", vid)
    except httpx.HTTPError as e:
        log.info("YouTube oEmbed olinmadi (%s) — nomsiz kartochka", type(e).__name__)
    video = youtube.Video(id=vid, title=title, channel=channel,
                          thumb=f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", choices=choices(), remote=True)
    youtube._cache[vid] = video
    return video


def _headers() -> dict:
    return {"Authorization": f"Bearer {config.YT_GITHUB_TOKEN}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "anna-assistant-bot"}


def run_title(vid: str, key: str) -> str:
    """Workflow'dagi run-name bilan bir xil: «YouTube {vid} · {key}»."""
    return f"YouTube {vid} · {key}"


async def find_run(vid: str, key: str, since: float) -> dict | None:
    """Shu buyruqning GitHub run'i: {"status", "conclusion", "url"}. Topilmasa yoki xato bo'lsa — None.
    since — buyruq yuborilgan vaqt (unix); soatlar farqi uchun 60 s zaxira."""
    url = f"https://api.github.com/repos/{config.YT_GITHUB_REPO}/actions/workflows/{WORKFLOW}/runs"
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(url, params={"event": "workflow_dispatch", "per_page": 10}, headers=_headers())
        if r.status_code != 200:
            return None
        runs = r.json().get("workflow_runs") or []
    except (httpx.HTTPError, ValueError):
        return None
    want = run_title(vid, key)
    for item in runs:
        if item.get("display_title") != want:
            continue
        try:
            created = datetime.fromisoformat(str(item.get("created_at")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if created >= since - 60:
            return {"status": item.get("status") or "", "conclusion": item.get("conclusion") or "",
                    "url": item.get("html_url") or ""}
    return None


async def dispatch(vid: str, key: str, chat_id: int, msg_id: int) -> None:
    """GitHub Actions'ga «yukla» buyrug'i. Xato bo'lsa — odam tushunadigan RuntimeError."""
    if not youtube.LINK_RE.search(f"youtu.be/{vid}") or not KEY_RE.match(key):
        raise RuntimeError("Noto'g'ri so'rov")
    url = f"https://api.github.com/repos/{config.YT_GITHUB_REPO}/actions/workflows/{WORKFLOW}/dispatches"
    body = {"ref": config.YT_GITHUB_REF,
            "inputs": {"vid": vid, "key": key, "chat": str(chat_id), "msg": str(msg_id)}}
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(url, json=body, headers=_headers())
    except httpx.HTTPError as e:
        raise RuntimeError(f"GitHub'ga ulanib bo'lmadi ({type(e).__name__}) — keyinroq urinib ko'ring") from e
    if r.status_code == 204:
        _sent[f"{vid}:{key}"] = time.time()
        for old in [k for k, t in _sent.items() if time.time() - t > REPEAT_SECONDS]:
            _sent.pop(old, None)
        return
    log.warning("GitHub workflow_dispatch: %s %s", r.status_code, r.text[:300])
    if r.status_code == 401:
        raise RuntimeError("GitHub tokeni yaroqsiz yoki muddati tugagan — YT_GITHUB_TOKEN ni yangilang")
    if r.status_code in (403, 404):
        raise RuntimeError("GitHub ruxsat bermadi: token shu repo uchun «Actions: Read and write» bo'lishi va "
                           f".github/workflows/{WORKFLOW} GitHub'ga push qilingan bo'lishi kerak")
    if r.status_code == 422:
        raise RuntimeError(f"GitHub workflow'ni ishga tushirmadi: {html.escape(r.text[:150])}")
    raise RuntimeError(f"GitHub xatosi: {r.status_code}")
