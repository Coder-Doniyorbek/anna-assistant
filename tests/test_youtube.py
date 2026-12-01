"""▶️ YouTube'dan yuklash: havolalar, sifatlar ro'yxati, kartochka, widget mavzusi (tarmoqsiz)."""
import zlib

import pytest

import config
import progress
import youtube


# ---------- havolalar ----------
@pytest.mark.parametrize("text,ids", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", ["dQw4w9WgXcQ"]),
    ("qara: https://youtu.be/dQw4w9WgXcQ?si=abc zo'r", ["dQw4w9WgXcQ"]),
    ("https://youtube.com/shorts/aqz-KE-bpKQ?feature=share", ["aqz-KE-bpKQ"]),
    ("https://m.youtube.com/watch?feature=x&v=dQw4w9WgXcQ&t=10", ["dQw4w9WgXcQ"]),
    ("https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RD", ["dQw4w9WgXcQ"]),
    ("https://www.youtube.com/live/jNQXAC9IVRw", ["jNQXAC9IVRw"]),
    ("youtu.be/dQw4w9WgXcQ youtu.be/dQw4w9WgXcQ youtu.be/jNQXAC9IVRw", ["dQw4w9WgXcQ", "jNQXAC9IVRw"]),
    ("https://www.youtube.com/@kanal", []),
    ("https://instagram.com/reel/abcdef/", []),
    ("https://youtu.be/dQw4w9WgXcQXYZ", []),      # id 11 belgidan uzun — noto'g'ri
])
def test_parse_links(text, ids):
    assert youtube.parse_links(text) == ids
    assert youtube.has_link(text) == bool(ids)


def test_parse_links_limit():
    text = " ".join(f"https://youtu.be/{'a' * 10}{c}" for c in "bcdefg")
    assert len(youtube.parse_links(text)) == youtube.MAX_LINKS


# ---------- formatlar ----------
def fmt(fid, *, v="none", a="none", w=0, h=0, size=0, ext="mp4", proto="https", abr=0, fps=30, tbr=0, ch=None,
        note=""):
    return {"format_id": fid, "vcodec": v, "acodec": a, "width": w, "height": h, "filesize": size, "ext": ext,
            "protocol": proto, "abr": abr, "fps": fps, "tbr": tbr, "audio_channels": ch, "format_note": note}


FORMATS = [
    fmt("140", a="mp4a.40.2", ext="m4a", abr=129, size=3_000_000, ch=2),
    fmt("140-drc", a="mp4a.40.2", ext="m4a", abr=130, size=3_000_000, ch=2),
    fmt("256", a="mp4a.40.5", ext="m4a", abr=384, size=9_000_000, ch=6),     # 5.1 — tanlanmasin
    fmt("251", a="opus", ext="webm", abr=140, size=3_200_000, ch=2),
    fmt("160", v="avc1.4d400c", w=256, h=144, size=1_000_000),
    fmt("136", v="avc1.4d401f", w=1280, h=720, size=20_000_000, tbr=1500),
    fmt("247", v="vp9", w=1280, h=720, size=15_000_000, ext="webm", tbr=1400),
    fmt("313", v="vp9", w=3840, h=2160, size=300_000_000, ext="webm", fps=60),
    fmt("96", v="avc1", a="mp4a", w=1920, h=1080, proto="m3u8_native"),       # HLS — e'tiborsiz
    fmt("18", v="avc1.42001E", a="mp4a.40.2", w=640, h=360, size=8_000_000),
]


def test_quality_of_vertical_and_odd_sizes():
    assert youtube.quality_of({"width": 1080, "height": 1920}) == 1080     # shorts
    assert youtube.quality_of({"width": 1920, "height": 1080}) == 1080
    assert youtube.quality_of({"width": 608, "height": 1080}) == 720         # eng yaqin standart
    assert youtube.quality_of({"height": 0}) == 0


def test_best_audio_prefers_stereo_aac():
    assert youtube.best_audio(FORMATS)["format_id"] == "140"


def test_best_video_prefers_h264():
    assert youtube.best_video(FORMATS, 720)["format_id"] == "136"
    assert youtube.best_video(FORMATS, 2160)["format_id"] == "313"
    assert youtube.best_video(FORMATS, 1080) is None                       # faqat HLS bor


def test_build_choices_with_ffmpeg():
    choices = youtube.build_choices(FORMATS, duration=200, ffmpeg=True)
    keys = [c.key for c in choices]
    assert keys == ["144", "720", "2160", "mp3-320", "mp3-128", "m4a"]
    c720 = choices[1]
    assert c720.fmt == "136+140" and c720.size == 23_000_000 and c720.label == "🎬 720p"
    assert choices[2].label == "🎬 4K60"
    mp3 = choices[3]
    assert mp3.audio_only and mp3.kbps == 320 and mp3.size == 200 * 320 * 1000 // 8
    assert choices[-1].size == 3_000_000 and choices[-1].fmt == "140"


def test_build_choices_without_ffmpeg_uses_single_files():
    choices = youtube.build_choices(FORMATS, duration=200, ffmpeg=False)
    assert [c.key for c in choices] == ["360", "m4a"]                      # MP3 ham yo'q
    assert choices[0].fmt == "18"


def test_build_choices_empty():
    assert youtube.build_choices([], 10) == []


# ---------- kartochka ----------
def make_video(**kw):
    v = youtube.Video(id="dQw4w9WgXcQ", title="Qo'shiq <b>", channel="Kanal & Co", duration=3725,
                      views=1_234_567, date="20240501", **kw)
    v.choices = youtube.build_choices(FORMATS, v.duration)
    return v


def test_card_text_and_buttons():
    text, rows = youtube.card(make_video())
    assert "Qo'shiq &lt;b&gt;" in text and "Kanal &amp; Co" in text
    assert "1:02:05" in text and "1.2 mln" in text and "01.05.2024" in text
    flat = [b for row in rows for b in row]
    datas = [d for _, d in flat]
    assert "yt:d:dQw4w9WgXcQ:720" in datas and "yt:d:dQw4w9WgXcQ:mp3-320" in datas
    assert datas[-1] == "yt:x:dQw4w9WgXcQ"
    assert all(len(d.encode()) <= 64 for d in datas)                       # Telegram cheklovi
    assert any(t.startswith("🎬 720p · ") for t, _ in flat)


def test_card_marks_too_big(monkeypatch):
    monkeypatch.setattr(config, "YT_MAX_MB", 100)
    text, rows = youtube.card(make_video())
    labels = [t for row in rows for t, _ in row]
    assert any(t.startswith("🚫 🎬 4K") for t in labels)
    assert not any(t.startswith("🚫 🎬 720p") for t in labels)
    assert "100 MB" in text


def test_card_live():
    text, rows = youtube.card(make_video(live=True))
    assert "jonli efir" in text
    assert rows[0][0][1] == "yt:r:dQw4w9WgXcQ"


def test_result_names(tmp_path):
    v = make_video()
    v.title = 'A/B: "test"?'
    f = tmp_path / "x.mp4"
    f.write_bytes(b"0" * 2048)
    res = youtube.Result(str(f), v, v.choice("720"))
    assert res.filename() == "A B test [720p].mp4"
    cap = res.caption()
    assert "🎬 720p · 2 KB" in cap and "youtu.be/dQw4w9WgXcQ" in cap


@pytest.mark.parametrize("msg,part", [
    ("ERROR: [youtube] x: Private video. Sign in", "yopiq"),
    ("ERROR: [youtube] x: Video unavailable", "mavjud emas"),
    ("ERROR: [youtube] x: Sign in to confirm your age", "yosh"),
])
def test_explain(msg, part):
    assert part in youtube.explain(RuntimeError(msg))


def test_human_helpers():
    assert youtube.human_size(500) == "1 KB"
    assert youtube.human_size(5 * 1024 * 1024) == "5.0 MB"
    assert youtube.human_size(3 * 1024 ** 3) == "3.00 GB"
    assert youtube.human_duration(59) == "0:59"
    assert youtube.human_views(999) == "999"


# ---------- 🎨 widget mavzusi ----------
@pytest.mark.parametrize("theme", list(progress.THEMES))
def test_widget_theme_fits_limits(theme):
    page = progress.widget_html(theme)
    assert "$" not in page.split("<script>")[0]                              # hamma rang qo'yilgan
    raw = page.encode()
    assert len(raw) <= 32768 and len(zlib.compress(raw, 9)) <= 4096
    assert progress.THEMES[theme]["DOT"] in page


def test_widget_default_is_instagram():
    assert progress.WIDGET_HTML == progress.widget_html("instagram")
    assert progress.widget_html("youtube") == progress.YT_WIDGET_HTML       # o'z premium shabloni
    assert progress.widget_html("nomalum") == progress.WIDGET_HTML


def test_explain_bot_check_says_if_cookie_found(monkeypatch, tmp_path):
    err = RuntimeError("ERROR: [youtube] x: Sign in to confirm you're not a bot")
    monkeypatch.setattr(youtube, "SECRET_COOKIES", str(tmp_path / "yoq.txt"))
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(config, "YT_COOKIES", "")
    assert "TOPILMADI" in youtube.explain(err)
    (tmp_path / "cookies.txt").write_text("# Netscape HTTP Cookie File\n")
    assert "topildi" in youtube.explain(err) and "eskirgan" in youtube.explain(err)


def test_cookie_file_finds_render_secret_even_if_env_points_elsewhere(monkeypatch, tmp_path):
    secret = tmp_path / "cookies.txt"
    secret.write_text("x")
    monkeypatch.setattr(config, "YT_COOKIES", str(tmp_path / "yoq" / "cookies.txt"))   # .env dan qolgan yo'l
    monkeypatch.setattr(youtube, "SECRET_COOKIES", str(secret))
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "boshqa")
    assert youtube.cookie_file() == str(secret)


def test_cookie_from_b64_env(monkeypatch, tmp_path):
    import base64
    monkeypatch.setattr(config, "YT_COOKIES", "")
    monkeypatch.setattr(youtube, "SECRET_DIR", str(tmp_path / "secrets"))
    monkeypatch.setattr(youtube, "SECRET_COOKIES", str(tmp_path / "secrets" / "cookies.txt"))
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "loyiha")
    monkeypatch.setattr(youtube, "_TEMP_COOKIES", str(tmp_path / "tmp.txt"))
    monkeypatch.setattr(youtube, "_b64_written", "")
    text = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc\n"
    b64 = base64.b64encode(text.encode()).decode()
    monkeypatch.setattr(config, "YT_COOKIES_B64", b64[:20] + "\n " + b64[20:])   # bo'sh joy/qator bo'lsa ham
    path = youtube.cookie_file()
    assert path == str(tmp_path / "tmp.txt") and open(path, encoding="utf-8").read() == text


def test_cookie_any_name_in_secret_dir(monkeypatch, tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "www.youtube.com_cookies.txt").write_text("x")
    monkeypatch.setattr(config, "YT_COOKIES", "")
    monkeypatch.setattr(youtube, "SECRET_DIR", str(secrets))
    monkeypatch.setattr(youtube, "SECRET_COOKIES", str(secrets / "cookies.txt"))
    monkeypatch.setattr(config, "BASE_DIR", tmp_path / "loyiha")
    assert "www.youtube.com_cookies.txt" in youtube.cookie_sources()[-1]
    assert youtube.cookie_file()


# ---------- 🧠 xotira nazorati: Render 512 MB'da bot yiqilmasin ----------
def fake_cgroup(tmp_path, limit, current, inactive=0):
    (tmp_path / "memory.max").write_text(str(limit))
    (tmp_path / "memory.current").write_text(str(current))
    (tmp_path / "memory.stat").write_text(f"anon 1\ninactive_file {inactive}\nactive_file 5\n")
    return str(tmp_path)


def test_memory_state_reads_cgroup(monkeypatch, tmp_path):
    mb = 2 ** 20
    monkeypatch.setattr(youtube, "CGROUP", fake_cgroup(tmp_path, 512 * mb, 400 * mb, inactive=100 * mb))
    used, limit = youtube.memory_state()
    assert (round(used), round(limit)) == (300, 512)         # fayl keshi hisobga olinmaydi


def test_memory_problem_when_little_room(monkeypatch, tmp_path):
    mb = 2 ** 20
    monkeypatch.setattr(youtube, "CGROUP", fake_cgroup(tmp_path, 512 * mb, 330 * mb))
    text = youtube.memory_problem()
    assert "xotira yetmaydi" in text and "330 / 512" in text
    assert youtube.explain(youtube.MemoryShort(text)) == text  # xabar qisqartirilmaydi


def test_memory_ok_with_room_or_no_limit(monkeypatch, tmp_path):
    mb = 2 ** 20
    monkeypatch.setattr(youtube, "CGROUP", fake_cgroup(tmp_path, 2048 * mb, 400 * mb))
    assert youtube.memory_problem() == ""
    (tmp_path / "memory.max").write_text("max")                # kompyuter: chegara yo'q
    assert youtube.memory_state() is None and youtube.memory_problem() == ""
    monkeypatch.setattr(youtube, "CGROUP", str(tmp_path / "yoq"))
    assert youtube.memory_problem() == ""


def test_probe_refuses_instead_of_crashing(monkeypatch, tmp_path):
    from conftest import run
    mb = 2 ** 20
    monkeypatch.setattr(youtube, "CGROUP", fake_cgroup(tmp_path, 512 * mb, 450 * mb))
    called = []
    monkeypatch.setattr(youtube, "_probe_sync", lambda vid: called.append(vid) or {})
    youtube._cache.pop("dQw4w9WgXcQ", None)
    with pytest.raises(youtube.MemoryShort):
        run(youtube.probe("dQw4w9WgXcQ"))
    assert called == []                                        # yt-dlp/Deno umuman ishga tushmadi
