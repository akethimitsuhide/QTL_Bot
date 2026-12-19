"""
tests/test_kyoshin_latest_lag.py
================================
強震モニタ画像を、latest.json の最新から KYOSHIN_LATEST_LAG_SEC 秒前で取得する処理のテスト
（cogs/kyoshin_monitor.py _download_latest_image・core/config.py、2026-12-19 追加）。

不具合（2026-12-19 の実測）: 最新の画像を直後に取得すると約3割が不正（0バイト、または4096バイトで
途切れた GIF）。配信元のキャッシュに残るため直後の再取得でも直らず、最新から5秒前の画像は
60回中0回だった。完成後の画像を最初に取得するため、最新から N 秒前の画像を取る。
"""
import asyncio
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import cogs.kyoshin_monitor as km  # noqa: E402

JST = timezone(timedelta(hours=9))
ROOT = os.path.join(os.path.dirname(__file__), "..")


class _Resp:
    def __init__(self, status, body=b"GIF89a"):
        self.status = status
        self._body = body

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, status=200):
        self.urls = []
        self.status = status

    def get(self, url, **kw):
        self.urls.append(url)
        return _Resp(self.status)


def _cog(monkeypatch, latest, lag, status=200):
    monkeypatch.setattr(km, "KYOSHIN_LATEST_LAG_SEC", lag)
    cog = km.KyoshinMonitorCog.__new__(km.KyoshinMonitorCog)
    cog.session = _Session(status)
    cog._last_image_time_jst = None

    async def fake_latest():
        return latest
    cog._fetch_latest_image_time = fake_latest
    return cog


def test_requests_image_lag_seconds_before_latest(monkeypatch):
    latest = datetime(2026, 12, 19, 22, 15, 30, tzinfo=JST)
    cog = _cog(monkeypatch, latest, 5)
    data, url = asyncio.run(cog._download_latest_image())
    assert data == b"GIF89a"
    assert url.endswith("/20261219/20261219221525.jma_s.gif")
    assert cog.session.urls == [url]                       # 1回だけ取得する
    assert cog._last_image_time_jst == latest - timedelta(seconds=5)


def test_lag_zero_keeps_old_behavior(monkeypatch):
    latest = datetime(2026, 12, 19, 22, 15, 30, tzinfo=JST)
    cog = _cog(monkeypatch, latest, 0)
    _data, url = asyncio.run(cog._download_latest_image())
    assert url.endswith("/20261219/20261219221530.jma_s.gif")


def test_lag_crosses_midnight_into_previous_day_folder(monkeypatch):
    latest = datetime(2026, 12, 20, 0, 0, 3, tzinfo=JST)
    cog = _cog(monkeypatch, latest, 5)
    _data, url = asyncio.run(cog._download_latest_image())
    assert url.endswith("/20261219/20261219235958.jma_s.gif")


def test_falls_back_to_search_when_lagged_image_missing(monkeypatch):
    latest = datetime(2026, 12, 19, 22, 15, 30, tzinfo=JST)
    cog = _cog(monkeypatch, latest, 5, status=404)
    data, url = asyncio.run(cog._download_latest_image())
    assert (data, url) == (None, None)
    assert len(cog.session.urls) == 1 + km.KYOSHIN_IMAGE_MAX_RETRY   # 1回 + 従来の探索


def test_latest_json_failure_uses_only_old_search(monkeypatch):
    cog = _cog(monkeypatch, None, 5)
    data, _url = asyncio.run(cog._download_latest_image())
    assert data == b"GIF89a"
    assert cog._last_image_time_jst is None
    assert len(cog.session.urls) == 1


def _config_value(env_value):
    env = dict(os.environ, BOT_TOKEN="x", CHANNEL_ID="1")
    env.pop("KYOSHIN_LATEST_LAG_SEC", None)
    if env_value is not None:
        env["KYOSHIN_LATEST_LAG_SEC"] = env_value
    out = subprocess.run(
        [sys.executable, "-c", "import core.config as c; print(c.KYOSHIN_LATEST_LAG_SEC)"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    return out.stdout.strip()


def test_config_default_and_clamp():
    assert _config_value(None) == "5"
    assert _config_value("0") == "0"
    assert _config_value("99") == "30"
    assert _config_value("-3") == "0"
    assert _config_value("abc") == "5"
