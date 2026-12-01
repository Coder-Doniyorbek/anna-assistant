"""☁️ YouTube GitHub orqali: kartochka (oEmbed), workflow buyrug'i, ishchi ko'rsatkichi (tarmoqsiz)."""
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

import config
import youtube
import yt_remote
import yt_worker
from conftest import run

ROOT = Path(__file__).resolve().parent.parent


def mock_http(monkeypatch, handler):
    """yt_remote ichidagi httpx.AsyncClient — tarmoq o'rniga handler."""
    real = httpx.AsyncClient
    seen = []

    def factory(*a, **kw):
        kw.pop("follow_redirects", None)
        return real(transport=httpx.MockTransport(lambda req: seen.append(req) or handler(req)), **kw)

    monkeypatch.setattr(yt_remote.httpx, "AsyncClient", factory)
    return seen


@pytest.fixture(autouse=True)
def github(monkeypatch):
    monkeypatch.setattr(config, "YT_GITHUB_TOKEN", "ghp_test")
    monkeypatch.setattr(config, "YT_GITHUB_REPO", "egasi/repo")
    monkeypatch.setattr(config, "YT_GITHUB_REF", "main")
    monkeypatch.setattr(yt_remote, "_sent", {})
    youtube._cache.clear()


def test_enabled_only_with_token(monkeypatch):
    assert yt_remote.enabled()
    monkeypatch.setattr(config, "YT_GITHUB_TOKEN", "")
    assert not yt_remote.enabled()


def test_probe_uses_oembed_without_ytdlp(monkeypatch):
    seen = mock_http(monkeypatch, lambda req: httpx.Response(200, json={"title": "Qo'shiq", "author_name": "Kanal"}))
    video = run(yt_remote.probe("dQw4w9WgXcQ"))
    assert video.remote and video.title == "Qo'shiq" and video.channel == "Kanal"
    assert "oembed" in str(seen[0].url)
    keys = [c.key for c in video.choices]
    assert keys[:3] == ["144", "360", "480"] and "2160" in keys and keys[-3:] == ["mp3-320", "mp3-128", "m4a"]
    text, rows = youtube.card(video)
    assert "GitHub serverida" in text and "Google Drive" in text and "hajmi taxminiy" not in text
    assert all(" · " not in t for row in rows for t, _ in row)               # hajm noma'lum — ko'rsatilmaydi


def test_probe_missing_video(monkeypatch):
    mock_http(monkeypatch, lambda req: httpx.Response(404))
    with pytest.raises(RuntimeError, match="topilmadi"):
        run(yt_remote.probe("dQw4w9WgXcQ"))


def test_probe_embed_disabled_still_gives_card(monkeypatch):
    mock_http(monkeypatch, lambda req: httpx.Response(401))
    video = run(yt_remote.probe("dQw4w9WgXcQ"))
    assert video.title == "dQw4w9WgXcQ" and video.choices


def test_dispatch_sends_workflow(monkeypatch):
    seen = mock_http(monkeypatch, lambda req: httpx.Response(204))
    run(yt_remote.dispatch("dQw4w9WgXcQ", "720", 5626042722, 77))
    req = seen[0]
    assert str(req.url) == "https://api.github.com/repos/egasi/repo/actions/workflows/youtube.yml/dispatches"
    assert req.headers["authorization"] == "Bearer ghp_test"
    assert json.loads(req.content) == {"ref": "main", "inputs": {"vid": "dQw4w9WgXcQ", "key": "720",
                                                                 "chat": "5626042722", "msg": "77"}}
    assert yt_remote.recently_sent("dQw4w9WgXcQ", "720") and not yt_remote.recently_sent("dQw4w9WgXcQ", "480")


@pytest.mark.parametrize("status,part", [(401, "tokeni yaroqsiz"), (404, "Actions: Read and write"),
                                         (403, "ruxsat bermadi"), (500, "500")])
def test_dispatch_errors_are_readable(monkeypatch, status, part):
    mock_http(monkeypatch, lambda req: httpx.Response(status, text="{}"))
    with pytest.raises(RuntimeError, match=part):
        run(yt_remote.dispatch("dQw4w9WgXcQ", "720", 1, 2))
    assert not yt_remote.recently_sent("dQw4w9WgXcQ", "720")


@pytest.mark.parametrize("vid,key", [("bad", "720"), ("dQw4w9WgXcQ", "720;rm"), ("dQw4w9WgXcQ", "../x")])
def test_dispatch_rejects_bad_input(monkeypatch, vid, key):
    seen = mock_http(monkeypatch, lambda req: httpx.Response(204))
    with pytest.raises(RuntimeError):
        run(yt_remote.dispatch(vid, key, 1, 2))
    assert seen == []


# ---------- tanlangan sifat videoda bo'lmasa ----------
def make(keys):
    v = youtube.Video(id="x" * 11, title="t")
    v.choices = [youtube.Choice(k, k, 0, "", audio_only=not k.isdigit()) for k in keys]
    return v


@pytest.mark.parametrize("keys,want,got", [
    (["144", "240", "360", "mp3-128"], "720", "360"),      # eng yaqin pastrog'i
    (["144", "720", "1080"], "720", "720"),                # aynan o'zi
    (["480", "720"], "144", "480"),                        # pastrog'i yo'q — eng pasti
    (["144", "mp3-128"], "mp3-128", "mp3-128"),
    (["144"], "mp3-320", None),
])
def test_nearest_quality(keys, want, got):
    c = make(keys).nearest(want)
    assert (c.key if c else None) == got


# ---------- GitHub ishchisi ----------
def test_worker_bar_text():
    bar = yt_worker.Bar(None, 1, "Qo'shiq <b>", "mp3-320")
    bar.set("🎬 720p yuklanmoqda", 0.5, done=5 * 1024 * 1024, total=10 * 1024 * 1024)
    text = bar.build()
    assert "<code>▰▰▰▰▰▰▱▱▱▱▱▱</code>" in text and " · 50%" in text and "5.0 MB / 10.0 MB" in text
    assert "Qo'shiq &lt;b&gt;" in text and "🎵 MP3 320 kbps · ☁️ GitHub serveri" in text
    assert "✅ Navbat › ✅ Tahlil › " in text and "<b>Yuklash</b>" in text and "▫️ Ishlov" in text


def test_worker_bar_stages_follow_status_text():
    bar = yt_worker.Bar(None, 1, "x", "720")
    assert bar.stage == 1                                          # server ishga tushdi — tahlil
    for text, stage in [("🎬 720p yuklanmoqda (1/2)", 2), ("🔧 Video va ovoz birlashtirilmoqda", 3),
                        ("📤 Telegram'ga yuborilmoqda (5 MB)", 4), ("☁️ Google Drive'ga yuklanmoqda (90 MB)", 4)]:
        bar.set(text, None)
        assert bar.stage == stage, text
    assert "<code>" in bar.build() and " · <code>0:0" in bar.build()     # foiz yo'q — taymer va kometa


def _runs(*items):
    return {"workflow_runs": [dict(display_title=t, created_at=c, status=s, conclusion=k, html_url=u)
                              for t, c, s, k, u in items]}


def test_find_run_picks_matching_fresh_run(monkeypatch):
    seen = mock_http(monkeypatch, lambda req: httpx.Response(200, json=_runs(
        ("YouTube dQw4w9WgXcQ · 720", "2026-12-01T07:00:00Z", "completed", "success", "old"),       # eski
        ("YouTube aaaaaaaaaaa · 720", "2026-12-01T08:00:30Z", "queued", None, "other"),             # boshqa video
        ("YouTube dQw4w9WgXcQ · 720", "2026-12-01T08:00:05Z", "in_progress", None, "mine"))))
    since = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc).timestamp()
    got = run(yt_remote.find_run("dQw4w9WgXcQ", "720", since))
    assert got == {"status": "in_progress", "conclusion": "", "url": "mine"}
    assert "/actions/workflows/youtube.yml/runs" in str(seen[0].url)
    assert seen[0].headers["authorization"] == "Bearer ghp_test"


@pytest.mark.parametrize("status", [403, 500])
def test_find_run_errors_are_quiet(monkeypatch, status):
    mock_http(monkeypatch, lambda req: httpx.Response(status, text="{}"))
    assert run(yt_remote.find_run("dQw4w9WgXcQ", "720", 0)) is None


def test_run_title_matches_workflow():
    text = (ROOT / ".github" / "workflows" / "youtube.yml").read_text(encoding="utf-8")
    assert 'run-name: "YouTube ${{ inputs.vid }} · ${{ inputs.key }}"' in text
    assert yt_remote.run_title("v", "k") == "YouTube v · k"


def test_worker_rejects_bad_env(monkeypatch):
    for k, v in {"VID": "dQw4w9WgXcQ", "KEY": "720; echo", "CHAT": "1", "MSG": "", "BOT_TOKEN": "x"}.items():
        monkeypatch.setenv(k, v)
    assert yt_worker.main() == 2
    monkeypatch.setenv("KEY", "720")
    monkeypatch.setenv("BOT_TOKEN", "")
    assert yt_worker.main() == 2


def test_workflow_passes_inputs_only_via_env():
    """Kirishlar run: buyrug'iga to'g'ridan-to'g'ri qo'yilmasin (buyruq in'ektsiyasi bo'lmasin)."""
    text = (ROOT / ".github" / "workflows" / "youtube.yml").read_text(encoding="utf-8")
    runs = [line for line in text.splitlines() if line.strip().startswith("run:")]
    assert runs and all("${{" not in line for line in runs)
    assert "workflow_dispatch" in text and "python yt_worker.py" in text
    for name in ("BOT_TOKEN", "YT_COOKIES_B64", "GOOGLE_OAUTH_REFRESH_TOKEN"):
        assert f"secrets.{name}" in text
