"""外部プロセス待機のタイムアウトと、音声ワーカーが固まったプレイヤーで止まらないことのテスト（2026-12-06追加）。

以前は AquesTalkPi・ffmpeg・aplay の communicate() にタイムアウトが無く、1回固まると音声ワーカーが
永久に止まり、以後のすべての読み上げが出なくなっていた。
"""
import asyncio
import io
import os
import stat
import struct
import sys
import time
import wave

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("BOT_TOKEN", "x")
os.environ.setdefault("CHANNEL_ID", "1")

import pytest  # noqa: E402

import core.audio as audio  # noqa: E402
from core.proc_util import communicate_with_timeout, terminate_process  # noqa: E402
from core.tts_engines import estimate_wav_seconds  # noqa: E402


def _wav(seconds: float, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


async def _spawn(*argv):
    return await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)


# ───────────────────────── communicate_with_timeout ─────────────────────────
def test_normal_process_returns_output():
    async def scenario():
        proc = await _spawn("cat")
        return await communicate_with_timeout(proc, b"hello", timeout=5, label="cat")

    out, _ = asyncio.run(scenario())
    assert out == b"hello"


def test_timeout_kills_the_process_and_raises():
    async def scenario():
        proc = await _spawn("sleep", "30")
        t0 = time.monotonic()
        with pytest.raises(asyncio.TimeoutError):
            await communicate_with_timeout(proc, timeout=0.3, label="sleep")
        return proc.returncode, time.monotonic() - t0

    returncode, elapsed = asyncio.run(scenario())
    assert returncode is not None and returncode != 0     # kill されて回収済み（ゾンビを残さない）
    assert elapsed < 3


def test_cancellation_also_kills_the_process():
    async def scenario():
        proc = await _spawn("sleep", "30")
        task = asyncio.ensure_future(communicate_with_timeout(proc, timeout=60, label="sleep"))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return proc.returncode

    assert asyncio.run(scenario()) is not None


def test_terminate_process_is_safe_on_finished_process():
    async def scenario():
        proc = await _spawn("true")
        await proc.communicate()
        await terminate_process(proc)          # 例外を出さない
        return proc.returncode

    assert asyncio.run(scenario()) == 0


# ───────────────────────── 再生時間の推定とプレイヤーの待ち時間 ─────────────────────────
def test_estimate_wav_seconds_matches_real_length():
    assert estimate_wav_seconds(_wav(2.0)) == pytest.approx(2.0, abs=0.05)


def test_estimate_wav_seconds_ignores_bogus_pipe_header_sizes():
    """ffmpeg の pipe:1 出力のようにヘッダーのデータ長が不定値でも、実バイト数から計算する。"""
    data = bytearray(_wav(3.0))
    data[4:8] = struct.pack("<I", 0xFFFFFFFF)       # RIFF サイズ
    data[40:44] = struct.pack("<I", 0xFFFFFFFF)     # data サイズ
    assert estimate_wav_seconds(bytes(data)) == pytest.approx(3.0, abs=0.05)


def test_estimate_wav_seconds_none_for_non_wav():
    assert estimate_wav_seconds(b"ID3\x04\x00not a wav") is None


def test_player_timeout_never_cuts_off_long_speech():
    assert audio._player_timeout_sec(_wav(1.0)) == audio._PLAYER_MIN_TIMEOUT_SEC          # 短い音声は最低値
    long_speech = _wav(60.0)                                                              # 60秒の読み上げ
    assert audio._player_timeout_sec(long_speech) >= 60.0 + audio._PLAYER_MARGIN_SEC - 1  # 再生時間より長く待つ
    assert audio._player_timeout_sec(b"not wav") == audio._PLAYER_UNKNOWN_TIMEOUT_SEC


# ───────────────────────── 音声ワーカー ─────────────────────────
class _Bot:
    closed = False

    def is_closed(self):
        return self.closed


class _Speaker(audio.AudioMixin):
    def __init__(self):
        self.bot = _Bot()
        self.speech_queue = asyncio.PriorityQueue(maxsize=200)


def test_speech_worker_survives_a_hanging_player(monkeypatch, tmp_path):
    """プレイヤーが固まっても、タイムアウトで kill して次の読み上げへ進む（以前はここで永久に止まった）。"""
    player = tmp_path / "hang_player.sh"
    player.write_text("#!/bin/sh\nexec sleep 30\n")
    player.chmod(player.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setattr(audio, "TTS_ENGINE", "scratchtts")
    monkeypatch.setattr(audio, "AUDIO_PLAYER", str(player))
    monkeypatch.setattr(audio, "_PLAYER_MIN_TIMEOUT_SEC", 0.3)
    monkeypatch.setattr(audio, "_PLAYER_MARGIN_SEC", 0.0)

    real_sleep = asyncio.sleep

    async def short_sleep(delay, *a, **k):          # ワーカー内の 0.8 秒の間隔だけ詰める
        return await real_sleep(min(delay, 0.01), *a, **k)

    monkeypatch.setattr(asyncio, "sleep", short_sleep)
    spoken = []
    sp = _Speaker()

    async def fake_synthesize(engine, text):
        spoken.append(text)
        if len(spoken) >= 2:
            sp.bot.closed = True
        return _wav(0.1)

    monkeypatch.setattr(audio, "synthesize", fake_synthesize)

    async def run():
        await sp.speak_local("一件目", 2)
        await sp.speak_local("二件目", 2)
        await asyncio.wait_for(sp.speech_worker(), timeout=8)

    t0 = time.monotonic()
    asyncio.run(run())
    assert spoken == ["一件目", "二件目"]            # 1件目が固まっても2件目まで処理が進んだ
    assert time.monotonic() - t0 < 6
