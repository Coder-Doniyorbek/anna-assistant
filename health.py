"""Holat nazorati: baza (Google Drive), OpenAI, VoiceLab va Telegram'ni muntazam tekshiradi.

Biror qism ishdan chiqsa yoki qayta tiklansa — nazorat botiga BIR MARTA xabar yuboradi
(har tekshiruvda takrorlamaydi).
"""
import asyncio
import itertools
import logging

import ai
import config
import storage
import voicelab

log = logging.getLogger("health")

OPENAI_EVERY = 6  # OpenAI har 6-tekshiruvda (standart: 30 daqiqada) — keraksiz so'rov qilmaslik uchun
MEMORY_WARN_MB = 400       # server limiti aniqlanmasa shundan oshsa ogohlantiriladi (aks holda — limitning 80 %i)
MEMORY_ALERT_EVERY = 3600  # bir xil ogohlantirish shuncha soniyada bir marta


def memory_mb() -> float:
    """Dastur ishlatayotgan xotira (MB). Linux'da /proc dan, aniqlanmasa 0.
    Render'da dastur xotira chegarasidan oshsa, servis logga xato yozmasdan qayta ishga tushadi —
    shuning uchun buni o'zimiz kuzatamiz."""
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak / 1024          # Linux: kilobayt
    except Exception:
        return 0.0


def trim_memory() -> None:
    """Og'ir ishdan keyin bo'shagan xotirani tizimga qaytaradi: gc + glibc malloc_trim (Linux).
    Python/glibc bo'shatilgan xotirani o'zida ushlab turadi — busiz RSS cho'qqidan pastga tushmaydi."""
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass                        # Windows/macOS yoki musl — shunchaki o'tkazib yuboramiz


M_ARENA_MAX = -8            # glibc mallopt parametri (MALLOC_ARENA_MAX muhit o'zgaruvchisi bilan bir xil)


def limit_malloc_arenas(arenas: int = 2) -> bool:
    """glibc har bir oqim (thread) uchun alohida xotira «arenasi» ochadi va bo'shaganini qaytarmaydi —
    asyncio.to_thread ishlatilganda RSS keraksiz o'sadi. Ishga tushishda arenalar sonini cheklaymiz
    (serverda MALLOC_ARENA_MAX=2 qo'yish bilan bir xil). MALLOC_ARENA_MAX qo'lda berilgan bo'lsa — tegmaymiz.
    Linux/glibc bo'lmasa (Windows, musl) — jim o'tadi. Qo'llangan bo'lsa True."""
    import os
    if os.environ.get("MALLOC_ARENA_MAX"):
        return False
    try:
        import ctypes
        return bool(ctypes.CDLL("libc.so.6").mallopt(M_ARENA_MAX, arenas))
    except Exception:
        return False


def biggest_collections(n: int = 5, sample: int = 200) -> list[tuple[str, int, float]]:
    """Xotiradagi eng katta kolleksiyalar: (nom, hujjatlar soni, taxminiy hajm MB).
    Hajm — tasodifiy bo'lmagan namunaning (har k-hujjat) JSON uzunligidan hisoblanadi; Python'da
    haqiqiy RAM bundan ~3-5 barobar ko'p, lekin qaysi kolleksiya «og'ir»ligini solishtirish uchun yetadi."""
    try:
        import drivedb
        db = storage._real_db()
    except Exception:
        return []
    out = []
    for name, coll in list(db._colls.items()):
        docs = coll._docs
        count = len(docs)
        if not count:
            continue
        step = max(1, count // sample)
        total = taken = 0
        picked = itertools.islice(docs.values(), 0, None, step)
        for i, doc in enumerate(itertools.islice(picked, sample)):
            try:
                total += len(drivedb.dumps(doc))
            except Exception:
                total += 200
            taken = i + 1
        out.append((name, count, (total / max(taken, 1)) * count / 1048576))
    out.sort(key=lambda r: -r[2])
    return out[:n]


def collections_note(n: int = 5) -> str:
    rows = biggest_collections(n)
    if not rows:
        return ""
    return "\n".join(f"  • {name}: {count:,} ta (~{mb:.1f} MB)".replace(",", " ") for name, count, mb in rows)


def _read_mb(path: str) -> float | None:
    """cgroup faylidan baytlarni MB qilib o'qiydi. «max» yoki juda katta son (cheklov yo'q) — None."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
    except OSError:
        return None
    if not raw.isdigit():
        return None             # cgroup v2: «max» — cheklov yo'q
    mb = int(raw) / 1048576
    return mb if 0 < mb < 1 << 30 else None   # cgroup v1: cheklovsizda ~8 EB qaytaradi


def memory_limit_mb() -> float | None:
    """Serverning (konteynerning) xotira chegarasi, MB. Docker/cgroup cheklovi bo'lmasa — mashinaning
    umumiy RAM'i (/proc/meminfo). Aniqlanmasa (Windows) — None."""
    for path in ("/sys/fs/cgroup/memory.max",                       # cgroup v2
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):    # cgroup v1
        mb = _read_mb(path)
        if mb:
            return mb
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def memory_warn_mb() -> float:
    """Ogohlantirish chegarasi: server limitining 80 %i (limit aniqlanmasa — MEMORY_WARN_MB)."""
    limit = memory_limit_mb()
    return limit * 0.8 if limit else MEMORY_WARN_MB


def memory_note() -> str:
    mb = memory_mb()
    if not mb:
        return "aniqlanmadi"
    limit = memory_limit_mb()
    if not limit:
        return f"{mb:.0f} MB"
    return f"{mb:.0f} MB / {limit:.0f} MB ({mb / limit * 100:.0f}%)"


class Monitor:
    def __init__(self, user, alert) -> None:
        self.user = user
        self.alert = alert          # async alert(text)
        self.state: dict[str, bool] = {}
        self.round = 0
        self.memory = 0.0           # oxirgi o'lchangan xotira (MB)
        self._mem_alert = 0.0

    async def _check_mongo(self) -> str | None:
        try:
            await asyncio.wait_for(storage.ping(), timeout=15)
            return None
        except Exception as e:
            return type(e).__name__

    async def _check_openai(self) -> str | None:
        try:
            return await asyncio.wait_for(ai.check_key(), timeout=30)
        except Exception as e:
            return type(e).__name__

    async def _check_voicelab(self) -> str | None:
        try:
            return await asyncio.wait_for(voicelab.check_key(), timeout=30)
        except Exception as e:
            return type(e).__name__

    async def _check_telegram(self) -> str | None:
        return None if self.user.is_connected() else "ulanish uzilgan"

    async def _check_memory(self) -> None:
        """Xotira chegaraga yaqinlashsa ogohlantiradi: server dasturni jim o'ldirib qayta ishga tushiradi."""
        import time
        self.memory = memory_mb()
        warn = memory_warn_mb()         # server limitining 80 %i (aniqlanmasa — MEMORY_WARN_MB)
        if self.memory < warn:
            return
        before = self.memory
        trim_memory()                   # avval o'zimiz tozalab ko'ramiz — ko'pincha shuning o'zi yetadi
        self.memory = memory_mb() or before
        if self.memory < warn:
            log.info("Xotira tozalandi: %.0f -> %.0f MB", before, self.memory)
            return
        if time.time() - self._mem_alert < MEMORY_ALERT_EVERY:
            return
        self._mem_alert = time.time()
        log.warning("Xotira sarfi yuqori: %.0f MB", self.memory)
        await self._safe_alert(
            f"🧠 Xotira sarfi yuqori: {memory_note()} (avtomatik tozalashdan keyin ham).\n"
            "Server chegarasi oshsa, dastur logga xato yozmasdan "
            "qayta ishga tushadi. Odatiy sarf ~300-350 MB (kutubxonalar + Telegram/Instagram ulanishlari); "
            "undan oshsa — odatda og'ir ish (media bilan HTML eksport, YouTube, Instagram media) paytidagi cho'qqi. "
            "Kamaytirish: server Environment'ida MALLOC_ARENA_MAX=2, IG_HTML_MEDIA_MB=20; "
            "oxirgi chora — INSTAGRAM_ENABLED=false. HOT_DAYS (cold.py) faqat quyidagi arxiv kolleksiyalari "
            "katta bo'lsa yordam beradi."
            + (f"\n\nEng katta kolleksiyalar (JSON hajmi):\n{note}" if (note := collections_note()) else ""))

    async def check_once(self) -> dict[str, str | None]:
        self.round += 1
        await self._check_memory()
        results = {"Baza (Drive)": await self._check_mongo(), "Telegram": await self._check_telegram()}
        if self.round == 1 or self.round % OPENAI_EVERY == 0:
            results["OpenAI"] = await self._check_openai()
            if voicelab.enabled():
                results["VoiceLab"] = await self._check_voicelab()
        for name, problem in results.items():
            ok = problem is None
            before = self.state.get(name)
            self.state[name] = ok
            if before is None and ok:
                continue  # birinchi tekshiruv va hammasi joyida — xabar shart emas
            if before is not False and not ok:
                log.error("%s ishlamayapti: %s", name, problem)
                await self._safe_alert(f"❌ {name} ishlamayapti: {problem}")
            elif before is False and ok:
                log.info("%s tiklandi", name)
                await self._safe_alert(f"✅ {name} qayta ishlayapti")
        return results

    async def _safe_alert(self, text: str) -> None:
        try:
            await self.alert(text)
        except Exception:
            log.warning("Ogohlantirish yuborilmadi: %s", text)

    async def run(self) -> None:
        while True:
            try:
                await self.check_once()
            except Exception:
                log.exception("Holat tekshiruvida xato")
            await asyncio.sleep(config.HEALTH_CHECK_SECONDS)

    def summary(self) -> str:
        if not self.state:
            return "hali tekshirilmadi"
        return ", ".join(f"{'✅' if ok else '❌'} {name}" for name, ok in self.state.items())
