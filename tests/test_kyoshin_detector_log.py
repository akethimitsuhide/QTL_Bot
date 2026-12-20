"""
tests/test_kyoshin_detector_log.py
==================================
揺れ検知イベントの生成・終了ログ（core/kyoshin_detector.py、2026-12-20 追加）。

誤検知（KyoshinEewViewer では検知しないのに Bot だけ検知する）を事後に調べられるよう、イベントを
生成した起点の観測点・上昇幅・近隣の上昇数を INFO で残す。震度の値そのものは出さない。
"""
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

from core.kyoshin_detector import DetectorConfig, EventManager  # noqa: E402

IDS = ["a", "b", "c", "d"]


def _manager():
    mgr = EventManager(DetectorConfig(startup_warmup_sec=0, neighbor_trigger_count=2))
    for sid in IDS:
        mgr.register_station(sid, neighbors=[n for n in IDS if n != sid])
    return mgr


def _run(mgr, seconds):
    for t in range(seconds):
        value = 0.0 if t < 30 else 2.0          # 30秒目に全観測点が 2.0 上昇し、そのまま推移
        for sid in IDS:
            mgr.ingest(sid, value, float(t))
        mgr.tick(float(t))


def test_created_and_ended_are_logged(caplog):
    caplog.set_level(logging.INFO, logger="QTLBot")
    _run(_manager(), 200)
    msgs = [r.getMessage() for r in caplog.records]
    created = [m for m in msgs if "揺れ検知イベントを生成しました" in m]
    ended = [m for m in msgs if "揺れ検知イベントを終了しました" in m]
    assert len(created) == 1 and len(ended) == 1
    assert "起点=" in created[0] and "上昇幅=2.00" in created[0] and "近隣の上昇=3/3" in created[0]
    assert "フェーズ=" in created[0]
    assert "観測点=4点" in ended[0] and "継続=" in ended[0]


def test_no_event_no_log(caplog):
    caplog.set_level(logging.INFO, logger="QTLBot")
    mgr = _manager()
    for t in range(100):
        for sid in IDS:
            mgr.ingest(sid, 0.0, float(t))
        mgr.tick(float(t))
    assert not [r for r in caplog.records if "揺れ検知イベント" in r.getMessage()]


def test_log_does_not_contain_intensity_class(caplog):
    """通知・ログには震度階級への換算結果を出さない方針（検知ロジックの設計メモ）。"""
    caplog.set_level(logging.INFO, logger="QTLBot")
    _run(_manager(), 200)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "震度" not in text
