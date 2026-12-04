"""☁️ GitHub Actions ishchisi: YouTube videoni yuklab, egasiga yuboradi (.github/workflows/youtube.yml).

Render serveri (512 MB) YouTube'ning JS tekshiruvini ko'tarolmaydi — og'ir ish shu yerda, GitHub'ning bepul
serverida bajariladi. Bot «⏳» xabarini yuborib, uning id sini beradi; ishchi o'sha xabarni jonli yangilab turadi:
foiz, hajm, tezlik. Natija:
  • 49 MB gacha — fayl Telegram'ga (video — video bo'lib, MP3 — musiqa bo'lib, muqova bilan);
  • kattasi — Google Drive'ning «YouTube» papkasiga, botga havolasi.

Muhit o'zgaruvchilari (workflow beradi): VID, KEY, CHAT, MSG; maxfiylari: BOT_TOKEN, YT_COOKIES_B64,
GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, GOOGLE_OAUTH_REFRESH_TOKEN, GOOGLE_DRIVE_ROOT_FOLDER_ID.
Repo ochiq — loglarga maxfiy narsa yozilmaydi (GitHub ham ularni yashiradi).
"""
import asyncio
import logging
import os
import re
import sys
import time

import httpx

import gdrive
import youtube
import yt_look

log = logging.getLogger("yt_worker")
MB = 1024 * 1024
EDIT_EVERY = 2.5               # Telegram cheklovi: bitta xabarni juda tez-tez tahrirlab bo'lmaydi
VID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
KEY_RE = re.compile(r"^(?:\d{3,4}|mp3-320|mp3-128|m4a)$")


class Telegram:
    """Bot API (HTTP) — ishchi faqat yuboradi, yangilanishlarni o'qimaydi (asosiy botga xalaqit bermaydi)."""

    def __init__(self, token: str, chat: int) -> None:
        self.api = f"https://api.telegram.org/bot{token}"
        self.chat = chat
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(30, write=600, read=600))

    async def call(self, method: str, data: dict | None = None, files: dict | None = None) -> dict:
        for _ in range(3):
            r = await self.http.post(f"{self.api}/{method}", data=data, files=files)
            body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if body.get("ok"):
                return body.get("result") or {}
            wait = (body.get("parameters") or {}).get("retry_after")
            if r.status_code == 429 and wait and not files:
                await asyncio.sleep(min(int(wait), 30))
                continue
            raise RuntimeError(f"Telegram: {body.get('description') or r.status_code}")
        raise RuntimeError("Telegram: juda ko'p so'rov")

    async def send(self, text: str, buttons: list | None = None) -> int:
        data = {"chat_id": self.chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
        if buttons:
            import json
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        return int((await self.call("sendMessage", data)).get("message_id") or 0)

    async def edit(self, msg: int, text: str) -> None:
        try:
            await self.call("editMessageText", {"chat_id": self.chat, "message_id": msg, "text": text,
                                                "parse_mode": "HTML", "disable_web_page_preview": "true"})
        except RuntimeError as e:
            if "not modified" not in str(e):
                log.info("Ko'rsatkich yangilanmadi: %s", e)

    async def delete(self, msg: int) -> None:
        try:
            await self.call("deleteMessage", {"chat_id": self.chat, "message_id": msg})
        except RuntimeError:
            pass

    async def send_file(self, res: youtube.Result) -> None:
        """Video — video bo'lib (Telegram'da o'ynaydi), audio — musiqa bo'lib; bo'lmasa — hujjat."""
        c, v = res.choice, res.video
        data = {"chat_id": self.chat, "caption": res.caption(), "parse_mode": "HTML",
                "duration": str(int(v.duration or 0))}
        if c.audio_only:
            method, field = "sendAudio", "audio"
            data.update(title=v.title[:200], performer=v.channel[:100])
        else:
            method, field = "sendVideo", "video"
            data.update(width=str(c.width or 0), height=str(c.height or 0), supports_streaming="true")
        for attempt in (method, "sendDocument"):
            key = field if attempt == method else "document"
            with open(res.path, "rb") as f:
                files = {key: (res.filename(), f)}
                thumb = open(res.thumb, "rb") if res.thumb else None
                try:
                    if thumb:
                        files["thumbnail"] = ("thumb.jpg", thumb, "image/jpeg")
                    await self.call(attempt, data if attempt == method else
                                    {k: data[k] for k in ("chat_id", "caption", "parse_mode")}, files)
                    return
                except RuntimeError as e:
                    if attempt == "sendDocument":
                        raise
                    log.info("%s o'tmadi (%s) — hujjat qilib yuboriladi", method, e)
                finally:
                    if thumb:
                        thumb.close()


class Bar:
    """youtube.download ko'rsatkichi (set/restart) — holat Telegram xabarida, har EDIT_EVERY soniyada.
    Ko'rinish — yt_look.card (bot bilan bir xil premium uslub)."""

    def __init__(self, tg: Telegram, msg: int, title: str, key: str = "") -> None:
        self.tg, self.msg, self.title = tg, msg, title
        self.meta = f"{yt_look.key_label(key)} · ☁️ GitHub serveri" if key else "☁️ GitHub serveri"
        self.text, self.fraction, self.done, self.total = "GitHub serveri ishga tushdi", None, 0, 0
        self.stage = yt_look.TAHLIL
        self.speed, self._last, self._tick, self._shown = 0.0, None, 0, ""
        self._start = time.monotonic()

    def set(self, text=None, fraction=None, done: int = 0, total: int = 0) -> None:
        if text is not None:
            self.text = text
            stage = yt_look.stage_of(text)
            if stage is not None:
                self.stage = stage
        self.fraction, self.total = fraction, total
        if done:
            now = time.monotonic()
            if self._last and now - self._last[0] >= 0.5 and done > self._last[1]:
                fresh = (done - self._last[1]) / (now - self._last[0])
                self.speed = fresh if not self.speed else 0.6 * self.speed + 0.4 * fresh
                self._last = (now, done)
            elif not self._last:
                self._last = (now, done)
        self.done = done

    def restart(self) -> None:
        self.speed, self._last, self.done, self.total = 0.0, None, 0, 0

    def stats(self) -> str:
        bits = []
        if self.done:
            bits.append(f"{youtube.human_size(self.done)} / {youtube.human_size(self.total)}" if self.total
                        else youtube.human_size(self.done))
        if self.speed:
            bits.append(f"{youtube.human_size(self.speed)}/s")
            if self.total and self.done < self.total:
                left = int((self.total - self.done) / self.speed)
                bits.append(f"~{left // 60} daq {left % 60} s" if left >= 60 else f"~{max(1, left)} s")
        return " · ".join(bits)

    def build(self) -> str:
        elapsed = time.monotonic() - self._start if self.fraction is None and not self.done else None
        return yt_look.card(self.text, self.title, self.meta, self.stage, self._tick, self.fraction,
                            self.stats(), elapsed)

    async def loop(self) -> None:
        while True:
            text = self.build()
            self._tick += 1
            if text != self._shown:
                await self.tg.edit(self.msg, text)
                self._shown = text
            await asyncio.sleep(EDIT_EVERY)


def _mime(path: str) -> str:
    return {".mp4": "video/mp4", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".webm": "video/webm",
            ".mkv": "video/x-matroska"}.get(os.path.splitext(path)[1].lower(), "application/octet-stream")


async def to_drive(res: youtube.Result) -> str:
    folder = await gdrive.ensure_folder("YouTube")
    meta = await gdrive.upload(res.filename(), path=res.path, mime=_mime(res.path), parent=folder)
    return meta.get("webViewLink") or f"https://drive.google.com/file/d/{meta['id']}/view"


async def run(vid: str, key: str, chat: int, msg: int, token: str) -> int:
    tg = Telegram(token, chat)
    if not msg:
        msg = await tg.send("⏳ ☁️ GitHub serveri ishga tushdi")
    bar = Bar(tg, msg, vid, key)
    ticker = asyncio.create_task(bar.loop())
    res = None
    try:
        bar.set("🔎 YouTube'dan ma'lumot olinmoqda", None)
        try:
            video = await youtube.probe(vid)
        except Exception as e:
            raise RuntimeError(youtube.explain(e)) from e
        bar.title = video.title
        choice = video.nearest(key)
        if choice is None:
            raise RuntimeError("Bu videoda yuklab olinadigan format topilmadi")
        res = await youtube.download(vid, choice.key, bar)
        size = res.size
        note = "" if choice.key == key else f"\nℹ️ {key}p videoda yo'q — {choice.label} yuborildi"
        bar.restart()
        if size <= youtube.TG_FILE_MB * MB:
            bar.set(f"📤 Telegram'ga yuborilmoqda ({youtube.human_size(size)})", None)
            await tg.send_file(res)
            if note:
                await tg.send(note.strip())
        else:
            if not gdrive.enabled():
                raise RuntimeError(f"Fayl {youtube.human_size(size)} — Telegram'ga {youtube.TG_FILE_MB} MB gacha "
                                   "yuborsa bo'ladi, Google Drive esa GitHub Secrets'da sozlanmagan")
            bar.set(f"☁️ Google Drive'ga yuklanmoqda ({youtube.human_size(size)})", None)
            link = await to_drive(res)
            await tg.send(f"{res.caption()}\n\n☁️ Fayl katta ({youtube.human_size(size)}) — Google Drive'ga "
                          f"joylandi (📁 YouTube papkasi).{note}",
                          buttons=[[{"text": "☁️ Google Drive'da ochish", "url": link}]])
        ticker.cancel()
        await tg.delete(msg)
        log.info("Tayyor: %s %s (%s)", vid, choice.key, youtube.human_size(size))
        return 0
    except Exception as e:
        ticker.cancel()
        reason = str(e) if isinstance(e, RuntimeError) else youtube.explain(e)
        if isinstance(e, gdrive.DriveError):
            reason = "Google Drive: " + gdrive.explain(e)
        log.error("Yuklanmadi: %s", reason)
        await tg.edit(msg, yt_look.error_card(reason, bar.title, bar.stage))
        return 0              # egasiga Telegram'da aytildi — GitHub «failed» xati yubormasin
    finally:
        if res is not None:
            res.cleanup()
        await tg.http.aclose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)      # so'rov manzillarida bot tokeni bor
    vid, key = os.getenv("VID", "").strip(), os.getenv("KEY", "").strip()
    chat, msg = os.getenv("CHAT", "").strip(), os.getenv("MSG", "").strip()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not (VID_RE.match(vid) and KEY_RE.match(key) and chat.lstrip("-").isdigit() and (not msg or msg.isdigit())):
        log.error("Noto'g'ri kirish: vid/key/chat/msg")
        return 2
    if not token:
        log.error("BOT_TOKEN GitHub Secrets'da yo'q")
        return 2
    return asyncio.run(run(vid, key, int(chat), int(msg or 0), token))


if __name__ == "__main__":
    sys.exit(main())
