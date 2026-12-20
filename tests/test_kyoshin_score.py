"""
tests/test_kyoshin_score.py
===========================
距離重み付けスコアによる空間検証（core/kyoshin_detector.py の EventManager._passes_score、
core/kyoshin_stations.py の build_score_neighbors、2026-12-20 追加）の、合成データによるテスト。

【背景】KyoshinEewViewer では検知しないのに Bot だけ検知する誤検知がある。Bot の従来の判定は
「近隣K点のうちN点が同時に上昇」だけで、近隣K点が画像上で近接している（色ノイズが相関する）と、
単一のノイズ源で満たしてしまう。KyoshinEewViewer の考え方（近すぎる点の重みを下げる・遠くの
近隣が無反応なら減点する）を参考に、従来の判定に追加の絞り込みを入れた。
ここでは、観測点を人工的に配置し、「近接した一群だけが上昇」（ノイズ）と「広い範囲で上昇」
（本物の揺れ）を作って、判定の違いを確かめる。実データ・実際の観測点は使わない。
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

from core.kyoshin_detector import DetectorConfig, EventManager, distance_weight  # noqa: E402
from core.kyoshin_stations import (  # noqa: E402
    KyoshinStationMeta, build_k_nearest_neighbors, build_score_neighbors, haversine_km,
)

LAT0, LON0 = 35.0, 135.0


def _meta(code, lat, lon):
    return KyoshinStationMeta(code=code, name=code, region="r", sub_region="s",
                              latitude=lat, longitude=lon, pixel_x=0, pixel_y=0)


def _stations(n_cluster=7, n_far=60, extra_far_km=None):
    """近接した一群（約0.2km間隔）と、その周囲20〜35km の環状の観測点（隣同士は約3km）を作る。
    環状の観測点が十分に密なので、環状の観測点のK近傍は環状の観測点どうしになる。"""
    st = [_meta(f"c{i}", LAT0 + i * 0.002, LON0) for i in range(n_cluster)]
    for i in range(n_far):
        th = 2 * math.pi * i / n_far
        r = 0.18 + 0.14 * (i % 3) / 2          # 約20〜35km
        st.append(_meta(f"f{i}", LAT0 + r * math.cos(th), LON0 + r * 1.2 * math.sin(th)))
    if extra_far_km:
        st.append(_meta("x0", LAT0 + extra_far_km / 111.0, LON0))
    return st


def _manager(stations, score_enabled=True, with_score_neighbors=True, **cfg):
    config = DetectorConfig(rise_threshold=1.0, neighbor_trigger_count=3, startup_warmup_sec=0,
                            score_enabled=score_enabled, **cfg)
    mgr = EventManager(config)
    knn = build_k_nearest_neighbors(stations, 6)
    score = build_score_neighbors(stations) if with_score_neighbors else {}
    for s in stations:
        mgr.register_station(s.code, neighbors=knn[s.code], score_neighbors=score.get(s.code))
    return mgr


def _run(mgr, rising, rise=2.0, quiet_ticks=30, rise_ticks=3):
    """quiet_ticks 秒は全点 0.0。その後 rise_ticks 秒、rising の観測点だけ rise 上昇させる。"""
    codes = list(mgr.stations)
    t = 0
    for _ in range(quiet_ticks):
        for c in codes:
            mgr.ingest(c, 0.0, float(t))
        mgr.tick(float(t))
        t += 1
    for _ in range(rise_ticks):
        for c in codes:
            mgr.ingest(c, rise if c in rising else 0.0, float(t))
        mgr.tick(float(t))
        t += 1
    return len(mgr.events)


def _codes(prefix, n):
    return {f"{prefix}{i}" for i in range(n)}


# ---------------------------------------------------------------- 重みと近隣

def test_distance_weight_curve():
    assert distance_weight(0, 14, 60) == 0
    assert distance_weight(7, 14, 60) == 0.5
    assert distance_weight(14, 14, 60) == 1.0
    assert math.isclose(distance_weight(37, 14, 60), 0.5)
    assert distance_weight(60, 14, 60) == 0
    assert distance_weight(90, 14, 60) == 0


def test_build_score_neighbors():
    stations = _stations(extra_far_km=100)
    nb = build_score_neighbors(stations)
    c0 = nb["c0"]
    codes = [c for c, _w in c0]
    assert "c0" not in codes                      # 自分自身は含めない
    assert "x0" not in codes                      # 60km 以上は含めない
    assert all(0 < w <= 1.0 for _c, w in c0)
    assert len(c0) == 50                          # 既定の最大 50 点
    assert {f"c{i}" for i in range(1, 7)} <= set(codes)   # 近い順なので、近接した一群は全て入る
    dists = [haversine_km(stations[0].latitude, stations[0].longitude,
                          next(s for s in stations if s.code == c).latitude,
                          next(s for s in stations if s.code == c).longitude) for c in codes]
    assert dists == sorted(dists)                 # 近い順
    assert len(build_score_neighbors(stations, max_count=10)["c0"]) == 10
    # 近接した一群の重みは小さく、遠い観測点の重みは大きい
    w = dict(c0)
    assert max(w[f"c{i}"] for i in range(1, 7)) < 0.2
    assert min(wt for code, wt in c0 if code.startswith("f")) > 0.4


# ---------------------------------------------------------------- 判定

def test_correlated_noise_in_tight_cluster_is_rejected_with_scoring():
    """近接した一群だけが同時に上昇（単一のノイズ源）。従来の判定は通ってしまうが、スコアで弾く。"""
    stations = _stations()
    rising = _codes("c", 7)
    assert _run(_manager(stations, score_enabled=False), rising) >= 1      # 従来: 検知してしまう
    assert _run(_manager(stations, score_enabled=True), rising) == 0       # スコア: 検知しない


def test_wide_area_rise_is_detected_with_scoring():
    """周囲の遠い観測点も同時に上昇（本物の揺れ）。スコアを有効にしても検知する。"""
    stations = _stations()
    rising = _codes("c", 7) | _codes("f", 60)
    assert _run(_manager(stations, score_enabled=True), rising) >= 1


def test_few_far_stations_rising_is_not_enough():
    stations = _stations()
    rising = _codes("c", 7) | _codes("f", 2)
    assert _run(_manager(stations, score_enabled=True), rising) == 0
    rising = _codes("c", 7) | _codes("f", 45)
    assert _run(_manager(stations, score_enabled=True), rising) >= 1


def test_threshold_ratio_is_adjustable():
    stations = _stations()
    rising = _codes("c", 7) | _codes("f", 25)
    assert _run(_manager(stations, score_enabled=True, score_threshold_ratio=0.2), rising) >= 1
    assert _run(_manager(stations, score_enabled=True, score_threshold_ratio=2.7), rising) == 0


def test_no_score_neighbors_means_legacy_only():
    stations = _stations()
    rising = _codes("c", 7)
    assert _run(_manager(stations, score_enabled=True, with_score_neighbors=False), rising) >= 1


def test_sparse_neighbors_fall_back_to_legacy_rule():
    """近隣の重み合計が小さい（離島など、近隣が疎）ときは、従来の判定だけを使う。"""
    stations = _stations(n_far=0)
    rising = _codes("c", 7)
    assert _run(_manager(stations, score_enabled=True), rising) >= 1


def test_nothing_rises_nothing_detected():
    stations = _stations()
    assert _run(_manager(stations, score_enabled=True), set()) == 0
