"""
tests/test_advisory_speech_priority.py
======================================
後発地震注意情報の読み上げの優先度（cogs/other.py、2026-12-19 追加）。

不具合（2026-12-18 実機ログ）: 後発地震注意情報の読み上げが、直前に積まれた震源要素更新の読み上げに
約9秒待たされた（00:16:44 追加 → 00:16:53 再生）。後発地震注意情報などは優先度1、震源要素更新は
従来どおり2にして、再生待ちのときは先に読み上げる。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import cogs.other as other_mod  # noqa: E402


class _Channel:
    async def send(self, *a, **kw):
        return None


def _cog():
    cog = object.__new__(other_mod.OtherInfoCog)
    cog.other_channel = _Channel()
    cog.channel = _Channel()
    cog.spoken = []

    async def speak_local(text, priority=2, **kw):
        cog.spoken.append((priority, text))

    async def noop(*a, **kw):
        pass

    cog.speak_local = speak_local
    cog.play_mp3 = noop
    cog.session = None
    return cog


def _notify(cog, title, body):
    asyncio.run(cog.notify_quake_advisory(is_test=True, detail_data={
        "Control": {"PublishingOffice": "気象庁"}, "Head": {"Title": title}, "Body": body}))


def test_advisory_is_priority_1_and_hypo_update_stays_2():
    cog = _cog()
    _notify(cog, "顕著な地震の震源要素更新のお知らせ",
            {"Earthquake": {"OriginTime": "2026-12-18T21:55:00+09:00", "Magnitude": "7.4",
                            "Hypocenter": {"Area": {"Name": "北海道東方沖"}}}, "Comments": {}})
    _notify(cog, "北海道・三陸沖後発地震注意情報", {"EarthquakeInfo": {"Text": "本文"}})
    assert [p for p, _t in cog.spoken] == [2, 1]
    assert "震源要素を更新しました" in cog.spoken[0][1]
    assert cog.spoken[1][1] == "北海道・三陸沖後発地震注意情報 が発表されました"
