"""▶️ YouTube'dan yuklash: havolani botga tashlang — bot video kartochkasini (rasm, nom, kanal, davomiylik)
chiqaradi va sifatni so'raydi:

  🎬 Video — 144p ... 4K (har bir tugmada taxminiy hajmi), video va ovoz bitta MP4 bo'lib keladi
  🎵 Audio — MP3 320 / MP3 128 (muqova rasmi va nomi bilan, musiqa pleyerida chiroyli ko'rinadi) yoki
             M4A (asl sifat, qayta kodlanmaydi — eng tez)

Yuklab olish va Telegram'ga yuborish jonli animatsiyali ko'rsatkichda ko'rinadi (progress.py, qizil mavzu):
foiz, hajm, tezlik, qolgan vaqt.

Kerak: yt-dlp (pip), ffmpeg (video+audio birlashtirish va MP3 uchun), Node.js yoki Deno (YouTube'ning
JS tekshiruvi). ffmpeg bo'lmasa — faqat birlashtirish shart bo'lmagan formatlar (360p va M4A) taklif qilinadi.
"""
import asyncio
import html
import importlib.util
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field

import config

# yt-dlp ~11 MB xotira oladi — birinchi kerak bo'lganda yuklanadi (GitHub rejimida bot uni umuman ochmaydi).
# O'rnatilmagan bo'lsa — havola tashlanganda bot shuni aytadi.
_YTDLP_INSTALLED = importlib.util.find_spec("yt_dlp") is not None
yt_dlp = None


def available() -> bool:
    return yt_dlp is not None or _YTDLP_INSTALLED


def _ytdlp():
    global yt_dlp
    if yt_dlp is None:
        import yt_dlp as module
        yt_dlp = module
    return yt_dlp

log = logging.getLogger("youtube")

# youtube.com/watch?v=ID · youtu.be/ID · /shorts/ID · /live/ID · /embed/ID · music.youtube.com/watch?v=ID
LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com/(?:watch\?(?:[^\s#]*?&)?v=|shorts/|live/|embed/|v/)"
    r"|youtu\.be/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])", re.IGNORECASE)
MAX_LINKS = 3                 # bitta xabarda ko'pi bilan shuncha video
CACHE_SECONDS = 4 * 3600      # video ma'lumoti shuncha vaqt eslab qolinadi (tugmalar uchun)
CACHE_MAX = 40
# Bir vaqtda bittadan: YouTube tekshiruvini yechadigan Deno ~250 MB xotira oladi — ikkitasi serverni yiqitadi
PARALLEL = 1
JS_NEED_MB = 300              # Deno + yt-dlp uchun kerak bo'ladigan bo'sh xotira (o'lchangan: ~250 + ~50 MB)
TG_FILE_MB = 49               # GitHub serveridan Telegram Bot API orqali yuboriladigan eng katta fayl (cheklov 50 MB)
STANDARD = (144, 240, 360, 480, 720, 1080, 1440, 2160, 4320)
QUALITY_NAMES = {1440: "2K", 2160: "4K", 4320: "8K"}
AUDIO = {                     # tanlov -> (tugma nomi, kbps; 0 = asl sifat)
    "mp3-320": ("🎵 MP3 320", 320),
    "mp3-128": ("🎵 MP3 128", 128),
    "m4a": ("🎧 M4A", 0),
}

_sem = asyncio.Semaphore(PARALLEL)
_busy: set[str] = set()       # hozir yuklanayotgan (video, tanlov) — ikki marta bosilsa takrorlanmasin


# ---------- 🧠 xotira nazorati (server yiqilmasin) ----------
CGROUP = "/sys/fs/cgroup"


def _read(path: str) -> str:
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return ""


def memory_state() -> tuple[float, float] | None:
    """(band, chegara) MB — butun konteyner bo'yicha (bot + Deno + ffmpeg). Chegara bo'lmasa None.
    Render konteyneri chegaradan oshsa — dastur ogohlantirishsiz o'ldiriladi va qayta ishga tushadi."""
    limit_raw = _read(f"{CGROUP}/memory.max") or _read(f"{CGROUP}/memory/memory.limit_in_bytes")
    if not limit_raw.isdigit():
        return None                                   # «max» — chegara yo'q (kompyuter)
    limit = int(limit_raw)
    if limit >= 1 << 50:                              # cgroup v1 «cheksiz» qiymati
        return None
    used_raw = _read(f"{CGROUP}/memory.current") or _read(f"{CGROUP}/memory/memory.usage_in_bytes")
    if not used_raw.isdigit():
        return None
    used = int(used_raw)
    # Fayl keshi (inactive_file) kerak bo'lsa tizim o'zi bo'shatadi — band xotiraga qo'shilmaydi
    stat = _read(f"{CGROUP}/memory.stat") or _read(f"{CGROUP}/memory/memory.stat")
    for line in stat.splitlines():
        key, _, val = line.partition(" ")
        if key in ("inactive_file", "total_inactive_file") and val.isdigit():
            used = max(0, used - int(val))
            break
    return used / 2 ** 20, limit / 2 ** 20


def memory_problem() -> str:
    """Bo'sh xotira YouTube uchun yetmasa — sababi (matn), yetsa ""."""
    state = memory_state()
    if state is None:
        return ""
    used, limit = state
    if limit - used >= JS_NEED_MB:
        return ""
    return (f"🧠 Serverda xotira yetmaydi: band {used:.0f} / {limit:.0f} MB, YouTube uchun yana ~{JS_NEED_MB} MB "
            "kerak. Bot yiqilmasligi uchun to'xtatdim. Yechim: serverning xotirasi ko'proq tarifi (1 GB+).")


# ---------- havolalar ----------
def parse_links(text: str) -> list[str]:
    """Matndagi YouTube video id lari (takrorlanmaydi, tartib saqlanadi)."""
    out: list[str] = []
    for m in LINK_RE.finditer(text or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out[:MAX_LINKS]


def has_link(text: str) -> bool:
    return config.YT_ENABLED and bool(LINK_RE.search(text or ""))


def watch_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


# ---------- formatlar (sof funksiyalar — testlanadi) ----------
def _size(f: dict) -> int:
    return int(f.get("filesize") or f.get("filesize_approx") or 0)


def _direct(f: dict) -> bool:
    """Oddiy HTTP fayl (m3u8/DASH bo'laklari emas) — hajmi ma'lum, tez yuklanadi."""
    return str(f.get("protocol") or "https") in ("http", "https")


def _has_video(f: dict) -> bool:
    return (f.get("vcodec") or "none") != "none"


def _has_audio(f: dict) -> bool:
    return (f.get("acodec") or "none") != "none"


def quality_of(f: dict) -> int:
    """«720p» dagi raqam: vertikal videoda (shorts 1080x1920) kichik tomoni olinadi."""
    w, h = int(f.get("width") or 0), int(f.get("height") or 0)
    p = min(w, h) if w and h else h
    # 1080x1920 -> 1080; 608x1080 kabi notekislar eng yaqin standartga tortiladi
    return min(STANDARD, key=lambda s: abs(s - p)) if p else 0


def best_audio(formats: list[dict]) -> dict | None:
    """Eng yaxshi alohida audio: MP4'ga sig'adigan m4a afzal (birlashtirish qayta kodlashsiz bo'ladi)."""
    cands = [f for f in formats if _has_audio(f) and not _has_video(f) and _direct(f)
             and not str(f.get("format_id", "")).endswith("-drc")]
    if not cands:
        return None
    def rank(f: dict) -> tuple:
        note = str(f.get("format_note", "")).lower()
        return (f.get("ext") == "m4a",
                str(f.get("acodec", "")).startswith("mp4a"),       # AAC — hamma pleyerda o'ynaydi
                int(f.get("audio_channels") or 2) <= 2,             # 5.1 emas, oddiy stereo
                "original" in note or "default" in note,            # dublyaj emas, asl tilda
                float(f.get("abr") or 0))
    return max(cands, key=rank)


def best_video(formats: list[dict], quality: int) -> dict | None:
    """Shu sifatdagi eng yaxshi video (ovozsiz). H.264 afzal — Telegram uni hamma qurilmada o'ynatadi."""
    cands = [f for f in formats if _has_video(f) and not _has_audio(f) and _direct(f) and quality_of(f) == quality]
    if not cands:
        return None
    return max(cands, key=lambda f: (str(f.get("vcodec", "")).startswith("avc1"), f.get("ext") == "mp4",
                                     float(f.get("fps") or 0), float(f.get("tbr") or 0)))


def best_single(formats: list[dict], quality: int | None = None) -> dict | None:
    """Video+ovoz bitta faylda (ffmpeg kerak emas). quality berilsa — faqat shu sifat."""
    cands = [f for f in formats if _has_video(f) and _has_audio(f) and _direct(f)
             and (quality is None or quality_of(f) == quality)]
    return max(cands, key=lambda f: (f.get("ext") == "mp4", quality_of(f), float(f.get("tbr") or 0)),
               default=None)


@dataclass
class Choice:
    key: str                  # tugmadagi kalit: "720" yoki "mp3-320"
    label: str                # «🎬 720p»
    size: int                 # taxminiy bayt (0 — noma'lum)
    fmt: str                  # yt-dlp format satri
    audio_only: bool = False
    kbps: int = 0             # MP3 uchun
    width: int = 0
    height: int = 0
    fps: float = 0


def build_choices(formats: list[dict], duration: float, ffmpeg: bool = True) -> list[Choice]:
    """Videoda mavjud sifatlar ro'yxati (pastdan yuqoriga) + audio variantlar."""
    out: list[Choice] = []
    audio = best_audio(formats)
    asize = _size(audio) if audio else 0
    if ffmpeg and audio:
        for q in sorted({quality_of(f) for f in formats if _has_video(f) and _direct(f)} - {0}):
            v = best_video(formats, q)
            if v is None:
                continue
            fps = float(v.get("fps") or 0)
            name = QUALITY_NAMES.get(q, f"{q}p") + ("60" if fps > 31 and q >= 720 else "")
            vsize = _size(v)
            out.append(Choice(str(q), f"🎬 {name}", vsize + asize if vsize else 0,
                              f"{v['format_id']}+{audio['format_id']}",
                              width=int(v.get("width") or 0), height=int(v.get("height") or 0), fps=fps))
    if not out:
        # ffmpeg yo'q (yoki alohida oqimlar yo'q) — video+ovoz bitta fayldagi formatlar
        for q in sorted({quality_of(f) for f in formats if _has_video(f) and _has_audio(f) and _direct(f)} - {0}):
            s = best_single(formats, q)
            if s is not None:
                out.append(Choice(str(q), f"🎬 {QUALITY_NAMES.get(q, f'{q}p')}", _size(s), str(s["format_id"]),
                                  width=int(s.get("width") or 0), height=int(s.get("height") or 0),
                                  fps=float(s.get("fps") or 0)))
    if audio:
        for key, (label, kbps) in AUDIO.items():
            if kbps and not ffmpeg:
                continue          # MP3 ga o'girish uchun ffmpeg kerak
            size = int(duration * kbps * 1000 / 8) if kbps and duration else asize
            out.append(Choice(key, label, size, str(audio["format_id"]), audio_only=True, kbps=kbps))
    return out


# ---------- video ma'lumoti ----------
@dataclass
class Video:
    id: str
    title: str
    channel: str = ""
    duration: float = 0
    views: int = 0
    date: str = ""            # YYYYMMDD
    thumb: str = ""
    live: bool = False
    choices: list[Choice] = field(default_factory=list)
    fetched: float = field(default_factory=time.time)
    remote: bool = False      # ☁️ GitHub serverida yuklanadi (yt_remote.py) — hajmlar oldindan noma'lum

    def choice(self, key: str) -> Choice | None:
        return next((c for c in self.choices if c.key == key), None)

    def nearest(self, key: str) -> Choice | None:
        """Tanlangan sifat yoki (videoda bo'lmasa) eng yaqin pastrog'i; pastrog'i ham bo'lmasa — eng pasti."""
        if exact := self.choice(key):
            return exact
        if not key.isdigit():
            return None
        videos = [c for c in self.choices if not c.audio_only and c.key.isdigit()]
        lower = [c for c in videos if int(c.key) <= int(key)]
        if lower:
            return max(lower, key=lambda c: int(c.key))
        return min(videos, key=lambda c: int(c.key), default=None)


_cache: dict[str, Video] = {}


def ffmpeg_path() -> str:
    """Tizimdagi ffmpeg; bo'lmasa (masalan Render serverida) — pip'dagi imageio-ffmpeg ichidagi tayyor ffmpeg."""
    if found := shutil.which("ffmpeg"):
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ""


def _js_runtimes() -> dict:
    """YouTube'ning JS tekshiruvi uchun: yt-dlp standart holda faqat Deno'ni qidiradi — Node.js ham qo'shamiz.
    Deno PATH'da bo'lmasa — pip'dagi «deno» paketi (Render serverida shunisi ishlaydi)."""
    out = {}
    for name in ("deno", "node", "bun"):
        path = shutil.which(name)
        if not path and name == "deno":
            try:
                import deno
                path = deno.find_deno_bin()
            except Exception:
                path = None
        if path:
            out[name] = {"path": path}
    return out


# Render → Environment → Secret Files ga «cookies.txt» yuklansa, shu yerda paydo bo'ladi
SECRET_DIR = "/etc/secrets"
SECRET_COOKIES = f"{SECRET_DIR}/cookies.txt"
_TEMP_COOKIES = os.path.join(tempfile.gettempdir(), "anna_yt_cookies.txt")
_b64_written = ""             # YT_COOKIES_B64 dan yozilgan fayl (har chaqiruvda qayta yozilmasin)


def _cookie_like(folder: str) -> list[str]:
    """Papkadagi nomida «cookie» bor .txt fayllar (www.youtube.com_cookies.txt kabi nomlar ham)."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [os.path.join(folder, n) for n in names if "cookie" in n.lower() and n.lower().endswith(".txt")]


def _from_b64() -> str:
    """YT_COOKIES_B64 — cookies.txt ning base64 ko'rinishi (Render Environment'ga bitta qator bo'lib qo'yiladi)."""
    global _b64_written
    raw = config.YT_COOKIES_B64
    if not raw:
        return ""
    if _b64_written and os.path.isfile(_b64_written):
        return _b64_written
    import base64
    try:
        text = base64.b64decode("".join(raw.split()), validate=False).decode("utf-8")
    except Exception:
        log.warning("YT_COOKIES_B64 o'qilmadi — base64 matn to'liq nusxalanmagan bo'lishi mumkin")
        return ""
    with open(_TEMP_COOKIES, "w", encoding="utf-8") as f:
        f.write(text)
    _b64_written = _TEMP_COOKIES
    return _TEMP_COOKIES


def cookie_sources() -> list[str]:
    """Cookie fayli qidiriladigan joylar (tartib bo'yicha)."""
    out = [config.YT_COOKIES,
           # Render'da .env dagi «YT_COOKIES=cookies.txt» qolib ketsa ham Secret File topilsin
           f"{SECRET_DIR}/{os.path.basename(config.YT_COOKIES)}" if config.YT_COOKIES else "",
           SECRET_COOKIES, str(config.BASE_DIR / "cookies.txt")]
    out += _cookie_like(SECRET_DIR) + _cookie_like(str(config.BASE_DIR))
    return [p for p in out if p]


def cookie_file() -> str:
    """YouTube cookie fayli: YT_COOKIES, Render Secret File, loyiha papkasidagi cookies.txt yoki YT_COOKIES_B64.
    yt-dlp cookie'larni yangilab faylga qayta yozadi — Render'dagi fayl faqat o'qiladi, shuning uchun nusxasi
    vaqtinchalik papkaga olinadi."""
    src = next((p for p in cookie_sources() if os.path.isfile(p)), "")
    if not src:
        return _from_b64()
    if os.access(src, os.W_OK) and not src.startswith("/etc/secrets/"):
        return src
    dst = _TEMP_COOKIES
    try:
        if not os.path.isfile(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
            shutil.copyfile(src, dst)       # yangi fayl yuklangan bo'lsa — qaytadan olinadi
        return dst
    except OSError:
        return src


def _base_opts() -> dict:
    opts = {
        "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
        "socket_timeout": 30, "retries": 5, "fragment_retries": 5, "concurrent_fragment_downloads": 4,
        "logger": _QuietLogger(),
    }
    if runtimes := _js_runtimes():
        opts["js_runtimes"] = runtimes
    if ff := ffmpeg_path():
        opts["ffmpeg_location"] = ff        # faylning o'zi: imageio-ffmpeg'dagi nom «ffmpeg-linux-...» bo'ladi
    if cookies := cookie_file():
        opts["cookiefile"] = cookies
    if config.YT_PROXY:
        opts["proxy"] = config.YT_PROXY
    return opts


class _QuietLogger:
    """yt-dlp ichki xabarlari bot logiga (konsolga to'kilmasin)."""

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        log.debug("yt-dlp: %s", msg)

    def error(self, msg):
        log.info("yt-dlp: %s", msg)


def explain(e: Exception) -> str:
    """yt-dlp xatosini odam tushunadigan qilib."""
    text = str(e)
    low = text.lower()
    if isinstance(e, MemoryShort):
        return text
    if "private video" in low:
        return "Bu video yopiq (private)"
    if "sign in to confirm your age" in low or "age-restricted" in low:
        return "Video yosh cheklovli — .env da YT_COOKIES (cookies.txt) ko'rsatilsa ochiladi"
    if "not a bot" in low or "sign in to confirm" in low:
        head = "YouTube «bot emasligingizni tasdiqlang» dedi.\n"
        if not cookie_file():
            try:
                found = ", ".join(sorted(os.listdir(SECRET_DIR))) or "bo'sh"
            except OSError:
                found = "papka yo'q — Secret File qo'shilmagan"
            return head + ("🍪 Cookie TOPILMADI. Render → Environment'ga YT_COOKIES_B64 qo'shing yoki Secret "
                           f"Files'ga cookies.txt yuklang.\n📂 Secret Files ({SECRET_DIR}): {found}")
        return head + ("🍪 Cookie fayli topildi, lekin YouTube uni qabul qilmadi — cookie eskirgan. Inkognito "
                       "oynada YouTube'ga kirib yangi cookies.txt oling va Secret File'ni yangilang")
    if "video unavailable" in low or "has been removed" in low or "does not exist" in low:
        return "Video mavjud emas (o'chirilgan yoki sizning mamlakatingizda yopiq)"
    if "members-only" in low or "join this channel" in low:
        return "Bu video faqat kanal a'zolari uchun"
    if "premieres in" in low or "live event will begin" in low:
        return "Bu video hali boshlanmagan (premyera / jonli efir)"
    if "timed out" in low or "connection" in low or "network" in low:
        return "Internet aloqasida muammo — keyinroq urinib ko'ring"
    first = text.replace("ERROR: ", "").strip().splitlines()[0] if text.strip() else type(e).__name__
    return first[:200]


class MemoryShort(RuntimeError):
    """Serverda bo'sh xotira yetmaydi — YouTube boshlanmadi (bot yiqilmasin)."""


def _check_memory() -> None:
    if problem := memory_problem():
        log.warning("YouTube to'xtatildi: %s", problem)
        raise MemoryShort(problem)


def _probe_sync(vid: str) -> dict:
    with _ytdlp().YoutubeDL({**_base_opts(), "skip_download": True}) as ydl:
        return ydl.extract_info(watch_url(vid), download=False) or {}


async def probe(vid: str, force: bool = False) -> Video:
    """Video ma'lumoti va mavjud sifatlar (kesh bilan). Xatoni yuqoriga uzatadi."""
    cached = _cache.get(vid)
    if cached and not force and time.time() - cached.fetched < CACHE_SECONDS:
        return cached
    async with _sem:                  # Deno bir vaqtda bittadan ishlasin (xotira)
        _check_memory()
        info = await asyncio.to_thread(_probe_sync, vid)
    duration = float(info.get("duration") or 0)
    video = Video(
        id=vid, title=info.get("title") or vid,
        channel=info.get("channel") or info.get("uploader") or "",
        duration=duration, views=int(info.get("view_count") or 0), date=str(info.get("upload_date") or ""),
        thumb=info.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        live=bool(info.get("is_live")),
        choices=build_choices(info.get("formats") or [], duration, bool(ffmpeg_path())),
    )
    _cache[vid] = video
    while len(_cache) > CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    return video


# ---------- kartochka ----------
def human_size(n: float) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.0f} MB" if n >= 100 * 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"
    return f"{max(1, round(n / 1024))} KB"


def human_duration(seconds: float) -> str:
    s = int(seconds)
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def human_views(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f} mlrd"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} mln"
    if n >= 1000:
        return f"{n / 1000:.1f} ming"
    return str(n)


def _date(raw: str) -> str:
    return f"{raw[6:8]}.{raw[4:6]}.{raw[:4]}" if len(raw) == 8 and raw.isdigit() else ""


def too_big(c: Choice) -> bool:
    return bool(c.size) and c.size > config.YT_MAX_MB * 1024 * 1024


def card(video: Video) -> tuple[str, list[list[tuple[str, str]]]]:
    """Kartochka matni (HTML) va tugmalar [[(matn, callback_data)]]."""
    meta = []
    if video.channel:
        meta.append(f"👤 {html.escape(video.channel, quote=False)}")
    if video.duration:
        meta.append(f"⏱ {human_duration(video.duration)}")
    if video.views:
        meta.append(f"👁 {human_views(video.views)}")
    if d := _date(video.date):
        meta.append(f"📅 {d}")
    lines = [f"▶️ <b>{html.escape(video.title[:200], quote=False)}</b>", " · ".join(meta)]
    rows: list[list[tuple[str, str]]] = []
    if video.live:
        lines.append("\n🔴 Bu jonli efir — tugagach yuklab olsa bo'ladi.")
        return "\n".join(lines), [[("🔄 Qayta tekshirish", f"yt:r:{video.id}"), ("✖️ Yopish", f"yt:x:{video.id}")]]
    videos = [c for c in video.choices if not c.audio_only]
    audios = [c for c in video.choices if c.audio_only]
    if not video.choices:
        lines.append("\n😔 Yuklab olinadigan format topilmadi.")
    elif video.remote:
        lines.append("\n<b>Sifatni tanlang</b> 👇\n☁️ GitHub serverida tayyorlanadi (~1 daqiqa). Videoda bu sifat "
                     f"bo'lmasa — eng yaqin pastrog'i. {TG_FILE_MB} MB gacha — fayl, kattasi — Google Drive havolasi.")
    else:
        lines.append("\n<b>Sifatni tanlang</b> 👇 (hajmi taxminiy)")
        if any(too_big(c) for c in video.choices):
            lines.append(f"🚫 — {config.YT_MAX_MB} MB dan katta, Telegram orqali yuborib bo'lmaydi")
        if not ffmpeg_path():
            lines.append("⚠️ ffmpeg o'rnatilmagan — yuqori sifat va MP3 mavjud emas")

    def btn(c: Choice) -> tuple[str, str]:
        size = f" · {human_size(c.size)}" if c.size else ""
        return (("🚫 " if too_big(c) else "") + c.label + size, f"yt:d:{video.id}:{c.key}")

    for i in range(0, len(videos), 2):
        rows.append([btn(c) for c in videos[i:i + 2]])
    if audios:
        rows.append([btn(c) for c in audios])
    rows.append([("✖️ Yopish", f"yt:x:{video.id}")])
    return "\n".join(lines), rows


# ---------- yuklab olish ----------
@dataclass
class Result:
    path: str
    video: Video
    choice: Choice
    thumb: str = ""           # Telegram uchun kichik JPEG (320px), bo'lmasa ""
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
        c, v = self.choice, self.video
        meta = [c.label, human_size(self.size)]
        if v.duration:
            meta.append(f"⏱ {human_duration(v.duration)}")
        lines = [f"▶️ <b>{html.escape(v.title[:300], quote=False)}</b>"]
        if v.channel:
            lines.append(f"👤 {html.escape(v.channel, quote=False)}")
        lines.append(" · ".join(meta))
        lines.append(f"🔗 <a href=\"https://youtu.be/{v.id}\">youtu.be/{v.id}</a>")
        return "\n".join(lines)

    def filename(self) -> str:
        """Telegram'da ko'rinadigan nom: «Video nomi [720p].mp4»."""
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", self.video.title)     # Windows'da taqiqlangan belgilar
        safe = re.sub(r"\s+", " ", safe).strip()[:120] or self.video.id
        ext = os.path.splitext(self.path)[1] or ".mp4"
        tag = self.choice.label.split(" ", 1)[-1]
        return f"{safe} [{tag}]{ext}"


def _labels(choice: Choice) -> dict:
    return {
        "Merger": "🔧 Video va ovoz birlashtirilmoqda",
        "FFmpegExtractAudio": f"🎵 MP3 {choice.kbps} ga o'girilmoqda" if choice.kbps else "🎧 Audio tayyorlanmoqda",
        "EmbedThumbnail": "🖼 Muqova qo'shilmoqda",
        "FFmpegMetadata": "🏷 Ma'lumotlar yozilmoqda",
        "FFmpegVideoRemuxer": "🔧 MP4 ga o'tkazilmoqda",
    }


def _download_sync(video: Video, choice: Choice, out: str, bar) -> str:
    """yt-dlp bilan yuklaydi (alohida oqimda). Tayyor fayl yo'lini qaytaradi."""
    head = "🎵 Audio" if choice.audio_only else f"🎬 {choice.label.split(' ', 1)[-1]}"
    got: dict[str, int] = {}
    expected = choice.size if not choice.kbps else 0     # MP3 hajmi yuklanayotgan m4a'nikidan farq qiladi
    labels = _labels(choice)
    parts = choice.fmt.count("+") + 1

    def hook(d: dict) -> None:
        if bar is None:
            return
        name = d.get("filename") or d.get("tmpfilename") or ""
        if d.get("status") == "downloading":
            got[name] = int(d.get("downloaded_bytes") or 0)
            cur_total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            done = sum(got.values())
            total = expected or (cur_total if parts == 1 else 0)
            if total and done > total:
                total = done
            step = f" ({len(got)}/{parts})" if parts > 1 else ""
            bar.set(f"{head} yuklanmoqda{step}", done / total if total else None, done=done, total=total)
        elif d.get("status") == "finished" and name:
            got[name] = int(d.get("total_bytes") or d.get("downloaded_bytes") or got.get(name, 0))

    def pp_hook(d: dict) -> None:
        if bar is not None and d.get("status") == "started":
            text = labels.get(d.get("postprocessor") or "")
            if text:
                bar.restart()
                bar.set(text, None)

    opts = {
        **_base_opts(),
        "format": choice.fmt,
        "outtmpl": os.path.join(out, "%(id)s.%(ext)s"),
        "progress_hooks": [hook], "postprocessor_hooks": [pp_hook],
        "overwrites": True, "continuedl": False,
    }
    if choice.audio_only:
        if choice.kbps:
            opts["writethumbnail"] = True
            opts["postprocessors"] = [
                {"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"},  # webp -> jpg
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": str(choice.kbps)},
                {"key": "FFmpegMetadata", "add_metadata": True},
                {"key": "EmbedThumbnail"},
            ]
    else:
        opts["merge_output_format"] = "mp4"
    with _ytdlp().YoutubeDL(opts) as ydl:
        info = ydl.extract_info(watch_url(video.id), download=True) or {}
    for item in info.get("requested_downloads") or []:
        path = item.get("filepath")
        if path and os.path.isfile(path):
            return path
    # zaxira: papkadagi eng katta fayl (muqova rasmlari emas)
    files = [os.path.join(out, f) for f in os.listdir(out)
             if not f.endswith((".jpg", ".webp", ".png", ".part", ".ytdl"))]
    if not files:
        raise RuntimeError("fayl topilmadi")
    return max(files, key=os.path.getsize)


def _thumb_sync(url: str, out: str) -> str:
    """Telegram uchun kichik muqova (JPEG, ≤320px). Bo'lmasa ""."""
    ff = ffmpeg_path()
    if not url or not ff:
        return ""
    import httpx
    try:
        r = httpx.get(url, timeout=20, follow_redirects=True)
        r.raise_for_status()
        src = os.path.join(out, "thumb_src")
        with open(src, "wb") as f:
            f.write(r.content)
        dst = os.path.join(out, "thumb.jpg")
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", src, "-vf",
                        "scale='if(gt(iw,ih),320,-2)':'if(gt(iw,ih),-2,320)'", "-frames:v", "1", "-q:v", "4", dst],
                       check=True, timeout=30, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return dst if os.path.isfile(dst) else ""
    except Exception as e:
        log.info("YouTube muqovasi olinmadi (%s)", type(e).__name__)
        return ""


def busy(vid: str, key: str) -> bool:
    return f"{vid}:{key}" in _busy


async def download(vid: str, key: str, bar=None) -> Result:
    """Tanlangan sifatda yuklaydi. Result.cleanup() ni chaqirish — chaqiruvchining ishi.
    Xato bo'lsa — odam tushunadigan matnli RuntimeError."""
    if not available():
        raise RuntimeError("yt-dlp o'rnatilmagan: pip install -U \"yt-dlp[default]\"")
    try:
        video = await probe(vid)
    except Exception as e:
        raise RuntimeError(explain(e)) from e
    choice = video.choice(key)
    if choice is None:
        raise RuntimeError("Bu sifat endi mavjud emas — havolani qaytadan tashlang")
    if too_big(choice):
        raise RuntimeError(f"Fayl juda katta (~{human_size(choice.size)}). Telegram orqali {config.YT_MAX_MB} MB "
                           "gacha yuborsa bo'ladi — pastroq sifatni tanlang")
    tag = f"{vid}:{key}"
    _busy.add(tag)
    tmp = tempfile.mkdtemp(prefix="yt_")
    try:
        if bar is not None and _sem.locked():
            bar.set("⏳ Navbatda — boshqa yuklash tugashini kutyapman", None)
        async with _sem:
            _check_memory()
            if bar is not None:
                bar.set("🔎 YouTube'ga ulanmoqda", None)
            try:
                path = await asyncio.to_thread(_download_sync, video, choice, tmp, bar)
            except Exception as e:
                log.warning("YouTube yuklanmadi: %s", e)
                if "requested format is not available" in str(e).lower():
                    _cache.pop(vid, None)      # formatlar o'zgargan — keyingi safar qaytadan olinadi
                    raise RuntimeError("Bu sifat endi mavjud emas — havolani qaytadan tashlang") from e
                raise RuntimeError(explain(e)) from e
        size = os.path.getsize(path)
        if size > config.YT_MAX_MB * 1024 * 1024:
            raise RuntimeError(f"Fayl juda katta ({human_size(size)}) — pastroq sifatni tanlang")
        thumb = await asyncio.to_thread(_thumb_sync, video.thumb, tmp)
        return Result(path, video, choice, thumb, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        _busy.discard(tag)
