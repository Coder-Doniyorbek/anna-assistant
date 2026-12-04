"""🎬 YouTube yuklash ko'rsatkichining yagona premium ko'rinishi (matnli xabar, HTML).

Uch joy bir xil ko'rinadi: bot (navbat kutish, lokal yuklash) va GitHub ishchisi (yt_worker.py).
Sof funksiyalar — faqat standart kutubxona, shuning uchun ishchi ham bemalol import qiladi.

    ⠹ Yuklab olinmoqda · 47%
    ▶️ Qo'shiq nomi
    🎵 MP3 320 kbps · ☁️ GitHub serveri

    ▰▰▰▰▰▰▱▱▱▱▱▱
    4.2 / 9.1 MB · 2.4 MB/s · ~3 s

    ✅ Navbat › ✅ Tahlil › ⠹ Yuklash › ▫️ Ishlov › ▫️ Yuborish
"""
import html

SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
BAR_LEN = 12
COMET_LEN = 4
FULL, EMPTY = "▰", "▱"
STEPS = ("Navbat", "Tahlil", "Yuklash", "Ishlov", "Yuborish")
NAVBAT, TAHLIL, YUKLASH, ISHLOV, YUBORISH = range(len(STEPS))

# Bosqichni mavjud holat matnlaridan topamiz (youtube.py ga tegmasdan). Tartib muhim: «Drive'ga yuklanmoqda»
# — yuborish, «yuklanmoqda» emas.
_STAGE_WORDS = (
    (YUBORISH, ("yuborilmoqda", "drive")),
    (ISHLOV, ("birlashtir", "o'girilmoqda", "audio tayyorlanmoqda", "muqova", "yozilmoqda", "o'tkazilmoqda")),
    (YUKLASH, ("yuklanmoqda",)),
    (TAHLIL, ("ulanmoqda", "ma'lumot", "ishga tushdi", "tayyorlanmoqda")),
    (NAVBAT, ("navbat",)),
)


def stage_of(text: str | None) -> int | None:
    """Holat matnidan bosqich raqami; tanilmasa None (oldingisi qoladi)."""
    low = (text or "").lower()
    for stage, words in _STAGE_WORDS:
        if any(w in low for w in words):
            return stage
    return None


def spin(tick: int) -> str:
    return SPIN[tick % len(SPIN)]


def bar(fraction: float) -> str:
    n = max(0, min(BAR_LEN, round(fraction * BAR_LEN)))
    return FULL * n + EMPTY * (BAR_LEN - n)


def comet(tick: int) -> str:
    """Foiz noma'lum: 4 katakli yorug' bo'lak chapdan o'ngga suzib o'tadi (kirib-chiqib)."""
    head = tick % (BAR_LEN + COMET_LEN)
    return "".join(FULL if head - COMET_LEN < i <= head else EMPTY for i in range(BAR_LEN))


def clock(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"


def key_label(key: str) -> str:
    """«mp3-320» → «🎵 MP3 320 kbps», «720» → «🎬 720p»."""
    if key.startswith("mp3-"):
        return f"🎵 MP3 {key[4:]} kbps"
    if key == "m4a":
        return "🎧 M4A audio"
    return f"🎬 {key}p" if key.isdigit() else key


def stepper(stage: int, tick: int = 0, failed: bool = False) -> str:
    parts = []
    for i, name in enumerate(STEPS):
        if i < stage:
            parts.append(f"✅ {name}")
        elif i == stage:
            parts.append(f"{'❌' if failed else spin(tick)} <b>{name}</b>")
        else:
            parts.append(f"▫️ {name}")
    return " › ".join(parts)


def _esc(text: str, limit: int = 120) -> str:
    return html.escape((text or "")[:limit], quote=False)


def card(text: str, title: str = "", meta: str = "", stage: int = NAVBAT, tick: int = 0,
         fraction: float | None = None, stats: str = "", elapsed: float | None = None) -> str:
    """To'liq ko'rsatkich xabari (parse_mode=html). Foiz ma'lum bo'lsa bar, bo'lmasa kometa."""
    head = f"{spin(tick)} <b>{_esc(text, 200)}</b>"
    if fraction is not None:
        head += f" · {min(100, max(0, round(fraction * 100)))}%"
    elif elapsed is not None:
        head += f" · <code>{clock(elapsed)}</code>"
    lines = [head]
    if title:
        lines.append(f"▶️ <i>{_esc(title)}</i>")
    if meta:
        lines.append(_esc(meta, 200))
    lines.append("")
    lines.append(f"<code>{bar(fraction) if fraction is not None else comet(tick)}</code>")
    if stats:
        lines.append(_esc(stats, 200))
    lines.append("")
    lines.append(stepper(stage, tick))
    return "\n".join(lines)


def error_card(reason: str, title: str = "", stage: int | None = None, icon: str = "❌",
               head: str = "Yuklanmadi") -> str:
    lines = [f"{icon} <b>{_esc(head, 100)}</b>"]
    if title:
        lines.append(f"▶️ <i>{_esc(title)}</i>")
    lines += ["", _esc(reason, 1500)]
    if stage is not None:
        lines += ["", stepper(stage, failed=True)]
    return "\n".join(lines)
