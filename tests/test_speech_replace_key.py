"""
tests/test_speech_replace_key.py
================================
読み上げの「置き換え」（speak_local の replace_key）のテスト（2026-12-19 追加）。

不具合（2026-12-18 実機ログ）: 21:55:25 に新しい推定震度「5弱」を積んだ後、21:55:27 に先に積まれていた
古い「4」が読み上げられ、最後に聞こえるのが古い情報になった。同じ EventID の推定震度・震源の更新は、
新しい報が来たら再生待ちの古い更新を読み飛ばす。別の EventID・初報・警報の読み上げは対象にしない。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import core.audio as audio  # noqa: E402


class _Bot:
    def __init__(self):
        self.closed = False

    def is_closed(self):
        return self.closed


class _Speaker(audio.AudioMixin):
    def __init__(self):
        self.bot = _Bot()
        self.speech_queue = asyncio.PriorityQueue(maxsize=200)


async def _no_sleep(*a, **kw):
    return None


def _spoken(items, expected, monkeypatch):
    """items: (text, priority, replace_key) を積み、実際に合成へ渡された読み上げの順を返す。"""
    monkeypatch.setattr(audio, "TTS_ENGINE", "scratchtts")
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    spoken = []
    sp = _Speaker()

    async def fake_synthesize(engine, text):
        spoken.append(text)
        if len(spoken) >= expected:
            sp.bot.closed = True
        return None

    monkeypatch.setattr(audio, "synthesize", fake_synthesize)

    async def run():
        for text, priority, key in items:
            await sp.speak_local(text, priority, replace_key=key)
        await asyncio.wait_for(sp.speech_worker(), timeout=5)

    asyncio.run(run())
    return spoken


def test_older_waiting_update_is_skipped(monkeypatch):
    items = [("推定震度4", 2, "eew-update:E1"), ("推定震度5弱", 2, "eew-update:E1")]
    assert _spoken(items, 1, monkeypatch) == ["推定震度5弱"]


def test_only_latest_of_many_is_spoken(monkeypatch):
    items = [(f"推定震度{i}", 2, "eew-update:E1") for i in range(5)]
    assert _spoken(items, 1, monkeypatch) == ["推定震度4"]


def test_other_event_and_no_key_are_not_dropped(monkeypatch):
    items = [
        ("E1 推定震度4", 2, "eew-update:E1"),
        ("E2 推定震度3", 2, "eew-update:E2"),
        ("初報", 2, None),
        ("E1 推定震度5弱", 2, "eew-update:E1"),
    ]
    assert _spoken(items, 3, monkeypatch) == ["E2 推定震度3", "初報", "E1 推定震度5弱"]


def test_stale_item_skipped_even_if_newer_has_higher_priority(monkeypatch):
    """新しい更新が先に取り出される優先度でも、後から古い更新が読まれない。"""
    items = [("古い震源更新", 3, "eew-update:E1"), ("新しい震度更新", 2, "eew-update:E1")]
    assert _spoken(items, 1, monkeypatch) == ["新しい震度更新"]


def test_new_update_after_old_was_already_taken_is_spoken(monkeypatch):
    sp = _Speaker()

    async def run():
        await sp.speak_local("古い", 2, replace_key="k")
        _p, seq, _t, key = sp.speech_queue.get_nowait()
        assert not sp._speech_is_stale(seq, key)
        await sp.speak_local("新しい", 2, replace_key="k")
        _p, seq2, _t2, key2 = sp.speech_queue.get_nowait()
        assert not sp._speech_is_stale(seq2, key2)

    asyncio.run(run())


def test_latest_table_is_bounded(monkeypatch):
    monkeypatch.setattr(audio, "_SPEECH_LATEST_MAX", 10)
    sp = _Speaker()
    sp.speech_queue = asyncio.PriorityQueue(maxsize=0)

    async def run():
        for i in range(50):
            await sp.speak_local("x", 2, replace_key=f"k{i}")

    asyncio.run(run())
    assert len(sp._speech_latest) <= 10
