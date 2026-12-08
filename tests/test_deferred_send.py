"""core.discord_send.DeferredSend（背景送信）のテスト（2026-12-06追加）。

送信を背景で先に開始し、呼び出し側は結果を最後に回収する。失敗は例外で投げず戻り値で返す。
"""
import asyncio
import os

os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

from core import discord_send  # noqa: E402
from core.discord_send import DeferredSend  # noqa: E402


def test_send_starts_before_wait_and_body_runs_meanwhile():
    async def scenario():
        started, release, order = asyncio.Event(), asyncio.Event(), []

        async def slow_send():
            order.append("send-start")
            started.set()
            await release.wait()
            order.append("send-end")

        pending = DeferredSend(slow_send())
        await asyncio.wait_for(started.wait(), 1)     # wait() を呼ぶ前に送信が始まっている
        order.append("body")                          # 送信が未完了のまま本体の処理（音声）が進む
        assert pending.done is False
        release.set()
        assert await pending.wait() is None
        return order

    assert asyncio.run(scenario()) == ["send-start", "body", "send-end"]


def test_wait_returns_exception_instead_of_raising():
    async def scenario():
        async def failing():
            raise ValueError("boom")

        err = await DeferredSend(failing()).wait()
        return err

    err = asyncio.run(scenario())
    assert isinstance(err, ValueError) and str(err) == "boom"


def test_cancelling_the_waiter_cancels_the_send():
    async def scenario():
        started = asyncio.Event()
        state = {"cancelled": False}

        async def hang():
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise

        pending = DeferredSend(hang())
        await started.wait()
        waiter = asyncio.ensure_future(pending.wait())
        await asyncio.sleep(0)
        waiter.cancel()
        try:
            await waiter
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0)
        return state["cancelled"]

    assert asyncio.run(scenario()) is True


def test_unawaited_failure_is_consumed_and_reference_released():
    """wait() されないまま失敗しても、強い参照が解放され、未取得例外の警告を残さない。"""
    async def scenario():
        async def failing():
            raise RuntimeError("never awaited")

        DeferredSend(failing())
        for _ in range(5):
            await asyncio.sleep(0)
        return len(discord_send._BACKGROUND_SENDS)

    assert asyncio.run(scenario()) == 0


def test_duration_measures_the_send_itself():
    """送信の開始から完了までの所要時間を持つ（通知遅延の計測に使う）。未完了なら None。"""
    async def scenario():
        release = asyncio.Event()

        async def send():
            await release.wait()

        pending = DeferredSend(send())
        before = pending.duration
        await asyncio.sleep(0.05)
        release.set()
        await pending.wait()
        return before, pending.duration

    before, after = asyncio.run(scenario())
    assert before is None
    assert 0.04 <= after < 2
