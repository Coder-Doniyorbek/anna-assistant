from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import ai
import health
import report
import runtime
import storage
import tg_client
import usage
from conftest import run

TZ = ZoneInfo("Asia/Tashkent")


# ---------- xarajat nazorati (AI_DAILY_LIMIT=5, AI_CHAT_DAILY_LIMIT=2 — conftest) ----------
def test_per_chat_limit(fake_storage):
    for _ in range(2):
        assert run(usage.check(10))[0]
        run(usage.record(10, "chat", tokens=100))
    ok, reason = run(usage.check(10))
    assert not ok and "suhbatdosh" in reason
    assert run(usage.check(11))[0]  # boshqa odamga ta'sir qilmaydi
    assert fake_storage.d_stats["ai_tokens"] == 200


def test_global_limit(fake_storage):
    for cid in range(5):
        run(usage.record(cid, "chat"))
    ok, reason = run(usage.check(99))
    assert not ok and "umumiy" in reason


def test_alert_once_per_day(monkeypatch):
    monkeypatch.setattr(usage, "_alerted", set())
    assert usage.should_alert("bu suhbatdosh uchun kunlik limit", 1)
    assert not usage.should_alert("bu suhbatdosh uchun kunlik limit", 1)
    assert usage.should_alert("bu suhbatdosh uchun kunlik limit", 2)
    assert usage.should_alert("kunlik umumiy AI limiti tugadi", 1)
    assert not usage.should_alert("kunlik umumiy AI limiti tugadi", 3)


# ---------- kunlik hisobot ----------
def test_report_empty_day():
    text = report.build_report({}, [], datetime(2026, 11, 12, tzinfo=TZ))
    assert "12-noyabr" in text and "hech kim yozmadi" in text


def test_report_full():
    stats = {"chats": [1, 2, 3], "messages": 9, "urgent": 1, "calls": 2, "spam": 1,
             "ai_requests": 6, "ai_chat": 5, "ai_voice": 1, "ai_tokens": 4200}
    pending = [{"name": "Ali <script>", "summary": "Sayt buyurtma", "urgent": True},
               {"name": "Vali", "last_text": "salom", "urgent": False}]
    text = report.build_report(stats, pending, datetime(2026, 11, 12, tzinfo=TZ))
    assert "<b>3</b> kishi (9 ta xabar)" in text
    assert "🔴 muhim: 1" in text and "📞 chaqirishgan: 2" in text and "🚫 spam: 1" in text
    assert "~4.2k token" in text
    assert "Javob kutayotganlar: 2" in text
    assert "&lt;script&gt;" in text  # HTML xavfsiz


def test_seconds_until():
    now = datetime(2026, 11, 12, 20, 0, tzinfo=TZ)
    assert report.seconds_until(now, 21, 0) == 3600
    assert report.seconds_until(now, 19, 0) == 23 * 3600  # ertaga


# ---------- holat nazorati ----------
class FakeUser:
    connected = True

    def is_connected(self):
        return self.connected


def test_health_alerts_only_on_change(fake_storage, monkeypatch):
    async def key_ok():
        return None
    monkeypatch.setattr(ai, "check_key", key_ok)
    alerts = []

    async def alert(text):
        alerts.append(text)

    user = FakeUser()
    m = health.Monitor(user, alert)
    run(m.check_once())
    assert alerts == []                                  # hammasi joyida — jim

    fake_storage.d_ping_error = ConnectionError("x")
    user.connected = False
    run(m.check_once())
    run(m.check_once())                                  # ikkinchi marta takrorlanmaydi
    assert len(alerts) == 2 and all(a.startswith("❌") for a in alerts)

    fake_storage.d_ping_error = None
    user.connected = True
    run(m.check_once())
    assert len(alerts) == 4 and alerts[-1].startswith("✅")


# ---------- xotira kuzatuvi (server dasturni jim qayta ishga tushirmasligi uchun) ----------
def test_memory_mb_reads_proc_status(monkeypatch, tmp_path):
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nVmRSS:\t   262144 kB\nThreads:\t5\n", encoding="utf-8")
    real_open = open
    monkeypatch.setattr("builtins.open",
                        lambda f, *a, **kw: real_open(status, *a, **kw) if f == "/proc/self/status"
                        else real_open(f, *a, **kw))
    assert health.memory_mb() == 256.0
    assert health.memory_note() == "256 MB"


def test_memory_mb_zero_when_unavailable(monkeypatch):
    import builtins
    real_open, real_import = open, builtins.__import__

    def no_proc(f, *a, **kw):
        if f == "/proc/self/status":
            raise OSError("bu tizimda yo'q")
        return real_open(f, *a, **kw)

    def no_resource(name, *a, **kw):
        if name == "resource":
            raise ImportError("Windows")
        return real_import(name, *a, **kw)

    monkeypatch.setattr("builtins.open", no_proc)
    monkeypatch.setattr(builtins, "__import__", no_resource)
    assert health.memory_mb() == 0.0
    assert health.memory_note() == "aniqlanmadi"


def test_memory_alert_once_per_hour(fake_storage, monkeypatch):
    async def key_ok():
        return None

    monkeypatch.setattr(ai, "check_key", key_ok)
    monkeypatch.setattr(health, "memory_mb", lambda: 450.0)
    alerts = []

    async def alert(text):
        alerts.append(text)

    m = health.Monitor(FakeUser(), alert)
    run(m.check_once())
    run(m.check_once())                                  # bir soat ichida takrorlanmaydi
    assert len(alerts) == 1 and "450 MB" in alerts[0] and "MALLOC_ARENA_MAX" in alerts[0]
    assert m.memory == 450.0
    m._mem_alert = 0.0                                   # bir soat o'tdi
    run(m.check_once())
    assert len(alerts) == 2


def test_memory_trimmed_before_alert(fake_storage, monkeypatch):
    """Avval o'zimiz tozalaymiz; xotira pasaysa — ogohlantirish yuborilmaydi."""
    async def key_ok():
        return None

    monkeypatch.setattr(ai, "check_key", key_ok)
    readings = iter([450.0, 250.0])
    monkeypatch.setattr(health, "memory_mb", lambda: next(readings))
    trims = []
    monkeypatch.setattr(health, "trim_memory", lambda: trims.append(1))
    alerts = []

    async def alert(text):
        alerts.append(text)

    m = health.Monitor(FakeUser(), alert)
    run(m.check_once())
    assert trims == [1] and alerts == [] and m.memory == 250.0


def test_trim_memory_is_safe():
    health.trim_memory()                                 # Windows'da libc yo'q — xato bermasligi kerak


def test_memory_below_limit_is_quiet(fake_storage, monkeypatch):
    async def key_ok():
        return None

    monkeypatch.setattr(ai, "check_key", key_ok)
    monkeypatch.setattr(health, "memory_mb", lambda: 120.0)
    alerts = []

    async def alert(text):
        alerts.append(text)

    m = health.Monitor(FakeUser(), alert)
    run(m.check_once())
    assert alerts == [] and m.memory == 120.0


# ---------- runtime sozlamalar ----------
def test_runtime_update_wakes_listeners(fake_storage, monkeypatch):
    monkeypatch.setattr(runtime, "_listeners", [])
    monkeypatch.setattr(runtime, "_values", dict(runtime.DEFAULTS))

    async def scenario():
        a, c = runtime.listener(), runtime.listener()
        await runtime.update(online=False)
        return a.is_set(), c.is_set()

    assert run(scenario()) == (True, True)
    assert runtime.get("online") is False
    assert fake_storage.d_runtime == {"online": False}
    with pytest.raises(KeyError):
        run(runtime.update(nomalum=1))


def test_runtime_load_ignores_unknown(fake_storage, monkeypatch):
    monkeypatch.setattr(runtime, "_values", dict(runtime.DEFAULTS))
    fake_storage.d_runtime = {"quote_mode": "off", "last_report": "2026-11-12"}
    run(runtime.load())
    assert runtime.get("quote_mode") == "off"
    assert "last_report" not in runtime._values


# ---------- maxfiy ma'lumotlar logga chiqmaydi ----------
def test_redact_secrets(monkeypatch):
    import logging
    monkeypatch.setattr(tg_client.config, "MONGODB_URI", "mongodb://user1:parol123@host/db")
    f = tg_client._RedactSecrets()
    rec = logging.LogRecord("x", logging.INFO, "", 0, "hash=%s uri=%s pw=%s",
                            ("testhash12345", "mongodb://user1:parol123@host/db", "parol123"), None)
    f.filter(rec)
    msg = rec.getMessage()
    assert "testhash12345" not in msg and "parol123" not in msg and msg.count("***") == 3


def test_today_key_format():
    assert len(storage.today_key()) == 10


def _fake_files(monkeypatch, files):
    real_open = open

    def fake(f, *a, **kw):
        if f in files:
            import io
            return io.StringIO(files[f])
        if isinstance(f, str) and (f.startswith("/sys/") or f.startswith("/proc/")):
            raise OSError("yo'q")
        return real_open(f, *a, **kw)
    monkeypatch.setattr("builtins.open", fake)


def test_memory_limit_from_cgroup_v2(monkeypatch):
    _fake_files(monkeypatch, {"/sys/fs/cgroup/memory.max": "2147483648\n",
                              "/proc/self/status": "VmRSS:\t   524288 kB\n"})
    assert health.memory_limit_mb() == 2048.0
    assert health.memory_warn_mb() == 2048.0 * 0.8
    assert health.memory_note() == "512 MB / 2048 MB (25%)"


def test_memory_limit_unlimited_cgroup_falls_back_to_meminfo(monkeypatch):
    _fake_files(monkeypatch, {"/sys/fs/cgroup/memory.max": "max\n",
                              "/sys/fs/cgroup/memory/memory.limit_in_bytes": "9223372036854771712\n",
                              "/proc/meminfo": "MemTotal:        4194304 kB\nMemFree: 1 kB\n"})
    assert health.memory_limit_mb() == 4096.0


def test_memory_limit_unknown_keeps_default_warn(monkeypatch):
    _fake_files(monkeypatch, {})
    assert health.memory_limit_mb() is None
    assert health.memory_warn_mb() == health.MEMORY_WARN_MB


def test_memory_profile_big_on_2gb_server(monkeypatch):
    """2 GB serverda «katta xotira» profili: cheklovlar kengayadi, YouTube serverning o'zida."""
    import importlib
    import config
    _fake_files(monkeypatch, {"/sys/fs/cgroup/memory.max": str(2048 * 1048576)})
    for name in ("MEMORY_PROFILE", "MAX_MEDIA_MB", "IG_HTML_MEDIA_MB", "HOT_DAYS", "YT_REMOTE"):
        monkeypatch.delenv(name, raising=False)
    try:
        importlib.reload(config)
        assert config.BIG_MEMORY and config.SERVER_RAM_MB == 2048.0
        assert config.MAX_MEDIA_MB == 200 and config.IG_HTML_MEDIA_MB == 150 and config.HOT_DAYS == 180
        assert config.YT_REMOTE is False
        monkeypatch.setenv("IG_HTML_MEDIA_MB", "20")          # qo'lda berilgani ustun
        monkeypatch.setenv("MEMORY_PROFILE", "small")
        importlib.reload(config)
        assert not config.BIG_MEMORY and config.IG_HTML_MEDIA_MB == 20 and config.MAX_MEDIA_MB == 50
    finally:
        monkeypatch.undo()
        importlib.reload(config)
