"""
tests/test_subscribe_cog.py
============================
SubscribeCog（cogs/subscribe.py）: コマンドの応答が常に本人だけに見えること、他人の設定が
漏れないこと、DM／メンションの配信と重複防止、他の Cog からの呼び出し配線。
"""
import asyncio
import os

os.environ.setdefault("BOT_TOKEN", "test")
os.environ.setdefault("CHANNEL_ID", "1")

import discord  # noqa: E402

import cogs.subscribe as sub_mod  # noqa: E402
from cogs.subscribe import SubscribeCog  # noqa: E402
from core.subscriptions import SubscriptionStore  # noqa: E402


# ---------- 偽物 ----------
class _Resp:
    def __init__(self):
        self.sent = []          # (text, ephemeral)
        self._done = False

    async def send_message(self, text=None, *, ephemeral=False, **kw):
        self.sent.append((text, ephemeral))
        self._done = True

    async def defer(self, *, ephemeral=False):
        self._done = True

    def is_done(self):
        return self._done


class _Followup:
    def __init__(self):
        self.sent = []

    async def send(self, text=None, *, ephemeral=False, **kw):
        self.sent.append((text, ephemeral))


class _Interaction:
    def __init__(self, uid, guild_id=10):
        self.user = type("U", (), {"id": uid, "guild_permissions": None, "roles": []})()
        self.guild_id = guild_id
        self.response = _Resp()
        self.followup = _Followup()

    @property
    def replies(self):
        return self.response.sent + self.followup.sent


class _DmUser:
    def __init__(self, uid, bot, exc=None):
        self.uid, self.bot, self.exc = uid, bot, exc

    async def send(self, *, embed):
        if self.exc is not None:
            raise self.exc
        self.bot.dms.setdefault(self.uid, []).append(embed)


class _Bot:
    def __init__(self):
        self.dms = {}
        self.fail = {}                  # uid → 例外

    def get_user(self, uid):
        return _DmUser(uid, self, self.fail.get(uid))

    async def fetch_user(self, uid):
        return self.get_user(uid)


class _Channel:
    def __init__(self, guild_id=10):
        self.guild = type("G", (), {"id": guild_id})()
        self.sent = []

    async def send(self, **kw):
        self.sent.append(kw)


def _cog(tmp_path):
    bot = _Bot()
    cog = SubscribeCog(bot)
    cog.store = SubscriptionStore(str(tmp_path / "subs.json"), 50)
    return cog, bot


def _run(coro):
    return asyncio.run(coro)


def _cmd(cog, name, interaction, *args, **kw):
    return _run(getattr(cog, name).callback(cog, interaction, *args, **kw))


def _setup_user(cog, uid, prefs=("岩手県",), guild_id=10, **kw):
    ia = _Interaction(uid, guild_id)
    for p in prefs:
        _cmd(cog, "slash_add", ia, p)
    if kw:
        _cmd(cog, "slash_set", _Interaction(uid, guild_id), **kw)
    return ia


QUAKE = {
    "issue": {"type": "DetailScale"},
    "earthquake": {"time": "2026/11/27 05:37:00", "hypocenter": {"name": "岩手県沖", "magnitude": 6.5}},
    "points": [{"pref": "岩手県", "addr": "盛岡市", "scale": 45}, {"pref": "宮城県", "addr": "仙台市", "scale": 40}],
}


# ---------- コマンド: プライバシー ----------
def test_all_command_replies_are_ephemeral(tmp_path):
    cog, _ = _cog(tmp_path)
    ia = _Interaction(1)
    _cmd(cog, "slash_add", ia, "岩手")
    _cmd(cog, "slash_set", ia, min_scale=45, mode="both")
    _cmd(cog, "slash_show", ia)
    _cmd(cog, "slash_remove", ia, "岩手県")
    _cmd(cog, "slash_test", ia)
    _cmd(cog, "slash_off", ia)
    replies = ia.replies
    assert len(replies) >= 6 and all(eph is True for _, eph in replies)


def test_show_never_reveals_other_users_settings(tmp_path):
    cog, _ = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("沖縄県",), min_scale=70)
    other = _Interaction(2)
    _cmd(cog, "slash_show", other)
    text = other.replies[0][0]
    assert "沖縄" not in text and "震度7" not in text and "まだ購読していません" in text


def test_remove_autocomplete_only_offers_own_prefectures(tmp_path):
    cog, _ = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("沖縄県",))
    _setup_user(cog, 2, prefs=("岩手県",))
    choices = _run(cog._ac_remove(_Interaction(2), ""))
    assert [c.value for c in choices] == ["岩手県"]
    assert _run(cog._ac_remove(_Interaction(3), "")) == []


def test_mention_mode_warns_about_visibility_and_dm_is_default(tmp_path):
    cog, _ = _cog(tmp_path)
    _setup_user(cog, 1)
    assert cog.store.get(1).mode == "dm"
    ia = _Interaction(1)
    _cmd(cog, "slash_set", ia, mode="mention")
    assert "他のメンバーにも" in ia.replies[0][0]
    ia2 = _Interaction(1)
    _cmd(cog, "slash_set", ia2, mode="dm")
    assert "他のメンバーにも" not in ia2.replies[0][0]


def test_add_validates_limits_and_off_deletes(tmp_path):
    cog, _ = _cog(tmp_path)
    ia = _Interaction(1)
    _cmd(cog, "slash_add", ia, "でたらめ")
    assert "認識できません" in ia.replies[0][0] and cog.store.get(1) is None
    for p in ["北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県", "群馬県"]:
        _cmd(cog, "slash_add", _Interaction(1), p)
    ia2 = _Interaction(1)
    _cmd(cog, "slash_add", ia2, "埼玉県")
    assert "最大 10 件" in ia2.replies[0][0] and len(cog.store.get(1).prefectures) == 10
    ia3 = _Interaction(1)
    _cmd(cog, "slash_off", ia3)
    assert cog.store.get(1) is None and "削除" in ia3.replies[0][0]


def test_user_cap_message(tmp_path):
    cog, _ = _cog(tmp_path)
    cog.store = SubscriptionStore(str(tmp_path / "s.json"), 1)
    _setup_user(cog, 1)
    ia = _Interaction(2)
    _cmd(cog, "slash_add", ia, "岩手県")
    assert "上限" in ia.replies[0][0] and cog.store.get(2) is None


def test_test_command_sends_dm_and_reports_failure(tmp_path):
    cog, bot = _cog(tmp_path)
    ia = _Interaction(1)
    _cmd(cog, "slash_test", ia)
    assert len(bot.dms[1]) == 1 and "DM に送りました" in ia.replies[0][0]
    bot.fail[2] = discord.Forbidden(type("R", (), {"status": 403, "reason": "x"})(), "closed")
    ia2 = _Interaction(2)
    _cmd(cog, "slash_test", ia2)
    assert "送れませんでした" in ia2.replies[0][0]


def test_access_mode_admin_blocks_regular_user(tmp_path, monkeypatch):
    cog, _ = _cog(tmp_path)
    monkeypatch.setattr(sub_mod, "QTL_SUBSCRIBE_ACCESS", "admin")
    ia = _Interaction(1)
    _cmd(cog, "slash_add", ia, "岩手県")
    assert "権限がありません" in ia.replies[0][0] and cog.store.count() == 0
    assert _run(cog._ac_add(ia, "")) == []


# ---------- 配信: 地震情報 ----------
def test_quake_dm_contains_only_matched_prefectures(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県", "宮城県"), min_scale=45)
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], _Channel(), True))
    embed = bot.dms[1][0]
    body = embed.fields[0].value
    assert "岩手県: 震度5弱" in body and "宮城県" not in body          # 宮城は 4 < 5弱
    assert "購読" in embed.title


def test_quake_no_dm_for_unmatched_or_wrong_type(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("沖縄県",), min_scale=10)
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], _Channel(), True))
    _setup_user(cog, 2, prefs=("岩手県",), min_scale=10)
    _run(cog._dispatch_quake(QUAKE, "Destination", QUAKE["points"], _Channel(), True))
    assert bot.dms == {}


def test_quake_dedupe_notifies_again_only_when_scale_rises(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), min_scale=40)
    ch = _Channel()
    _run(cog._dispatch_quake(QUAKE, "ScalePrompt", QUAKE["points"], ch, True))
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], ch, True))      # 同じ地震・同じ震度
    assert len(bot.dms[1]) == 1
    higher = [{"pref": "岩手県", "addr": "盛岡市", "scale": 55}]
    _run(cog._dispatch_quake(QUAKE, "DetailScale", higher, ch, True))
    assert len(bot.dms[1]) == 2


def test_mention_goes_to_same_guild_channel_and_leaks_no_details(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), guild_id=10, mode="mention", min_scale=40)
    _setup_user(cog, 2, prefs=("岩手県",), guild_id=99, mode="mention", min_scale=40)      # 別サーバーで設定
    _setup_user(cog, 3, prefs=("岩手県",), guild_id=10, mode="both", min_scale=40)
    ch = _Channel(guild_id=10)
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], ch, True))
    assert len(ch.sent) == 1
    msg = ch.sent[0]
    assert "<@1>" in msg["content"] and "<@3>" in msg["content"] and "<@2>" not in msg["content"]
    import re
    assert "岩手" not in msg["content"] and not re.search(r"震度\s*[1-7]", msg["content"])     # 地域・震度の数値は書かない
    am = msg["allowed_mentions"]
    assert am.everyone is False and am.roles is False and {u.id for u in am.users} == {1, 3}
    assert list(bot.dms) == [3]                                                           # DM は both の人だけ


def test_mention_is_skipped_when_channel_notice_not_posted(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), mode="mention", min_scale=40)
    _setup_user(cog, 2, prefs=("岩手県",), mode="dm", min_scale=40)
    ch = _Channel()
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], ch, False))           # 通知本体は出ない
    assert ch.sent == [] and list(bot.dms) == [2]
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], ch, True))            # 後で本体が出た → メンションする
    assert len(ch.sent) == 1


def test_mentions_are_chunked(tmp_path):
    cog, _ = _cog(tmp_path)
    ch = _Channel()
    ids = list(range(1, sub_mod._MENTIONS_PER_MESSAGE * 2 + 5))
    assert _run(cog._send_mentions(ch, ids, "地震情報")) == len(ids)
    assert len(ch.sent) == 3 and all(len(m["content"]) < 2000 for m in ch.sent)


# ---------- 配信: EEW ----------
EEW = {"EventID": "E1", "isWarn": True, "Hypocenter": "三陸沖", "MaxIntensity": "5強", "Magunitude": "7.0",
       "WarnArea": [{"Chiiki": "岩手県沿岸北部", "Pref": "岩手県", "Shindo1": "5弱", "Shindo2": "4"}]}


def test_eew_warning_dm_and_dedupe_and_cancel(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), min_scale=40)
    _setup_user(cog, 2, prefs=("沖縄県",), min_scale=10)
    _run(cog._dispatch_eew(EEW, _Channel()))
    assert list(bot.dms) == [1] and "警報" in bot.dms[1][0].title
    assert "岩手県: 震度5弱程度" in bot.dms[1][0].fields[0].value
    _run(cog._dispatch_eew({**EEW, "Serial": 2}, _Channel()))                              # 同じ内容の続報
    assert len(bot.dms[1]) == 1
    _run(cog._dispatch_eew({"EventID": "E1", "isCancel": True}, _Channel()))
    assert len(bot.dms[1]) == 2 and "キャンセル" in bot.dms[1][1].title
    assert 2 not in bot.dms                                                                  # 通知していない人には送らない


def test_eew_forecast_by_hypocenter_and_warn_upgrade_renotifies(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), min_scale=30)
    forecast = {"EventID": "E2", "isWarn": False, "Hypocenter": "岩手県沿岸北部", "MaxIntensity": "3", "WarnArea": []}
    _run(cog._dispatch_eew(forecast, _Channel()))
    assert "予報" in bot.dms[1][0].title
    _run(cog._dispatch_eew({**EEW, "EventID": "E2"}, _Channel()))                           # 警報へ
    assert len(bot.dms[1]) == 2 and "警報" in bot.dms[1][1].title


def test_eew_cancel_is_not_sent_to_mention_only_users(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), mode="mention", min_scale=40)
    ch = _Channel()
    _run(cog._dispatch_eew(EEW, ch))
    assert len(ch.sent) == 1 and bot.dms == {}
    _run(cog._dispatch_eew({"EventID": "E1", "isCancel": True}, ch))
    assert bot.dms == {}


# ---------- DM 失敗の扱い ----------
def test_dm_forbidden_is_flagged_only_for_that_user_and_not_found_deletes(tmp_path):
    cog, bot = _cog(tmp_path)
    _setup_user(cog, 1, prefs=("岩手県",), min_scale=40)
    _setup_user(cog, 2, prefs=("岩手県",), min_scale=40)
    resp = type("R", (), {"status": 403, "reason": "x"})()
    bot.fail[1] = discord.Forbidden(resp, "closed")
    bot.fail[2] = discord.NotFound(type("R", (), {"status": 404, "reason": "x"})(), "gone")
    _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], _Channel(), True))
    ia = _Interaction(1)
    _cmd(cog, "slash_show", ia)
    assert "DM を送れませんでした" in ia.replies[0][0]
    assert cog.store.get(2) is None                                # 削除済みアカウントの設定は消す


def test_no_subscribers_means_no_work(tmp_path):
    cog, bot = _cog(tmp_path)
    cog.schedule_quake(QUAKE, "DetailScale", QUAKE["points"], _Channel(), True)     # 例外・タスク生成なし
    cog.schedule_eew(EEW, _Channel())
    assert cog._tasks == set() and bot.dms == {}


# ---------- 秘匿（ログ・外部転送） ----------
def test_logs_do_not_contain_user_ids_or_prefectures(tmp_path, caplog):
    cog, _ = _cog(tmp_path)
    _setup_user(cog, 987654321, prefs=("岩手県",), min_scale=40, mode="both")
    with caplog.at_level("DEBUG", logger="QTLBot"):
        _run(cog._dispatch_quake(QUAKE, "DetailScale", QUAKE["points"], _Channel(), True))
        _run(cog._dispatch_eew(EEW, _Channel()))
        _run(cog._dispatch_eew({"EventID": "E1", "isCancel": True}, _Channel()))
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "購読通知" in logged and "987654321" not in logged and "岩手県" not in logged


def test_mentions_do_not_use_send_with_retry():
    # send_with_retry は Webhook への転送経路を持つため、ユーザー ID を含む送信では使わない
    assert not hasattr(sub_mod, "send_with_retry")


# ---------- 他の Cog からの配線 ----------
import cogs.eew as eew_mod  # noqa: E402
import cogs.quake as quake_mod  # noqa: E402


class _Recorder:
    def __init__(self, boom=False):
        self.calls, self.boom = [], boom

    def schedule_quake(self, *a):
        self.calls.append(("quake", a))
        if self.boom:
            raise RuntimeError("boom")

    def schedule_eew(self, *a):
        self.calls.append(("eew", a))
        if self.boom:
            raise RuntimeError("boom")


class _BotWith:
    def __init__(self, rec):
        self.rec = rec

    def get_cog(self, name):
        return self.rec if name == "SubscribeCog" else None


def test_quake_hook_passes_filter_result_and_survives_errors():
    cog = object.__new__(quake_mod.QuakeInfoCog)
    rec = _Recorder()
    cog.bot = _BotWith(rec)
    cog._schedule_subscribers({"x": 1}, "DetailScale", [], "ch", True)
    assert rec.calls[0][0] == "quake" and rec.calls[0][1][-1] is True
    cog.bot = _BotWith(_Recorder(boom=True))
    cog._schedule_subscribers({}, "DetailScale", [], "ch", False)       # 例外でも通知本体を止めない
    cog.bot = _BotWith(None)
    cog._schedule_subscribers({}, "DetailScale", [], "ch", False)       # SubscribeCog 未登録でも何もしない


def test_quake_filters_unchanged(monkeypatch):
    settings = {"QUAKE_ENABLE_SCALE_PROMPT": True, "QUAKE_ENABLE_DESTINATION": False,
                "QUAKE_ENABLE_SCALE_AND_DEST": True, "QUAKE_ENABLE_DETAIL_SCALE": True,
                "QUAKE_ENABLE_FOREIGN": True, "QUAKE_ENABLE_OTHER": True,
                "QUAKE_MIN_SCALE": 30, "QUAKE_MIN_MAG": 3.0, "QUAKE_MIN_DEPTH": 0, "QUAKE_MAX_DEPTH": 700}
    monkeypatch.setattr(quake_mod.rs, "get", lambda k: settings[k])
    f = quake_mod.QuakeInfoCog._passes_quake_filters
    ok = ("DetailScale", {"maxScale": 40}, {"magnitude": 5.0, "depth": 10})
    assert f(*ok) is True
    assert f("Destination", {"maxScale": 40}, {"magnitude": 5.0, "depth": 10}) is False     # 種別が無効
    assert f("DetailScale", {"maxScale": 20}, {"magnitude": 5.0, "depth": 10}) is False     # 最小震度未満
    assert f("DetailScale", {"maxScale": -1}, {"magnitude": 2.0, "depth": 10}) is False     # M 未満
    assert f("DetailScale", {"maxScale": 40}, {"magnitude": 5.0, "depth": 800}) is False    # 深すぎる
    assert f("DetailScale", {"maxScale": 40}, {"magnitude": -1, "depth": -1}) is True       # 不明は通す


def test_eew_hook_calls_subscribe_cog_before_building_notification(monkeypatch):
    cog = object.__new__(eew_mod.EewCog)
    rec = _Recorder()
    cog.bot = _BotWith(rec)
    cog.eew_channel = cog.p2p_eew_channel = cog.channel = "CH"
    monkeypatch.setattr(eew_mod.rs, "get", lambda k: True)

    class _Stop(Exception):
        pass

    def stop(*a, **k):
        raise _Stop()
    monkeypatch.setattr(cog, "_update_cumulative_warn_areas", stop, raising=False)
    cog.recent_eews, cog.eew_state = {}, {}
    cog.recent_eews_max_size = cog._eew_state_max_size = 10
    data = {"EventID": "E1", "Serial": 1}
    try:
        _run(cog.notify_eew(data, source="p2p_eew"))
    except _Stop:
        pass
    except Exception:
        pass
    assert rec.calls and rec.calls[0][0] == "eew" and rec.calls[0][1] == (data, "CH")
    rec.calls.clear()
    try:
        _run(cog.notify_eew({**data, "isTraining": True}, source="p2p_eew"))
    except Exception:
        pass
    assert rec.calls == []                                           # 訓練報は購読通知しない
    try:
        _run(cog.notify_eew(data, is_test=True, source="p2p_eew"))
    except Exception:
        pass
    assert rec.calls == []                                           # テスト通知も対象外
    try:
        _run(cog.notify_eew(data, source="wolfx"))
    except Exception:
        pass
    assert rec.calls == []                       # Wolfx 由来は購読の仕組みで配信しない


# ---------- スラッシュコマンドの登録（Discord に送る定義が正しいこと） ----------
def test_slash_commands_register_and_serialize(tmp_path):
    from discord.ext import commands as dcmds

    async def run():
        bot = dcmds.Bot(command_prefix="!", intents=discord.Intents.default())
        await bot.add_cog(SubscribeCog(bot))
        groups = {c.name: c for c in bot.tree.get_commands()}
        group = groups["qtl_notify"]
        assert {c.name for c in group.commands} == {"add", "remove", "set", "show", "test", "off"}
        data = group.to_dict(bot.tree)                       # Discord へ送る定義に変換できる
        assert data["dm_permission"] is False if "dm_permission" in data else True
        by_name = {o["name"]: o for o in data["options"]}
        set_opts = {o["name"]: o for o in by_name["set"]["options"]}
        assert [c["value"] for c in set_opts["mode"]["choices"]] == ["dm", "mention", "both"]
        assert [c["value"] for c in set_opts["min_scale"]["choices"]] == [10, 20, 30, 40, 45, 50, 55, 60, 70]
        assert all(not o.get("required") for o in set_opts.values())
        assert by_name["add"]["options"][0]["autocomplete"] is True
        await bot.close()

    asyncio.run(run())
