"""読み上げのログ: 置き換えは待ちがあるときだけ出し、同文でも省略しない。"""
import asyncio
import logging

from core.audio import AudioMixin, _NO_DEDUP
from core.logging_setup import _RateLimitedHandler


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def test_replace_log_only_when_waiting(caplog):
    cog = AudioMixin.__new__(AudioMixin)

    def replaced():
        return sum("置き換え key=k" in r.getMessage() for r in caplog.records)

    async def run():
        cog.speech_queue = asyncio.PriorityQueue()
        await cog.speak_local("一つ目", 3, replace_key="k")
        cog.speech_queue.get_nowait()            # 再生に回った（待ちは無い）
        await cog.speak_local("二つ目", 3, replace_key="k")
        assert replaced() == 0
        await cog.speak_local("三つ目", 3, replace_key="k")
        assert replaced() == 1

    with caplog.at_level(logging.INFO, logger="QTLBot"):
        asyncio.run(run())


def test_no_dedup_records_are_not_suppressed():
    inner = _Capture()
    logger = logging.getLogger("test_speech_log")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = _RateLimitedHandler(inner, 60)
    logger.addHandler(handler)
    try:
        for _ in range(2):
            logger.info("通常")
            logger.info("読み上げ", extra=_NO_DEDUP)
    finally:
        logger.removeHandler(handler)
    assert inner.messages == ["通常", "読み上げ", "読み上げ"]
