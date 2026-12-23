"""
tests/test_kyoshin_kevi.py
==========================
algorithm="kevi"（KyoshinEewViewer の検知アルゴリズム、core/kyoshin_detector.py、2026-12-20 追加）の
合成データによるテスト。実データ・実際の観測点は使わない。

KyoshinEewViewer の作者（ingen084氏）の記事と、2022年12月時点のソース（KyoshinMonitorWatchService.cs・
RealtimeObservationPoint.cs・KyoshinEvent.cs）から読み取った次の動作を確かめる:
  - 直近約10秒の「最新値 − 最古値」を上昇幅（diff）とする
  - 自観測点の diff が 1.1 以上で、近隣（半径50km・近い順に最大12点）のうち diff が 0.5 以上の点数が
    min(有効な近隣数, max(有効な近隣数 / 3, 4)) 以上なら揺れと判定（東京都・神奈川県は / 1.5）
  - 近隣が無い観測点は diff が 2.0 以上で単独判定
  - 観測点ごとの期限（検知時の震度で 10/15/30/60/90 秒）で終了を管理
  - 近隣のイベントは古い方へ統合。250km 以内のイベントどうしも統合
  - 異常値（常に高い値を出し続ける観測点）の一時除外と復帰
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

from core.kyoshin_detector import DetectorConfig, EventManager  # noqa: E402
from core.kyoshin_stations import DENSE_REGIONS, KyoshinStationMeta, build_near_points  # noqa: E402


def _meta(code, lat, lon, region="r"):
    return KyoshinStationMeta(code=code, name=code, region=region, sub_region="s",
                              latitude=lat, longitude=lon, pixel_x=0, pixel_y=0)


def _grid(n=10, step=0.1, region="r", lat0=35.0, lon0=135.0):
    return [_meta(f"c{i}_{j}", lat0 + i * step, lon0 + j * step, region) for i in range(n) for j in range(n)]


def _manager(stations, **cfg):
    config = DetectorConfig(algorithm="kevi", startup_warmup_sec=0, **cfg)
    mgr = EventManager(config)
    near = build_near_points(stations)
    for s in stations:
        mgr.register_station(s.code, near_points=near[s.code], dense_region=s.region in DENSE_REGIONS,
                             location=(s.latitude, s.longitude))
    return mgr


def _drive(mgr, t0, t1, value_of):
    """t0 <= t < t1 の各秒に、value_of(t, code) の値（None なら取り込まない）を ingest して tick する。"""
    changes = []
    for t in range(t0, t1):
        for code in mgr.stations:
            v = value_of(t, code)
            if v is not None:
                mgr.ingest(code, v, float(t))
        changes += mgr.tick(float(t))
    return changes


def _step(rising, before=0.0, after=1.5, at=20):
    return lambda t, code: (after if (t >= at and code in rising) else before)


# ---------------------------------------------------------------- diff の定義

def test_diff_is_latest_minus_oldest_in_about_10_seconds():
    mgr = _manager(_grid(2))
    code = "c0_0"
    for t in range(0, 6):
        mgr.ingest(code, 0.0, float(t))
    for t in range(6, 8):
        mgr.ingest(code, 2.0, float(t))
    st = mgr.stations[code]
    mgr._kevi_refresh(st, 7.0)
    assert st._kevi_diff == 2.0 and st._kevi_latest == 2.0
    for t in range(8, 20):
        mgr.ingest(code, 2.0, float(t))
    mgr._kevi_refresh(st, 19.0)
    assert st._kevi_diff == 0.0                  # 上昇から約10秒たつと、上昇幅は 0 に戻る


def test_stale_latest_is_treated_as_missing():
    mgr = _manager(_grid(2))
    for t in range(0, 5):
        mgr.ingest("c0_0", 1.0, float(t))
    st = mgr.stations["c0_0"]
    mgr._kevi_refresh(st, 4.0)
    assert st._kevi_latest == 1.0
    mgr._kevi_refresh(st, 9.0)                   # 最後の取り込みから 5 秒（既定 3 秒を超える）
    assert st._kevi_latest is None and st._kevi_diff == 0.0


# ---------------------------------------------------------------- 近隣の必要数

def test_single_station_rising_is_not_detected():
    mgr = _manager(_grid())
    changes = _drive(mgr, 0, 26, _step({"c5_5"}))
    assert not mgr.events and not [c for c in changes if c.kind == "created"]


def test_needs_four_rising_neighbors_by_default():
    mgr = _manager(_grid())
    center = "c5_5"
    near = mgr.stations[center].near_points
    assert len(near) == 12
    for k, expected in ((3, 0), (4, 1)):
        m = _manager(_grid())
        _drive(m, 0, 26, _step({center, *near[:k]}))
        assert len(m.events) == expected, k


def test_dense_region_needs_more_neighbors():
    """東京都・神奈川県は近隣15点で、必要数は max(15 / 1.5, 4) = 10 点。"""
    stations = _grid(region="東京都")
    center = "c5_5"
    mgr = _manager(stations)
    near = mgr.stations[center].near_points
    assert len(near) == 15
    for k, expected in ((9, 0), (10, 1)):
        m = _manager(stations)
        _drive(m, 0, 26, _step({center, *near[:k]}))
        assert len(m.events) == expected, k


def test_station_without_near_points_needs_diff_2():
    for after, expected in ((1.5, 0), (2.0, 1)):
        mgr = EventManager(DetectorConfig(algorithm="kevi", startup_warmup_sec=0))
        mgr.register_station("solo", near_points=[], location=(35.0, 135.0))
        _drive(mgr, 0, 26, lambda t, code, a=after: (a if t >= 20 else 0.0))
        assert len(mgr.events) == expected, after


def test_small_rise_is_not_a_candidate():
    mgr = _manager(_grid())
    near = mgr.stations["c5_5"].near_points
    _drive(mgr, 0, 26, _step({"c5_5", *near[:8]}, after=1.0))     # 自観測点の diff が 1.1 に届かない
    assert not mgr.events


def test_warmup_suppresses_detection():
    mgr = _manager(_grid(), )
    mgr.config.startup_warmup_sec = 30.0
    near = mgr.stations["c5_5"].near_points
    _drive(mgr, 0, 28, _step({"c5_5", *near[:6]}))
    assert not mgr.events


# ---------------------------------------------------------------- 期限と終了

def _run_to_end(before, after):
    """6点が同時に before から after へ上昇し、そのまま推移したとき、(最後に検知した秒, イベントが終了した秒) を返す。"""
    mgr = _manager(_grid())
    near = mgr.stations["c5_5"].near_points
    rising = {"c5_5", *near[:6]}
    for t in range(0, 140):
        for code in mgr.stations:
            mgr.ingest(code, after if (t >= 20 and code in rising) else before, float(t))
        for change in mgr.tick(float(t)):
            if change.kind == "ended":
                assert not mgr.events
                return float(change.event.last_rise_at), float(t)
    raise AssertionError("イベントが終了しなかった")


def test_weak_event_expires_in_15_seconds_and_strong_in_60():
    # 検知時の最新値が 0.0（Weak: 15秒）と 3.5（Strong: 60秒）の場合の、最後の検知から終了までの秒数
    weak_last, weak_end = _run_to_end(before=-1.5, after=0.0)
    strong_last, strong_end = _run_to_end(before=0.0, after=3.5)
    assert 15 <= weak_end - weak_last <= 17
    assert 60 <= strong_end - strong_last <= 62


def test_expiry_levels_follow_the_intensity_at_detection():
    mgr = _manager(_grid(2))
    secs = [mgr._kevi_expire_sec(v) for v in (-2.0, -0.5, 1.0, 3.0, 5.0)]
    assert secs == [10.0, 15.0, 30.0, 60.0, 90.0]
    assert mgr._kevi_expire_sec(0.5) == 15.0 and mgr._kevi_expire_sec(4.5) == 60.0   # 境界は「超える」で上のレベル


# ---------------------------------------------------------------- 統合

def _clusters(lat_b):
    a = [_meta(f"a{i}", 35.0 + 0.03 * i, 135.0) for i in range(6)]
    b = [_meta(f"b{i}", lat_b + 0.03 * i, 135.0) for i in range(6)]
    return a + b


def _cluster_step(t, code):
    start = 20 if code.startswith("a") else 23
    return 1.5 if t >= start else 0.0


def test_events_within_250km_are_merged_into_the_oldest():
    mgr = _manager(_clusters(36.0))               # 約111km 離れた2つの一群
    changes = _drive(mgr, 0, 28, _cluster_step)
    assert len(mgr.events) == 1
    ev = next(iter(mgr.events.values()))
    assert ev.created_at == 20.0                  # 古い方のイベントが残る
    assert {f"a{i}" for i in range(6)} | {f"b{i}" for i in range(6)} == ev.member_station_ids
    assert any(c.kind == "merged" for c in changes)


def test_events_farther_than_250km_stay_separate():
    mgr = _manager(_clusters(38.5))               # 約390km 離れた2つの一群
    _drive(mgr, 0, 28, _cluster_step)
    assert len(mgr.events) == 2


# ---------------------------------------------------------------- 異常値の一時除外

def test_stuck_high_station_is_disabled_and_restored():
    mgr = _manager(_grid(5))
    code = "c2_2"
    stuck = lambda t, c: (4.0 if (c == code and t < 20) else 0.0)           # noqa: E731
    _drive(mgr, 0, 5, stuck)
    assert not mgr.stations[code].blacklisted                                # 履歴が足りない間は除外しない
    _drive(mgr, 5, 14, stuck)
    assert mgr.stations[code].blacklisted
    _drive(mgr, 14, 24, stuck)                                               # 20秒で値が 0 に戻る
    assert not mgr.stations[code].blacklisted
    assert all(not s.blacklisted for s in mgr.stations.values())


def test_uniformly_high_area_is_not_treated_as_outlier():
    """周囲も同じように高い（実際に強く揺れている）ときは、異常値として除外しない。"""
    mgr = _manager(_grid(5))
    _drive(mgr, 0, 20, lambda t, c: 4.0)
    assert all(not s.blacklisted for s in mgr.stations.values())


# ---------------------------------------------------------------- 近隣の構築・既定値

def test_build_near_points_radius_count_and_dense_regions():
    nb = build_near_points(_grid(10))
    assert all(len(v) == 12 for k, v in nb.items() if k == "c5_5")
    tokyo = build_near_points(_grid(10, region="神奈川県"))
    assert len(tokyo["c5_5"]) == 15
    far = [_meta("a", 35.0, 135.0), _meta("b", 35.0 + 60 / 111.0, 135.0)]      # 約60km（50km 以上）
    assert build_near_points(far) == {"a": [], "b": []}


def test_default_algorithm_stays_legacy_and_ingest_keeps_disabled_stations():
    assert DetectorConfig().algorithm == "legacy"
    mgr = _manager(_grid(3))
    mgr.stations["c0_0"].blacklisted = True
    mgr.ingest("c0_0", 1.0, 1.0)
    assert mgr.stations["c0_0"].history                                      # 除外中も履歴は蓄積する


def test_inactive_pixel_is_missing_when_sentinel_is_none():
    """色の無い画素は、代表値に置き換えず欠測（None）にできる。"""
    from core.kyoshin_stations import make_patch_shindo_sampler, make_shindo_decoder

    gray = (128, 128, 128)
    assert make_shindo_decoder(None)(*gray) is None
    pixels = {(0, 0): gray}
    assert make_patch_shindo_sampler(None, 1)(pixels, 0, 0, 1, 1) is None
