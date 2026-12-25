"""Wolfx 利用規約への対応: Web への非公開・認証なしの外部拒否・入手元の表示。"""
import discord
import pytest

from cogs.eew import _set_eew_footer
from core.attribution import WOLFX_ATTRIBUTION
from core.log_view import read_entries
from core.web_access import is_loopback


@pytest.mark.parametrize("ip,local", [
    ("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
    ("192.168.1.10", False), ("203.0.113.5", False), ("", False), (None, False),
])
def test_is_loopback(ip, local):
    assert is_loopback(ip) is local


def test_web_log_view_hides_eew_records(tmp_path):
    log = tmp_path / "qtlbot.log"
    log.write_text(
        '[2026-12-25 10:00:00] [INFO] QTLBot: EEW_RECORD_V1 {"id": "1"}\n'
        '[2026-12-25 10:00:01] [INFO] QTLBot: NOTIF_RECORD_V1 {"kind": "EEW"}\n'
        '[2026-12-25 10:00:02] [INFO] QTLBot: NOTIF_RECORD_V1 {"kind": "地震情報"}\n',
        encoding="utf-8",
    )
    shown = read_entries(str(log), hide_eew_records=True)["entries"]
    assert len(shown) == 1 and "地震情報" in shown[0]["text"]
    assert len(read_entries(str(log))["entries"]) == 3


@pytest.mark.parametrize("source,is_test,expected", [
    ("wolfx", False, WOLFX_ATTRIBUTION),
    ("wolfx", True, WOLFX_ATTRIBUTION + "\n※これはテスト通知です。"),
    ("p2p_eew", False, None),
    ("p2p_eew", True, "※これはテスト通知です。"),
])
def test_eew_footer(source, is_test, expected):
    embed = discord.Embed(title="t")
    _set_eew_footer(embed, source, is_test)
    assert embed.footer.text == expected
