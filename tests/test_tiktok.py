"""🎵 TikTok'dan yuklash: havolalar, xato matnlari, sarlavha va fayl nomi (tarmoqsiz)."""
import pytest

import config
import tiktok


@pytest.mark.parametrize("text,urls", [
    ("https://www.tiktok.com/@user.name/video/7301234567890123456?is_from_webapp=1",
     ["https://www.tiktok.com/@user.name/video/7301234567890123456"]),
    ("qara: https://vm.tiktok.com/ZMabcdEF/ zo'r", ["https://vm.tiktok.com/ZMabcdEF"]),
    ("https://vt.tiktok.com/ZS9xYz12/", ["https://vt.tiktok.com/ZS9xYz12"]),
    ("https://www.tiktok.com/t/ZTRabc123/", ["https://www.tiktok.com/t/ZTRabc123"]),
    ("https://m.tiktok.com/v/7301234567890123456.html", ["https://m.tiktok.com/v/7301234567890123456.html"]),
    ("vm.tiktok.com/ZMabcdEF vm.tiktok.com/ZMabcdEF", ["https://vm.tiktok.com/ZMabcdEF"]),
    ("https://www.tiktok.com/@user", []),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", []),
    ("https://instagram.com/reel/abcdef/", []),
])
def test_parse_links(text, urls):
    assert tiktok.parse_links(text) == urls
    assert tiktok.has_link(text) == bool(urls)


def test_has_link_disabled(monkeypatch):
    monkeypatch.setattr(config, "TT_ENABLED", False)
    assert not tiktok.has_link("https://vm.tiktok.com/ZMabcdEF/")


def test_parse_links_limit():
    text = " ".join(f"https://vm.tiktok.com/ZM{i}abc/" for i in range(9))
    assert len(tiktok.parse_links(text)) == tiktok.MAX_LINKS


def test_format_avoids_watermark():
    first = tiktok.FORMAT.split("/")[0]
    assert "format_id!*=download" in first and "h264" in first


@pytest.mark.parametrize("msg,part", [
    ("ERROR: [TikTok] 123: Video not available, status code 10204", "mavjud emas"),
    ("ERROR: This post may not be comfortable for some audiences. Log in for access", "yopiq"),
    ("ERROR: Unsupported URL: https://www.tiktok.com/@u/photo/1", "rasmli"),
    ("ERROR: Your IP address is blocked from accessing this post", "TT_PROXY"),
    ("ERROR: Connection reset by peer", "bloklagan"),
    ("ERROR: [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol", "TT_PROXY"),
    ("ERROR: Read timed out", "Internet"),
])
def test_explain(msg, part):
    assert part in tiktok.explain(RuntimeError(msg))


def test_caption_and_filename(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 2048)
    r = tiktok.Result(str(f), "https://www.tiktok.com/@a/video/1", title='Zo\'r <video> #fyp: a/b?',
                      author="a_b", duration=75)
    cap = r.caption()
    assert "&lt;video&gt;" in cap and "@a_b" in cap and "1:15" in cap and "2 KB" in cap
    assert r.filename() == "Zo'r video #fyp a b.mp4"
    assert not any(ch in r.filename() for ch in '\\/:*?"<>|')
    assert tiktok.Result(str(f), "u").filename() == "tiktok.mp4"
