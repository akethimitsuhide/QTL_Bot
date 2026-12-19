"""
tests/test_mp3_queue_priority.py
================================
MP3（効果音）キューの取り出し順と積み増し抑制のテスト（2026-12-19 追加）。

不具合（2026-12-18 実機ログ）:
  1. 警報チャイム（high_alert）が、先に積まれた予報チャイム（eew3）の再生後まで約2秒待たされた。
  2. 更新音（koushin）が1報ごとに積まれ、キュー深さ5まで溜まって約14秒連続で鳴った。
警報系を優先して先に再生し、同じ優先度は到着順。更新音は再生待ちに残っている間は積まない。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import core.audio as audio  # noqa: E402


class Dummy(audio.AudioMixin):
    def __init__(self, queue_cls=asyncio.PriorityQueue):
        self.mp3_queue = queue_cls(maxsize=50)
        self.audio_files = {
            k: f"{k}.mp3"
            for k in ("high_alert", "eew3", "low_alert", "koushin", "saisyu", "eewC", "vxse51", "lv100")
        }


def _setup(monkeypatch, queue_cls=asyncio.PriorityQueue):
    monkeypatch.setattr(audio, "_PYGAME_AVAILABLE", True)
    monkeypatch.setattr(audio.os.path, "exists", lambda p: True)
    return Dummy(queue_cls)


def _drain(d):
    out = []
    while not d.mp3_queue.empty():
        _p, _s, key, _path = d.mp3_queue.get_nowait()
        d._mp3_waiting_dec(key)
        out.append(key)
    return out


def test_high_alert_jumps_ahead_of_forecast_chime(monkeypatch):
    d = _setup(monkeypatch)

    async def run():
        await d.play_mp3("eew3")
        await d.play_mp3("high_alert")
    asyncio.run(run())
    assert _drain(d) == ["high_alert", "eew3"]


def test_same_priority_keeps_arrival_order(monkeypatch):
    d = _setup(monkeypatch)

    async def run():
        await d.play_mp3("vxse51")
        await d.play_mp3("lv100")
        await d.play_mp3("vxse51")
    asyncio.run(run())
    assert _drain(d) == ["vxse51", "lv100", "vxse51"]


def test_order_by_table(monkeypatch):
    d = _setup(monkeypatch)

    async def run():
        for k in ("vxse51", "koushin", "eew3", "eewC", "high_alert"):
            await d.play_mp3(k)
    asyncio.run(run())
    assert _drain(d) == ["high_alert", "eewC", "eew3", "koushin", "vxse51"]


def test_koushin_not_stacked_while_waiting(monkeypatch):
    d = _setup(monkeypatch)

    async def run():
        for _ in range(5):
            await d.play_mp3("koushin")
    asyncio.run(run())
    assert _drain(d) == ["koushin"]


def test_koushin_can_be_queued_again_after_it_is_taken(monkeypatch):
    d = _setup(monkeypatch)

    async def run():
        await d.play_mp3("koushin")
        d.mp3_queue.get_nowait()
        d._mp3_waiting_dec("koushin")   # ワーカーが取り出した状態
        await d.play_mp3("koushin")
    asyncio.run(run())
    assert d.mp3_queue.qsize() == 1


def test_works_with_plain_fifo_queue(monkeypatch):
    """津波・火山・USGS Cog は従来の asyncio.Queue のまま（先着順）。壊れないこと。"""
    d = _setup(monkeypatch, asyncio.Queue)

    async def run():
        await d.play_mp3("eew3")
        await d.play_mp3("high_alert")
    asyncio.run(run())
    assert _drain(d) == ["eew3", "high_alert"]


def test_explicit_priority_overrides_table(monkeypatch):
    d = _setup(monkeypatch)

    async def run():
        await d.play_mp3("high_alert")
        await d.play_mp3("vxse51", priority=-1)
    asyncio.run(run())
    assert _drain(d) == ["vxse51", "high_alert"]
