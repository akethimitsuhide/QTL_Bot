"""
core/audio.py
=============
音声読み上げ（AquesTalkPi / ScratchTTS）・MP3再生を提供する Mixin クラス。

【TTS_ENGINE による読み上げエンジンの切り替え】
.env の TTS_ENGINE で読み上げエンジンを選択できる：
    TTS_ENGINE=aquestalk  （デフォルト）ローカルの AquesTalkPi バイナリを使用
    TTS_ENGINE=scratchtts Scratch の音声合成APIをネットワーク経由で使用
実際の音声合成は core/tts_engines.py の synthesize() に委譲している。
ScratchTTS を選んだ場合、取得した音声は ffmpeg で約3セミトーン
（core.tts_engines.SCRATCHTTS_PITCH_SEMITONES）ピッチアップしてから再生する
（テンポ・再生時間は変えずピッチだけを上げる。詳細は tts_engines.py 参照）。

【設計方針: なぜ Mixin なのか】
speak_local() や play_mp3() は notify_quake / notify_tsunami / notify_volcano
など、ほぼ全ての Cog から呼ばれる。しかし Cog を分割すると、これらのメソッドは
物理的に別クラスへ移ってしまう。

解決策として、このファイルは「メソッドの実装だけ」を提供する AudioMixin を定義する。
各 Cog は commands.Cog と AudioMixin を多重継承することで、
自分自身の self.speech_queue / self.mp3_queue / self.audio_files を使って
これらのメソッドをそのまま呼び出せるようになる。

    class TsunamiCog(commands.Cog, AudioMixin):
        def __init__(self, bot):
            self.bot = bot
            self.speech_queue = asyncio.PriorityQueue(maxsize=SPEECH_QUEUE_MAXSIZE)
            self.mp3_queue    = asyncio.Queue(maxsize=MP3_QUEUE_MAXSIZE)
            self.audio_files  = {...}
            ...

【Step8時点: 音声キューの実体を持つCogと、それを参照するだけのCogが混在】
cogs/audio_shared.py の AudioCog が「音声の実体」を持つ唯一の Cog になった
（EewCog・QuakeInfoCog がこれを使う）。この2Cogは自分自身のキューを持たず、
AudioMixin ではなく本ファイルの AudioClientMixin を継承し、
`self.bot.get_cog("AudioCog").speak_local(...)` に相当する処理を
簡潔に呼び出せるようにしている。

一方 tsunami.py / volcano.py / usgs.py / other.py は今なお AudioMixin を
直接継承し、自分自身の speech_queue / mp3_queue を保持したままである
（Step8ではEEW・地震情報の2Cogのみを対象とした）。将来的に全Cogを
AudioCogへ統合する場合は、これらのCogも AudioClientMixin に置き換える。

【bot.py からの移行元】
元 bot.py の speak_local() 〜 play_mp3() 定義（旧 1602〜1728行目付近）。
"""
import os
import time
import asyncio
import itertools
import logging

from core.config import (
    AQUESTALK_PATH, AQUESTALK_SPEED, AUDIO_PLAYER,
    SPEECH_QUEUE_MAXSIZE, MP3_QUEUE_MAXSIZE,
    TTS_ENGINE, SCRATCHTTS_LOCALE, SCRATCHTTS_GENDER,
)
from core.tts_engines import synthesize, estimate_wav_seconds, SCRATCHTTS_PITCH_SEMITONES
from core.proc_util import communicate_with_timeout
from core.ews_signal import SAMPLE_RATE as EWS_PCM_SAMPLE_RATE

logger = logging.getLogger("QTLBot")

# 再生プレイヤー（aplay 等）の待ち時間の上限（2026-12-06 追加）。
# プレイヤーは再生が終わるまで戻らないため、「合成にかかる時間」ではなく「音声の長さ」を基準に、
# 実際の再生時間より先に打ち切らない上限を決める。デバイスの占有などで固まったときだけ、
# 上限で kill して以後の読み上げを続けられるようにする。
_PLAYER_MIN_TIMEOUT_SEC = 30.0       # 短い音声でも、この秒数までは待つ
_PLAYER_MARGIN_SEC = 15.0            # 音声の長さに足す余裕
_PLAYER_UNKNOWN_TIMEOUT_SEC = 120.0  # 長さを推定できない形式（WAV 以外）のとき


def _player_timeout_sec(audio_out: bytes) -> float:
    seconds = estimate_wav_seconds(audio_out)
    if seconds is None:
        return _PLAYER_UNKNOWN_TIMEOUT_SEC
    return max(_PLAYER_MIN_TIMEOUT_SEC, seconds + _PLAYER_MARGIN_SEC)

# 読み上げキューの到着順を保つための通し番号。
# 【2026-11 修正】(priority, text) をそのまま積むと、同じ優先度では読み上げ文の文字列順で
# 取り出されてしまう（実機で、先に積んだ「推定最大震度6弱」より後に積んだ「5強」が先に
# 読み上げられ、最後に聞こえるのが古い情報になった）。同じ優先度は到着順（FIFO）にする。
_speech_seq = itertools.count()
_SPEECH_LATEST_MAX = 1000   # replace_key ごとの最新番号の保持数の上限（古いキーから捨てる）

# 読み上げの経過ログは、同じ本文が続いても省略しない（ログの重複抑制の対象外にする）
_NO_DEDUP = {"no_dedup": True}

# MP3（効果音）キューの取り出し順（2026-12-19 追加）。小さいほど先に再生する。
# 【経緯】実機（2026-12-18 北海道東方沖）で、警報チャイム（high_alert）が先に積まれた
# 予報チャイム（eew3）の再生後まで約2秒待たされた。警報系を先着順の列の前へ割り込ませる。
# 同じ優先度は到着順（_mp3_seq の通し番号）。表に無いキーは _MP3_DEFAULT_PRIORITY。
MP3_PRIORITY: dict[str, int] = {
    "high_alert": 0,                    # 警報
    "eewC": 1,                          # キャンセル報
    "eew3": 2, "low_alert": 2,          # 予報（震度3以上・初報）
    "saisyu": 3, "koushin": 3,          # 最終報・更新
}
_MP3_DEFAULT_PRIORITY = 4               # 地震情報・強震モニタ系の効果音
# 再生待ちに同じ音が残っている間は積み増さないキー。更新音が1報ごとに積まれて
# 約14秒連続で鳴り続けた（同、キュー深さ5まで）ため。
MP3_COALESCE_KEYS = frozenset({"koushin"})
_mp3_seq = itertools.count()

try:
    import pygame
    # 【2026-08-04 修正】frequency未指定だとpygame.mixerはデフォルトの
    # 22050Hzでミキサーを初期化する。pygame.mixer.music（MP3再生）は
    # ファイルを都度デコードして再生するため、ミキサー周波数と実ファイルの
    # サンプルレートが異なっていてもSDL_mixerが自動リサンプリングして
    # 正しいピッチで再生されるが、pygame.mixer.Sound(buffer=...)
    # （core.ews_signal で生成する生PCMバッファの再生に使用）は
    # 自動リサンプリングされず、バッファの中身をミキサー周波数・
    # チャンネル数のデータとしてそのまま解釈してしまう。
    #
    # 実機検証で以下2点のズレが同時に起きていたことを確認した:
    #   1. サンプルレート: ews_signal.SAMPLE_RATE=44100Hz に対し、
    #      ミキサーはデフォルトの22050Hzで初期化されていた
    #   2. チャンネル数: ews_signal が生成するPCMはモノラル(1ch)だが、
    #      ミキサーはデフォルトのステレオ(2ch)で初期化されていた
    #      （モノラルデータをステレオのインターリーブとして誤読し、
    #      実際のサンプル数が半分に解釈されてしまう）
    # どちらも「実際より短い時間で再生し切ってしまう＝ピッチが上がる」
    # 方向にズレるため、両方が重なると影響が増幅する。
    # ews_signal.SAMPLE_RATE・生成PCMのチャンネル数（モノラル）と
    # 一致させるため、frequency・channels を明示的に指定する。
    pygame.mixer.init(frequency=44100, channels=1)
    _PYGAME_AVAILABLE = True
except Exception as e:
    _PYGAME_AVAILABLE = False
    print(f"[WARNING] pygame.mixer の初期化に失敗しました。MP3再生は無効です: {e}")


class AudioClientMixin:
    """
    自分自身のキューを持たず、共通の AudioCog（cogs/audio_shared.py）に
    処理を委譲するための薄い Mixin。

    EewCog・QuakeInfoCog のように「音声の実体は持たないが speak_local /
    play_mp3 を呼びたい」Cogがこれを継承する。継承先は self.bot を
    持っている必要がある（commands.Cog は通常持っている）。

    AudioCog が何らかの理由でまだ登録されていない場合は、警告ログを
    出すだけで例外にはしない（起動順序の問題で通知自体が失われるのを防ぐ）。
    """

    def _get_audio_cog(self):
        audio_cog = self.bot.get_cog("AudioCog")
        if audio_cog is None:
            logger.warning(
                "AudioCog が見つかりません。音声再生をスキップします "
                "（bot.py での登録順序を確認してください）"
            )
        return audio_cog

    async def speak_local(self, text: str, priority: int = 2, replace_key: str | None = None):
        audio_cog = self._get_audio_cog()
        if audio_cog is not None:
            await audio_cog.speak_local(text, priority, replace_key=replace_key)

    async def play_mp3(self, key: str):
        audio_cog = self._get_audio_cog()
        if audio_cog is not None:
            await audio_cog.play_mp3(key)

    async def play_ews_pcm(self, pcm_bytes: bytes, label: str = "ews"):
        audio_cog = self._get_audio_cog()
        if audio_cog is not None:
            await audio_cog.play_ews_pcm(pcm_bytes, label)


class AudioMixin:
    """
    音声読み上げ・MP3再生のメソッド群を提供する Mixin。

    要求する self の属性（継承先のCogが __init__ で用意する必要がある）:
        self.bot            : commands.Bot インスタンス
        self.speech_queue    : asyncio.PriorityQueue
        self.mp3_queue       : asyncio.Queue
        self.audio_files     : dict[str, str]  # キー → ファイル名
    """

    async def speak_local(self, text: str, priority: int = 2, replace_key: str | None = None):
        """読み上げキューに追加する。

        replace_key（2026-12-19 追加）: 同じキーで再生待ちの古い読み上げを無効にして、
        この読み上げに置き換える。EEW の推定震度の更新など「新しい報が来たら古い待機分は
        読む意味がない」場合に使う（実機で、新しい「5弱」を積んだ後に古い「4」が遅れて
        読み上げられ、最後に聞こえるのが古い情報になった）。再生中のものは止めない。
        """
        if not text or not text.strip():
            return
        try:
            seq = next(_speech_seq)
            replaces_waiting = self._has_waiting_speech(replace_key)
            self.speech_queue.put_nowait((priority, seq, text, replace_key))
            if replace_key is not None:
                latest = self.__dict__.setdefault("_speech_latest", {})
                if replaces_waiting:
                    logger.info(f"音声キュー: 再生待ちの古い読み上げを新しい報に置き換え key={replace_key}",
                                extra=_NO_DEDUP)
                latest.pop(replace_key, None)       # 挿入順を更新（古いキーから間引くため）
                latest[replace_key] = seq
                while len(latest) > _SPEECH_LATEST_MAX:
                    del latest[next(iter(latest))]
            logger.info(
                f"音声キュー追加 [優先度{priority}] "
                f"(深さ: {self.speech_queue.qsize()}/{SPEECH_QUEUE_MAXSIZE}): {text[:60]}",
                extra=_NO_DEDUP,
            )
        except asyncio.QueueFull:
            logger.warning(
                f"音声キューが満杯です (深さ: {self.speech_queue.qsize()}): {text[:60]} はスキップされました"
            )

    def _has_waiting_speech(self, replace_key: str | None) -> bool:
        """同じ replace_key の、まだ読まれる予定の読み上げがキューに残っていれば True。"""
        if replace_key is None:
            return False
        # PriorityQueue は中身を覗く公開 API が無いため _queue を参照する（件数は上限あり）
        return any(
            key == replace_key and not self._speech_is_stale(seq, key)
            for _, seq, _, key in self.speech_queue._queue
        )

    def _speech_is_stale(self, seq: int, replace_key: str | None) -> bool:
        """取り出した読み上げが、同じ replace_key のより新しい読み上げに置き換えられていれば True。

        優先度が違うと新しい方が先に取り出されることがあるため、キーごとの「最新の通し番号」は
        取り出した後も残し、それより古い通し番号は常に古いものとして扱う。
        """
        if replace_key is None:
            return False
        return self.__dict__.get("_speech_latest", {}).get(replace_key, -1) > seq

    async def speech_worker(self):
        if TTS_ENGINE == "aquestalk" and not AQUESTALK_PATH:
            logger.info("AQUESTALK_PATH 未設定のため音声読み上げ機能は無効です")
            return
        logger.info(
            f"音声読み上げ開始: engine={TTS_ENGINE} "
            f"/ player={AUDIO_PLAYER}"
            + (f" / aquestalk={AQUESTALK_PATH} speed={AQUESTALK_SPEED}" if TTS_ENGINE == "aquestalk" else
               f" / scratchtts locale={SCRATCHTTS_LOCALE} gender={SCRATCHTTS_GENDER} "
               f"pitch=+{SCRATCHTTS_PITCH_SEMITONES}semitones")
        )
        queue_warn_threshold = max(SPEECH_QUEUE_MAXSIZE * 0.8, 1)

        while not self.bot.is_closed():
            try:
                priority, _seq, text, replace_key = await self.speech_queue.get()
                if self._speech_is_stale(_seq, replace_key):
                    logger.info(f"音声再生スキップ（新しい報に置き換え済み）: {text[:60]}", extra=_NO_DEDUP)
                    self.speech_queue.task_done()
                    continue
                queue_size = self.speech_queue.qsize()

                if queue_size >= queue_warn_threshold:
                    logger.warning(f"音声キュー圧力高 (深さ: {queue_size}/{SPEECH_QUEUE_MAXSIZE})")

                logger.info(f"音声再生開始 [優先度{priority}] (キュー深さ: {queue_size}): {text[:60]}",
                            extra=_NO_DEDUP)

                audio_out = await synthesize(TTS_ENGINE, text)

                if audio_out:
                    try:
                        play_proc = await asyncio.create_subprocess_exec(
                            AUDIO_PLAYER, "-",
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        _, play_err = await communicate_with_timeout(
                            play_proc, audio_out,
                            timeout=_player_timeout_sec(audio_out), label=AUDIO_PLAYER,
                        )
                        logger.info(f"{AUDIO_PLAYER} 終了コード={play_proc.returncode}", extra=_NO_DEDUP)
                        if play_err and play_proc.returncode != 0:
                            logger.warning(f"{AUDIO_PLAYER} stderr: {play_err.decode(errors='replace')[:200]}")
                    except asyncio.TimeoutError:
                        # 強制終了済み（communicate_with_timeout が kill・回収）。次の読み上げへ進む
                        logger.error(f"音声プレイヤー '{AUDIO_PLAYER}' の再生がタイムアウトしました: {text[:60]}")
                    except FileNotFoundError:
                        logger.error(
                            f"音声プレイヤー '{AUDIO_PLAYER}' が見つかりません。"
                            f"環境変数 AUDIO_PLAYER で実行パスを指定できます"
                            f"（例: AUDIO_PLAYER=/usr/bin/aplay）。"
                        )
                else:
                    logger.warning(f"音声生成失敗（出力なし, engine={TTS_ENGINE}）: {text[:60]}")

                self.speech_queue.task_done()
                await asyncio.sleep(0.8)
            except Exception as e:
                logger.error(f"音声再生エラー: {e}")

    async def mp3_worker(self):
        if not _PYGAME_AVAILABLE:
            logger.info("MP3再生機能は無効です")
            return

        logger.info("MP3再生ワーカーを起動します")
        queue_warn_threshold = max(MP3_QUEUE_MAXSIZE * 0.8, 1)

        key = "?"
        while not self.bot.is_closed():
            try:
                _prio, _seq, key, path = await self.mp3_queue.get()
                self._mp3_waiting_dec(key)
                queue_size = self.mp3_queue.qsize()

                if queue_size >= queue_warn_threshold:
                    logger.warning(f"MP3キュー圧力高 (深さ: {queue_size}/{MP3_QUEUE_MAXSIZE})")

                logger.info(f"play_mp3: 再生開始 key={key} (キュー深さ: {queue_size})")
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, self._play_mp3_blocking, path, key)
                logger.info(f"play_mp3: 再生完了 key={key}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"MP3再生ワーカーでエラー key={key}: {e}")
            finally:
                try:
                    self.mp3_queue.task_done()
                except ValueError:
                    # task_done() の呼び出し過多（キューの管理がずれた場合）。再生は継続する
                    logger.debug("play_mp3: task_done() が get() より多く呼ばれました")

    def _play_mp3_blocking(self, path: str, key: str):
        try:
            pygame.mixer.music.load(path)
            pygame.mixer.music.play()
            while pygame.mixer.music.get_busy():
                time.sleep(0.1)
        except Exception as e:
            logger.error(f"play_mp3: 再生エラー key={key}: {e}")

    def _mp3_waiting_dec(self, key: str) -> None:
        """再生待ちの個数（キー別）を1つ減らす。"""
        waiting = self.__dict__.get("_mp3_waiting")
        if waiting and waiting.get(key, 0) > 0:
            waiting[key] -= 1

    async def play_mp3(self, key: str, priority: int | None = None):
        """効果音をキューへ積む。priority 省略時は MP3_PRIORITY の表で決める（小さいほど先）。"""
        if not _PYGAME_AVAILABLE:
            logger.warning("play_mp3: pygame.mixer が利用できないため再生をスキップします")
            return

        waiting = self.__dict__.setdefault("_mp3_waiting", {})
        if key in MP3_COALESCE_KEYS and waiting.get(key, 0) > 0:
            logger.debug(f"play_mp3: 再生待ちに同じ音があるため積み増しません key={key}")
            return

        filename = self.audio_files.get(key)
        if not filename:
            logger.warning(f"play_mp3: キー '{key}' が audio_files に存在しません")
            return

        # プロジェクトルート（core/ の1階層上）を基準にファイルを探す
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(base_dir, filename)
        if not os.path.exists(path):
            logger.warning(f"play_mp3: ファイルが見つかりません → {path}")
            return

        try:
            if priority is None:
                priority = MP3_PRIORITY.get(key, _MP3_DEFAULT_PRIORITY)
            self.mp3_queue.put_nowait((priority, next(_mp3_seq), key, path))
            waiting[key] = waiting.get(key, 0) + 1
            logger.info(f"play_mp3: キューに追加 key={key} (深さ: {self.mp3_queue.qsize()}/{MP3_QUEUE_MAXSIZE})")
        except asyncio.QueueFull:
            logger.warning(
                f"play_mp3: MP3キューが満杯です (深さ: {self.mp3_queue.qsize()}) → キー '{key}' はスキップされました"
            )

    def _play_pcm_blocking(self, pcm_bytes: bytes, label: str = "ews"):
        """
        16bit/モノラル/44100Hz の生PCMバイト列を、外部ファイルへ書き出さずに
        直接再生する（pygame.mixer.Sound の buffer 引数を使用）。
        _play_mp3_blocking と同様、pygame自体がブロッキングAPIのため
        run_in_executor から呼ばれる想定。
        """
        try:
            sound = pygame.mixer.Sound(buffer=pcm_bytes)
            channel = sound.play()
            while channel is not None and channel.get_busy():
                time.sleep(0.1)
        except Exception as e:
            logger.error(f"play_ews_pcm: 再生エラー label={label}: {e}")

    async def play_ews_pcm(self, pcm_bytes: bytes, label: str = "ews") -> None:
        """
        EWS（緊急警報放送）信号音等、core.ews_signal で生成した生PCM
        バイト列を、外部ファイルへ一切出力せずに再生する。

        既存の mp3_queue（ファイルパスベース）とは異なる経路のため、
        専用のキューは持たずその場で再生する。津波警報・大津波警報の
        発表・更新という緊急性の高い通知であり、他の音声キューの順番を
        待たせず即座に鳴らすことを優先する設計とした。
        pygame.mixer.Sound.play() 自体はブロッキングしないが、
        再生完了を待つ処理（get_busy() ポーリング）はブロッキングする
        ため、_play_mp3_blocking と同様 run_in_executor 経由で呼ぶ。
        """
        if not _PYGAME_AVAILABLE:
            logger.warning("play_ews_pcm: pygame.mixer が利用できないため再生をスキップします")
            return
        if not pcm_bytes:
            logger.warning(f"play_ews_pcm: PCMデータが空のため再生をスキップします label={label}")
            return

        # 【2026-08-04 追加】ミキサーの実際の初期化周波数と、
        # core.ews_signal が生成したPCMのサンプルレート（44100Hz固定）が
        # 一致しているかを検証する。一致していない場合、
        # pygame.mixer.Sound(buffer=...) はリサンプリングせずバッファを
        # そのまま解釈するため、意図しないピッチ・再生速度で鳴ってしまう
        # （実機で「音が高くなる」不具合として発現した根本原因）。
        # ここでは強制的に補正はせず、設定不一致に気づけるよう警告のみ
        # 出す（pygame.mixer.init の呼び出し側=モジュールロード時点で
        # frequency=44100 を明示指定することを主対策としている）。
        try:
            mixer_freq, _fmt, mixer_channels = pygame.mixer.get_init()
            if mixer_freq != EWS_PCM_SAMPLE_RATE:
                logger.warning(
                    f"play_ews_pcm: pygame.mixer の初期化周波数（{mixer_freq}Hz）が "
                    f"EWS PCMのサンプルレート（{EWS_PCM_SAMPLE_RATE}Hz）と一致していません。"
                    f"再生速度・ピッチが意図しない値になる可能性があります。"
                )
            if mixer_channels != 1:
                logger.warning(
                    f"play_ews_pcm: pygame.mixer のチャンネル数（{mixer_channels}ch）が "
                    f"EWS PCMのチャンネル数（1ch, モノラル）と一致していません。"
                    f"再生速度・ピッチが意図しない値になる可能性があります。"
                )
        except Exception as e:
            # get_init() 自体の失敗は再生継続を優先し、警告は出さない
            logger.debug(f"play_ews_pcm: mixer 設定の確認に失敗しました: {type(e).__name__}: {e}")

        logger.info(f"play_ews_pcm: 再生開始 label={label} ({len(pcm_bytes)} bytes)")
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._play_pcm_blocking, pcm_bytes, label)
        logger.info(f"play_ews_pcm: 再生完了 label={label}")
