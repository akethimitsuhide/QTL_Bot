"""ScratchTTS の応答（MP3）が WAV に変換され、生の MP3 が再生に回らないこと。"""
import array
import asyncio
import io
import shutil
import subprocess
import wave

import pytest

from core import tts_engines as tts


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い")
@pytest.mark.parametrize("speed", [1.0, 1.25])
def test_mp3_is_converted_to_wav(monkeypatch, speed):
    monkeypatch.setattr(tts, "FFMPEG_PATH", "ffmpeg")
    monkeypatch.setattr(tts, "SCRATCHTTS_SPEED", speed)
    mp3 = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-ar", "22050", "-ac", "1", "-f", "mp3", "pipe:1"],
        check=True, capture_output=True,
    ).stdout
    out = asyncio.run(tts._pitch_shift_ffmpeg(mp3, tts._PITCH_RATIO))
    with wave.open(io.BytesIO(out), "rb") as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (1, 2, 44100)
    # ピッチ変換では長さを変えず、話す速さの分だけ短くなる
    assert tts.estimate_wav_seconds(out) == pytest.approx(2.0 / speed, abs=0.15)


class _Response:
    status = 200

    def __init__(self, body):
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self._body


@pytest.mark.parametrize("body,playable", [
    (b"ID3\x04\x00\x00\x00\x00\x00\x00data", False),
    (b"RIFF\x00\x00\x00\x00WAVEdata", True),
])
def test_conversion_failure_never_returns_non_wav(monkeypatch, body, playable):
    class Session:
        def get(self, url):
            return _Response(body)

    async def session():
        return Session()

    async def fail(*args):
        return None

    monkeypatch.setattr(tts, "_get_scratchtts_session", session)
    monkeypatch.setattr(tts, "_pitch_shift_ffmpeg", fail)
    assert asyncio.run(tts.synthesize_scratchtts("テスト")) == (body if playable else None)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg が無い")
def test_volume_is_amplified_without_clipping(monkeypatch):
    monkeypatch.setattr(tts, "FFMPEG_PATH", "ffmpeg")
    src = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-f", "wav", "pipe:1"],
        check=True, capture_output=True,
    ).stdout

    def peak(volume):
        monkeypatch.setattr(tts, "SCRATCHTTS_VOLUME", volume)
        out = asyncio.run(tts._pitch_shift_ffmpeg(src, tts._PITCH_RATIO))
        with wave.open(io.BytesIO(out), "rb") as wf:
            samples = array.array("h", wf.readframes(10**6))
        return max(map(abs, samples))

    assert peak(2.5) == pytest.approx(peak(1.0) * 2.5, rel=0.1)
    assert peak(10.0) <= 32767 * 0.96
