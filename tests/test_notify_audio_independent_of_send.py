"""Discord への送信が失敗・遅延しても、ローカルの読み上げ・効果音が止まらないことのテスト（2026-12-06追加）。

以前は「送信 → 音声」の直列で、送信が最終的に失敗すると例外で音声が丸ごとスキップされ、
再送中も音声が待たされた。送信を背景で先に開始し、音声は待たずに進める構造に変えた。
例外の流れ（呼び出し元への再送出・失敗記録）は従来どおりであることも確認する。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import pytest  # noqa: E402

import cogs.eew as eew_mod  # noqa: E402
import cogs.quake as quake_mod  # noqa: E402
import cogs.tsunami as tsunami_mod  # noqa: E402
from core.tsunami_speech import AlertGate  # noqa: E402


class _SendDown(Exception):
    """再送されない種類の送信失敗（Discord 障害の代わり）。"""


def _run(coro, timeout=3):
    async def _guard():
        return await asyncio.wait_for(coro, timeout)   # 直列に戻ると送信待ちで固まるため、固まりは失敗にする
    return asyncio.run(_guard())


# ───────────────────────── EEW ─────────────────────────
def _report(event="E1", serial=1, **kw):
    d = {
        "EventID": event, "Serial": serial, "isCancel": False, "isFinal": False, "isWarn": False,
        "isAssumption": False, "Hypocenter": "三陸沖", "Latitude": 38.0, "Longitude": 142.0,
        "Magnitude": 5.0, "Depth": 10, "MaxIntensity": "3", "OriginTime": "2026/12/06 10:00:00",
        "WarnArea": [{"Chiiki": "宮城県北部", "Shindo1": "3", "Shindo2": "3", "Type": "予報"}],
    }
    d.update(kw)
    return d


@pytest.fixture
def eew(monkeypatch):
    c = object.__new__(eew_mod.EewCog)
    c.sent, c.audio, c.delivery = [], [], []
    c.send_behavior = None               # None=成功 / 関数=差し替え
    c.eew_channel = c.p2p_eew_channel = c.channel = object()
    c.recent_eews, c.recent_eews_max_size = {}, 50
    c.eew_state, c._eew_state_max_size = {}, 50
    c._last_eew_report = {}
    c.monitored_event_id = None
    c.eew_monitor_timeout_task = None
    c.last_eew_data = None
    c.gate = None

    async def speak(*a, **k):
        c.audio.append("speak")

    async def sound(*a, **k):
        c.audio.append("sound")
        if c.gate is not None:
            c.gate.set()                 # 音声が済んだら、止めていた送信を解放する

    async def gen(*a, **k):
        c.audio.append("gen")

    async def fake_send(channel, **kw):
        if c.send_behavior is not None:
            await c.send_behavior(kw)
        c.sent.append(kw)

    c.speak_local, c.play_eew_sound, c.generate_and_speak_eew = speak, sound, gen
    monkeypatch.setattr(eew_mod, "send_with_retry", fake_send)
    monkeypatch.setattr(eew_mod, "render_shindo_map", lambda **kw: b"\x89PNG")
    monkeypatch.setattr(eew_mod, "render_eew_warn_map", lambda **kw: b"\x89PNG")
    monkeypatch.setattr(eew_mod, "record_delivery", lambda *a, **k: c.delivery.append(a))
    monkeypatch.setattr(eew_mod, "record_notification", lambda *a, **k: None)
    monkeypatch.setattr(eew_mod, "ENABLE_KYOSHIN", False)
    monkeypatch.setattr(eew_mod.rs, "get", lambda key, *a, **k: True, raising=False)
    return c


def test_eew_audio_runs_even_if_send_fails(eew):
    async def down(kw):
        raise _SendDown("discord down")

    eew.send_behavior = down
    _run(eew.notify_eew(_report()))                      # 末尾の except が従来どおり握る（例外は出ない）
    assert eew.audio == ["gen", "sound"]                 # 読み上げ判定 → 効果音の順で、両方鳴る
    assert eew.delivery and eew.delivery[0][:2] == (False, "EEW")   # 失敗は従来どおり記録される
    assert (True, "EEW") not in [a[:2] for a in eew.delivery]       # 成功とは記録しない


def test_eew_audio_does_not_wait_for_slow_send(eew):
    async def scenario():
        eew.gate = asyncio.Event()

        async def hold(kw):                              # 送信は音声が終わるまで完了しない
            await asyncio.wait_for(eew.gate.wait(), 2)

        eew.send_behavior = hold
        await eew.notify_eew(_report())

    _run(scenario())
    assert eew.audio == ["gen", "sound"]
    assert len(eew.sent) == 1                            # 送信自体も最終的に成功する
    assert (True, "EEW") in [a[:2] for a in eew.delivery]


def test_eew_cancel_report_audio_runs_even_if_send_fails(eew):
    async def down(kw):
        raise _SendDown("discord down")

    _run(eew.notify_eew(_report()))                      # 先に通常報（成功）
    eew.audio.clear()
    eew.delivery.clear()
    eew.send_behavior = down
    _run(eew.notify_eew({"EventID": "E1", "Serial": 2, "isCancel": True, "OriginTime": "不明"}))
    assert eew.audio == ["speak", "sound"]               # キャンセル報の読み上げとキャンセル音
    assert eew.delivery and eew.delivery[0][:2] == (False, "EEW")


def test_eew_summary_failure_does_not_block_main_embed_or_audio(eew):
    _run(eew.notify_eew(_report(event="E1")))            # 1件目
    eew.sent.clear()
    eew.audio.clear()

    async def summary_fails(kw):
        if "複数" in (kw["embed"].title if "embed" in kw and kw["embed"] else ""):
            raise _SendDown("summary failed")

    eew.send_behavior = summary_fails
    _run(eew.notify_eew(_report(event="E2")))            # 2件目 → まとめ Embed が付く
    assert len(eew.sent) == 1                            # まとめは失敗しても本体は送られる
    assert eew.audio == ["gen", "sound"]


# ───────────────────────── 地震情報 ─────────────────────────
class _NoChannel:
    async def send(self, *a, **k):
        pass


def _quake_cog(monkeypatch):
    c = object.__new__(quake_mod.QuakeInfoCog)
    c.quake_channel = c.channel = _NoChannel()
    c.audio, c.delivery, c.gate = [], [], None

    async def speak(text, priority=2):
        c.audio.append("speak")
        if c.gate is not None:
            c.gate.set()

    async def noop(*a, **k):
        pass

    async def sound(*a, **k):
        c.audio.append("sound")

    c.speak_local, c.play_mp3, c.play_quake_sound = speak, noop, sound
    monkeypatch.setattr(quake_mod, "record_delivery", lambda *a, **k: c.delivery.append(a))
    monkeypatch.setattr(quake_mod, "record_notification", lambda *a, **k: None)
    return c


def _detail_scale():
    return {
        "id": "1", "issue": {"type": "DetailScale", "source": "気象庁"},
        "earthquake": {"time": "2026/12/06 08:20:00", "maxScale": 45, "domesticTsunami": "None",
                       "hypocenter": {"name": "能登半島沖", "magnitude": 6.1, "depth": 10}},
        "points": [{"addr": "志賀町", "scale": 45, "pref": "石川県"}], "comments": {},
    }


def test_quake_audio_runs_then_error_is_reraised(monkeypatch):
    cog = _quake_cog(monkeypatch)

    async def down(channel, **kw):
        raise _SendDown("discord down")

    monkeypatch.setattr(quake_mod, "send_with_retry", down)
    with pytest.raises(_SendDown):                       # 従来どおり呼び出し元へ再送出される
        _run(cog.notify_quake(_detail_scale(), is_test=True))
    assert cog.audio == ["speak", "sound"]               # 送信が失敗しても読み上げ・効果音は鳴った
    assert cog.delivery and cog.delivery[0][:2] == (False, "地震情報")


def test_quake_audio_does_not_wait_for_slow_send(monkeypatch):
    cog = _quake_cog(monkeypatch)
    sent = []

    async def scenario():
        cog.gate = asyncio.Event()

        async def hold(channel, **kw):                   # 読み上げが始まるまで送信は完了しない
            await asyncio.wait_for(cog.gate.wait(), 2)
            sent.append(kw)

        monkeypatch.setattr(quake_mod, "send_with_retry", hold)
        await cog.notify_quake(_detail_scale(), is_test=True)

    _run(scenario())
    assert cog.audio == ["speak", "sound"] and len(sent) == 1


# ───────────────────────── 津波 ─────────────────────────
class _TsunamiChannel:
    async def send(self, *a, **k):
        pass


def _tsunami_cog(monkeypatch):
    c = object.__new__(tsunami_mod.TsunamiCog)
    c.tsunami_channel = c.channel = _TsunamiChannel()
    c.spoken, c.ews, c.delivery = [], [], []
    c._alert_gate = AlertGate()
    c.session = None

    async def speak(text, priority=2):
        c.spoken.append(text)

    async def ews(grade):
        c.ews.append(grade)

    c.speak_local, c._play_ews_signal = speak, ews
    monkeypatch.setattr(tsunami_mod, "EWS_ENABLE", True)
    monkeypatch.setattr(tsunami_mod, "record_delivery", lambda *a, **k: c.delivery.append(a))
    monkeypatch.setattr(tsunami_mod, "record_notification", lambda *a, **k: None)
    return c


def _p2p():
    return {"id": "t1", "cancelled": False, "issue": {"time": "2026/12/06 17:00:00", "source": "気象庁"},
            "areas": [{"name": "岩手県", "grade": "Warning", "immediate": False}]}


def _jma():
    return {"Control": {"PublishingOffice": "気象庁"},
            "Head": {"Title": "津波警報・注意報・予報", "ReportDateTime": "2026-12-06T17:00:00+09:00",
                     "EventID": "E", "Headline": {"Text": ""}},
            "Body": {"Tsunami": {"Forecast": {"Item": [
                {"Area": {"Name": "岩手県"}, "Category": {"Kind": {"Name": "津波警報", "Code": "51"}}}]}}}}


@pytest.mark.parametrize("which", ["p2p", "jma"])
def test_tsunami_speech_and_ews_run_even_if_send_fails(monkeypatch, which):
    cog = _tsunami_cog(monkeypatch)

    async def down(channel, **kw):
        raise _SendDown("discord down")

    monkeypatch.setattr(tsunami_mod, "send_with_retry", down)
    if which == "p2p":
        _run(cog.notify_tsunami(_p2p()))
    else:
        _run(cog.notify_tsunami_forecast(_jma()))
    assert len(cog.spoken) == 1                          # 津波警報の読み上げ
    assert cog.ews == ["Warning"]                        # EWS 信号音
    assert cog.delivery and cog.delivery[0][0] is False  # 失敗は従来どおり記録される


@pytest.mark.parametrize("which", ["p2p", "jma"])
def test_tsunami_audio_does_not_wait_for_slow_send(monkeypatch, which):
    cog = _tsunami_cog(monkeypatch)
    sent = []

    async def scenario():
        gate = asyncio.Event()

        async def ews(grade):
            cog.ews.append(grade)
            gate.set()

        cog._play_ews_signal = ews

        async def hold(channel, **kw):                   # EWS 信号音が鳴るまで送信は完了しない
            await asyncio.wait_for(gate.wait(), 2)
            sent.append(kw)

        monkeypatch.setattr(tsunami_mod, "send_with_retry", hold)
        if which == "p2p":
            await cog.notify_tsunami(_p2p())
        else:
            await cog.notify_tsunami_forecast(_jma())

    _run(scenario())
    assert cog.ews == ["Warning"] and len(sent) == 1
    assert cog.delivery and cog.delivery[0][:2] in {(True, "津波情報"), (True, "津波予報")}


# ───────────────────────── 遅延の計測（core/metrics） ─────────────────────────
from datetime import datetime, timedelta, timezone  # noqa: E402

from core import metrics  # noqa: E402


@pytest.fixture
def latency(monkeypatch):
    fresh = metrics.LatencyStats()
    monkeypatch.setattr(metrics, "latency", fresh)
    return fresh


def _jst_now_text(seconds_ago=2):
    jst = timezone(timedelta(hours=9))
    return (datetime.now(jst) - timedelta(seconds=seconds_ago)).strftime("%Y/%m/%d %H:%M:%S")


def test_eew_records_stage_latencies(eew, latency):
    _run(eew.notify_eew(_report(AnnouncedTime=_jst_now_text())))
    stages = latency.summary()["eew"]
    assert set(stages) == {"source_delay", "prepare", "audio_queued", "send"}
    assert stages["source_delay"]["last"] >= 1.0
    assert stages["prepare"]["last"] <= stages["audio_queued"]["last"] + 0.5


def test_eew_test_notifications_are_not_recorded(eew, latency):
    _run(eew.notify_eew(_report(), is_test=True))
    assert latency.summary() == {}


def test_eew_failed_send_is_not_recorded_as_send_latency(eew, latency):
    async def down(kw):
        raise _SendDown("discord down")

    eew.send_behavior = down
    _run(eew.notify_eew(_report()))
    stages = latency.summary().get("eew", {})
    assert "send" not in stages                           # 失敗した送信の所要時間は統計に混ぜない
    assert "prepare" in stages and "audio_queued" in stages


def test_quake_records_stage_latencies(monkeypatch, latency):
    cog = _quake_cog(monkeypatch)
    sent = []

    async def ok(channel, **kw):
        sent.append(kw)

    monkeypatch.setattr(quake_mod, "send_with_retry", ok)
    data = _detail_scale()
    data["issue"]["time"] = _jst_now_text()
    _run(cog.notify_quake(data))
    stages = latency.summary()["quake"]
    assert {"source_delay", "prepare", "audio_queued", "send"} <= set(stages)


@pytest.mark.parametrize("which", ["p2p", "jma"])
def test_tsunami_records_stage_latencies(monkeypatch, latency, which):
    cog = _tsunami_cog(monkeypatch)

    async def ok(channel, **kw):
        pass

    monkeypatch.setattr(tsunami_mod, "send_with_retry", ok)
    if which == "p2p":
        data = _p2p()
        data["issue"]["time"] = _jst_now_text()
        _run(cog.notify_tsunami(data))
    else:
        data = _jma()
        data["Head"]["ReportDateTime"] = (datetime.now(timezone(timedelta(hours=9))) - timedelta(seconds=2)).isoformat()
        _run(cog.notify_tsunami_forecast(data))
    stages = latency.summary()["tsunami"]
    assert {"source_delay", "prepare", "send"} <= set(stages)
