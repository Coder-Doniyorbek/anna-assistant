"""🎬 YouTube premium ko'rsatkichi: bar, kometa, bosqichlar, karta (bot va GitHub ishchisi uchun umumiy)."""
import pytest

import yt_look


@pytest.mark.parametrize("fraction,full", [(0, 0), (0.5, 6), (1, 12), (1.7, 12), (-1, 0)])
def test_bar_always_12_cells(fraction, full):
    out = yt_look.bar(fraction)
    assert len(out) == 12 and out.count("▰") == full


def test_comet_moves_and_wraps():
    frames = [yt_look.comet(t) for t in range(16)]
    assert all(len(f) == 12 for f in frames)
    assert frames[0] == "▰" + "▱" * 11                      # kirib kelmoqda
    assert frames[5] == "▱▱▰▰▰▰▱▱▱▱▱▱"                    # to'liq 4 katak, suriladi
    assert frames[15] == "▱" * 12 and yt_look.comet(16) == frames[0]     # chiqib ketdi — qaytadan
    assert len(set(frames)) == 16                           # har kadr boshqacha — doim harakat


def test_stepper_states():
    out = yt_look.stepper(2, tick=0)
    assert out.startswith("✅ Navbat › ✅ Tahlil › ⠋ <b>Yuklash</b> › ▫️ Ishlov")
    assert yt_look.stepper(0, tick=1).startswith("⠙ <b>Navbat</b>")
    assert "❌ <b>Yuklash</b>" in yt_look.stepper(2, failed=True)


@pytest.mark.parametrize("text,stage", [
    ("⏳ Navbatda — boshqa yuklash tugashini kutyapman", 0),
    ("🔎 YouTube'ga ulanmoqda", 1), ("▶️ YouTube'dan ma'lumot olinmoqda", 1), ("▶️ Tayyorlanmoqda", 1),
    ("🎵 Audio yuklanmoqda", 2), ("🎬 720p yuklanmoqda (2/2)", 2),
    ("🔧 Video va ovoz birlashtirilmoqda", 3), ("🎵 MP3 320 ga o'girilmoqda", 3), ("🖼 Muqova qo'shilmoqda", 3),
    ("🏷 Ma'lumotlar yozilmoqda", 3), ("🎧 Audio tayyorlanmoqda", 3),
    ("📤 Telegram'ga yuborilmoqda", 4), ("☁️ Google Drive'ga yuklanmoqda (90 MB)", 4),
    ("nimadir boshqa", None), (None, None),
])
def test_stage_of(text, stage):
    assert yt_look.stage_of(text) == stage


@pytest.mark.parametrize("key,label", [("mp3-320", "🎵 MP3 320 kbps"), ("m4a", "🎧 M4A audio"), ("1080", "🎬 1080p")])
def test_key_label(key, label):
    assert yt_look.key_label(key) == label


def test_card_with_percent():
    text = yt_look.card("Yuklab olinmoqda", "A <b> & B", "🎵 MP3 320 kbps", 2, 0, 0.47, "4.2 / 9.1 MB")
    assert text.splitlines()[0] == "⠋ <b>Yuklab olinmoqda</b> · 47%"
    assert "▶️ <i>A &lt;b&gt; &amp; B</i>" in text
    assert "<code>" + yt_look.bar(0.47) + "</code>" in text and "4.2 / 9.1 MB" in text


def test_card_without_percent_shows_timer_and_comet():
    text = yt_look.card("Navbatda kutilmoqda", "x", "", 0, 3, elapsed=74)
    assert "· <code>1:14</code>" in text.splitlines()[0]
    assert f"<code>{yt_look.comet(3)}</code>" in text


def test_card_fits_telegram():
    text = yt_look.card("t" * 500, "n" * 500, "m" * 500, 4, 9, 0.99, "s" * 500)
    assert len(text) < 4096


def test_error_card():
    text = yt_look.error_card("Video <yopiq>", "Nom", 1)
    assert text.startswith("❌ <b>Yuklanmadi</b>") and "Video &lt;yopiq&gt;" in text
    assert "❌ <b>Tahlil</b>" in text
    assert "›" not in yt_look.error_card("x")                # bosqich berilmasa — stepper yo'q
