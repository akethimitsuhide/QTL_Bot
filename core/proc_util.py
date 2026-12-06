"""
core/proc_util.py
=================
外部プロセス（AquesTalkPi・ffmpeg・aplay 等）の待機を、タイムアウト付きで安全に行う共通ヘルパー。

【背景】（2026-12-06 追加）
音声の合成・再生は asyncio.create_subprocess_exec で外部プロセスを起動し、communicate() で
完了を待っていた。タイムアウトが無いため、プロセスが固まる（再生デバイスの占有・入出力待ちなど）と
その音声ワーカー自体が永久に止まり、以後のすべての読み上げが出なくなっていた。
このヘルパーは、時間切れ・タスクのキャンセルのどちらでも子プロセスを確実に kill して回収する。
"""
import asyncio
import logging

logger = logging.getLogger("QTLBot")

# kill したあと、プロセスの終了（ゾンビ化の防止）を待つ上限秒数
_REAP_TIMEOUT_SEC = 5.0


async def terminate_process(proc) -> None:
    """子プロセスが生きていれば kill し、終了を回収する。すでに終了していても安全。"""
    if proc.returncode is not None:
        return
    try:
        proc.kill()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), _REAP_TIMEOUT_SEC)
    except (asyncio.TimeoutError, ProcessLookupError):
        logger.warning("外部プロセスの終了を確認できませんでした（kill 済み）")


async def communicate_with_timeout(proc, input: bytes | None = None, *,
                                   timeout: float, label: str = "外部プロセス"):
    """
    proc.communicate(input) を timeout 秒で打ち切る。戻り値は (stdout, stderr)。

    - 時間切れ: 子プロセスを kill して回収し、asyncio.TimeoutError を送出する。
    - 呼び出し元タスクのキャンセル（Bot 終了など）: 子プロセスを kill して回収し、CancelledError を伝播する。
    """
    # 入力が無いときは引数なしで呼ぶ（従来の呼び出し方と同じ）
    coro = proc.communicate() if input is None else proc.communicate(input=input)
    try:
        return await asyncio.wait_for(coro, timeout)
    except asyncio.TimeoutError:
        logger.error(f"{label} が {timeout:.0f}秒以内に終了しませんでした。強制終了します")
        await terminate_process(proc)
        raise
    except asyncio.CancelledError:
        await terminate_process(proc)
        raise
