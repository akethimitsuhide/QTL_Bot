"""core/watchdog.py（systemd 連携・P2P 沈黙検知・ループ遅延の警告）のテスト（2026-12-06追加）。"""
import asyncio
import logging
import os
import socket
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import pytest  # noqa: E402

from core import watchdog as wd  # noqa: E402
from core.watchdog import Watchdog, is_p2p_silent, watchdog_interval  # noqa: E402


# ───────────────────────── sd_notify ─────────────────────────
def test_notify_systemd_returns_false_without_socket(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert wd.notify_systemd("READY=1") is False


def test_notify_systemd_sends_datagram(monkeypatch, tmp_path):
    path = str(tmp_path / "notify.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    server.bind(path)
    server.settimeout(2)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    try:
        assert wd.notify_systemd("WATCHDOG=1") is True
        assert server.recv(100) == b"WATCHDOG=1"
        assert wd.notify_systemd("STATUS=稼働中") is True
        assert server.recv(100).decode("utf-8") == "STATUS=稼働中"
    finally:
        server.close()


def test_notify_systemd_survives_dead_socket(monkeypatch, tmp_path):
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "nobody-listens.sock"))
    assert wd.notify_systemd("WATCHDOG=1") is False       # 例外にならない


def test_notify_systemd_rejects_unknown_address_form(monkeypatch):
    monkeypatch.setenv("NOTIFY_SOCKET", "vsock:1:2")
    assert wd.notify_systemd("READY=1") is False


# ───────────────────────── WATCHDOG_USEC ─────────────────────────
def test_watchdog_interval_is_half_of_watchdog_sec():
    assert watchdog_interval({"WATCHDOG_USEC": "60000000"}) == 30.0


@pytest.mark.parametrize("env", [{}, {"WATCHDOG_USEC": ""}, {"WATCHDOG_USEC": "abc"}, {"WATCHDOG_USEC": "0"},
                                 {"WATCHDOG_USEC": "-5"}])
def test_watchdog_interval_none_when_unconfigured(env):
    assert watchdog_interval(env) is None


def test_watchdog_interval_ignores_other_process():
    assert watchdog_interval({"WATCHDOG_USEC": "60000000", "WATCHDOG_PID": str(os.getpid() + 1)}) is None
    assert watchdog_interval({"WATCHDOG_USEC": "60000000", "WATCHDOG_PID": str(os.getpid())}) == 30.0


# ───────────────────────── 沈黙の判定 ─────────────────────────
def test_is_p2p_silent():
    assert is_p2p_silent({"connected": True, "silence_seconds": 901}, 900) is True
    assert is_p2p_silent({"connected": True, "silence_seconds": 899}, 900) is False
    assert is_p2p_silent({"connected": False, "silence_seconds": 5000}, 900) is False   # 未接続はハブの担当
    assert is_p2p_silent({"connected": True, "silence_seconds": None}, 900) is False    # まだ一度も受信していない
    assert is_p2p_silent({"connected": True, "silence_seconds": 5000}, 0) is False      # 0 は無効
    assert is_p2p_silent(None, 900) is False


# ───────────────────────── Watchdog 本体 ─────────────────────────
class _Hub:
    def __init__(self, running=True, **stats):
        self._running = running
        self.stats = {"connected": True, "silence_seconds": 1.0, "supervisor_restarts": 0, **stats}

    def is_running(self):
        return self._running

    def get_stats(self):
        return self.stats


class _Bot:
    def __init__(self, hub=None):
        self.p2p_hub = hub
        self.closed = False

    def is_closed(self):
        return self.closed


def _make(bot, sent, *, systemd=True, **kw):
    env = {"WATCHDOG_USEC": "20000000", "NOTIFY_SOCKET": "/x"} if systemd else {}
    return Watchdog(bot, environ=env, notifier=lambda s: sent.append(s) or True, **kw)


def _run_ticks(w, bot, n):
    """tick を n 回まわしてから Bot を閉じる。"""
    async def scenario():
        w._tick = 0.01
        task = w.start()
        while w.ticks < n:
            await asyncio.sleep(0.005)
        bot.closed = True
        await asyncio.wait_for(task, 2)
    asyncio.run(scenario())


def test_systemd_sequence_ready_watchdog_stopping():
    bot, sent = _Bot(_Hub()), []
    w = _make(bot, sent)
    assert w.systemd_enabled is True
    _run_ticks(w, bot, 2)
    assert sent[0] == "READY=1"
    assert "WATCHDOG=1" in sent
    assert any(s.startswith("STATUS=稼働中 P2P=接続中") for s in sent)
    assert sent[-1] == "STOPPING=1"


def test_nothing_is_sent_when_not_under_systemd():
    bot, sent = _Bot(_Hub()), []
    w = _make(bot, sent, systemd=False)
    assert w.systemd_enabled is False
    _run_ticks(w, bot, 2)
    assert sent == []


def test_keepalive_is_withheld_while_hub_task_is_dead(caplog):
    """ハブの監督タスクが死んだままなら生存通知を止める（systemd が再起動する）。"""
    bot, sent = _Bot(_Hub(running=False)), []
    w = _make(bot, sent)
    with caplog.at_level(logging.ERROR, logger="QTLBot"):
        _run_ticks(w, bot, 3)
    assert "WATCHDOG=1" not in sent
    assert sum("生存通知を止めます" in r.message for r in caplog.records) == 1     # 連発しない


def test_silence_alert_once_then_recovery(caplog):
    hub = _Hub(silence_seconds=2000.0)
    bot, sent = _Bot(hub), []
    w = _make(bot, sent, silence_limit_sec=900)

    async def scenario():
        w._tick = 0.01
        task = w.start()
        while w.ticks < 3:
            await asyncio.sleep(0.005)
        first = w.snapshot()["p2p_silence_alerting"]
        hub.stats["silence_seconds"] = 1.0           # 受信が再開
        n = w.ticks
        while w.ticks < n + 2:
            await asyncio.sleep(0.005)
        bot.closed = True
        await asyncio.wait_for(task, 2)
        return first, w.snapshot()["p2p_silence_alerting"]

    with caplog.at_level(logging.INFO, logger="QTLBot"):
        first, after = asyncio.run(scenario())
    assert first is True and after is False
    errors = [r for r in caplog.records if r.levelno == logging.ERROR and "メッセージが届いていません" in r.message]
    assert len(errors) == 1                           # 継続中は連発せず1回だけ
    assert any("受信が再開しました" in r.message for r in caplog.records)


def test_loop_lag_warning(caplog):
    bot, sent = _Bot(_Hub()), []
    w = _make(bot, sent, lag_warn_sec=0.05)
    with caplog.at_level(logging.WARNING, logger="QTLBot"):
        w._record_lag(0.5)
        w._record_lag(0.6)                            # 連発しない
    assert sum("イベントループが" in r.message for r in caplog.records) == 1
    assert w.loop_lag_max_sec == 0.6 and w.snapshot()["loop_lag_sec"] == 0.6


def test_loop_lag_warning_fires_right_after_boot(monkeypatch, caplog):
    """OS 起動直後（monotonic が警告間隔より小さい）でも、最初の遅延警告は抑制されない（2026-12-12追加）。"""
    import types

    monkeypatch.setattr(wd, "time", types.SimpleNamespace(monotonic=lambda: 5.0))
    bot, sent = _Bot(_Hub()), []
    w = _make(bot, sent, lag_warn_sec=0.05)
    with caplog.at_level(logging.WARNING, logger="QTLBot"):
        w._record_lag(0.5)
        w._record_lag(0.6)                            # 2回目は間隔内なので出ない
    assert sum("イベントループが" in r.message for r in caplog.records) == 1


def test_monitoring_error_does_not_stop_the_loop():
    class _BadHub(_Hub):
        def get_stats(self):
            raise RuntimeError("boom")

    bot, sent = _Bot(_BadHub()), []
    w = _make(bot, sent)
    _run_ticks(w, bot, 3)                             # 例外で止まらずに3周まわる
    assert w.ticks >= 3
