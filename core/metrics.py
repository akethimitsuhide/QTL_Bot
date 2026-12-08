"""
core/metrics.py
===============
通知の遅延を測るための軽量な統計と、Prometheus テキスト形式（/metrics）の組み立て。

【目的】（2026-12-06 追加）
「EEW が実際にどれだけ遅れているか」「地図の描画が通知をどれだけ遅らせているか」「Discord への
送信にどれだけかかっているか」を、実機の数字で見られるようにする。これまでは体感や推測に頼っていた。

【方針】
- 外部ライブラリ・外部 DB は使わない（標準ライブラリのみ）。常時稼働の Raspberry Pi でメモリを
  増やさないよう、種類（kind）×段階（stage）ごとに直近 MAXLEN 件だけを deque で保持する。
- 記録は例外を出さない（計測の失敗で通知を妨げない）。
- 集計（パーセンタイル）は参照時にだけ計算する。

【記録する段階（stage）】
- source_delay : 発表時刻 → Bot が受信・処理を始めるまで（Bot の外側の遅れ＋受信の遅れ。参考値）
- prepare      : 処理の開始 → Discord 送信の開始まで（主に地図の描画にかかる時間）
- audio_queued : 処理の開始 → 読み上げをキューへ積み終えるまで
- send         : Discord への送信そのもの（再送の待ちを含む）にかかった時間
"""
import logging
import math
import threading
import time
from collections import deque
from datetime import datetime

logger = logging.getLogger("QTLBot")

# 種類×段階ごとに保持する直近の件数
MAXLEN = 200

# 発表時刻からの経過が、これを超える・負になる値は「時計のずれ・解釈違い」とみなして記録しない
SOURCE_DELAY_MAX_SEC = 3600.0

# /metrics に出す分位点
QUANTILES = (0.5, 0.95)


def percentile(sorted_values: list[float], q: float) -> float:
    """昇順に並んだ値の q 分位点（線形補間）。空なら nan。"""
    n = len(sorted_values)
    if n == 0:
        return math.nan
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac


class LatencyStats:
    """種類（EEW・地震情報・津波）×段階ごとの所要時間（秒）を直近 MAXLEN 件保持する。"""

    def __init__(self, maxlen: int = MAXLEN):
        self._maxlen = maxlen
        self._samples: dict[tuple[str, str], deque] = {}
        self._total_count: dict[tuple[str, str], int] = {}
        self._total_sum: dict[tuple[str, str], float] = {}
        # 通知は asyncio のイベントループ内で記録するが、描画スレッドなどからの呼び出しに備えて保護する
        self._lock = threading.Lock()

    def record(self, kind: str, stage: str, seconds) -> None:
        """所要時間を1件記録する。不正な値（None・負・nan・inf）は黙って捨てる。"""
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value) or value < 0:
            return
        if stage == "source_delay" and value > SOURCE_DELAY_MAX_SEC:
            return
        key = (str(kind), str(stage))
        with self._lock:
            buf = self._samples.get(key)
            if buf is None:
                buf = self._samples[key] = deque(maxlen=self._maxlen)
                self._total_count[key] = 0
                self._total_sum[key] = 0.0
            buf.append(value)
            self._total_count[key] += 1
            self._total_sum[key] += value

    def summary(self) -> dict:
        """{kind: {stage: {count, p50, p95, max, last}}}（秒、小数第3位まで）。直近 MAXLEN 件の集計。"""
        out: dict = {}
        with self._lock:
            snapshot = {k: list(v) for k, v in self._samples.items()}
        for (kind, stage), values in snapshot.items():
            if not values:
                continue
            ordered = sorted(values)
            out.setdefault(kind, {})[stage] = {
                "count": len(ordered),
                "p50": round(percentile(ordered, 0.5), 3),
                "p95": round(percentile(ordered, 0.95), 3),
                "max": round(ordered[-1], 3),
                "last": round(values[-1], 3),
            }
        return out

    def render_prometheus(self) -> list[str]:
        """Prometheus の summary 形式の行（分位点は直近 MAXLEN 件、_count/_sum は起動からの累計）。"""
        name = "qtl_notify_latency_seconds"
        with self._lock:
            snapshot = {k: list(v) for k, v in self._samples.items()}
            counts = dict(self._total_count)
            sums = dict(self._total_sum)
        if not snapshot:
            return []
        lines = [
            f"# HELP {name} 通知の各段階の所要時間（分位点は直近{self._maxlen}件）",
            f"# TYPE {name} summary",
        ]
        for (kind, stage) in sorted(snapshot):
            values = sorted(snapshot[(kind, stage)])
            if not values:
                continue
            base = f'kind="{_escape(kind)}",stage="{_escape(stage)}"'
            for q in QUANTILES:
                lines.append(f'{name}{{{base},quantile="{q}"}} {_fmt(percentile(values, q))}')
            lines.append(f"{name}_sum{{{base}}} {_fmt(sums[(kind, stage)])}")
            lines.append(f"{name}_count{{{base}}} {counts[(kind, stage)]}")
        return lines


def _escape(value: str) -> str:
    """Prometheus のラベル値のエスケープ（バックスラッシュ・二重引用符・改行）。"""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _fmt(value) -> str:
    """数値を Prometheus の値の文字列にする（nan・inf も表記できる）。"""
    v = float(value)
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    return repr(round(v, 6)) if v != int(v) else str(int(v))


def gauge(name: str, value, help_text: str, labels: dict | None = None, *, typ: str = "gauge") -> list[str]:
    """単一の gauge／counter を HELP・TYPE 付きの行として返す。value が None なら何も出さない。"""
    if value is None:
        return []
    label_text = ""
    if labels:
        label_text = "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items()) + "}"
    return [f"# HELP {name} {help_text}", f"# TYPE {name} {typ}", f"{name}{label_text} {_fmt(value)}"]


def labeled_samples(name: str, help_text: str, samples: list[tuple[dict, float]], *, typ: str = "gauge") -> list[str]:
    """同じ名前でラベル違いの複数サンプルを、HELP・TYPE を1回だけ付けて返す。"""
    if not samples:
        return []
    lines = [f"# HELP {name} {help_text}", f"# TYPE {name} {typ}"]
    for labels, value in samples:
        label_text = "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items()) + "}"
        lines.append(f"{name}{label_text} {_fmt(value)}")
    return lines


# プロセス全体で共有する統計（各 Cog が import して record() する）
latency = LatencyStats()


def record_safely(kind: str, stage: str, seconds) -> None:
    """latency.record の例外を握る薄いラッパー（計測の不具合で通知を妨げないため）。"""
    try:
        latency.record(kind, stage, seconds)
    except Exception as e:  # pragma: no cover - 防御的
        logger.debug(f"遅延の記録に失敗しました: {type(e).__name__}: {e}")


def record_source_delay(kind: str, published_text) -> None:
    """
    発表時刻の文字列から、いまの時刻までの経過秒を source_delay として記録する。
    解釈できない・負（時計のずれ）・極端に大きい値は記録しない。タイムゾーンの無い値は JST とみなす。
    """
    try:
        from core.eew_wave import parse_eew_time   # 循環 import を避けるため遅延 import
        published = parse_eew_time(published_text)
        if published is None:
            return
        record_safely(kind, "source_delay", (datetime.now(published.tzinfo) - published).total_seconds())
    except Exception as e:  # pragma: no cover - 防御的
        logger.debug(f"source_delay の記録に失敗しました: {type(e).__name__}: {e}")


class NotifyTimer:
    """
    通知1件ぶんの計測。生成した時点（通知処理の開始）を基準に、段階ごとの経過時間を記録する。
    enabled=False（テスト通知など）のときは何も記録しない。

        timer = NotifyTimer("eew", enabled=not is_test, published_text=data.get("AnnouncedTime"))
        ...
        timer.mark("prepare")        # 開始 → Discord 送信の開始まで（主に地図の描画）
        timer.mark("audio_queued")   # 開始 → 読み上げをキューへ積み終えるまで
        timer.send_done(pending)     # DeferredSend の送信そのものの所要時間
    """

    __slots__ = ("kind", "enabled", "t0")

    def __init__(self, kind: str, *, enabled: bool = True, published_text=None):
        self.kind = kind
        self.enabled = enabled
        self.t0 = time.monotonic()
        if enabled and published_text:
            record_source_delay(kind, published_text)

    def mark(self, stage: str) -> None:
        if self.enabled:
            record_safely(self.kind, stage, time.monotonic() - self.t0)

    def send_done(self, pending) -> None:
        """送信が成功したときだけ、その所要時間（再送の待ちを含む）を記録する。"""
        if not self.enabled:
            return
        try:
            duration = pending.duration
        except Exception:
            return
        if duration is not None:
            record_safely(self.kind, "send", duration)


def _bool_num(value) -> int:
    return 1 if value else 0


def build_metrics_text(*, uptime_sec=None, memory_mb=None, hub_stats=None, watchdog=None,
                       stats: "LatencyStats | None" = None) -> str:
    """
    GET /metrics の本文（Prometheus テキスト形式 0.0.4）を組み立てる。

    引数は参照時の値をそのまま渡す純関数（テストしやすいよう、Cog や Bot には依存しない）。
      uptime_sec : Bot の稼働秒数
      memory_mb  : プロセスの常駐メモリ（MB）
      hub_stats  : P2PWebSocketHub.get_stats() の戻り値（未起動なら None）
      watchdog   : Watchdog.snapshot() の戻り値（無効なら None）
      stats      : 遅延統計（省略時はプロセス共有の latency）
    """
    lines: list[str] = []
    lines += gauge("qtl_up", 1, "Bot が応答している（常に1）")
    lines += gauge("qtl_uptime_seconds", uptime_sec, "Bot の稼働秒数")
    if memory_mb is not None:
        lines += gauge("qtl_process_resident_memory_bytes", memory_mb * 1024 * 1024, "プロセスの常駐メモリ（バイト）")

    if hub_stats:
        lines += gauge("qtl_p2p_hub_task_alive", _bool_num(hub_stats.get("task_alive")),
                       "P2P ハブの受信タスクが動いているか（1=稼働）")
        lines += gauge("qtl_p2p_hub_connected", _bool_num(hub_stats.get("connected")),
                       "P2P の WebSocket が接続中か（1=接続中）")
        lines += gauge("qtl_p2p_hub_failover_active", _bool_num(hub_stats.get("failover_active")),
                       "P2P の代替取得（フォールバック）が動作中か（1=動作中）")
        lines += gauge("qtl_p2p_hub_supervisor_restarts_total", hub_stats.get("supervisor_restarts", 0),
                       "P2P ハブの監督による再起動回数", typ="counter")
        lines += gauge("qtl_p2p_hub_silence_seconds", hub_stats.get("silence_seconds"),
                       "P2P から最後にメッセージを受信してからの秒数")
        recv = hub_stats.get("recv_count") or {}
        lines += labeled_samples("qtl_p2p_hub_messages_total", "P2P から受信して配信したメッセージ数（種別別）",
                                 [({"type": k}, v) for k, v in sorted(recv.items())], typ="counter")
        lines += gauge("qtl_p2p_hub_ignored_messages_total", hub_stats.get("ignored_count", 0),
                       "P2P から受信して対象外として破棄したメッセージ数", typ="counter")

    if watchdog:
        lines += gauge("qtl_event_loop_lag_seconds", watchdog.get("loop_lag_sec"),
                       "監視ループの直近の遅れ（秒）。大きいほどイベントループが塞がれている")
        lines += gauge("qtl_event_loop_lag_max_seconds", watchdog.get("loop_lag_max_sec"),
                       "起動以降の監視ループの最大の遅れ（秒）")
        lines += gauge("qtl_p2p_silence_alerting", _bool_num(watchdog.get("p2p_silence_alerting")),
                       "P2P の沈黙を警告中か（1=警告中）")

    lines += (stats if stats is not None else latency).render_prometheus()
    return "\n".join(lines) + "\n"
