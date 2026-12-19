"""
core/watchdog.py
================
Bot 自身の生存監視（systemd ウォッチドッグ連携・P2P の沈黙検知・イベントループ遅延の警告）。

【背景】（2026-12-06 追加）
「プロセスは生きているのに、イベントループが固まって何も通知できない」「接続は維持されているのに
P2P から何も届かなくなる」といった“静かな障害”は、ログにも通知にも現れず、地震が起きて初めて
気付くことになる。このモジュールは、そうした障害を自分で検知して知らせ、systemd 配下であれば
再起動に任せられるようにする。

【やること】
1. systemd 連携（sd_notify）: 標準ライブラリの socket だけで NOTIFY_SOCKET へ送る（依存なし）。
   起動時に READY=1、イベントループが応答している間は定期的に WATCHDOG=1、終了時に STOPPING=1。
   ループが固まれば WATCHDOG=1 が止まり、WatchdogSec= の経過後に systemd が再起動する。
   WATCHDOG_USEC が無い（WatchdogSec= 未設定の）場合は何も送らず、以下の監視だけ行う。
2. P2P の沈黙検知: 接続中なのに WATCHDOG_SILENCE_SEC 秒間なにも届かなければ、ERROR ログで管理者へ通知する
   （既存のエラー通知の仕組みに乗る。回復したら INFO で知らせる）。
3. イベントループ遅延の警告: 監視ループの周期が WATCHDOG_LOOP_LAG_WARN_SEC 秒以上遅れたら警告ログを出す。

systemd のユニットファイルの設定例は docs/operations.md を参照。
"""
import asyncio
import logging
import os
import socket
import time

logger = logging.getLogger("QTLBot")

# 監視ループの周期（秒）の上限。WatchdogSec= が短い場合は、その半分以下に縮める
DEFAULT_TICK_SEC = 10.0

# 遅延警告を連発しないための最小間隔（秒）
_LAG_WARN_MIN_INTERVAL_SEC = 60.0


def notify_systemd(state: str) -> bool:
    """
    systemd へ状態を通知する（sd_notify 相当）。送れたら True。
    NOTIFY_SOCKET が無い（systemd 配下でない・NotifyAccess 無効）ときは何もせず False。
    """
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr[0] == "@":                 # 抽象ソケット
        addr = "\0" + addr[1:]
    elif addr[0] != "/":
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | getattr(socket, "SOCK_CLOEXEC", 0)) as sock:
            sock.settimeout(1.0)
            sock.sendto(state.encode("utf-8"), addr)
        return True
    except OSError as e:
        logger.debug(f"systemd への通知に失敗しました: {type(e).__name__}: {e}")
        return False


def watchdog_interval(environ=None) -> float | None:
    """
    systemd が期待する生存通知の間隔（秒）。WatchdogSec= の半分。設定が無ければ None。
    WATCHDOG_PID が自プロセスと違う場合（子プロセス）も None。
    """
    env = os.environ if environ is None else environ
    raw = env.get("WATCHDOG_USEC")
    if not raw:
        return None
    pid = env.get("WATCHDOG_PID")
    if pid and pid != str(os.getpid()):
        return None
    try:
        usec = int(raw)
    except ValueError:
        return None
    if usec <= 0:
        return None
    return usec / 1_000_000 / 2


def is_p2p_silent(stats: dict | None, limit_sec: float) -> bool:
    """
    P2P が沈黙しているか。接続中で、最後の受信から limit_sec 秒を超えていれば True。
    limit_sec <= 0（無効）・ハブ未起動・未接続・まだ一度も受信していない場合は False
    （未接続はハブ自身のフォールバック・通知の担当）。
    """
    if not stats or limit_sec <= 0:
        return False
    if not stats.get("connected"):
        return False
    silence = stats.get("silence_seconds")
    return silence is not None and silence > limit_sec


class Watchdog:
    """監視ループ。start() で起動し、Bot の終了とともに止まる。"""

    def __init__(self, bot, *, silence_limit_sec: float = 900.0,
                 lag_warn_sec: float = 5.0, environ=None, notifier=notify_systemd):
        self._bot = bot
        self._silence_limit = silence_limit_sec
        self._lag_warn = lag_warn_sec
        self._notifier = notifier
        interval = watchdog_interval(environ)
        # WatchdogSec= が設定されていて、通知先（NOTIFY_SOCKET）もあるときだけ systemd 連携を行う
        env = os.environ if environ is None else environ
        self._systemd = interval is not None and bool(env.get("NOTIFY_SOCKET"))
        self._tick = min(DEFAULT_TICK_SEC, interval) if interval else DEFAULT_TICK_SEC
        self._task: asyncio.Task | None = None
        self._silence_alerting = False
        self._unhealthy_logged = False
        # 前回警告した時刻（monotonic）。None は「まだ警告していない」。
        # 0.0 で初期化すると、OS 起動直後（monotonic が間隔より小さい間）に最初の警告が抑制されるため
        # None で持つ（2026-12-12修正）。
        self._last_lag_warn: float | None = None
        self.loop_lag_sec = 0.0
        self.loop_lag_max_sec = 0.0
        self.ticks = 0

    # ---- 公開 ----
    @property
    def systemd_enabled(self) -> bool:
        return self._systemd

    def snapshot(self) -> dict:
        """/status・/metrics 用の状態。"""
        return {
            "systemd": self._systemd,
            "tick_sec": self._tick,
            "ticks": self.ticks,
            "loop_lag_sec": round(self.loop_lag_sec, 3),
            "loop_lag_max_sec": round(self.loop_lag_max_sec, 3),
            "p2p_silence_alerting": self._silence_alerting,
        }

    def start(self) -> "asyncio.Task":
        if self._task is not None and not self._task.done():
            return self._task
        self._task = asyncio.get_running_loop().create_task(self.run(), name="qtl_watchdog")
        return self._task

    # ---- 内部 ----
    def _hub_stats(self) -> dict | None:
        hub = getattr(self._bot, "p2p_hub", None)
        if hub is None:
            return None
        try:
            return hub.get_stats()
        except Exception:
            return None

    def _is_healthy(self) -> bool:
        """生存通知（WATCHDOG=1）を送ってよい状態か。ハブの監督タスクが死んだままなら送らない。"""
        if self._bot.is_closed():
            return False
        hub = getattr(self._bot, "p2p_hub", None)
        if hub is not None and not hub.is_running():
            return False
        return True

    def _check_silence(self) -> None:
        stats = self._hub_stats()
        silent = is_p2p_silent(stats, self._silence_limit)
        if silent and not self._silence_alerting:
            self._silence_alerting = True
            minutes = (stats.get("silence_seconds") or 0) / 60
            logger.error(
                f"P2P から {minutes:.0f}分以上メッセージが届いていません（接続は維持されています）。"
                "受信が止まっている可能性があります。長く続く場合は Bot の再起動や P2P 側の状況を確認してください"
            )
        elif not silent and self._silence_alerting:
            self._silence_alerting = False
            if stats and stats.get("connected"):
                logger.info("P2P の受信が再開しました（沈黙の警告を解除）")
            else:
                # 切断された場合は、接続状態の通知・フォールバックはハブ側が担当する
                logger.info("P2P の沈黙の警告を解除しました（接続状態はハブ側の通知を参照）")

    def _record_lag(self, lag: float) -> None:
        self.loop_lag_sec = lag
        if lag > self.loop_lag_max_sec:
            self.loop_lag_max_sec = lag
        if self._lag_warn > 0 and lag >= self._lag_warn:
            now = time.monotonic()
            if self._last_lag_warn is None or now - self._last_lag_warn >= _LAG_WARN_MIN_INTERVAL_SEC:
                self._last_lag_warn = now
                logger.warning(
                    f"イベントループが {lag:.1f}秒 遅れました。同期処理（重い描画・ファイル処理など）で"
                    "ループが塞がれている可能性があります"
                )

    def _status_text(self) -> str:
        stats = self._hub_stats()
        if stats is None:
            return "稼働中 (P2P ハブ未起動)"
        state = "接続中" if stats.get("connected") else "未接続"
        silence = stats.get("silence_seconds")
        silence_text = f" 最終受信{silence:.0f}秒前" if silence is not None else ""
        return f"稼働中 P2P={state}{silence_text} ハブ再起動{stats.get('supervisor_restarts', 0)}回"

    # ---- 本体 ----
    async def run(self) -> None:
        # Type=notify のユニットは READY=1 を待つ。ここまで来た時点で各 Cog の登録は済んでいる
        if self._systemd:
            self._notifier("READY=1")
            logger.info(f"systemd ウォッチドッグ連携を開始しました（生存通知の周期 {self._tick:.0f}秒）")
        last = time.monotonic()
        try:
            while not self._bot.is_closed():
                await asyncio.sleep(self._tick)
                now = time.monotonic()
                self._record_lag(max(0.0, now - last - self._tick))
                last = now
                self.ticks += 1
                try:
                    self._check_silence()
                except Exception as e:           # 監視の不具合で監視ループ自体を止めない
                    logger.warning(f"ウォッチドッグの沈黙検知でエラー: {type(e).__name__}: {e}")
                if not self._systemd:
                    continue
                if self._is_healthy():
                    self._unhealthy_logged = False
                    self._notifier("WATCHDOG=1")
                    self._notifier(f"STATUS={self._status_text()}")
                elif not self._unhealthy_logged:
                    self._unhealthy_logged = True
                    logger.error(
                        "ウォッチドッグ: P2P ハブの監督タスクが停止しているため、生存通知を止めます"
                        "（systemd の WatchdogSec= の経過後に再起動されます）"
                    )
        finally:
            if self._systemd:
                self._notifier("STOPPING=1")
