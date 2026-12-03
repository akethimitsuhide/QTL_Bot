"""core/tts_engines.synthesize_aquestalk: 外部由来テキストの先頭 '-' をオプションとして渡さない。"""
import asyncio

import core.tts_engines as tts


class _FakeProc:
    returncode = 0

    async def communicate(self):
        return b"RIFF", b""


def _run_with_capture(monkeypatch, text):
    captured = {}

    async def fake_exec(*args, **kwargs):
        captured["args"] = args
        return _FakeProc()

    monkeypatch.setattr(tts, "AQUESTALK_PATH", "/usr/bin/AquesTalkPi")
    monkeypatch.setattr(tts.asyncio, "create_subprocess_exec", fake_exec)
    out = asyncio.run(tts.synthesize_aquestalk(text))
    return out, captured.get("args")


def test_leading_hyphen_is_not_passed_as_option(monkeypatch):
    out, args = _run_with_capture(monkeypatch, "-f /etc/passwd 震源は千葉県")
    assert out == b"RIFF"
    assert not args[-1].startswith("-")


def test_only_hyphens_is_skipped(monkeypatch):
    out, args = _run_with_capture(monkeypatch, " --- ")
    assert out is None and args is None


def test_normal_text_is_unchanged(monkeypatch):
    _, args = _run_with_capture(monkeypatch, "緊急地震速報です")
    assert args[-1] == "緊急地震速報です"
