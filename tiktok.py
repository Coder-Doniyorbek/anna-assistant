"""🎵 TikTok'dan yuklash: havolani botga tashlang — bot videoni suv belgisiz (watermark'siz) yuklab, Telegram'ga
yuboradi. Sifat tanlash shart emas: TikTok bitta asosiy sifat beradi, eng yaxshisi olinadi (H.264 afzal — Telegram
uni hamma qurilmada o'ynatadi).

Qabul qilinadigan havolalar:
  https://www.tiktok.com/@user/video/1234567890123456789
  https://vm.tiktok.com/ZMabcdef/  ·  https://vt.tiktok.com/ZSabcdef/  ·  https://www.tiktok.com/t/ZTabcdef/
  https://m.tiktok.com/v/1234567890123456789.html

Kerak: yt-dlp (YouTube bilan bir xil). Deno/Node shart emas — server xotirasini deyarli olmaydi.
"""
import asyncio
import html
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass

import config
import youtube

log = logging.getLogger("tiktok")

LINK_RE = re.compile(
    r"(?:https?://)?(?:"
    r"(?:www\.|m\.)?tiktok\.com/(?:@[\w.\-]+/(?:video|photo)/\d+|v/\d+(?:\.html)?|t/[A-Za-z0-9]+|embed(?:/v2)?/\d+)"
    r"|(?:vm|vt)\.tiktok\.com/[A-Za-z0-9]+"
    r")/?", re.IGNORECASE)
MAX_LINKS = 5                 # bitta xabarda ko'pi bilan shuncha video
PARALLEL = 2
# H.264 afzal; «download» formati — suv belgili nusxa, uni olmaymiz (boshqasi bo'lmasa — oxirgi zaxira)
FORMAT = ("b[vcodec^=h264][format_id!*=download]/b[vcodec^=avc1][format_id!*=download]"
          "/b[format_id!*=download]/b")

_sem = asyncio.Semaphore(PARALLEL)
_busy: set[str] = set()


def parse_links(text: str) -> list[str]:
    """Matndagi TikTok havolalari (to'liq URL, https bilan; takrorlanmaydi, tartib saqlanadi)."""
    out: list[str] = []
    for m in LINK_RE.finditer(text or ""):
        url = m.group(0).rstrip("/")
        if not url.lower().startswith("http"):
            url = "https://" + url
        if url not in out:
            out.append(url)
    return out[:MAX_LINKS]


def has_link(text: str) -> bool:
    return config.TT_ENABLED and bool(LINK_RE.search(text or ""))


def explain(e: Exception) -> str:
    """yt-dlp xatosini odam tushunadigan qilib."""
    text = str(e)
    low = text.lower()
    if "/photo/" in low or "unsupported url" in low:
        return "Bu rasmli post (slayd-shou) — hozircha faqat videolar yuklanadi"
    if "private" in low or "log in" in low or "login" in low:
        return "Video yopiq (private) yoki faqat kirgan foydalanuvchilarga ko'rinadi"
    if "not available" in low or "unavailable" in low or "removed" in low or "status code 10204" in low:
        return "Video mavjud emas (o'chirilgan yoki sizning mamlakatingizda yopiq)"
    if "ip address is blocked" in low or "blocked" in low:
        return "TikTok server IP manzilini blokladi — .env da TT_PROXY ko'rsating"
    if "ssl" in low or "eof occurred" in low or "connection reset" in low:
        return ("TikTok'ga ulanib bo'lmadi — internet provayder uni bloklagan (O'zbekistonda TikTok yopiq). "
                "Bot chet eldagi serverda (Render) ishlasa yuklanadi yoki .env da TT_PROXY ko'rsating")
    if "timed out" in low or "connection" in low or "network" in low:
        return "Internet aloqasida muammo — keyinroq urinib ko'ring"
    first = text.replace("ERROR: ", "").strip().splitlines()[0] if text.strip() else type(e).__name__
    return first[:200]


@dataclass
class Result:
    path: str
    url: str
    title: str = ""
    author: str = ""
    duration: float = 0
    width: int = 0
    height: int = 0
    thumb: str = ""
    tmp: str = ""

    def cleanup(self) -> None:
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)

    @property
    def size(self) -> int:
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def caption(self) -> str:
        lines = ["🎵 <b>TikTok</b>"]
        if self.title:
            lines.append(html.escape(self.title[:500], quote=False))
        meta = []
        if self.author:
            meta.append(f"👤 @{html.escape(self.author, quote=False)}")
        if self.duration:
            meta.append(f"⏱ {youtube.human_duration(self.duration)}")
        meta.append(youtube.human_size(self.size))
        lines.append(" · ".join(meta))
        lines.append(f"🔗 <a href=\"{html.escape(self.url)}\">Asl havola</a>")
        return "\n".join(lines)

    def filename(self) -> str:
        base = self.title or (f"tiktok_{self.author}" if self.author else "tiktok")
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", base)
        safe = re.sub(r"\s+", " ", safe).strip()[:100] or "tiktok"
        return f"{safe}.mp4"


def _opts(out: str, bar) -> dict:
    def hook(d: dict) -> None:
        if bar is None or d.get("status") != "downloading":
            return
        done = int(d.get("downloaded_bytes") or 0)
        total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        bar.set("🎵 TikTok'dan yuklanmoqda", done / total if total else None, done=done, total=total)

    opts = {
        "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
        "socket_timeout": 30, "retries": 5, "fragment_retries": 5,
        "logger": youtube._QuietLogger(),
        "format": FORMAT,
        "outtmpl": os.path.join(out, "%(id)s.%(ext)s"),
        "progress_hooks": [hook],
        "overwrites": True, "continuedl": False,
        "merge_output_format": "mp4",
    }
    if ff := youtube.ffmpeg_path():
        opts["ffmpeg_location"] = ff
    if config.TT_PROXY:
        opts["proxy"] = config.TT_PROXY
    return opts


def _download_sync(url: str, out: str, bar) -> tuple[str, dict]:
    with youtube._ytdlp().YoutubeDL(_opts(out, bar)) as ydl:
        info = ydl.extract_info(url, download=True) or {}
    if info.get("_type") == "playlist" or info.get("entries"):
        raise RuntimeError("Bu rasmli post (slayd-shou) — hozircha faqat videolar yuklanadi")
    for item in info.get("requested_downloads") or []:
        path = item.get("filepath")
        if path and os.path.isfile(path):
            return path, info
    files = [os.path.join(out, f) for f in os.listdir(out)
             if not f.endswith((".jpg", ".webp", ".png", ".part", ".ytdl"))]
    if not files:
        raise RuntimeError("fayl topilmadi")
    return max(files, key=os.path.getsize), info


def busy(url: str) -> bool:
    return url in _busy


async def download(url: str, bar=None) -> Result:
    """Videoni yuklaydi. Result.cleanup() ni chaqirish — chaqiruvchining ishi.
    Xato bo'lsa — odam tushunadigan matnli RuntimeError."""
    if not youtube.available():
        raise RuntimeError("yt-dlp o'rnatilmagan: pip install -U \"yt-dlp[default]\"")
    _busy.add(url)
    tmp = tempfile.mkdtemp(prefix="tt_")
    try:
        if bar is not None and _sem.locked():
            bar.set("⏳ Navbatda — boshqa yuklash tugashini kutyapman", None)
        async with _sem:
            if bar is not None:
                bar.set("🔎 TikTok'ga ulanmoqda", None)
            try:
                path, info = await asyncio.to_thread(_download_sync, url, tmp, bar)
            except Exception as e:
                log.warning("TikTok yuklanmadi: %s", e)
                raise RuntimeError(explain(e)) from e
        size = os.path.getsize(path)
        if size > config.YT_MAX_MB * 1024 * 1024:
            raise RuntimeError(f"Fayl juda katta ({youtube.human_size(size)}) — Telegram orqali "
                               f"{config.YT_MAX_MB} MB gacha yuborsa bo'ladi")
        thumb = await asyncio.to_thread(youtube._thumb_sync, info.get("thumbnail") or "", tmp)
        title = (info.get("description") or info.get("title") or "").strip()
        return Result(
            path=path, url=info.get("webpage_url") or url, title=title,
            author=info.get("uploader") or info.get("creator") or info.get("channel") or "",
            duration=float(info.get("duration") or 0),
            width=int(info.get("width") or 0), height=int(info.get("height") or 0),
            thumb=thumb, tmp=tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        _busy.discard(url)
