"""
tests/test_subscriptions.py
============================
購読通知の中核ロジック（core/subscriptions.py）: 正規化・保存（0600・アトミック・破損対策）・
判定（地震情報・EEW）・重複防止・秘匿。
"""
import json
import os
import stat

import pytest

from core.subscriptions import (
    DEFAULT_MIN_SCALE, MAX_PREFECTURES, SubscriberGate, Subscription, SubscriptionStore,
    match_eew, match_quake, normalize_prefecture, prefecture_of_text, scale_code, search_prefectures,
)

PREF_MAP = {"岩手県沿岸北部": "岩手県", "石川県能登": "石川県"}


# ---------- 正規化 ----------
@pytest.mark.parametrize("text,expected", [
    ("岩手", "岩手県"), ("岩手県", "岩手県"), ("　東京 ", "東京都"), ("京都", "京都府"),
    ("大阪", "大阪府"), ("北海道", "北海道"), ("ＮＹ", None), ("", None), (None, None), ("岩", None),
])
def test_normalize_prefecture(text, expected):
    assert normalize_prefecture(text) == expected


def test_search_prefectures_orders_and_limits():
    assert search_prefectures("県")[:2] == ["青森県", "岩手県"]
    assert search_prefectures("京") == ["東京都", "京都府"]
    assert len(search_prefectures("", limit=25)) == 25


def test_prefecture_of_text():
    assert prefecture_of_text("岩手県沿岸北部", PREF_MAP) == "岩手県"
    assert prefecture_of_text("石川県志賀町") == "石川県"          # 先頭一致
    assert prefecture_of_text("三陸沖", PREF_MAP) is None          # 沖合は特定できない
    assert prefecture_of_text("", PREF_MAP) is None


@pytest.mark.parametrize("value,expected", [
    (45, 45), (46, 45), (10, 10), (70, 70), (99, None), (-1, None), (True, None),
    ("5弱", 45), ("震度5強", 50), ("5弱以上", 45), ("6強程度", 60), ("7", 70), ("不明", None), (None, None),
])
def test_scale_code(value, expected):
    assert scale_code(value) == expected


# ---------- 設定 ----------
def test_from_dict_sanitizes_bad_values():
    s = Subscription.from_dict(1, {"prefectures": ["岩手", "岩手県", "存在しない", 5, "東京"] + ["北海道"] * 20,
                                   "min_scale": 999, "mode": "evil", "guild_id": "x", "eew": 0})
    assert s.prefectures == ["岩手県", "東京都", "北海道"] and s.min_scale == DEFAULT_MIN_SCALE
    assert s.mode == "dm" and s.guild_id is None and s.eew is False and s.quake is True


def test_from_dict_caps_prefecture_count():
    from core.subscriptions import PREFECTURES
    s = Subscription.from_dict(1, {"prefectures": list(PREFECTURES)})
    assert len(s.prefectures) == MAX_PREFECTURES


def test_repr_hides_identity_and_content():
    text = repr(Subscription(user_id=123456789, prefectures=["岩手県"]))
    assert "123456789" not in text and "岩手" not in text


# ---------- 保存 ----------
def _sub(uid=1, **kw):
    return Subscription(user_id=uid, guild_id=10, prefectures=["岩手県"], **kw)


def test_store_roundtrip_and_delete(tmp_path):
    path = str(tmp_path / "data" / "subs.json")
    st = SubscriptionStore(path)
    assert st.upsert(_sub(1, min_scale=45, mode="both")) and st.upsert(_sub(2))
    st2 = SubscriptionStore(path)
    st2.load()
    assert st2.count() == 2 and st2.get(1).min_scale == 45 and st2.get(1).mode == "both"
    assert st2.delete(1) is True and st2.delete(1) is False
    st3 = SubscriptionStore(path)
    st3.load()
    assert st3.count() == 1 and st3.get(1) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX のみ")
def test_store_file_is_owner_only_and_no_temp_left(tmp_path):
    path = str(tmp_path / "data" / "subs.json")
    st = SubscriptionStore(path)
    st.upsert(_sub(1))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700       # 新規作成したディレクトリ
    assert os.listdir(os.path.dirname(path)) == ["subs.json"]                    # 一時ファイルが残らない


def test_store_enforces_user_cap(tmp_path):
    st = SubscriptionStore(str(tmp_path / "s.json"), max_users=2)
    assert st.upsert(_sub(1)) and st.upsert(_sub(2))
    assert st.upsert(_sub(3)) is False and st.count() == 2
    assert st.upsert(_sub(1, min_scale=50)) is True            # 登録済みの人は更新できる


def test_store_recovers_from_corrupt_file(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("{broken", encoding="utf-8")
    st = SubscriptionStore(str(path))
    st.load()
    assert st.count() == 0
    backups = [p for p in os.listdir(tmp_path) if p.startswith("s.json.corrupt-")]
    assert len(backups) == 1 and not path.exists()
    assert st.upsert(_sub(1))                                   # 退避後は普通に保存できる


def test_store_file_contains_no_unexpected_fields(tmp_path):
    path = str(tmp_path / "s.json")
    SubscriptionStore(path).upsert(_sub(7))
    doc = json.load(open(path, encoding="utf-8"))
    assert set(doc["subscriptions"]["7"]) == {"guild_id", "prefectures", "min_scale", "mode", "eew", "quake", "updated_at"}


# ---------- 判定: 地震情報 ----------
def _pt(pref, scale, addr="x"):
    return {"pref": pref, "scale": scale, "addr": addr}


def test_match_quake_filters_by_pref_and_scale():
    sub = Subscription(1, prefectures=["岩手県", "宮城県"], min_scale=40)
    m = match_quake(sub, "DetailScale", [_pt("岩手県", 40), _pt("岩手県", 45), _pt("宮城県", 30), _pt("青森県", 50)])
    assert m.by_pref == {"岩手県": 45} and m.max_scale == 45          # 宮城は 3 < 4、青森は対象外


def test_match_quake_none_cases():
    sub = Subscription(1, prefectures=["岩手県"], min_scale=40)
    pts = [_pt("岩手県", 50)]
    assert match_quake(sub, "Destination", pts) is None                # 震源のみの情報は対象外
    assert match_quake(sub, "Foreign", pts) is None
    assert match_quake(Subscription(1, prefectures=["岩手県"], quake=False), "DetailScale", pts) is None
    assert match_quake(Subscription(1, prefectures=[]), "DetailScale", pts) is None
    assert match_quake(sub, "DetailScale", [_pt("岩手県", 30)]) is None
    assert match_quake(sub, "DetailScale", []) is None


def test_match_quake_estimated_5_lower_and_addr_fallback():
    sub = Subscription(1, prefectures=["岩手県", "石川県"], min_scale=45)
    pts = [{"scale": 46, "addr": "岩手県沿岸北部"}, {"scale": 50, "addr": "石川県志賀町"}]
    m = match_quake(sub, "ScalePrompt", pts, PREF_MAP)                 # pref 欠落でも addr から都道府県を推定
    assert m.by_pref == {"岩手県": 45, "石川県": 50}


# ---------- 判定: EEW ----------
def _eew(**kw):
    base = {"EventID": "E1", "isWarn": True, "Hypocenter": "三陸沖", "MaxIntensity": "5強",
            "WarnArea": [{"Chiiki": "岩手県沿岸北部", "Pref": "岩手県", "Shindo1": "5弱", "Shindo2": "4", "Type": "警報"},
                         {"Chiiki": "宮城県北部", "Pref": "宮城県", "Shindo1": "4", "Shindo2": None, "Type": "警報"}]}
    base.update(kw)
    return base


def test_match_eew_area_based():
    sub = Subscription(1, prefectures=["岩手県", "宮城県"], min_scale=45)
    m = match_eew(sub, _eew())
    assert m.by_pref == {"岩手県": 45} and m.is_warn and m.basis == "area"     # 宮城は 4 < 5弱


def test_match_eew_open_upper_uses_lower_bound():
    sub = Subscription(1, prefectures=["岩手県"], min_scale=45)
    data = _eew(WarnArea=[{"Chiiki": "岩手県沿岸北部", "Shindo1": "以上", "Shindo2": "5弱"}])
    assert match_eew(sub, data, PREF_MAP).by_pref == {"岩手県": 45}              # Pref 無しは Chiiki から推定


def test_match_eew_forecast_uses_hypocenter_prefecture():
    sub = Subscription(1, prefectures=["岩手県"], min_scale=30)
    data = {"EventID": "E2", "isWarn": False, "Hypocenter": "岩手県沿岸北部", "MaxIntensity": "3", "WarnArea": []}
    m = match_eew(sub, data, PREF_MAP)
    assert m.basis == "hypocenter" and m.by_pref == {"岩手県": 30} and m.is_warn is False
    assert match_eew(sub, {**data, "Hypocenter": "三陸沖"}, PREF_MAP) is None    # 沖合は特定できない
    assert match_eew(sub, {**data, "MaxIntensity": "2"}, PREF_MAP) is None


def test_match_eew_excludes_training_cancel_and_disabled():
    sub = Subscription(1, prefectures=["岩手県"], min_scale=10)
    assert match_eew(sub, _eew(isTraining=True)) is None
    assert match_eew(sub, _eew(isCancel=True)) is None
    assert match_eew(Subscription(1, prefectures=["岩手県"], eew=False), _eew()) is None


# ---------- 重複防止 ----------
def test_gate_notifies_only_on_rise_per_user_and_event():
    g = SubscriberGate(ttl_sec=100)
    assert g.should_notify("q:1", 1, 40, 0.0) is True
    assert g.should_notify("q:1", 1, 40, 1.0) is False         # 同じ震度の続報
    assert g.should_notify("q:1", 1, 30, 2.0) is False         # 下降
    assert g.should_notify("q:1", 1, 50, 3.0) is True          # 上昇
    assert g.should_notify("q:1", 2, 40, 3.0) is True          # 別のユーザーは別管理
    assert g.should_notify("q:2", 1, 40, 3.0) is True          # 別の地震


def test_gate_eew_warn_beats_scale_and_ttl_expires():
    g = SubscriberGate(ttl_sec=10)
    assert g.should_notify("e:1", 1, (0, 40), 0.0) is True      # 予報
    assert g.should_notify("e:1", 1, (1, 40), 1.0) is True      # 同じ震度でも警報になった
    assert g.should_notify("e:1", 1, (1, 40), 2.0) is False
    assert g.should_notify("e:1", 1, (1, 40), 100.0) is True    # 期限切れ後は新規扱い


def test_gate_users_notified_and_forget():
    g = SubscriberGate(ttl_sec=10)
    g.should_notify("e:1", 1, (1, 40), 0.0)
    g.should_notify("e:1", 2, (1, 40), 0.0)
    g.should_notify("e:2", 3, (1, 40), 0.0)
    assert sorted(g.users_notified("e:1", 1.0)) == [1, 2] and g.users_notified("e:1", 50.0) == []
    g.forget("e:1")
    assert g.users_notified("e:1", 1.0) == [] and g.users_notified("e:2", 1.0) == [3]


def test_gate_is_bounded():
    g = SubscriberGate(ttl_sec=10**9)
    for i in range(SubscriberGate.MAX_ENTRIES + 500):
        g.should_notify(f"k{i}", i, 1, float(i))
    assert len(g._d) <= SubscriberGate.MAX_ENTRIES
