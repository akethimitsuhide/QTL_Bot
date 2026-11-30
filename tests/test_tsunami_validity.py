"""津波予報の有効期間（Head.ValidDateTime）の表示・期限切れ通知のテスト。"""
import asyncio
import os
from datetime import datetime, timedelta

os.environ.setdefault("BOT_TOKEN", "test")
os.environ.setdefault("CHANNEL_ID", "1")

import cogs.tsunami as tsunami_mod
from core.tsunami_validity import (
    ACTION_CANCEL, ACTION_IGNORE, ACTION_REGISTER, JST, ValidityEntry, ValidityTracker,
    decide_validity_action, format_valid_spoken, format_valid_until, parse_valid_datetime,
)
from core.yomiage import TSUNAMI_DEFAULTS, TSUNAMI_TAGS, TemplateSet

NOW = datetime(2026, 11, 30, 13, 5, tzinfo=JST)
VALID = parse_valid_datetime("2026-12-01T15:00:00+09:00")


# ---- 純関数 ----
def test_parse_and_format():
    assert VALID == datetime(2026, 12, 1, 15, 0, tzinfo=JST)
    assert format_valid_until(VALID) == "2026年12月1日15時00分まで"
    assert format_valid_spoken(VALID) == "12月1日15時00分"
    # UTC で届いても JST に直して表示する
    assert format_valid_until(parse_valid_datetime("2026-12-01T06:00:00Z")) == "2026年12月1日15時00分まで"
    # タイムゾーンが無ければ JST
    assert parse_valid_datetime("2026-12-01T15:00:00") == VALID


def test_parse_invalid_values():
    for raw in (None, "", "不明", "2026-13-45", 123):
        assert parse_valid_datetime(raw) is None


def test_decide_validity_action():
    d = lambda **kw: decide_validity_action(**{
        "event_id": "E1", "valid_at": VALID, "max_level": 1, "is_cancelled": False, "now": NOW, **kw})
    assert d() == ACTION_REGISTER
    assert d(max_level=2) == ACTION_CANCEL            # 津波注意報への切り替え
    assert d(max_level=4) == ACTION_CANCEL            # 津波警報への切り替え
    assert d(max_level=0, is_cancelled=True) == ACTION_CANCEL   # 解除
    assert d(valid_at=None) == ACTION_CANCEL          # 期限が無い電文
    assert d(valid_at=NOW) == ACTION_CANCEL           # 既に過ぎている
    assert d(valid_at=NOW - timedelta(hours=1)) == ACTION_CANCEL
    assert d(event_id=None) == ACTION_IGNORE
    assert d(event_id="") == ACTION_IGNORE


def _entry(event_id="E1", valid_at=VALID):
    return ValidityEntry(event_id, valid_at, "津波予報", "2026年11月30日13時00分頃")


def test_tracker_overwrite_cancel_and_due():
    t = ValidityTracker()
    assert t.seconds_until_next(NOW) is None and len(t) == 0
    t.register(_entry("E1", VALID))
    t.register(_entry("E1", VALID + timedelta(hours=3)))   # 続報: 古い期限は上書きされる
    assert len(t) == 1 and t.get("E1").valid_at == VALID + timedelta(hours=3)
    t.register(_entry("E2", VALID))
    assert t.seconds_until_next(NOW) == (VALID - NOW).total_seconds()
    assert t.pop_due(VALID - timedelta(seconds=1)) == []
    due = t.pop_due(VALID)
    assert [e.event_id for e in due] == ["E2"] and len(t) == 1   # 取り出したものは消える
    assert t.cancel("E1") is True and t.cancel("E1") is False and len(t) == 0


def test_tracker_pop_due_is_ordered_and_seconds_never_negative():
    t = ValidityTracker()
    t.register(_entry("late", VALID + timedelta(minutes=5)))
    t.register(_entry("early", VALID))
    assert t.seconds_until_next(VALID + timedelta(hours=1)) == 0.0
    assert [e.event_id for e in t.pop_due(VALID + timedelta(hours=1))] == ["early", "late"]


# ---- TsunamiCog ----
class _Channel:
    def __init__(self):
        self.embeds = []

    async def send(self, *args, **kwargs):
        if kwargs.get("embed") is not None:
            self.embeds.append(kwargs["embed"])


class _Bot:
    def __init__(self):
        self.closed = False

    def is_closed(self):
        return self.closed


def _cog():
    cog = object.__new__(tsunami_mod.TsunamiCog)   # __init__ を通らない生成でも動くこと
    cog.tsunami_channel = cog.channel = _Channel()
    cog.spoken = []

    async def speak_local(text, priority=2):
        cog.spoken.append(text)

    async def noop(*args, **kwargs):
        pass

    cog.speak_local = speak_local
    cog.play_mp3 = noop
    cog._play_ews_signal = noop
    cog.session = None
    cog.bot = _Bot()
    return cog


def _forecast(code="71", kind="津波予報（若干の海面変動）", valid_at=None, event_id="E1",
              title="津波予報"):
    head = {"Title": title, "ReportDateTime": "2026-11-30T13:00:00+09:00", "EventID": event_id,
            "Headline": {"Text": ""}}
    if valid_at is not None:
        head["ValidDateTime"] = valid_at.isoformat()
    return {"Control": {"PublishingOffice": "気象庁"}, "Head": head,
            "Body": {"Tsunami": {"Forecast": {"Item": [
                {"Area": {"Name": "岩手県"}, "Category": {"Kind": {"Name": kind, "Code": code}}}]}}}}


def _future(hours=1):
    return (datetime.now(JST) + timedelta(hours=hours)).replace(microsecond=0)


def test_forecast_embed_shows_valid_until_below_report_time():
    cog = _cog()
    asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=VALID), is_test=True))
    lines = cog.channel.embeds[0].description.split("\n")
    assert lines[0] == "**発表機関:** 気象庁"
    assert lines[1] == "**発表時刻:** 2026年11月30日13時00分頃"
    assert lines[2] == "**有効期限:** 2026年12月1日15時00分まで"


def test_forecast_without_valid_datetime_has_no_valid_line():
    cog = _cog()
    asyncio.run(cog.notify_tsunami_forecast(_forecast(code="62", kind="津波注意報"), is_test=True))
    assert "有効期限" not in cog.channel.embeds[0].description


def test_forecast_registers_validity_and_update_renews_it():
    cog = _cog()
    first, second = _future(1), _future(5)
    asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=first)))
    assert cog._validity_tracker().get("E1").valid_at == first
    asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=second)))   # 続報: 数え直す
    tracker = cog._validity_tracker()
    assert len(tracker) == 1 and tracker.get("E1").valid_at == second


def test_switch_to_watch_or_warning_or_cancel_cancels_validity():
    cases = [("62", "津波注意報"), ("51", "津波警報"), ("50", "津波警報解除")]
    for code, kind in cases:
        cog = _cog()
        asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=_future())))
        assert len(cog._validity_tracker()) == 1
        asyncio.run(cog.notify_tsunami_forecast(_forecast(code=code, kind=kind)))
        assert len(cog._validity_tracker()) == 0, kind


def test_other_event_is_not_cancelled():
    cog = _cog()
    asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=_future(), event_id="E1")))
    asyncio.run(cog.notify_tsunami_forecast(_forecast(code="62", kind="津波注意報", event_id="E2")))
    assert cog._validity_tracker().get("E1") is not None


def test_test_notification_and_past_validity_are_not_registered():
    cog = _cog()
    asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=_future()), is_test=True))
    assert len(cog._validity_tracker()) == 0
    asyncio.run(cog.notify_tsunami_forecast(_forecast(valid_at=_future(-1))))   # 既に過ぎた期限
    assert len(cog._validity_tracker()) == 0


def test_expired_notification_wording():
    cog = _cog()
    asyncio.run(cog.notify_tsunami_validity_expired(_entry()))
    embed = cog.channel.embeds[0]
    assert embed.title == "津波予報の有効期間が終了しました"
    assert embed.description == ("**発表時刻:** 2026年11月30日13時00分頃\n"
                                 "**有効期限:** 2026年12月1日15時00分まで")
    assert cog.spoken == ["津波予報の有効期間が終了しました"]


def test_expired_speech_custom_template(monkeypatch):
    monkeypatch.setattr(tsunami_mod, "_YOMI", TemplateSet(
        TSUNAMI_DEFAULTS, TSUNAMI_TAGS,
        {"TSUNAMI_JMA_VALIDITY_END": "{情報名}は{有効期限}で終了。"}))
    cog = _cog()
    asyncio.run(cog.notify_tsunami_validity_expired(_entry()))
    assert cog.spoken == ["津波予報は12月1日15時00分で終了。"]


def test_worker_notifies_when_due_and_not_when_cancelled():
    async def scenario():
        cog = _cog()
        tracker = cog._validity_tracker()
        now = datetime.now(JST)
        tracker.register(_entry("DUE", now + timedelta(seconds=0.3)))
        tracker.register(_entry("CANCELLED", now + timedelta(seconds=0.3)))
        task = asyncio.create_task(cog._validity_worker())
        await asyncio.sleep(0.05)
        tracker.cancel("CANCELLED")          # 期限前に注意報・警報へ切り替わった想定
        cog._validity_event().set()
        await asyncio.sleep(0.6)
        cog.bot.closed = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return cog

    cog = asyncio.run(scenario())
    assert len(cog.channel.embeds) == 1 and cog.spoken == ["津波予報の有効期間が終了しました"]


def test_worker_wakes_for_newly_registered_earlier_deadline():
    async def scenario():
        cog = _cog()
        task = asyncio.create_task(cog._validity_worker())
        await asyncio.sleep(0.05)            # 登録が無い間は待機している
        cog._validity_tracker().register(_entry("E1", datetime.now(JST) + timedelta(seconds=0.2)))
        cog._validity_event().set()
        await asyncio.sleep(0.5)
        cog.bot.closed = True
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return cog

    assert len(asyncio.run(scenario()).channel.embeds) == 1
