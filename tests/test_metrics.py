"""core/metrics.py（通知遅延の統計と /metrics の本文）のテスト（2026-12-06追加）。"""
import math
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import pytest  # noqa: E402

from core import metrics  # noqa: E402
from core.metrics import LatencyStats, NotifyTimer, build_metrics_text, percentile  # noqa: E402


# ───────────────────────── 統計 ─────────────────────────
def test_percentile_basics():
    assert math.isnan(percentile([], 0.5))
    assert percentile([2.0], 0.95) == 2.0
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert percentile(values, 0.5) == 3.0
    assert percentile(values, 0.0) == 1.0
    assert percentile(values, 1.0) == 5.0
    assert percentile(values, 0.95) == pytest.approx(4.8)


def test_summary_per_kind_and_stage():
    st = LatencyStats()
    for v in (0.1, 0.2, 0.3):
        st.record("eew", "send", v)
    st.record("quake", "prepare", 1.5)
    out = st.summary()
    assert out["eew"]["send"] == {"count": 3, "p50": 0.2, "p95": 0.29, "max": 0.3, "last": 0.3}
    assert out["quake"]["prepare"]["count"] == 1


@pytest.mark.parametrize("bad", [None, "x", -1.0, float("nan"), float("inf")])
def test_invalid_values_are_ignored(bad):
    st = LatencyStats()
    st.record("eew", "send", bad)
    assert st.summary() == {}


def test_source_delay_outliers_are_dropped():
    st = LatencyStats()
    st.record("eew", "source_delay", metrics.SOURCE_DELAY_MAX_SEC + 1)   # 時計のずれ・解釈違い
    st.record("eew", "source_delay", 2.5)
    assert st.summary()["eew"]["source_delay"]["count"] == 1


def test_ring_buffer_keeps_only_recent_but_totals_are_cumulative():
    st = LatencyStats(maxlen=3)
    for v in (1, 2, 3, 4, 5):
        st.record("eew", "send", v)
    assert st.summary()["eew"]["send"]["count"] == 3                       # 直近3件
    text = "\n".join(st.render_prometheus())
    assert 'qtl_notify_latency_seconds_count{kind="eew",stage="send"} 5' in text   # 累計は5件
    assert 'qtl_notify_latency_seconds_sum{kind="eew",stage="send"} 15' in text


# ───────────────────────── Prometheus 出力 ─────────────────────────
_LINE = re.compile(r'^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[^}]*\})? (-?[0-9.]+(e[+-]?[0-9]+)?|NaN|\+Inf|-Inf)$')


def _assert_valid_exposition(text: str):
    assert text.endswith("\n")
    for line in text.strip().split("\n"):
        if line.startswith("# HELP ") or line.startswith("# TYPE "):
            continue
        assert _LINE.match(line), f"不正な行: {line!r}"


def test_build_metrics_text_is_valid_prometheus_format():
    st = LatencyStats()
    st.record("eew", "send", 0.31)
    st.record("quake", "prepare", 0.12)
    hub = {"task_alive": True, "connected": True, "failover_active": False, "supervisor_restarts": 2,
           "silence_seconds": 3.25, "recv_count": {"eew": 2, "quake": 1}, "ignored_count": 10}
    wd = {"loop_lag_sec": 0.004, "loop_lag_max_sec": 0.2, "p2p_silence_alerting": False}
    text = build_metrics_text(uptime_sec=100.5, memory_mb=95.2, hub_stats=hub, watchdog=wd, stats=st)
    _assert_valid_exposition(text)
    assert "qtl_p2p_hub_task_alive 1" in text
    assert "qtl_p2p_hub_supervisor_restarts_total 2" in text
    assert 'qtl_p2p_hub_messages_total{type="eew"} 2' in text
    assert 'qtl_notify_latency_seconds{kind="eew",stage="send",quantile="0.5"} 0.31' in text
    assert "qtl_event_loop_lag_max_seconds 0.2" in text


def test_build_metrics_text_works_without_hub_or_watchdog():
    text = build_metrics_text(uptime_sec=1, stats=LatencyStats())
    _assert_valid_exposition(text)
    assert "qtl_p2p_hub" not in text and "qtl_event_loop" not in text
    assert "qtl_up 1" in text


def test_none_gauge_values_are_omitted():
    text = build_metrics_text(hub_stats={"task_alive": True, "silence_seconds": None}, stats=LatencyStats())
    assert "qtl_p2p_hub_silence_seconds" not in text      # 未受信（None）は出力しない


def test_label_values_are_escaped():
    st = LatencyStats()
    st.record('a"b\\c', "send", 1.0)
    text = "\n".join(st.render_prometheus())
    assert 'kind="a\\"b\\\\c"' in text


# ───────────────────────── NotifyTimer ─────────────────────────
@pytest.fixture
def shared_stats(monkeypatch):
    fresh = LatencyStats()
    monkeypatch.setattr(metrics, "latency", fresh)
    return fresh


def test_notify_timer_records_stages(shared_stats):
    timer = NotifyTimer("eew")
    time.sleep(0.02)
    timer.mark("prepare")

    class _Pending:
        duration = 0.4

    timer.send_done(_Pending())
    out = shared_stats.summary()["eew"]
    assert out["prepare"]["last"] >= 0.02
    assert out["send"]["last"] == 0.4


def test_notify_timer_disabled_records_nothing(shared_stats):
    timer = NotifyTimer("eew", enabled=False, published_text="2026-12-06T10:00:00+09:00")
    timer.mark("prepare")

    class _Pending:
        duration = 0.4

    timer.send_done(_Pending())
    assert shared_stats.summary() == {}


def test_send_done_ignores_unfinished_send(shared_stats):
    class _Pending:
        duration = None

    NotifyTimer("eew").send_done(_Pending())
    assert shared_stats.summary() == {}


def test_source_delay_from_published_text(shared_stats):
    from datetime import datetime, timedelta, timezone
    jst = timezone(timedelta(hours=9))
    published = (datetime.now(jst) - timedelta(seconds=3)).strftime("%Y/%m/%d %H:%M:%S")   # タイムゾーン無し＝JST
    NotifyTimer("quake", published_text=published)
    assert 2.0 <= shared_stats.summary()["quake"]["source_delay"]["last"] <= 6.0


def test_unparseable_published_text_is_ignored(shared_stats):
    NotifyTimer("quake", published_text="不明")
    NotifyTimer("quake", published_text=None)
    assert shared_stats.summary() == {}
