"""!status / /health が、P2P ハブの「オブジェクトがある」ではなく「タスクが動いている」を見ることのテスト（2026-12-06追加）。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import cogs.system as system_mod  # noqa: E402


class _Hub:
    def __init__(self, stats):
        self._stats = stats

    def get_stats(self):
        return self._stats


class _Bot:
    def __init__(self, hub):
        self.p2p_hub = hub


def _cog(hub):
    c = object.__new__(system_mod.SystemCog)
    c.bot = _Bot(hub)
    return c


def test_running_when_task_alive():
    assert _cog(_Hub({"task_alive": True}))._p2p_hub_running() is True


def test_not_running_when_task_dead_even_though_hub_object_exists():
    cog = _cog(_Hub({"task_alive": False, "recv_count": {}}))
    assert cog._p2p_hub_stats() is not None           # 従来の判定（オブジェクトの有無）なら「稼働中」になってしまう
    assert cog._p2p_hub_running() is False


def test_stats_without_task_alive_are_treated_as_running():
    assert _cog(_Hub({"recv_count": {}}))._p2p_hub_running() is True


def test_not_started_is_not_running():
    assert _cog(None)._p2p_hub_running() is False


# ───────────────────────── /metrics（2026-12-06追加） ─────────────────────────
def test_metrics_endpoint_requires_authentication():
    from core.dashboard_auth import PUBLIC_PATHS
    assert "/metrics" not in PUBLIC_PATHS                # /health と違い、認証対象


def test_watchdog_snapshot_is_none_when_disabled():
    cog = _cog(None)
    assert cog._watchdog_snapshot() is None


def test_watchdog_snapshot_comes_from_the_watchdog():
    class _Wd:
        def snapshot(self):
            return {"loop_lag_sec": 0.1}

    bot = _Bot(None)
    bot.watchdog = _Wd()
    cog = object.__new__(system_mod.SystemCog)
    cog.bot = bot
    assert cog._watchdog_snapshot() == {"loop_lag_sec": 0.1}
