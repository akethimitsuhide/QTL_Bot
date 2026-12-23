"""
core/tts_engines.py
====================
TTS_ENGINE の設定値に応じて、テキストから再生可能な音声バイト列（wav/mp3等、
指定した AUDIO_PLAYER がそのまま再生できる形式）を生成する。

現在サポートするエンジン:
    - "aquestalk"  : ローカルの AquesTalkPi バイナリ（raw wav 出力）
    - "scratchtts" : Scratch の音声合成API（https://synthesis-service.scratch.mit.edu/synth）
                     を HTTP 経由で呼び出す。取得した音声（MP3）は ffmpeg で
                     約3セミトーン（2^(3/12)倍）ピッチアップして返す
                     （ScratchTTSの声が低めに聞こえるための調整。
                     テンポ・再生時間は変えずピッチだけを上げる）。

いずれのエンジンも、生成に失敗した場合は None を返す
（呼び出し元の speech_worker が「生成失敗」としてログを出し、
 再生をスキップする）。

【ClientSession のシングルトン化について】
ScratchTTS用の aiohttp.ClientSession はモジュールレベルで1つだけ保持し、
使い回す（_get_scratchtts_session()）。TCP接続確立・TLSハンドシェイクの
コストを毎回払わないようにするための最適化。Bot終了時は
close_scratchtts_session() を呼び出して明示的にクローズすること
（bot.py の finally 節で呼び出し済み）。
"""
import asyncio
import logging
import urllib.parse
import wave
import io

import aiohttp

from core.proc_util import communicate_with_timeout

from core.config import (
    AQUESTALK_PATH, AQUESTALK_SPEED,
    SCRATCHTTS_URL, SCRATCHTTS_LOCALE, SCRATCHTTS_GENDER, SCRATCHTTS_TIMEOUT_SEC,
    SCRATCHTTS_VOLUME, SCRATCHTTS_SPEED,
    FFMPEG_PATH,
)

logger = logging.getLogger("QTLBot")

# ScratchTTS の音声を上げるセミトーン数。
# 周波数比 = 2^(semitones/12)。3セミトーンで約1.1892倍。
SCRATCHTTS_PITCH_SEMITONES = 3.0
_PITCH_RATIO = 2 ** (SCRATCHTTS_PITCH_SEMITONES / 12)

# ── ScratchTTS 用 ClientSession シングルトン ──
# 以前は synthesize_scratchtts() 呼び出しのたびに aiohttp.ClientSession を
# 新規生成していたため、TCP接続確立・TLSハンドシェイクのコストが読み上げの
# たびに発生していた（ScratchTTSは仕様上「重複読み上げOK」で呼び出し頻度が
# 高くなりうるため、影響が大きい）。モジュールレベルで1つのセッションを
# 保持し、初回呼び出し時にのみ生成して使い回す。
# ClientSession はイベントループに紐づくため、生成は必ず実行中の
# イベントループ内（= 非同期関数の中）で行う。二重生成を防ぐため
# asyncio.Lock で保護する。
_scratchtts_session: aiohttp.ClientSession | None = None
_scratchtts_session_lock = asyncio.Lock()


async def _get_scratchtts_session() -> aiohttp.ClientSession:
    """ScratchTTS用のClientSessionをシングルトンとして取得する（なければ生成）。"""
    global _scratchtts_session
    if _scratchtts_session is None or _scratchtts_session.closed:
        async with _scratchtts_session_lock:
            # ロック待ちの間に他のタスクが生成済みの可能性があるため再チェック
            if _scratchtts_session is None or _scratchtts_session.closed:
                _scratchtts_session = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=SCRATCHTTS_TIMEOUT_SEC)
                )
                logger.info("ScratchTTS: ClientSession を新規生成しました")
    return _scratchtts_session


async def close_scratchtts_session() -> None:
    """Bot終了時に呼び出し、ScratchTTS用のClientSessionを明示的に閉じる。"""
    global _scratchtts_session
    if _scratchtts_session is not None and not _scratchtts_session.closed:
        await _scratchtts_session.close()
        logger.info("ScratchTTS: ClientSession を閉じました")
    _scratchtts_session = None


async def synthesize_aquestalk(text: str) -> bytes | None:
    """AquesTalkPi バイナリを実行し、生成された wav バイト列を返す。"""
    if not AQUESTALK_PATH:
        logger.info("AQUESTALK_PATH 未設定のため音声読み上げをスキップします")
        return None

    escaped = text.replace('"', '\\"')
    # 【修正】テキストは外部の情報（震央名・コメント等）由来。先頭が '-' だと AquesTalkPi の
    # オプション（-f でファイル読み込み等）として解釈されうるため、先頭の '-' と空白を除く。
    escaped = escaped.lstrip("- \t\n")
    if not escaped:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            AQUESTALK_PATH, "-s", str(AQUESTALK_SPEED), escaped,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await communicate_with_timeout(proc, timeout=SYNTH_TIMEOUT_SEC, label="AquesTalkPi")
        logger.info(f"AquesTalkPi 終了コード={proc.returncode} 出力バイト数={len(out)}")
        if err:
            logger.warning(f"AquesTalkPi stderr: {err.decode(errors='replace')[:200]}")
        return out or None
    except Exception as e:
        logger.error(f"AquesTalkPi 実行エラー: {type(e).__name__}: {e}")
        return None


async def synthesize_scratchtts(text: str) -> bytes | None:
    """
    ScratchTTS API から音声を取得し、ffmpeg で約3セミトーンピッチアップして返す。

    エンドポイント仕様:
        GET {SCRATCHTTS_URL}?locale=<ロケール>&gender=<female|male>&text=<内容>
    """
    params = {
        "locale": SCRATCHTTS_LOCALE,
        "gender": SCRATCHTTS_GENDER,
        "text": text,
    }
    url = f"{SCRATCHTTS_URL}?{urllib.parse.urlencode(params)}"

    try:
        session = await _get_scratchtts_session()
        async with session.get(url) as resp:
            if resp.status != 200:
                logger.warning(f"ScratchTTS 取得失敗: HTTP {resp.status} ({text[:30]})")
                return None
            raw_audio = await resp.read()
    except asyncio.TimeoutError:
        logger.warning(f"ScratchTTS タイムアウト（{SCRATCHTTS_TIMEOUT_SEC}秒）: {text[:30]}")
        return None
    except Exception as e:
        logger.warning(f"ScratchTTS 取得エラー: {e} ({text[:30]})")
        return None

    if not raw_audio:
        logger.warning(f"ScratchTTS: 空のレスポンス ({text[:30]})")
        return None

    pitched = await _pitch_shift_ffmpeg(raw_audio, _PITCH_RATIO)
    if pitched is not None:
        return pitched
    # aplay は MP3 などを生の PCM とみなして雑音を鳴らすため、WAV 以外は再生しない
    if raw_audio[:4] == b"RIFF" and raw_audio[8:12] == b"WAVE":
        logger.warning("ScratchTTS: ピッチシフトに失敗したため、元の音声をそのまま使用します")
        return raw_audio
    logger.warning("ScratchTTS: WAV に変換できないため再生をスキップします（ffmpeg を確認してください）")
    return None


# 音声合成プロセス（AquesTalkPi・ffmpeg）の待ち時間の上限。通常は1秒未満で終わる処理のため、
# 固まったときに音声ワーカーが止まり続けないよう、十分に余裕のある値で打ち切る。
SYNTH_TIMEOUT_SEC = 20.0


def estimate_wav_seconds(audio_bytes: bytes) -> float | None:
    """
    WAV（PCM）の再生時間（秒）を概算する。WAV として解析できない場合は None。

    パイプ出力の WAV（ffmpeg の pipe:1 など）はヘッダーのデータ長が不定値になるため、
    ヘッダーのフレーム数ではなく、実際のバイト数とフォーマット（レート・チャンネル・サンプル幅）
    から計算する。
    """
    try:
        with io.BytesIO(audio_bytes) as buf:
            with wave.open(buf, "rb") as wf:
                byte_rate = wf.getframerate() * wf.getnchannels() * wf.getsampwidth()
    except Exception:
        return None
    if byte_rate <= 0:
        return None
    return max(0.0, len(audio_bytes) - 44) / byte_rate


async def _pitch_shift_ffmpeg(audio_bytes: bytes, ratio: float) -> bytes | None:
    """
    音声（MP3・WAV など ffmpeg が読める形式）を、ピッチを ratio 倍、速さを
    SCRATCHTTS_SPEED 倍にした WAV（16bit・モノラル・44.1kHz）へ変換する。
    音量は SCRATCHTTS_VOLUME 倍にし、音割れはリミッターで抑える。

    先に 44.1kHz へ揃えてから asetrate で ratio 倍にするため、入力の
    サンプルレートを事前に調べる必要はない。asetrate で上がった再生速度は
    atempo で 1/ratio 倍にして戻し、そこに話す速さの倍率を掛ける。
    """
    filter_chain = (
        f"aresample=44100,asetrate={round(44100 * ratio)},"
        f"aresample=44100,atempo={SCRATCHTTS_SPEED/ratio},"
        f"volume={SCRATCHTTS_VOLUME},alimiter=limit=0.95:level=false"
    )

    try:
        proc = await asyncio.create_subprocess_exec(
            FFMPEG_PATH,
            "-y",
            "-i", "pipe:0",
            "-filter:a", filter_chain,
            "-ac", "1",
            "-c:a", "pcm_s16le",
            "-f", "wav",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await communicate_with_timeout(proc, audio_bytes, timeout=SYNTH_TIMEOUT_SEC, label="ffmpeg")
        if proc.returncode != 0 or not out:
            logger.warning(
                f"ffmpeg ピッチシフト失敗 (code={proc.returncode}): "
                f"{err.decode(errors='replace')[:200]}"
            )
            return None
        return out
    except FileNotFoundError:
        logger.warning(
            f"ffmpeg が見つかりません（FFMPEG_PATH={FFMPEG_PATH!r}）。"
            f"環境変数 FFMPEG_PATH で実行パスを指定できます。"
            f"ScratchTTS のピッチシフトをスキップします"
        )
        return None
    except Exception as e:
        logger.error(f"ffmpeg ピッチシフト実行エラー: {type(e).__name__}: {e}")
        return None


async def synthesize(engine: str, text: str) -> bytes | None:
    """TTS_ENGINE の値に応じて適切なエンジンで音声を合成する。"""
    if engine == "scratchtts":
        return await synthesize_scratchtts(text)
    return await synthesize_aquestalk(text)
