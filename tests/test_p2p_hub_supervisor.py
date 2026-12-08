"""P2PWebSocketHub の監督（run_supervised / start / is_running）のテスト（2026-12-06追加）。

以前はハブを create_task で起動して参照も保持せず、run() が想定外の例外で終わると受信が
黙って止まり、!status も「稼働中」のままだった。監督ループで再開し、稼働状態を正しく報告する。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import pytest  # noqa: E402

from core.p2p_ws_hub import P2PWebSocketHub  # noqa: E402


def _hub(closed):
    return P2PWebSocketHub(lambda: closed["v"])


def test_restarts_after_unexpected_exception():
    async def scenario():
        closed = {"v": False}
        hub = _hub(closed)
        calls = {"n": 0}

        async def flaky_run():
            calls["n"] += 1
            if calls["n"] < 3:
                raise RuntimeError("bug in hub")          # 想定外の例外（2回）
            closed["v"] = True                             # 3回目で Bot 終了扱い → 正常に抜ける

        hub.run = flaky_run
        await asyncio.wait_for(hub.run_supervised(restart_delay=0.01), 2)
        return calls["n"], hub.get_stats()["supervisor_restarts"]

    assert asyncio.run(scenario()) == (3, 2)


def test_restarts_when_run_returns_while_bot_is_running():
    async def scenario():
        closed = {"v": False}
        hub = _hub(closed)
        calls = {"n": 0}

        async def returns_early():
            calls["n"] += 1
            if calls["n"] == 2:
                closed["v"] = True

        hub.run = returns_early
        await asyncio.wait_for(hub.run_supervised(restart_delay=0.01), 2)
        return calls["n"]

    assert asyncio.run(scenario()) == 2


def test_cancellation_is_not_swallowed():
    async def scenario():
        hub = _hub({"v": False})

        async def forever():
            await asyncio.sleep(60)

        hub.run = forever
        task = asyncio.ensure_future(hub.run_supervised(restart_delay=0.01))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return hub.get_stats()["supervisor_restarts"]

    assert asyncio.run(scenario()) == 0               # キャンセルは再起動として数えない


def test_start_keeps_task_and_reports_liveness():
    async def scenario():
        hub = _hub({"v": False})
        started = asyncio.Event()

        async def forever():
            started.set()
            await asyncio.sleep(60)

        hub.run = forever
        assert hub.is_running() is False and hub.get_stats()["task_alive"] is False   # 起動前
        task = hub.start()
        assert hub.start() is task                    # 二重起動しない
        await asyncio.wait_for(started.wait(), 1)
        alive_running = (hub.is_running(), hub.get_stats()["task_alive"])
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return alive_running, hub.is_running(), hub.get_stats()["task_alive"]

    assert asyncio.run(scenario()) == ((True, True), False, False)


# ───────────────────────── 沈黙検知用の統計（2026-12-06追加） ─────────────────────────
def test_stats_report_connection_and_silence():
    async def scenario():
        hub = _hub({"v": False})
        before = hub.get_stats()
        hub._on_ws_connect()
        connected = hub.get_stats()
        await hub._handle_message('{"code": 555, "areas": []}')     # 対象外 code でも「受信した」と数える
        after = hub.get_stats()
        return before, connected, after

    before, connected, after = asyncio.run(scenario())
    assert before["connected"] is False and before["silence_seconds"] is None
    assert connected["connected"] is True and connected["silence_seconds"] is not None
    assert after["ignored_count"] == 1 and 0 <= after["silence_seconds"] < 2
    assert after["failover_active"] is False


def test_reconnect_resets_silence_clock():
    """再接続した時点を最後の活動とみなす（古い時刻で沈黙と誤検知しない）。"""
    async def scenario():
        hub = _hub({"v": False})
        hub._last_message_monotonic = 1.0                # 遠い過去
        hub._on_ws_connect()
        return hub.silence_seconds()

    assert asyncio.run(scenario()) < 2
