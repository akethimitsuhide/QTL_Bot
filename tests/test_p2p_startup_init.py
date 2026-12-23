"""起動時の履歴取得に失敗しても、起動後の最初の P2P 情報は通知される。"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from cogs.quake import QuakeInfoCog
from cogs.tsunami import TsunamiCog
from core import startup_guard

CASES = [
    (QuakeInfoCog, "quake", "_notify_quake_deduped"),
    (TsunamiCog, "tsunami", "notify_tsunami"),
]


def _cog(cls, kind, notify):
    cog = cls.__new__(cls)
    setattr(cog, f"last_{kind}_id", None)
    cog._last_recv, cog._recv_count = {}, {kind: 0}
    mock = AsyncMock()
    setattr(cog, notify, mock)
    return cog, mock


@pytest.mark.parametrize("cls,kind,notify", CASES)
@pytest.mark.parametrize("data,expected", [
    ({"id": "a", "time": "2026/12/23 10:00:00.123"}, 1),
    ({"id": "a", "issue": {"time": "2026/12/23 10:00:00"}}, 1),
    ({"time": "2026/12/23 10:00:00.123"}, 1),
    ({"id": "a", "time": "2020/01/01 00:00:00.000"}, 0),
    ({"id": "a"}, 0),
])
def test_first_message(monkeypatch, cls, kind, notify, data, expected):
    monkeypatch.setattr(startup_guard, "BOT_START_EPOCH",
                        startup_guard.parse_report_epoch("2026/12/01 00:00:00"))
    cog, mock = _cog(cls, kind, notify)
    handler = getattr(cog, f"handle_p2p_{kind}")

    async def run():
        await handler(dict(data))
        if "id" in data:   # 同じ ID の再受信では増えない
            await handler(dict(data))

    asyncio.run(run())
    assert mock.await_count == expected
