"""
cogs/tsunami.py
================
津波情報関連の通知を扱う Cog。

【この Cog が担当する機能】
- P2P地震情報 WebSocket（code=552, core.p2p_ws_hub 経由）からの津波情報通知
- JMA tsunami API のポーリング（60秒間隔）・種別振り分け
  - 津波観測情報（VTSE41/51/52）
  - 津波予報・警報・注意報（VTSE41系のForecast）
  - 顕著な地震の震源要素更新のお知らせ（VXSE61）・
    南海トラフ地震臨時情報・関連解説情報（VYSE50）
    ※フェッチ（tsunami/data/list.jsonのポーリング）は本Cogが担うが、
    通知処理の実体は cogs/other.py（OtherInfoCog）
    notify_hypocenter_update() / notify_nankai_trough() に委譲する
    （2026-09-01移設。津波固有の処理を含まず地震情報の一種であるため、
    OtherInfoCogに置く方が実態に合っていると判断した。詳細は
    OtherInfoCog冒頭のdocstring・fetch_tsunami_observation内の
    コメント参照）

【WebSocket移行について（2026-08 feature/p2p-websocket-migration）】
従来は本Cog自身が /v2/history?codes=552 を10秒間隔でポーリングしていたが
（fetch_tsunami）、core.p2p_ws_hub.P2PWebSocketHub が保持する単一WebSocket
接続から code=552 のメッセージを受け取る方式に移行した
（handle_p2p_tsunami）。ポーリングは廃止したが、Bot起動直後に既存の最新
津波情報を誤って新着として通知しないよう、on_ready 時に一度だけ
/v2/history を参照して last_tsunami_id を初期化する
（_init_last_tsunami_id）。

なお、JMA tsunami API（fetch_tsunami_observation, 60秒間隔）は P2P
WebSocketとは無関係の別経路（気象庁HPのXML/JSON）のため、今回の移行対象
外とし、従来通りポーリングを継続する。

【他モジュールとの依存関係】
- core.config       : TSUNAMI_ENABLE, CHANNEL_ID, TSUNAMI_CHANNEL_ID,
                       EWS_ENABLE, EWS_REGION, EWS_BLOCKS,
                       EWS_PRETONE_SEC, EWS_POSTTONE_SEC
- core.constants    : TSUNAMI_MAP, TSUNAMI_GRADE_ORDER, _tsunami_height_key
- core.helpers      : safe_int, safe_float, safe_bool,
                       truncate_embed_description, format_jma_time
- core.audio.AudioMixin       : speak_local, play_mp3, play_ews_pcm（多重継承で利用）
- core.ews_signal   : generate_ews_pcm（2026-09-01追加。津波警報・
                       大津波警報発表/更新時のEWS信号音再生用）

【2026-09-13 廃止】P2P地震情報CDNの動的地図画像添付（core.p2p_image.
P2PImageMixin）は、気象庁シェープファイル/GeoJSONベースの地図描画機能
（試験導入予定）に置き換えるため廃止した。core/p2p_image.py 自体も
削除済み。

【設計メモ】
- 本Cogは Circuit Breaker（連続失敗時のバックオフ）を持たない。fetch_tsunamiの
  旧ポーリング処理がP2P津波情報WebSocket化により廃止されたため
  （2026-08: 使われなくなっていた重複実装を削除した）。
- 音声再生（speak_local/play_mp3）は AudioMixin 経由で「自分自身の」
  speech_queue/mp3_queue/audio_files を使う設計のため、
  この Cog も __init__ で自前のキューを持つ
  （Step1の quake.py と同様、Step2時点ではまだ音声再生の一本化は行わない）。
- 津波予報（VTSE41）の有効期限（Head.ValidDateTime）: 通知に表示し、期限になったら
  notify_tsunami_validity_expired で「有効期間が終了しました」と通知・読み上げする
  （core/tsunami_validity.py）。期限の管理は EventID 単位で、続報で数え直し、注意報・警報へ
  の切り替えや解除では通知しない。状態は保存しない（再起動で消える）。
"""
import discord
from discord.ext import commands, tasks
import aiohttp
import asyncio
import io
import re
import time
import traceback
from datetime import datetime
from collections import defaultdict
import logging

from core.discord_send import DeferredSend, send_with_retry
from core import runtime_settings as rs  # 津波通知の ON/OFF は実行時の値を読む
from core.channels import resolve_channels
from core.config import (
    CHANNEL_IDS, TSUNAMI_CHANNEL_IDS, TSUNAMI_CHANNEL_ID,
    SPEECH_QUEUE_MAXSIZE, MP3_QUEUE_MAXSIZE,
    EWS_ENABLE, EWS_REGION, EWS_BLOCKS, EWS_PRETONE_SEC, EWS_POSTTONE_SEC,
    TSUNAMI_COLOR_MAJOR_WARNING, TSUNAMI_COLOR_WARNING,
    TSUNAMI_COLOR_WATCH, TSUNAMI_COLOR_FORECAST, TSUNAMI_COLOR_UNKNOWN,
    YOMI_TSUNAMI_P2P_ISSUED, YOMI_TSUNAMI_P2P_ISSUED_PLAIN, YOMI_TSUNAMI_P2P_CANCEL,
    YOMI_TSUNAMI_JMA_ISSUED, YOMI_TSUNAMI_JMA_CANCEL, YOMI_TSUNAMI_JMA_VALIDITY_END,
    YOMI_TSUNAMI_COASTAL, YOMI_TSUNAMI_OFFSHORE, YOMI_TSUNAMI_TIDE_TIME,
)
from core.constants import TSUNAMI_MAP, TSUNAMI_GRADE_ORDER, _tsunami_height_key, format_tsunami_height_value
from core.tsunami_speech import (
    GRADE_LABEL, GRADE_ORDER as TIDE_GRADE_ORDER, OBS_TIER, AlertGate, AlertState, EventGate,
    StationHeightTracker, build_coastal_observation_speech, build_offshore_observation_speech,
    build_tide_time_speech,
    obs_grade_from_height, offshore_station_keys, state_from_jma_forecast, state_from_p2p_tsunami,
)
from core.tsunami_validity import (
    ACTION_CANCEL, ACTION_REGISTER, JST, ValidityEntry, ValidityTracker,
    decide_validity_action, format_valid_spoken, format_valid_until, parse_valid_datetime,
)
from core.helpers import truncate_embed_description, format_jma_time
from core.yomiage import TSUNAMI_DEFAULTS, TSUNAMI_TAGS, TemplateSet
from core.audio import AudioMixin
from core.startup_guard import reported_since_start
from core.gis_render import (
    render_tsunami_map, render_tsunami_observation_map, render_tsunami_offshore_map,
)
from core.gis_data import ensure_gis_data_ready
from core.ews_signal import generate_ews_pcm
from core.notification_log import record_notification
from core.delivery_stats import record_delivery
from core.metrics import NotifyTimer

logger = logging.getLogger("QTLBot")

# 読み上げテンプレート（.env.yomiage。未設定・書式ミスは従来の文言）。
# 設定ミスの警告はモジュール読み込み時に1回だけ出る。
_YOMI = TemplateSet(
    TSUNAMI_DEFAULTS, TSUNAMI_TAGS,
    {
        "TSUNAMI_P2P_ISSUED": YOMI_TSUNAMI_P2P_ISSUED,
        "TSUNAMI_P2P_ISSUED_PLAIN": YOMI_TSUNAMI_P2P_ISSUED_PLAIN,
        "TSUNAMI_P2P_CANCEL": YOMI_TSUNAMI_P2P_CANCEL,
        "TSUNAMI_JMA_ISSUED": YOMI_TSUNAMI_JMA_ISSUED,
        "TSUNAMI_JMA_CANCEL": YOMI_TSUNAMI_JMA_CANCEL,
        "TSUNAMI_JMA_VALIDITY_END": YOMI_TSUNAMI_JMA_VALIDITY_END,
        "TSUNAMI_COASTAL": YOMI_TSUNAMI_COASTAL,
        "TSUNAMI_OFFSHORE": YOMI_TSUNAMI_OFFSHORE,
        "TSUNAMI_TIDE_TIME": YOMI_TSUNAMI_TIDE_TIME,
    },
    warn=logger.warning,
)

# 有効期限の管理に使う情報名（有効期限が付くのは津波予報だけ）
WARN_LABEL_FORECAST = "津波予報"

# 津波警報等級の重要度順（高い順）。notify_tsunami の Embed本文組み立てと
# 読み上げ文言の両方から参照するため、モジュールレベルに定義する
# （以前は notify_tsunami 内の cancelled=False 分岐だけのローカル変数
# だったため、cancelled=True 側の読み上げロジックから参照すると
# NameError になっていた）。
# 2026-08: core.constants.TSUNAMI_GRADE_ORDER に共有定数として集約。
# cogs/quake.py の EWS 重複再生防止でも同じ順序が必要になったため。
# このモジュール内では従来通り GRADE_ORDER の名前で参照できるよう
# エイリアスとして残す（呼び出し箇所を書き換える必要をなくすため）。
GRADE_ORDER = TSUNAMI_GRADE_ORDER


# 津波情報（気象庁 JSON）の取得・通知に失敗したとき、次の周期で再試行する最大回数。
# 一時的な失敗で通知を取りこぼさないための再試行で、恒久的な失敗（404・通知処理の不具合など）
# で毎分リトライし続けないよう上限を設ける。
TSUNAMI_OBS_MAX_ATTEMPTS = 3


class TsunamiCog(commands.Cog, AudioMixin):
    """津波情報（P2P・JMA）を扱う Cog。"""

    # fetch_tsunami_observation の再試行管理。__init__ を通らない生成（テスト等）でも
    # 動くよう、既定値はクラス属性で持つ（代入時にインスタンス属性として上書きされる）。
    _obs_inflight_key = None   # 取得・通知の処理中にある項目のキー（失敗時の再試行判定用）
    _obs_retry_key = None      # 直近に失敗した項目のキー
    _obs_retry_count = 0       # そのキーの連続失敗回数

    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # -- チャンネル（on_ready で解決） --
        self.channel         = None
        self.tsunami_channel = None
        self.other_channel   = None  # 長周期地震動・気象庁その他情報用

        # -- HTTPセッション（この Cog 専用） --
        self.session = None
        self.headers = {"Accept-Encoding": "identity"}

        # -- 津波情報の重複排除状態 --
        self.last_tsunami_id = None
        self.last_tsunami_observation_id = None
        self._tsunami_observation_initialized = False  # 初回ポーリングでは通知せずIDのみ記録

        # 【2026-11-09 変更】警報・注意報・予報の読み上げと EWS 信号音の重複防止は、
        # 情報源（P2P地震情報・気象庁HP JSON）をまたいで1系統の AlertGate で判定する
        # （core/tsunami_speech.py の AlertGate 参照）。以前は EWS だけを、情報源ごとに
        # 別のID（P2Pの id / 気象庁の EventID）をキーにして判定していたため、同じ津波で
        # 両方の経路から届くと読み上げ・EWS が2回鳴り得た。Embed 通知は常に送る。
        self._alert_gate = AlertGate()

        # 【2026-09-28追加】満潮時刻・津波到達予想時刻情報の読み上げ重複防止。
        # 「最も早い到達予想の予報区・時刻」が変化し、かつ前回読み上げから
        # 一定時間（EventGate既定120秒）経過した場合のみ読み上げる
        # （core/tsunami_speech.py の EventGate/build_tide_time_speech 参照）。
        self._tide_speech_gate = EventGate(mode="change")

        # 【2026-10-01追加】沖合の津波観測情報（VTSE52）の読み上げ重複防止。
        # 同じ津波（EventID）について、初回、または観測点が追加されて前回
        # 読み上げから一定時間（EventGate既定120秒）経過した場合のみ読み上げる
        # （core/tsunami_speech.py の build_offshore_observation_speech /
        # offshore_station_keys 参照）。既存観測点の値の修正だけの続報は読まない。
        self._offshore_speech_gate = EventGate(mode="change")

        # 沿岸の津波観測情報（VTSE51）の読み上げ重複防止。同じ津波（EventID）について、
        # 初回、または最大階級（OBS_TIER）が上がった時だけ読み上げる
        # （core/tsunami_speech.py の build_coastal_observation_speech 参照）。
        self._coastal_speech_gate = EventGate(mode="rise")

        # 【2026-09-29追加】沿岸観測点（VTSE51）の「↑」表示用。前報の同じ
        # 観測点の値と比較して上昇していた場合のみ付ける
        # （core/tsunami_speech.py の StationHeightTracker 参照。以前は
        # MaxHeight.Condition=="観測中"であれば無条件に付けていた）。
        self._obs_height_tracker = StationHeightTracker()

        # 津波予報の有効期限（EventID単位）。期限になったら _validity_worker が通知する
        # （core/tsunami_validity.py）。状態は保存しない。
        self._validity = ValidityTracker()
        self._validity_wakeup = asyncio.Event()   # 期限の登録・取り消しをワーカーへ知らせる
        self._validity_task = None

        # -- 受信統計（!status 用。将来的にSystemCogと統合予定） --
        self._last_recv = {"tsunami": None}
        self._recv_count = {"tsunami": 0}

        # -- 音声再生（AudioMixin が要求する属性） --
        self.speech_queue = asyncio.PriorityQueue(maxsize=SPEECH_QUEUE_MAXSIZE)
        self.speech_task = None
        # 【2026-09-06 修正】以前は notify_tsunami / notify_tsunami_forecast が
        # ここに登録された vxse51/52/53/5c（本来は震度速報など地震情報向けの
        # チャイム）を再生していたが、津波情報の発表時に地震情報用のチャイムが
        # 鳴るのは文脈として不適切なため廃止した（音声はspeak_localの読み上げと
        # EWS警告音のみに限定）。mp3_queue/mp3_worker自体はAudioMixinの契約
        # （speak_local/play_ews_pcmと共通のMixin）上必要なため残しているが、
        # 現時点でTsunamiCogからplay_mp3()を呼ぶ箇所は無い。
        self.mp3_queue = asyncio.Queue(maxsize=MP3_QUEUE_MAXSIZE)
        self.mp3_task = None
        self.audio_files: dict[str, str] = {}

    # ===============================
    # Cog起動・終了
    # ===============================

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            headers=self.headers,
            timeout=aiohttp.ClientTimeout(total=30, connect=10, sock_read=20),
            connector=aiohttp.TCPConnector(limit=50, ttl_dns_cache=300),
        )
        logger.info("TsunamiCog: aiohttp セッションを作成しました")
        await ensure_gis_data_ready(self.session, "TsunamiCog")

    async def cog_unload(self):
        if self.fetch_tsunami_observation.is_running():
            self.fetch_tsunami_observation.cancel()

        for bg_task in (self.speech_task, self.mp3_task, self._validity_task):
            if bg_task and not bg_task.done():
                bg_task.cancel()

        if self.session and not self.session.closed:
            await self.session.close()
            logger.info("TsunamiCog: aiohttp セッションを閉じました")

    @commands.Cog.listener()
    async def on_ready(self):
        self.channel         = resolve_channels(self.bot, CHANNEL_IDS)
        self.tsunami_channel = resolve_channels(self.bot, TSUNAMI_CHANNEL_IDS, self.channel)

        if rs.get("TSUNAMI_ENABLE"):
            logger.info(f"津波情報機能: 有効（チャンネルID: {TSUNAMI_CHANNEL_ID}）")
        else:
            logger.warning("津波情報機能: 無効（TSUNAMI_ENABLE=false）")

        # P2P津波情報（code=552）の受信は core.p2p_ws_hub.P2PWebSocketHub が
        # 一元管理する接続から配信される（bot.py 側で
        # hub.register("tsunami", self.handle_p2p_tsunami) により登録される）。
        # ここでは起動前から存在していた最新情報を誤って新着扱いしないよう、
        # last_tsunami_id のみ一度初期化しておく。
        if self.last_tsunami_id is None:
            await self._init_last_tsunami_id()

        if not self.fetch_tsunami_observation.is_running():
            self.fetch_tsunami_observation.start()

        if self.speech_task is None or self.speech_task.done():
            self.speech_task = self.bot.loop.create_task(self.speech_worker())

        if self.mp3_task is None or self.mp3_task.done():
            self.mp3_task = self.bot.loop.create_task(self.mp3_worker())

        if self._validity_task is None or self._validity_task.done():
            self._validity_task = self.bot.loop.create_task(self._validity_worker())

        logger.info("TsunamiCog: on_ready 完了")

    # ===============================
    # ポーリング・通知
    # ===============================

    @tasks.loop(seconds=60)
    async def fetch_tsunami_observation(self):
        try:
            async with self.session.get(
                "https://www.jma.go.jp/bosai/tsunami/data/list.json",
                ) as resp:
                if resp.status != 200:
                    return
                data = await resp.json()
                if not data:
                    # 【2026-10-01修正】津波情報が1件も発表されていない平常時、
                    # JMAのlist.jsonは空リスト([])を返す。従来はここで初期化
                    # フラグを立てずにreturnしていたため、平常時にBotを起動した
                    # 場合、フラグが未初期化のまま残り、その後に最初に発表された
                    # 本物の新規津波情報（例: 2026-09-30の津波予報）が下の
                    # 「起動時の既存情報」として記録のみされ、通知されなかった。
                    # 空リスト＝「起動時点で既存情報は無い」ことが確定した状態
                    # なので、初期化済みとして扱う。
                    self._tsunami_observation_initialized = True
                    return

                # 観測情報（observation）
                # 【2026-09-28修正】従来は下記3種別すべてを同じ汎用ハンドラ
                # （notify_tsunami_observation）に流し込んでいたが、
                # VTSE51（沿岸）・VTSE52（沖合）はデータ構造・望ましい
                # 表示形式（グルーピング方法、地図の描画内容）が大きく
                # 異なるため専用ハンドラに分割した
                # （notify_tsunami_observation_coastal /
                # notify_tsunami_observation_offshore）。
                # 「各地の満潮時刻・津波到達予想時刻に関する情報」は今回
                # 対応対象外のため、従来通り汎用ハンドラに残す。
                OBS_COASTAL_TITLE  = "津波観測に関する情報"
                OBS_OFFSHORE_TITLE = "沖合の津波観測に関する情報"
                OBS_TIDE_TITLE     = "各地の満潮時刻・津波到達予想時刻に関する情報"
                # 予報・警報情報（forecast）
                FORECAST_TITLES = [
                    "津波予報",
                    "津波注意報",
                    "津波警報",
                    "大津波警報",
                ]
                # 震源要素更新のお知らせ（VXSE61）
                HYPO_UPDATE_TITLES = [
                    "顕著な地震の震源要素更新のお知らせ",
                ]
                # 南海トラフ地震関連情報（VYSE50）
                NANKAI_TITLES = [
                    "南海トラフ地震臨時情報",
                    "南海トラフ地震関連解説情報",
                ]

                for item in data:
                    ttl = item.get("ttl", "")
                    # 【注意】"沖合の津波観測に関する情報" は文字列として
                    # "津波観測に関する情報" を部分文字列に含むため、必ず
                    # 沖合側を先に判定してから沿岸側を判定する
                    # （沖合側に該当した場合は沿岸側の判定対象から除く）。
                    is_obs_offshore = OBS_OFFSHORE_TITLE in ttl
                    is_obs_coastal  = (not is_obs_offshore) and (OBS_COASTAL_TITLE in ttl)
                    is_obs_tide     = OBS_TIDE_TITLE in ttl
                    is_obs          = is_obs_offshore or is_obs_coastal or is_obs_tide
                    is_forecast     = any(x in ttl for x in FORECAST_TITLES)
                    is_hypo_update  = any(x in ttl for x in HYPO_UPDATE_TITLES)
                    is_nankai       = any(x in ttl for x in NANKAI_TITLES)
                    if not (is_obs or is_forecast or is_hypo_update or is_nankai):
                        continue

                    event_id    = item.get("eid") or item.get("ctt")
                    report_time = item.get("rdt", "")
                    current_key = f"{event_id}_{report_time}"

                    if self.last_tsunami_observation_id == current_key:
                        logger.debug(f"fetch_tsunami_observation: 既出情報をスキップ (ID: {event_id}, 時刻: {report_time})")
                        break

                    json_filename = item.get("json")
                    if not json_filename:
                        continue

                    # 初回ポーリングは「起動前から存在した情報」の可能性が高いため通知しない。
                    # IDだけ記録し、次回以降の本当の新規発生時のみ通知する。
                    # 【2026-10-09修正】発表時刻が起動後の情報は、初回ポーリングでも通知する
                    # （起動直後のJMA取得失敗で初期化が遅れ、その間に発表された本物の
                    # 新規情報が「既存情報」として握りつぶされるのを防ぐ）。
                    if (not self._tsunami_observation_initialized
                            and not reported_since_start(report_time)):
                        self.last_tsunami_observation_id = current_key
                        logger.info(f"fetch_tsunami_observation: 起動時の既存情報を記録（通知はしない） ID={event_id}")
                        break

                    detail_url = f"https://www.jma.go.jp/bosai/tsunami/data/{json_filename}"
                    self._obs_inflight_key = current_key  # 以降の例外は再試行（上限付き）の対象
                    async with self.session.get(detail_url, timeout=aiohttp.ClientTimeout(total=25)) as detail_resp:
                        if detail_resp.status != 200:
                            logger.warning(f"津波情報詳細取得失敗: HTTP {detail_resp.status}")
                            # 【2026-11 修正】従来は continue で、より古い項目を先に処理して
                            # しまい（通知の順序が前後）、最新項目は次の周期まで未処理だった。
                            # 最新項目の再試行を優先してここで打ち切る（上限付き）。
                            self._record_obs_failure(current_key)
                            break
                        detail = await detail_resp.json(content_type=None)

                    # 通知成功後に lastID を更新
                    if is_forecast:
                        logger.info(f"津波予報/警報取得: ID={event_id}, 時刻={report_time}, 種別={ttl}")
                        await self.notify_tsunami_forecast(detail, list_item=item)
                    elif is_hypo_update:
                        # 【2026-09-01 移設】notify_hypocenter_update は
                        # cogs/other.py（OtherInfoCog）へ移設した。
                        # 内容としては地震情報の一種で津波固有の処理を
                        # 含まないため、津波専用のTsunamiCogよりも
                        # OtherInfoCogに置く方が実態に合っている
                        # （詳細はOtherInfoCog側のコメント参照）。
                        # フェッチ自体（このポーリングループ）は
                        # tsunami/data/list.json 由来のままここに残し、
                        # 通知処理のみクロスCog呼び出しで委譲する。
                        logger.info(f"震源要素更新取得: ID={event_id}, 時刻={report_time}")
                        other_cog = self.bot.get_cog("OtherInfoCog")
                        if other_cog:
                            await other_cog.notify_hypocenter_update(detail, list_item=item)
                        else:
                            logger.error("OtherInfoCog が見つからないため震源要素更新を通知できません")
                    elif is_nankai:
                        # 【2026-09-01 移設】notify_nankai_trough も同様に
                        # cogs/other.py（OtherInfoCog）へ移設した。
                        logger.info(f"南海トラフ地震関連情報取得: ID={event_id}, 時刻={report_time}, 種別={ttl}")
                        other_cog = self.bot.get_cog("OtherInfoCog")
                        if other_cog:
                            await other_cog.notify_nankai_trough(detail, list_item=item)
                        else:
                            logger.error("OtherInfoCog が見つからないため南海トラフ地震関連情報を通知できません")
                    elif is_obs_offshore:
                        logger.info(f"津波観測情報（沖合）取得: ID={event_id}, 時刻={report_time}")
                        await self.notify_tsunami_observation_offshore(detail, list_item=item)
                    elif is_obs_coastal:
                        logger.info(f"津波観測情報（沿岸）取得: ID={event_id}, 時刻={report_time}")
                        await self.notify_tsunami_observation_coastal(detail, list_item=item)
                    else:
                        # 「各地の満潮時刻・津波到達予想時刻に関する情報」専用ハンドラ
                        # （2026-09-28: notify_tsunami_observationからの分離。
                        # OBS_TIDE_TITLE以外がここに来ることは現状無いが、
                        # 万一の未知タイトルに備えフォールバックも残す）
                        if is_obs_tide:
                            logger.info(f"満潮時刻・津波到達予想時刻情報取得: ID={event_id}, 時刻={report_time}")
                            await self.notify_tsunami_observation_tide(detail, list_item=item)
                        else:
                            logger.info(f"津波観測情報取得: ID={event_id}, 時刻={report_time}")
                            await self.notify_tsunami_observation(detail, list_item=item)
                    self.last_tsunami_observation_id = current_key
                    self._obs_inflight_key = None
                    self._obs_retry_key, self._obs_retry_count = None, 0
                    break

                self._tsunami_observation_initialized = True

        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            # 【2026-10-26修正】回線の一時断・DNS遅延などのネットワークエラーは、次の周期で
            # 自然に回復する想定内の事象。従来は下の汎用 except に落ちて ERROR（全文トレース）
            # となり、管理者チャンネルへの誤エラー通知も起きていた。USGS・火山と同様に
            # WARNING（トレースなし）で記録する。
            logger.warning(f"Fetch Tsunami Observation: ネットワークエラー（次回の周期で再試行します）: {type(e).__name__}: {e}")
            self._record_inflight_obs_failure()
        except Exception:
            logger.error(f"Fetch Tsunami Observation エラー:\n{traceback.format_exc()}")
            self._record_inflight_obs_failure()

    def _record_obs_failure(self, key: str) -> None:
        """津波情報の取得・通知の失敗を数える。上限に達したら、その項目を処理済みとして諦める。

        【2026-11 修正】従来は失敗しても last_tsunami_observation_id を更新しないため、恒久的な
        失敗（詳細 JSON が 404、通知処理の例外など）だと60秒ごとに同じ項目を再試行し続け、
        通知処理が途中まで進んでいた場合は重複通知にもなり得た。再試行は
        TSUNAMI_OBS_MAX_ATTEMPTS 回までにする。
        """
        self._obs_inflight_key = None
        count = self._obs_retry_count + 1 if self._obs_retry_key == key else 1
        if count >= TSUNAMI_OBS_MAX_ATTEMPTS:
            logger.warning(f"津波情報: {count}回連続で失敗したため再試行を打ち切ります（key={key}）")
            self.last_tsunami_observation_id = key
            self._obs_retry_key, self._obs_retry_count = None, 0
        else:
            self._obs_retry_key, self._obs_retry_count = key, count

    def _record_inflight_obs_failure(self) -> None:
        """処理中だった項目があれば、その失敗を数える（例外処理から呼ぶ）。"""
        if self._obs_inflight_key is not None:
            self._record_obs_failure(self._obs_inflight_key)


    @fetch_tsunami_observation.before_loop
    async def before_fetch_tsunami_observation(self):
        """セッション初期化完了まで待機"""
        await self.bot.wait_until_ready()


    async def _init_last_tsunami_id(self):
        """
        Bot起動直後、/v2/history を一度だけ参照して last_tsunami_id を
        初期化する。WebSocket移行前はポーリングループの初回実行時に
        これを行っていたが、ポーリング自体を廃止したため on_ready から
        明示的に1回だけ呼び出す。

        失敗しても致命的ではない（次にWebSocket経由で新しい津波情報が
        来た時点で last_tsunami_id が更新されるだけ）ため、例外はログのみ
        で握りつぶす。
        """
        try:
            async with self.session.get(
                "https://api.p2pquake.net/v2/history?codes=552&limit=1",
            ) as resp:
                if resp.status == 200:
                    data_list = await resp.json()
                    if data_list:
                        self.last_tsunami_id = data_list[0].get("id")
                        logger.info(
                            f"_init_last_tsunami_id: 起動時の既存最新情報を記録"
                            f"（通知はしない） id={self.last_tsunami_id}"
                        )
        except Exception as e:
            logger.warning(f"_init_last_tsunami_id: 初期化に失敗しました（続行します）: {e}")

    async def handle_p2p_tsunami(self, data: dict) -> None:
        """
        core.p2p_ws_hub.P2PWebSocketHub から code=552（津波予報・警報・
        注意報）のメッセージを受け取るハンドラ。

        【移行前との違い】
        以前は /v2/history?codes=552 を10秒間隔でポーリングしていた
        （fetch_tsunami）。WebSocket移行により、接続・code フィルタリング・
        重複排除（id ベース）は core.p2p_ws_hub.P2PWebSocketHub が
        一元的に行うようになったため、このメソッドは「552のデータを
        受け取った後の通知処理」のみを担当する。

        なお、JMA tsunami API 由来の津波観測情報（VTSE41/51/52等、
        fetch_tsunami_observation が処理するもの）はこのハンドラの対象外。
        """
        try:
            # 【2026-08-02 修正】P2P地震情報WebSocket APIはメッセージに
            # よって "id" ではなく "_id" を使うことがある（quake.py側の
            # handle_p2p_quakeと同じ理由）。両対応する。
            data_id = data.get("id") or data.get("_id")

            if data_id is None:
                logger.warning(
                    f"handle_p2p_tsunami: 受信データに id が含まれていません。"
                    f"原因調査用の生データ: {data!r}"
                )

            if self.last_tsunami_id is None:
                if data_id is not None:
                    self.last_tsunami_id = data_id
                    logger.info(f"handle_p2p_tsunami: 起動時の既存最新情報を記録（通知はしない） id={data_id}")
                else:
                    # 起動直後の最初のメッセージがidなしだった場合、
                    # last_tsunami_idをNoneのままにしておく。次に来る
                    # 有効なid付きメッセージから通常運用を開始する。
                    logger.warning(
                        "handle_p2p_tsunami: 起動時最初の受信メッセージにidが"
                        "ありません。次の有効なメッセージまで初期化を待機します"
                    )
                return

            if data_id is not None and data_id == self.last_tsunami_id:
                # ハブ側で既にid単位の重複排除は行われているはずだが、
                # 念のためこの階層でも同一IDの連続処理を防ぐ。
                # data_id が None の場合はこの等値比較で誤ってスキップ
                # されないよう明示的に除外する（None == None による
                # 「idが無い通知が繰り返し来た場合に2件目以降が
                # 誤って握りつぶされる」事故を防ぐ）。
                return

            if data_id is not None:
                self.last_tsunami_id = data_id
            self._last_recv["tsunami"] = datetime.now()
            self._recv_count["tsunami"] += 1
            logger.info(f"P2P津波情報取得: id={data_id}")
            await self.notify_tsunami(data)

        except Exception:
            logger.error(f"handle_p2p_tsunami エラー:\n{traceback.format_exc()}")


    # ===============================
    # 津波予想高さ文字列フォーマット
    # ===============================
    @staticmethod
    def _format_tsunami_height_value(raw: str) -> str:
        """
        JMA tsunami JSON の MaxHeight.TsunamiHeight（文字列）を表示用に整形する。

        実装本体は core.constants.format_tsunami_height_value に切り出した
        （2026-08 リファクタリング。cogs/tsunami.py の肥大化対策）。
        呼び出し方法・戻り値の仕様は変更していない。
        """
        return format_tsunami_height_value(raw)

    def _decide_alert(self, state: AlertState, is_test: bool) -> tuple[bool, bool]:
        """
        警報・注意報・予報の通知について、(読み上げるか, EWS信号音を鳴らしてよいか) を返す。

        情報源をまたいだ二重読み上げ・二重EWSの防止と、続報での不要な再読み上げの抑止
        （最上位区分が同じで、注意報以上の予報区の追加も無い続報は読まない）を AlertGate で行う。
        テスト通知は本番の状態を汚染しないよう、判定を経ずに (True, True) を返す
        （EWS は呼び出し側が警報区分でも絞る）。
        """
        if is_test:
            return True, True
        decision = self._alert_gate.decide(state, time.time())
        if not decision.speak:
            logger.info(
                f"津波: 読み上げ・EWSをスキップします（前回から変化なし、または別の情報源で通知済み）"
                f" source={state.source} change={decision.change.kind}"
            )
        return decision.speak, decision.ews

    async def _play_ews_signal(self, grade: str) -> None:
        """
        core.ews_signal.generate_ews_pcm でメモリ上にPCMを生成し、
        外部ファイルへ一切出力せずそのまま再生する
        （cogs/quake.py._play_ews_signal と同じ実装）。
        """
        try:
            pcm_bytes = generate_ews_pcm(
                region_key=EWS_REGION,
                blocks=EWS_BLOCKS,
                pre_tone_sec=EWS_PRETONE_SEC,
                post_tone_sec=EWS_POSTTONE_SEC,
            )
            logger.info(f"EWS信号音を再生します（津波警報区分={grade}, region={EWS_REGION}）")
            await self.play_ews_pcm(pcm_bytes, label=f"ews_tsunami_{grade}")
        except Exception:
            logger.error(f"EWS信号音の生成・再生でエラー:\n{traceback.format_exc()}")

    async def notify_tsunami(self, data, is_test=False):
        if not rs.get("TSUNAMI_ENABLE") and not is_test:
            return
        channel = self.tsunami_channel or self.channel
        if not channel:
            return

        # 通知の遅延の計測（処理の開始を基準にする。テスト通知は記録しない）
        timer = NotifyTimer("tsunami", enabled=not is_test,
                            published_text=(data.get("issue") or {}).get("time"))

        try:
            cancelled = data.get("cancelled", False)
            areas = data.get("areas", [])
            time_str = format_jma_time(data.get("issue", {}).get("time", "不明"))
            source = data.get("issue", {}).get("source", "P2P地震情報")

            # cancelled=True のときも読み上げブロックから安全に参照できるよう、
            # cancelled 分岐の外（try直下）で初期化しておく
            # 【2026-08-31 修正】値の型を list[str]（area_nameのみ）から
            # list[dict]（name/immediate/firstHeight情報を含む）に変更。
            # 公式仕様（P2P地震情報 津波予報API）のfirstHeight/immediate
            # フィールドを反映するため（詳細は下記のループ内コメント参照）。
            grade_height_map: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
            max_grade = "Unknown"

            title = "津波情報"
            if cancelled:
                title = "津波警報解除"
            if is_test:
                title = "【テスト】 " + title

            description = f"**発表機関： {source}**\n**発表時刻： {time_str}**\n\n"

            if cancelled:
                description += "すべての津波予報が解除されました。"
            else:
                # 【2026-08-31 修正】以前は area_name の文字列のみを保持する
                # {grade: {height_desc: [area_name, ...]}} という2段階
                # グループ化だったため、公式仕様（ユーザー提供のP2P地震情報
                # 津波予報API仕様書）にある firstHeight（到達予想時刻・
                # 状況）・immediate（ただちに来襲）が実装から欠落していた。
                # 元のbot.py（分割前）にはこれらの情報を反映する処理が
                # 存在しており、cogs/tsunami.py への分割時に取りこぼされた
                # リグレッションだったことが判明したため、area_name だけ
                # でなく immediate/firstHeight も保持するよう修正する。
                # {grade: {height_desc: [{"name":..., "immediate":...,
                #                          "first_cond":..., "first_time":...}, ...]}}
                for area in areas:
                    name  = area.get("name", "不明")
                    grade = area.get("grade", "Unknown")
                    max_h = area.get("maxHeight", {}).get("description", "")
                    immediate = bool(area.get("immediate", False))
                    first_height = area.get("firstHeight") or {}
                    first_cond = first_height.get("condition", "")
                    first_time = first_height.get("arrivalTime", "")
                    grade_height_map[grade][max_h].append({
                        "name": name,
                        "immediate": immediate,
                        "first_cond": first_cond,
                        "first_time": first_time,
                    })
                    if grade in ("MajorWarning", "Warning"):
                        max_grade = grade

                # 警報レベル別の注意喚起文
                alert_msg = ""
                if max_grade == "MajorWarning":
                    alert_msg = "\n【大至急】今すぐ高台に避難してください。\n"
                elif max_grade == "Warning":
                    alert_msg = "\n今すぐ海岸・河川から離れて避難してください。\n"
                elif "Watch" in grade_height_map:
                    alert_msg = "\n海岸・河川に近づかないでください。\n"

                if alert_msg:
                    description += alert_msg

                for grade in sorted(
                    grade_height_map.keys(),
                    key=lambda g: GRADE_ORDER.index(g) if g in GRADE_ORDER else 99
                ):
                    label = TSUNAMI_MAP.get(grade, grade)
                    description += f"**■ {label}**\n"
                    height_dict = grade_height_map[grade]
                    for height_desc in sorted(
                        height_dict.keys(), key=_tsunami_height_key, reverse=True
                    ):
                        area_entries = height_dict[height_desc]
                        if height_desc:
                            description += f"予想高さ {height_desc}\n"
                        for entry in area_entries:
                            line = f"　{entry['name']}"
                            annotations = []
                            if entry["immediate"]:
                                annotations.append("ただちに来襲")
                            if entry["first_cond"]:
                                annotations.append(entry["first_cond"])
                            if entry["first_time"]:
                                annotations.append(f"到達予想: {entry['first_time']}")
                            if annotations:
                                line += "　（" + "・".join(annotations) + "）"
                            description += line + "\n"

                # ===== 追加: コメント情報（Warning Comment）=====
                warning_comment = data.get("comments", {}).get("warningComment", {}).get("text", "")
                if warning_comment:
                    description += f"\n**注意:** {warning_comment}\n"

            # ===== 追加: 原因地震情報の強化 =====
            eq = data.get("earthquake", {})
            if eq:
                eq_source = eq.get("source", "")
                if eq_source:
                    # source が既に description に含まれているかチェック
                    if "※" not in description:
                        description += f"\n\n※原因地震情報は {eq_source} からの情報です"

            # Discord API の制限（4096文字）に対応した正確な切り詰め
            description = truncate_embed_description(
                description,
                max_chars=4096,
                suffix="\n\n（地域が多いため一部省略）"
            )

            color_map = {
                "MajorWarning": TSUNAMI_COLOR_MAJOR_WARNING,
                "Warning":      TSUNAMI_COLOR_WARNING,
                "Watch":        TSUNAMI_COLOR_WATCH,
                "Unknown":      TSUNAMI_COLOR_UNKNOWN,
            }
            color = 0x00FF00 if cancelled else color_map.get(max_grade, TSUNAMI_COLOR_UNKNOWN)

            embed = discord.Embed(
                title=title,
                description=description,
                color=color,
                timestamp=datetime.now()
            )

            footer_parts = []
            if is_test:
                footer_parts.append("※これはテスト通知です。")
            if footer_parts:
                embed.set_footer(text=" | ".join(footer_parts))

            # ── GIS地図描画（試験導入、2026-09-14〜） ──
            # 津波予報区の沿岸線（ポリゴンではなく線データ）を警報種別
            # ごとの色で塗り分ける。cancelled（解除）の場合は塗るべき
            # 対象が無いため描画自体を行わない。GIS_MAP_ENABLE=false・
            # 外部データ未取得・該当区域がGeoJSON上に見つからない場合は
            # render_tsunami_map() が None を返すので、その場合は画像
            # 添付自体を単に省略する。
            gis_file = None
            if not cancelled:
                area_grades = {
                    area.get("name"): area.get("grade", "Unknown")
                    for area in areas if area.get("name")
                }
                gis_image_bytes = await asyncio.to_thread(render_tsunami_map, area_grades)
                if gis_image_bytes:
                    gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                    embed.set_image(url="attachment://gis_map.png")

            # 【2026-12-06 修正】Discord への送信は背景で先に開始し、読み上げ・EWS 信号音は送信を
            # 待たずに進める。送信結果は最後に回収し、失敗なら従来どおり例外にする（末尾の except が
            # 失敗記録とログを行う）。以前は「送信 → 音声」の直列で、送信が最終的に失敗すると
            # 読み上げと EWS 信号音が丸ごとスキップされ、再送の間も音声が待たされていた。
            send_kwargs = {"embed": embed}
            if gis_file:
                send_kwargs["file"] = gis_file
            pending_send = DeferredSend(send_with_retry(channel, _label="津波", **send_kwargs))
            timer.mark("prepare")        # 開始 → 送信の開始（主に地図の描画）

            # ── 読み上げ文言 ──
            # 以前は「{title} が発表されました」の固定文言のみで、Embed本文には
            # 含まれている対象地域名・警報種別・予想される高さが読み上げには
            # 一切反映されていなかった。ここでは grade_height_map を使って
            # 「{地域名}に{警報種別}が発表されました」の形で組み立てる。
            if cancelled:
                speak_text = _YOMI.render("TSUNAMI_P2P_CANCEL", {"情報名": title})
            elif grade_height_map:
                # 最も重要度の高い grade を一つ選び、その地域名を読み上げる
                top_grade = min(
                    grade_height_map.keys(),
                    key=lambda g: GRADE_ORDER.index(g) if g in GRADE_ORDER else 99
                )
                grade_label = TSUNAMI_MAP.get(top_grade, top_grade)
                # top_grade に属する地域名を height_desc をまたいで集約
                # 【2026-08-31 修正】grade_height_map の値が area_name の
                # 文字列から、immediate/firstHeight情報を含む辞書
                # （{"name":..., "immediate":..., ...}）に変わったため、
                # ここでも "name" キーを取り出すよう対応する。
                area_names = []
                for entries in grade_height_map[top_grade].values():
                    area_names.extend(e["name"] for e in entries)
                if len(area_names) == 1:
                    area_text = area_names[0]
                elif len(area_names) <= 3:
                    area_text = "、".join(area_names)
                else:
                    area_text = "、".join(area_names[:3]) + "等"
                speak_text = _YOMI.render("TSUNAMI_P2P_ISSUED", {
                    "情報名": title, "区分": grade_label, "地域": area_text,
                })
            else:
                speak_text = _YOMI.render("TSUNAMI_P2P_ISSUED_PLAIN", {"情報名": title})

            speak_ok, ews_ok = self._decide_alert(state_from_p2p_tsunami(data), is_test)
            if speak_ok:
                await self.speak_local(speak_text)
            # 【2026-09-06 修正】以前は grade に応じて vxse51/52/53/5c の
            # MP3（元々は震度速報等・地震情報向けに用意されたチャイム）を
            # ここで再生していたが、津波情報の発表時に地震情報用のチャイムが
            # 鳴るのは文脈として不適切かつ紛らわしい（実運用で「無関係な
            # 音声が再生される」と報告された）。津波情報発表時に鳴らす音声は
            # 「読み上げ（speak_local）」と「EWS警告音（_play_ews_signal、
            # 下記）」の2つのみとし、mp3チャイムの再生はここでは行わない。

            # ── EWS（緊急警報放送）信号音 ──
            # 【2026-09-01 追加】津波警報（Warning）・大津波警報
            # （MajorWarning）が発表・更新された際にEWS信号音を鳴らす。
            # 従来はcogs/quake.pyの地震情報通知（domesticTsunami経由）
            # からのみ再生されており、津波情報そのもの（本メソッド）
            # では一切再生されていなかった不具合の修正（詳細は
            # _should_play_ews / _play_ews_signal のdocstring参照）。
            # is_test時は本番のEWS状態（_ews_last_grade_by_event）を
            # 汚染しないよう、判定を経ずに毎回鳴らす。
            if EWS_ENABLE and not cancelled and max_grade in ("Warning", "MajorWarning") and ews_ok:
                await self._play_ews_signal(max_grade)

            # ── 送信結果の回収（読み上げ・EWS のあと） ──
            send_error = await pending_send.wait()
            if send_error is not None:
                raise send_error
            timer.send_done(pending_send)
            if not is_test:
                record_delivery(True, "津波情報")
                record_notification("津波情報", title)
        except Exception as e:
            record_delivery(False, "津波情報", str(e))
            logger.error(f"notify_tsunami エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    # ===============================
    # 津波観測点の観測値ヘルパー（2026-09-28追加）
    # ===============================
    # notify_tsunami_observation（満潮時刻情報向けフォールバック）・
    # notify_tsunami_observation_coastal（VTSE51）で共通して使う、
    # Station.MaxHeight から表示用の値を取り出す処理を1箇所にまとめる
    # （以前はnotify_tsunami_observation内にインライン実装されていた）。
    @staticmethod
    def _extract_station_raw_height(station: dict) -> str:
        """
        観測点(Station)辞書からMaxHeightの生の値文字列を取り出す。
        Condition（定性的表現）優先、次にTsunamiHeight（数値文字列）、
        次にvalue、いずれも無ければ「欠測」を返す。
        """
        max_h = station.get("MaxHeight", {}) or {}
        condition = max_h.get("Condition", "")
        if condition:
            return condition
        tsunami_height = max_h.get("TsunamiHeight", "")
        if tsunami_height:
            return str(tsunami_height)
        value = max_h.get("value")
        if value is not None:
            return str(value)
        return "欠測"

    @staticmethod
    def _obs_sort_key(raw_height: str) -> tuple:
        """
        観測点を「高さが高い順」に並べるためのソートキー（2026-09-28追加）。
        タローさんの理想例（久慈港0.8m→宮古0.4m→大船渡/釜石「観測中」の順）
        に合わせ、まず警報色の階級（OBS_TIER。実測値の無い「観測中」等は
        「forecast」階級として最下位グループ寄りに扱う）で降順、階級内では
        実測値（数値化できる場合）の降順、数値化できないものは階級内の
        末尾に回す（安定ソートのため、元の並び順は保たれる）。
        戻り値は昇順ソート用（小さいほど「高さが高い」＝先頭に来る）。
        """
        tier = OBS_TIER.get(obs_grade_from_height(raw_height), 0)
        try:
            value = float(raw_height)
        except (TypeError, ValueError):
            value = -1.0
        return (-tier, -value)

    @staticmethod
    def _format_observation_height_display(raw_height: str) -> str:
        """
        _extract_station_raw_height() の生値を通知文表示用に整形する。
        "微弱"/"弱"/"低い"/"欠測"/"観測中" はそのまま、"<0.2"→"0.2m未満"、
        数値のみ→"Xm"、それ以外はそのまま返す。
        """
        if raw_height in ("微弱", "弱", "低い", "欠測", "観測中"):
            return raw_height
        if raw_height.startswith("<0.2"):
            return "0.2m未満"
        if raw_height and raw_height[0].isdigit():
            return f"{raw_height}m"
        return raw_height

    def _build_observation_cause_text(self, body: dict) -> str:
        """
        Body.Earthquake（原因地震情報）から通知文の1行を組み立てる。
        notify_tsunami_observation / notify_tsunami_observation_coastal /
        notify_tsunami_observation_offshore の3箇所で共通のため切り出した
        （2026-09-28追加）。原因地震情報が無ければ空文字列を返す。
        """
        eq_list = body.get("Earthquake", [])
        if not eq_list:
            return ""
        eq = eq_list[0] if isinstance(eq_list, list) else eq_list
        origin_time = format_jma_time(eq.get("OriginTime", "不明"))
        hypo = eq.get("Hypocenter", {})
        hypo_name = hypo.get("Area", {}).get("Name", "不明")
        magnitude = eq.get("Magnitude", "不明")
        depth = hypo.get("Depth", "")
        depth_str = f"　深さ{depth}" if depth else ""
        eq_source = eq.get("Source", "")
        source_note = f" ※原因地震情報は {eq_source} からの情報です" if eq_source else ""
        return f"原因地震： {hypo_name}　M{magnitude}{depth_str}（{origin_time}発生）{source_note}"

    # ===============================
    # 津波観測に関する情報（VTSE51、沿岸の潮位観測点）
    # ===============================
    async def notify_tsunami_observation_coastal(self, detail: dict, list_item: dict | None = None,
                                                    is_test: bool = False) -> None:
        """
        「津波観測に関する情報」（VTSE51）専用の通知（2026-09-28追加）。
        従来はnotify_tsunami_observationが「沖合の津波観測に関する情報」
        （VTSE52）等とまとめて処理していたが、以下の理由で分離した:
          - タイトルを一律「津波情報」等に一本化せず、{Head.Title}
            （＝この情報種別の場合は常に「津波観測に関する情報」）を
            そのまま使ってほしいという要望
          - 観測点を「警報区分（■津波警報／■津波注意報 等）→地域→
            観測点」の3段階でグルーピングして表示してほしいという要望
            （警報区分はBody.Tsunami.Forecast.Item[].Area.Codeで観測点の
            Areaと突き合わせて判定する。該当するForecast項目が無い
            場合は「観測情報」という見出しにまとめる）
          - GIS地図（render_tsunami_observation_map）に観測値の色分け
            付き観測点を描画してほしいという要望
          - 【2026-09-28追記】地域・観測点は高さが高い順（同階級内は
            実測値の降順）に並べてほしいという要望（_obs_sort_key参照）。
            地図には観測点マップの表示範囲のまま、大津波警報・津波警報・
            津波注意報・津波予報の分布も重ね描きしてほしいという要望
            （render_tsunami_map と同じ配色。表示範囲は観測点の位置の
            みで決め、警報区域の形状には合わせない）
        """
        channel = self.tsunami_channel or self.channel
        if not channel:
            return
        try:
            head = detail.get("Head", {}) or {}
            title = head.get("Title") or (list_item.get("ttl") if list_item else None) or "津波観測に関する情報"
            if is_test:
                title = "【テスト】 " + title

            source = detail.get("Control", {}).get("PublishingOffice", "気象庁")
            report_time = format_jma_time(head.get("ReportDateTime", "不明"))

            body = detail.get("Body", {}) or {}
            cause_text = self._build_observation_cause_text(body)

            description = (
                f"**発表機関:** {source}\n"
                f"**発表時刻:** {report_time}\n"
            )
            if cause_text:
                description += f"\n**{cause_text}**\n"

            tsunami = body.get("Tsunami", {}) or {}
            obs_items = tsunami.get("Observation", {}).get("Item", []) or []
            forecast_items = tsunami.get("Forecast", {}).get("Item", []) or []

            # Area.Code → 警報区分ラベル（Forecastから、観測点のグルーピングに使う）
            area_grade_label: dict[str, str] = {}
            for fcast in forecast_items:
                area = fcast.get("Area", {}) or {}
                code = area.get("Code")
                kind_name = fcast.get("Category", {}).get("Kind", {}).get("Name", "")
                if code and kind_name:
                    area_grade_label[code] = kind_name

            # 地図の警報分布オーバーレイ用（Area.Name → grade key）。
            # 見出しラベル（area_grade_label、上のCategory.Kind.Nameそのもの）
            # とは別に、core.tsunami_speech側の正規化済みgrade keyが必要な
            # ため state_from_jma_forecast を再利用する（tideハンドラと同じ）。
            area_grades = state_from_jma_forecast(detail).areas

            GRADE_LABEL_ORDER = ["大津波警報", "津波警報", "津波注意報", "津波予報"]

            def _grade_sort_key(label: str) -> int:
                return GRADE_LABEL_ORDER.index(label) if label in GRADE_LABEL_ORDER else len(GRADE_LABEL_ORDER)

            # grade_label → [(area_name, [表示行, ...], area_key), ...]
            grouped: "defaultdict[str, list[tuple[str, list[str], tuple]]]" = defaultdict(list)
            map_points: list[dict] = []

            # 「↑」判定（前報との比較）用。同一通知内の全観測点で同じ
            # 時刻・イベントIDを使う（2026-09-29追加）
            event_id = head.get("EventID", "")
            obs_now = datetime.now().timestamp()

            for item in obs_items:
                area = item.get("Area", {}) or {}
                area_name = area.get("Name") or "不明"
                grade_label = area_grade_label.get(area.get("Code"), "観測情報")

                # 観測点は高さが高い順に並べる（2026-09-28修正。安定ソート
                # のため、同じ高さ（実測値なし同士等）は元の並び順を維持）
                stations = sorted(
                    item.get("Station", []) or [],
                    key=lambda st: self._obs_sort_key(self._extract_station_raw_height(st)),
                )

                lines: list[str] = []
                for st in stations:
                    st_name = st.get("Name", "不明")
                    raw_height = self._extract_station_raw_height(st)
                    height_display = self._format_observation_height_display(raw_height)

                    max_h = st.get("MaxHeight", {}) or {}
                    first_h = st.get("FirstHeight", {}) or {}
                    # 【2026-09-29修正】以前はMaxHeight.Condition=="観測中"
                    # であれば無条件に上向き矢印を付けていたが、「観測中」は
                    # 「ピーク未確定」を示すのみで実際に上昇中かは分からない
                    # ため、前報の同じ観測点の値と比較し、実際に上昇して
                    # いた場合のみ付けるよう修正（StationHeightTracker）。
                    # 前報データが無い（今回はじめて見る観測点）場合は
                    # 上昇と判定しない。
                    tracker_key = f"{event_id}:{st.get('Code') or st_name}"
                    if self._obs_height_tracker.check_and_update(tracker_key, raw_height, obs_now):
                        height_display += "↑"

                    is_new = (first_h.get("Revise") == "追加") or (max_h.get("Revise") == "追加")
                    name_display = f"{st_name}（追加）" if is_new else st_name

                    lines.append(f"　　{name_display}　　高さ：{height_display}")

                    latlon = st.get("latlon") or {}
                    lat, lon = latlon.get("lat"), latlon.get("lon")
                    if lat is not None and lon is not None:
                        map_points.append({"lat": lat, "lon": lon, "height": raw_height})

                # 地域も、その地域内で最も高い観測点を基準に高い順へ並べる
                area_key = self._obs_sort_key(self._extract_station_raw_height(stations[0])) if stations \
                    else self._obs_sort_key("")
                grouped[grade_label].append((area_name, lines, area_key))

            if grouped:
                for grade_label in sorted(grouped.keys(), key=_grade_sort_key):
                    description += f"\n**■ {grade_label}**\n"
                    for area_name, lines, _area_key in sorted(grouped[grade_label], key=lambda t: t[2]):
                        description += f"　{area_name}\n"
                        description += "\n".join(lines) + "\n"
            else:
                description += "\n観測情報はありません。\n"

            # コメント情報（Body.Comments。以前はBody.Tsunami.Comment
            # という誤ったキーを参照しており常に空になっていたバグを
            # 2026-09-28に修正。cogs/other.py・notify_tsunami_forecastと
            # 同じ Body.Comments が正しいキー）
            comments = body.get("Comments", {}) or {}
            free_form = comments.get("FreeFormComment", "")
            if free_form:
                description += f"\n{free_form}\n"
            warning_comment = comments.get("WarningComment", {}).get("Text", "")
            if warning_comment:
                description += f"\n**注意:** {warning_comment}\n"

            description = truncate_embed_description(
                description, max_chars=4096, suffix="\n\n（地域が多いため一部省略）"
            )

            embed = discord.Embed(title=title, description=description, color=0x00BFFF, timestamp=datetime.now())
            if is_test:
                embed.set_footer(text="※これはテスト通知です。")

            gis_file = None
            gis_image_bytes = await asyncio.to_thread(render_tsunami_observation_map, map_points, area_grades=area_grades)
            if gis_image_bytes:
                gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                embed.set_image(url="attachment://gis_map.png")

            if gis_file:
                await send_with_retry(channel, _label="津波", embed=embed, file=gis_file)
            else:
                await send_with_retry(channel, _label="津波", embed=embed)

            if not is_test:
                record_delivery(True, "津波観測情報（沿岸）")
                record_notification("津波観測情報（沿岸）", title)
            logger.info(f"津波観測情報（沿岸）を通知しました: {title}")

            # ── 読み上げ ──
            # is_test時は本番の重複防止状態を汚染しないよう、判定を経ずに毎回読み上げる。
            speech = build_coastal_observation_speech(detail, yomi=_YOMI)
            if speech:
                text, priority, tier = speech
                gate_key = str(event_id or title)
                if is_test or self._coastal_speech_gate.decide(
                    gate_key, tier, datetime.now().timestamp()
                ):
                    await self.speak_local(text, priority)

        except Exception as e:
            record_delivery(False, "津波観測情報（沿岸）", str(e))
            logger.error(f"notify_tsunami_observation_coastal エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    # ===============================
    # 沖合の津波観測に関する情報（VTSE52、沖合の水圧計・GPS波浪計）
    # ===============================
    async def notify_tsunami_observation_offshore(self, detail: dict, list_item: dict | None = None,
                                                     is_test: bool = False) -> None:
        """
        「沖合の津波観測に関する情報」（VTSE52）専用の通知（2026-09-28追加）。
        この情報種別は気象庁データ上Observation.Item[].Area.Name/Codeが
        常にnullのため（実データで確認済み）、VTSE51のような地域別の
        グルーピングは行わず観測点をそのまま一覧表示する。初動
        （押し/引き）は通知文にも文字で示しつつ、GIS地図
        （render_tsunami_offshore_map）ではドーナツ（押し）／塗り円
        （引き）として視覚的にも表現する。

        【2026-09-28追記】地図に大津波警報・津波警報・津波注意報・津波予報
        の分布を重ね描きする機能（render_tsunami_offshore_mapのarea_grades
        引数）をVTSE51側と共通で追加したが、VTSE52自体のBody.Tsunami.
        Estimationには警報区分に相当するCategory情報が含まれない（実データ
        で確認済み）ため、本ハンドラでは現状area_gradesを渡していない
        （呼び出し側にその時点の警報状態が無い）。将来、Bot側で警報状態を
        保持するようになれば（ステップ③のAlertGate等）そこから渡せる。
        """
        channel = self.tsunami_channel or self.channel
        if not channel:
            return
        try:
            head = detail.get("Head", {}) or {}
            title = head.get("Title") or (list_item.get("ttl") if list_item else None) or "沖合の津波観測に関する情報"
            if is_test:
                title = "【テスト】 " + title

            source = detail.get("Control", {}).get("PublishingOffice", "気象庁")
            report_time = format_jma_time(head.get("ReportDateTime", "不明"))

            body = detail.get("Body", {}) or {}
            cause_text = self._build_observation_cause_text(body)

            description = (
                f"**発表機関:** {source}\n"
                f"**発表時刻:** {report_time}\n"
            )
            if cause_text:
                description += f"\n**{cause_text}**\n"

            tsunami = body.get("Tsunami", {}) or {}
            obs_items = tsunami.get("Observation", {}).get("Item", []) or []

            station_lines: list[str] = []
            map_points: list[dict] = []
            for item in obs_items:
                for st in item.get("Station", []) or []:
                    st_name = st.get("Name", "不明")
                    first_h = st.get("FirstHeight", {}) or {}
                    max_h = st.get("MaxHeight", {}) or {}

                    initial = first_h.get("Initial", "")
                    if initial == "押し":
                        kind_label, is_push = "押し", True
                    elif initial == "引き":
                        kind_label, is_push = "引き", False
                    else:
                        kind_label, is_push = "不明", None

                    raw_height = self._extract_station_raw_height(st)
                    status_display = self._format_observation_height_display(raw_height)

                    is_new = (first_h.get("Revise") == "追加") or (max_h.get("Revise") == "追加")
                    name_display = f"{st_name}（追加）" if is_new else st_name

                    station_lines.append(
                        f"■{name_display}\n"
                        f"　種類：{kind_label}\n"
                        f"　状態：{status_display}"
                    )

                    latlon = st.get("latlon") or {}
                    lat, lon = latlon.get("lat"), latlon.get("lon")
                    if lat is not None and lon is not None:
                        map_points.append({"lat": lat, "lon": lon, "is_push": is_push, "is_new": is_new})

            if station_lines:
                description += "\n" + "\n".join(station_lines) + "\n"
            else:
                description += "\n観測情報はありません。\n"

            # コメント情報（Body.Comments。VTSE51側と同じ2026-09-28修正）
            comments = body.get("Comments", {}) or {}
            free_form = comments.get("FreeFormComment", "")
            if free_form:
                description += f"\n{free_form}\n"
            # 【タローさんの理想例に合わせ、この情報種別ではWarningComment
            # を「**注意:**」の太字ラベル無しでそのまま表示する
            # （VTSE51側は従来通り太字ラベル付き）】
            warning_comment = comments.get("WarningComment", {}).get("Text", "")
            if warning_comment:
                description += f"\n{warning_comment}\n"

            description = truncate_embed_description(
                description, max_chars=4096, suffix="\n\n（観測点が多いため一部省略）"
            )

            embed = discord.Embed(title=title, description=description, color=0x00BFFF, timestamp=datetime.now())
            if is_test:
                embed.set_footer(text="※これはテスト通知です。")

            gis_file = None
            gis_image_bytes = await asyncio.to_thread(render_tsunami_offshore_map, map_points)
            if gis_image_bytes:
                gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                embed.set_image(url="attachment://gis_map.png")

            if gis_file:
                await send_with_retry(channel, _label="津波", embed=embed, file=gis_file)
            else:
                await send_with_retry(channel, _label="津波", embed=embed)

            if not is_test:
                record_delivery(True, "津波観測情報（沖合）")
                record_notification("津波観測情報（沖合）", title)
            logger.info(f"津波観測情報（沖合）を通知しました: {title}")

            # ── 読み上げ ──
            # 【2026-10-01追加】is_test時は本番の重複防止状態を汚染しないよう、
            # 判定を経ずに毎回読み上げる。
            speech = build_offshore_observation_speech(detail, yomi=_YOMI)
            if speech:
                text, priority = speech
                gate_key = str(head.get("EventID") or title)
                now = datetime.now().timestamp()
                if is_test or self._offshore_speech_gate.decide(
                    gate_key, offshore_station_keys(detail), now
                ):
                    await self.speak_local(text, priority)

        except Exception as e:
            record_delivery(False, "津波観測情報（沖合）", str(e))
            logger.error(f"notify_tsunami_observation_offshore エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    # ===============================
    # 各地の満潮時刻・津波到達予想時刻に関する情報（VTSE51の一種）
    # ===============================
    async def notify_tsunami_observation_tide(self, detail: dict, list_item: dict | None = None,
                                                is_test: bool = False) -> None:
        """
        「各地の満潮時刻・津波到達予想時刻に関する情報」専用の通知（2026-09-28追加）。
        従来はnotify_tsunami_observation（汎用フォールバック）が処理しており、
        到達予想時刻・満潮時刻が一切表示されない（Forecast.Item配下の
        Station.HighTideDateTime / FirstHeight.ArrivalTimeを読んでいなかった）
        うえ、大津波警報の区域を見つけた時点でbreakしGIS地図用のarea_gradesが
        不完全になる不具合があったため分離した。

        Body.Tsunami.Forecast.Item[] を core.tsunami_speech.state_from_jma_forecast
        でAlertStateに変換し、警報区分（■津波警報 等）→地域→観測点の3段階で
        表示する。警報・注意報の区域にはStation（観測点名・到達予想・満潮時刻）が
        付くが、津波予報（若干の海面変動）の区域には付かないため、区域名の一覧
        のみを表示する。地図は既存のrender_tsunami_map（津波予報区の色分け）を
        state.areasそのままで再利用する（新規の描画関数は不要）。
        """
        channel = self.tsunami_channel or self.channel
        if not channel:
            return
        try:
            head = detail.get("Head", {}) or {}
            title = head.get("Title") or (list_item.get("ttl") if list_item else None) \
                or "各地の満潮時刻・津波到達予想時刻に関する情報"
            if is_test:
                title = "【テスト】 " + title

            source = detail.get("Control", {}).get("PublishingOffice", "気象庁")
            report_dt_raw = head.get("ReportDateTime", "")
            report_date = report_dt_raw[:10]
            report_time = format_jma_time(report_dt_raw)

            body = detail.get("Body", {}) or {}
            cause_text = self._build_observation_cause_text(body)

            description = (
                f"**発表機関:** {source}\n"
                f"**発表時刻:** {report_time}\n"
            )
            if cause_text:
                description += f"\n**{cause_text}**\n"

            state = state_from_jma_forecast(detail)
            items = ((body.get("Tsunami", {}) or {}).get("Forecast", {}) or {}).get("Item", []) or []
            item_by_area = {(it.get("Area", {}) or {}).get("Name"): it for it in items}

            # grade → 見出しラベル（Category.Kind.Name。GRADE_LABELは表記ゆれ吸収用の
            # フォールバックとしてのみ使う。実データは同一grade内で表記が揃っている前提）
            grouped: "defaultdict[str, list[str]]" = defaultdict(list)
            label_for_grade: dict[str, str] = {}
            for name, grade in state.areas.items():
                grouped[grade].append(name)
                kind_name = (item_by_area.get(name, {}).get("Category", {})
                             .get("Kind", {}).get("Name"))
                label_for_grade.setdefault(grade, kind_name or GRADE_LABEL.get(grade, grade))

            def _grade_sort_key(g: str) -> int:
                return TIDE_GRADE_ORDER.index(g) if g in TIDE_GRADE_ORDER else len(TIDE_GRADE_ORDER)

            def _area_sort_key(name: str) -> tuple:
                return (state.arrival.get(name) or "~", name)

            if grouped:
                for grade in sorted(grouped.keys(), key=_grade_sort_key):
                    description += f"\n**■ {label_for_grade[grade]}**\n"
                    area_names = sorted(grouped[grade], key=_area_sort_key)

                    # 【2026-09-28修正】以前は津波予報（若干の海面変動）の
                    # 区域だけ「、」区切りの1行にまとめていたが、他の区分
                    # と同様に区域ごとに改行してほしいという要望のため統一
                    # した。津波予報の区域はStationを持たないため、下記の
                    # ループは自然と地域名の行だけになる（観測点の内側
                    # ループが0回で済む）。
                    for area_name in area_names:
                        item = item_by_area.get(area_name, {})
                        height = format_tsunami_height_value(
                            (item.get("MaxHeight", {}) or {}).get("TsunamiHeight", "")
                        )
                        first_h = item.get("FirstHeight", {}) or {}
                        line = f"　{area_name}"
                        if height:
                            line += f"　予想高さ：{height}"
                        if "ただちに" in (first_h.get("Condition") or ""):
                            line += "　ただちに津波来襲と予測"
                        elif first_h.get("ArrivalTime"):
                            line += f"　到達予想：{self._short_time(first_h['ArrivalTime'], report_date)}"
                        description += line + "\n"

                        stations = sorted(
                            item.get("Station", []) or [],
                            key=lambda st: (st.get("FirstHeight", {}).get("ArrivalTime") or "~",
                                             st.get("Name", ""))
                        )
                        for st in stations:
                            st_name = st.get("Name", "不明")
                            arr = self._short_time(
                                (st.get("FirstHeight", {}) or {}).get("ArrivalTime", ""), report_date
                            )
                            tide = self._short_time(st.get("HighTideDateTime", ""), report_date)
                            parts = []
                            if arr:
                                parts.append(f"到達 {arr}")
                            if tide:
                                parts.append(f"満潮 {tide}")
                            if parts:
                                description += f"　　{st_name}　　{'　'.join(parts)}\n"
                            else:
                                description += f"　　{st_name}\n"
            else:
                description += "\n対象区域はありません。\n"

            comments = body.get("Comments", {}) or {}
            free_form = comments.get("FreeFormComment", "")
            if free_form:
                description += f"\n{free_form}\n"
            warning_comment = comments.get("WarningComment", {}).get("Text", "")
            if warning_comment:
                description += f"\n**注意:** {warning_comment}\n"

            description = truncate_embed_description(
                description, max_chars=4096, suffix="\n\n（区域が多いため一部省略）"
            )

            embed = discord.Embed(title=title, description=description, color=0x00BFFF, timestamp=datetime.now())
            if is_test:
                embed.set_footer(text="※これはテスト通知です。")

            # ── GIS地図描画（津波予報区の色分け。既存のrender_tsunami_mapを再利用）──
            gis_file = None
            if state.areas:
                gis_image_bytes = await asyncio.to_thread(render_tsunami_map, state.areas)
                if gis_image_bytes:
                    gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                    embed.set_image(url="attachment://gis_map.png")

            if gis_file:
                await send_with_retry(channel, _label="津波", embed=embed, file=gis_file)
            else:
                await send_with_retry(channel, _label="津波", embed=embed)

            if not is_test:
                record_delivery(True, "満潮時刻・津波到達予想時刻情報")
                record_notification("満潮時刻・津波到達予想時刻情報", title)
            logger.info(f"満潮時刻・津波到達予想時刻情報を通知しました: {title}")

            # ── 読み上げ ──
            # 【2026-09-28追加】最も早い到達予想の予報区・時刻が変化し、かつ
            # 前回読み上げから一定時間（既定120秒）経過した場合のみ読み上げる
            # （core.tsunami_speech.EventGate mode="change"）。is_test時は
            # 本番の重複防止状態を汚染しないよう、判定を経ずに毎回読み上げる。
            speech = build_tide_time_speech(detail, yomi=_YOMI)
            if speech:
                text, priority, gate_value = speech
                now = datetime.now().timestamp()
                # 【2026-10-01修正】ゲートのキーを固定文字列"tide"からEventIDに変更。
                # 固定キーだと別の津波イベントでも直前のクールダウン・前回値を共有
                # してしまい、EventGateの「イベントID単位」の仕様と食い違っていた。
                gate_key = str((detail.get("Head", {}) or {}).get("EventID") or "tide")
                if is_test or self._tide_speech_gate.decide(gate_key, gate_value, now):
                    await self.speak_local(text, priority)

        except Exception as e:
            record_delivery(False, "満潮時刻・津波到達予想時刻情報", str(e))
            logger.error(f"notify_tsunami_observation_tide エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    @staticmethod
    def _short_time(iso: str, report_date: str) -> str:
        """
        ISO8601時刻文字列（例: "2026-04-20T17:30:00+09:00"）を "17:30" 形式に
        整形する。report_date（"YYYY-MM-DD"、発表日）と日付が異なる場合は
        "M/D 17:30" のように日付を前置する。解釈できない場合は空文字列。
        """
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", iso or "")
        if not m:
            return ""
        y, mo, d, hh, mm = m.groups()
        prefix = f"{int(mo)}/{int(d)} " if f"{y}-{mo}-{d}" != report_date else ""
        return f"{prefix}{hh}:{mm}"

    # ===============================
    # 津波到達時刻情報通知（汎用フォールバック。専用ハンドラ未対応の
    # 観測系情報向け。2026-09-28: VTSE51/52は専用ハンドラへ、「各地の
    # 満潮時刻・津波到達予想時刻に関する情報」もnotify_tsunami_observation_tide
    # へそれぞれ分離済みのため、実際にこの関数へ到達するケースは現状無い。
    # 未知のタイトルに備えたフォールバックとして残す）
    # ===============================
    async def notify_tsunami_observation(self, detail, list_item=None, is_test=False):
        channel = self.tsunami_channel or self.channel
        if not channel:
            return
        try:
            ttl = list_item.get("ttl", "津波情報") if list_item else "津波情報"
            title = f"{ttl}"
            if is_test:
                title = "【テスト】 " + title

            report_time = "不明"
            head = detail.get("Head", {})
            body = detail.get("Body", {})
            
            # 発表機関と発表時刻
            source = detail.get("Control", {}).get("PublishingOffice", "気象庁")
            report_time = format_jma_time(head.get("ReportDateTime", "不明"))
            
            # 原因地震情報
            cause_text = ""
            eq_list = body.get("Earthquake", [])
            if eq_list and len(eq_list) > 0:
                eq = eq_list[0] if isinstance(eq_list, list) else eq_list
                origin_time = format_jma_time(eq.get("OriginTime", "不明"))
                hypo = eq.get("Hypocenter", {})
                hypo_name = hypo.get("Area", {}).get("Name", "不明")
                magnitude = eq.get("Magnitude", "不明")
                depth = hypo.get("Depth", "")
                depth_str = f"　深さ{depth}" if depth else ""
                
                # ===== 追加: Earthquake.Source を含める =====
                eq_source = eq.get("Source", "")
                source_note = ""
                if eq_source:
                    source_note = f" ※原因地震情報は {eq_source} からの情報です"
                
                # 【2026-09-02 修正】以前は末尾に "\n\n" を含んだ文字列を
                # そのまま "**{cause_text}**" で囲んでいたため、太字終了の
                # "**" が改行を挟んだ次の行に孤立して表示される崩れが
                # あった（実際の通知文で確認）。太字で囲む対象からは
                # 改行を除外し、"\n\n" は呼び出し側で付与するよう修正する。
                cause_text = f"原因地震： {hypo_name}　M{magnitude}{depth_str}（{origin_time}発生）{source_note}"
            
            # 説明文の開始
            # 【2026-09-02 修正】embed.title と全く同じ文言を description の
            # 1行目にも太字で重複表示していたため削除した
            # （Discord上でタイトルと本文の両方に同じ文言が出てしまっていた）。
            description = (
                f"**発表機関:** {source}\n"
                f"**発表時刻:** {report_time}\n"
            )
            
            if cause_text:
                description += f"\n**{cause_text}**\n"
            
            # 津波観測情報
            tsunami = body.get("Tsunami", {})
            obs = tsunami.get("Observation", {})
            items = obs.get("Item", [])
            
            if items:
                # 注意喚起文
                description += "\n**避難を続けて！**\n"
                
                # 各地域の観測点情報
                for item in items:
                    area = item.get("Area", {})
                    area_name = area.get("Name", "不明")
                    
                    description += f"**■ {area_name}**\n"
                    
                    stations = item.get("Station", [])
                    if not stations:
                        description += "　観測点なし\n"
                        continue
                    
                    for st in stations:
                        st_name = st.get("Name", "不明")
                        
                        # 高さ情報を取得
                        max_h = st.get("MaxHeight", {})
                        height_str = ""
                        
                        if isinstance(max_h, dict):
                            condition = max_h.get("Condition", "")
                            value = max_h.get("value")
                            tsunami_height = max_h.get("TsunamiHeight", "")
                            
                            if condition:
                                height_str = condition
                            elif value is not None:
                                height_str = f"{value}"
                            elif tsunami_height:
                                height_str = tsunami_height
                        
                        if not height_str:
                            height_str = "欠測"

                        if height_str in ["微弱", "弱", "低い", "欠測", "観測中"]:
                            height_display = height_str
                        elif height_str.startswith("<0.2"):
                            height_display = "0.2m未満"
                        elif height_str and height_str[0].isdigit():
                            height_display = f"{height_str}m"
                        else:
                            height_display = height_str
                        
                        # 到達情報を取得
                        first_h = st.get("FirstHeight", {})
                        arrival_text = ""
                        
                        if isinstance(first_h, dict):
                            arrival_cond = first_h.get("Condition", "")
                            if arrival_cond and height_str != "欠測":
                                arrival_text = f"　{arrival_cond}"
                        
                        # 観測地点の表示
                        description += f"　　{st_name}　　{height_display}{arrival_text}\n"
                
                description += "\n"
            
            # コメント情報
            # 【2026-09-28修正】従来 tsunami.get("Comment", {})
            # （Body.Tsunami.Comment、単数形）を参照していたが、実際の
            # 気象庁JSONではComments（複数形）はBody直下
            # （Body.Comments）にあり、Body.Tsunami配下には存在しない
            # ため常に空辞書になっていた（notify_tsunami_forecast・
            # cogs/other.pyの実装との突き合わせで判明）。
            comment = body.get("Comments", {})
            free_form = comment.get("FreeFormComment", "")
            if free_form:
                description += f"{free_form}\n"
            
            # ===== 追加: Warning Comment =====
            warning_comment = comment.get("WarningComment", {}).get("Text", "")
            if warning_comment:
                description += f"\n**注意:** {warning_comment}\n"
            
            # 予報情報（参考）
            forecast = tsunami.get("Forecast", {})
            forecast_items = forecast.get("Item", [])
            area_grades = {}
            if forecast_items:
                # 最大の警報レベルを取得
                max_grade = "Unknown"
                # ── GIS地図描画用：区域ごとの警報種別（2026-09-16追加） ──
                # notify_tsunami_forecastと同じ理由で追加。この関数は
                # Category.Kind.Name（テキスト）で判定する設計のため、
                # 文字列の部分一致で判定する（"大津波警報"は"津波警報"の
                # 文字列を含むため、必ず大津波警報を先に判定すること。
                # "津波予報"は"警報"・"注意報"のいずれの文字列も含まない
                # ため、他の3パターンとの前方一致の曖昧さは無い）。
                # 【2026-09-26追加】notify_tsunami_forecastで発見した
                # 「津波予報のみの場合に地図が描画されない」不具合と
                # 同じ原因（"津波予報"が判定対象に含まれていなかった）が
                # ここにもあったため、あわせて追加した。
                grade_text_map = [
                    ("大津波警報", "MajorWarning"),
                    ("津波警報", "Warning"),
                    ("津波注意報", "Watch"),
                    ("津波予報", "Forecast"),
                ]
                for fcast in forecast_items:
                    cat = fcast.get("Category", {})
                    kind = cat.get("Kind", {}).get("Name", "")
                    if "大津波警報" in kind:
                        max_grade = "MajorWarning"
                        break
                    elif "津波警報" in kind:
                        max_grade = "Warning"
                    elif "津波注意報" in kind and max_grade == "Unknown":
                        max_grade = "Watch"
                    elif "津波予報" in kind and max_grade == "Unknown":
                        max_grade = "Forecast"

                    area_name = fcast.get("Area", {}).get("Name")
                    if not area_name:
                        continue
                    for text, grade in grade_text_map:
                        if text in kind:
                            area_grades[area_name] = grade
                            break
                
                # 警報ステータスを追加
                if max_grade == "MajorWarning":
                    description += "\n現在、大津波警報が発表されています"
                elif max_grade == "Warning":
                    description += "\n現在、津波警報が発表されています"
                elif max_grade == "Watch":
                    description += "\n現在、津波注意報が発表されています"
                elif max_grade == "Forecast":
                    description += "\n現在、津波予報が発表されています"
            
            # Embed 作成
            color = 0x00BFFF
            embed = discord.Embed(
                title=title,
                description=description,
                color=color
            )
            
            # 【2026-10-09削除】大津波警報時にBot自身へのメンション（self.bot.user.mention）を
            # 付けていたが、Bot自身へのメンションは誰にも通知されず意図が不明だったため廃止。

            # ── GIS地図描画（試験導入、2026-09-16〜） ──
            gis_file = None
            gis_image_bytes = await asyncio.to_thread(render_tsunami_map, area_grades)
            if gis_image_bytes:
                gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                embed.set_image(url="attachment://gis_map.png")

            if gis_file:
                await send_with_retry(channel, _label="津波", embed=embed, file=gis_file)
            else:
                await send_with_retry(channel, _label="津波", embed=embed)
            if not is_test:
                record_delivery(True, "津波観測情報")
                record_notification("津波観測情報", title)
            logger.info(f"津波観測情報を通知しました: {title}")
            
        except Exception as e:
            record_delivery(False, "津波観測情報", str(e))
            logger.error(f"notify_tsunami_observation エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")


    async def notify_tsunami_forecast(self, detail: dict, list_item: dict | None = None, is_test: bool = False) -> None:
        """
        気象庁 tsunami/data/{json} から取得した予報・警報情報を Discord に通知する。
        観測情報（Observation）は除外し、Forecast（警報種別・エリア）を中心に表示する。
        スタイルは notify_tsunami_observation に準拠。

        記事: https://qiita.com/KAI_Mutsumi/items/178739fa4bb95f2c574c 参考
        警報コード:
          00/60 → なし  50 → 解除  51 → 津波警報  52/53 → 大津波警報
          62 → 津波注意報  71/72/73 → 津波予報
        """
        channel = self.tsunami_channel or self.channel
        if not channel:
            return

        # 通知の遅延の計測（処理の開始を基準にする。テスト通知は記録しない）
        timer = NotifyTimer("tsunami", enabled=not is_test,
                            published_text=(detail.get("Head") or {}).get("ReportDateTime"))

        # 気象庁公式資料準拠の警報レベルマッピング。
        # 00=津波なし, 50=津波警報・大津波警報の解除, 51=津波警報,
        # 52=大津波警報, 53=大津波警報(新規発表/切替),
        # 60=津波注意報の解除（「なし」ではなく「注意報から解除された」の意味）,
        # 62=津波注意報, 71/72/73=津波予報（若干の海面変動）
        # ※ 73 は「津波警報解除、津波予報への切替」を意味する特殊コードだが、
        #   このBotでは「警報が完全に終わったわけではなく予報段階に移行した」
        #   という状態のため、危険度としては予報(lv=1)として扱う。
        WARN_LEVELS = {
            "00": 0, "50": 0,   # なし・警報系解除
            "51": 4,            # 津波警報
            "52": 5, "53": 5,   # 大津波警報
            "60": 0,            # 津波注意報解除（危険度としては0だが、意味は「なし」ではない）
            "62": 2,            # 津波注意報
            "71": 1, "72": 1, "73": 1,  # 津波予報
        }
        WARN_COLORS = {
            5: 0xC800FF,  # 大津波警報: 紫
            4: 0xFF2800,  # 津波警報: 赤
            2: 0xFAF500,  # 津波注意報: 黄
            # 津波予報のみ、下記GIS地図描画（render_tsunami_map）と同じ色を
            # 使うため、.envで上書き可能な共通定数に置き換えた
            # （2026-09-26。従来はここに0x80FFFFがハードコードされていた
            # だけで、値自体は変えていない）。他の3段階（5/4/2）は本来の
            # 修正対象ではないため、このBotではあえて手を加えていない
            # （揃えるなら別途相談ください）。
            1: TSUNAMI_COLOR_FORECAST,  # 津波予報: 水色
            0: 0xC8C8CB,  # なし・解除: グレー
        }
        WARN_LABEL = {
            5: "大津波警報", 4: "津波警報", 2: "津波注意報",
            1: "津波予報",   0: "解除/なし",
        }
        # 注意喚起文（絵文字なし）
        WARN_ALERT = {
            5: "【大至急】今すぐ高台に避難してください。",
            4: "今すぐ海岸・河川から離れて避難してください。",
            2: "海岸・河川に近づかないでください。",
        }
        try:
            ttl     = list_item.get("ttl", "津波情報") if list_item else "津波情報"
            title   = ("【テスト】 " if is_test else "") + ttl
            control = detail.get("Control", {})
            head    = detail.get("Head", {})
            body    = detail.get("Body", {})
            tsunami = body.get("Tsunami", {})

            source      = control.get("PublishingOffice", "気象庁")
            report_time = format_jma_time(head.get("ReportDateTime", "不明"))

            # ── 原因地震情報 ──
            cause_text = ""
            eq_list = body.get("Earthquake", [])
            if eq_list:
                eq = eq_list[0] if isinstance(eq_list, list) else eq_list
                origin_time = format_jma_time(eq.get("OriginTime", "不明"))
                hypo      = eq.get("Hypocenter", {})
                hypo_name = hypo.get("Area", {}).get("Name", "不明")
                magnitude = eq.get("Magnitude", "不明")
                depth     = hypo.get("Depth", "")
                depth_str = f"　深さ{depth}" if depth else ""
                eq_source = eq.get("Source", "")
                source_note = f" ※原因地震情報は {eq_source} からの情報です" if eq_source else ""
                # 【2026-09-02 修正】notify_tsunami_observationと同様、太字終了の
                # "**" が改行を挟んで孤立する崩れを解消するため、改行を
                # 呼び出し側に移した。
                cause_text = f"原因地震： {hypo_name}　M{magnitude}{depth_str}（{origin_time}発生）{source_note}"

            # ── Forecast（予報区別の警報種別） ──
            forecast = tsunami.get("Forecast", {})
            forecast_items = forecast.get("Item", []) if isinstance(forecast, dict) else []
            if isinstance(forecast_items, dict):
                forecast_items = [forecast_items]

            max_level = 0
            # {level: {height_desc: [area_name]}} の2段階グループ化
            level_height_areas: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

            # 解除コードの内訳を集計する。
            # Code: 50 = 津波警報・大津波警報の解除、60 = 津波注意報の解除、
            # 00 = 元々津波なし。同じ配信内にこれらが混在することもあるため、
            # 実際に解除されたレベルの最大値を別途追跡する
            # （例: 大津波警報→注意報に切り下げられた地域と、注意報→解除に
            #   なった地域が同時に配信されるケースがある）。
            cancelled_from_level = 0  # 0=なし, 2=注意報解除, 4=警報/大津波警報解除
            has_any_cancel_code = False

            for fi in forecast_items:
                area_name = fi.get("Area", {}).get("Name", "不明")
                kind_code = fi.get("Category", {}).get("Kind", {}).get("Code", "00")
                lv = WARN_LEVELS.get(kind_code, 0)

                if kind_code == "50":
                    has_any_cancel_code = True
                    cancelled_from_level = max(cancelled_from_level, 4)
                elif kind_code == "60":
                    has_any_cancel_code = True
                    cancelled_from_level = max(cancelled_from_level, 2)

                # 予想高さ取得
                # TsunamiHeight は dict（{"description": "..."}）の場合と
                # 文字列（"<0.2", ">10", "5" 等）の場合がある
                max_h_obj = fi.get("MaxHeight", {})
                height_desc = ""
                if isinstance(max_h_obj, dict):
                    th = max_h_obj.get("TsunamiHeight")
                    if isinstance(th, dict):
                        height_desc = (
                            th.get("description")
                            or th.get("Description")
                            or max_h_obj.get("Description")
                            or ""
                        )
                    elif isinstance(th, str) and th:
                        height_desc = self._format_tsunami_height_value(th)
                    else:
                        height_desc = max_h_obj.get("Description", "")

                level_height_areas[lv][height_desc].append(area_name)
                if lv > max_level:
                    max_level = lv

            # ── 解除判定 ──
            # Headline.Text は気象庁側で既に正確な文言（「津波注意報を
            # 解除しました。」等）が入っているため、これを最優先で使う。
            # 取得できない場合のみ、上で集計した cancelled_from_level から
            # 実際に解除された種別を組み立てる（従来はここが固定文言
            # 「津波警報が解除されました」になっており、実際には津波注意報
            # のみが解除された場合でも誤って警報解除と案内してしまっていた）。
            is_cancelled = max_level == 0 and bool(forecast_items) and has_any_cancel_code
            headline_text = (head.get("Headline", {}) or {}).get("Text", "").strip()
            # 読み上げテンプレート用の「解除文」「解除対象」（.env.yomiage の
            # YOMI_TSUNAMI_JMA_CANCEL。既定は {解除文} そのもの＝従来と同じ文言）
            cancel_sentence = ""
            cancel_target = {4: "津波警報", 2: "津波注意報"}.get(cancelled_from_level, "")
            if is_cancelled:
                if headline_text:
                    cancel_sentence = headline_text
                elif cancelled_from_level == 4:
                    cancel_sentence = "津波警報が解除されました"
                elif cancelled_from_level == 2:
                    cancel_sentence = "津波注意報が解除されました"
                else:
                    cancel_sentence = "津波の心配はなくなりました"
                # Embed本文（下の description）に載せる文言は従来どおり固定
                # （読み上げテンプレートの設定で本文が変わらないようにする）。
                cancel_speak_text = cancel_sentence
                cancel_speech = _YOMI.render("TSUNAMI_JMA_CANCEL", {
                    "情報名": title, "解除文": cancel_sentence,
                    "気象庁見出し": headline_text, "解除対象": cancel_target,
                })
            else:
                cancel_speak_text = ""
                cancel_speech = ""

            # ── 有効期限（津波予報のみ。Head.ValidDateTime） ──
            # 通知には「発表時刻」の下に表示する。期限切れの通知のための登録・取り消しは、
            # Discord への送信の成否に関わらず、届いた情報の内容で決める（テスト通知は対象外）。
            valid_at = parse_valid_datetime(head.get("ValidDateTime"))
            if not is_test:
                self._track_forecast_validity(
                    head.get("EventID"), valid_at, max_level, is_cancelled, report_time,
                )

            # ── description 組み立て（notify_tsunami_observation スタイル準拠） ──
            # 【2026-09-02 修正】embed.title と同じ文言をdescriptionの1行目にも
            # 重複表示していたため削除した。
            description = (
                f"**発表機関:** {source}\n"
                f"**発表時刻:** {report_time}\n"
            )
            if valid_at:
                description += f"**有効期限:** {format_valid_until(valid_at)}\n"
            if cause_text:
                description += f"\n**{cause_text}**\n"

            if is_cancelled:
                description += cancel_speak_text or "すべての津波警報・注意報・予報が解除されました。"
            else:
                # 注意喚起文（絵文字なし）
                alert_msg = WARN_ALERT.get(max_level, "")
                if alert_msg:
                    description += f"\n{alert_msg}\n"

                # 警報レベル別・予想高さ別エリア一覧（高いレベル・高い高さ順）
                for lv in (5, 4, 2, 1):
                    height_dict = level_height_areas.get(lv, {})
                    if not height_dict:
                        continue
                    label = WARN_LABEL[lv]
                    description += f"\n**■ {label}**\n"
                    for height_desc in sorted(
                        height_dict.keys(), key=_tsunami_height_key, reverse=True
                    ):
                        area_names = height_dict[height_desc]
                        if height_desc:
                            description += f"予想高さ {height_desc}\n"
                        for n in area_names:
                            description += f"　{n}\n"

                # 警報コメント
                # 【2026-10-01修正】従来 tsunami.get("Comment", {})
                # （Body.Tsunami.Comment、単数形）を参照していたが、気象庁JSONの
                # コメントはBody直下のBody.Comments（複数形）にあるため常に空で、
                # 「注意:」が表示されなかった（VTSE51/52側の2026-09-28修正と同じ原因）。
                # FreeFormCommentは下の「Body.Text と Body.Comments.FreeFormComment
                # を末尾に追加」で既に出力しているため、ここでは重複させず
                # WarningCommentのみを扱う。
                body_comments = body.get("Comments", {}) or {}
                warn_cmt = ""
                if isinstance(body_comments, dict):
                    warn_cmt = (body_comments.get("WarningComment", {}) or {}).get("Text", "")
                if warn_cmt:
                    description += f"\n**注意:** {warn_cmt}\n"

            # ── Body.Text と Body.Comments.FreeFormComment を末尾に追加 ──
            body_text = (body.get("Text") or "").strip()
            body_cmts = body.get("Comments", {}) or {}
            free_form = ((body_cmts.get("FreeFormComment") or "") if isinstance(body_cmts, dict) else "").strip()
            if body_text:
                description += f"\n\n{body_text}"
            if free_form:
                description += f"\n\n{free_form}"

            description = truncate_embed_description(description)

            # ── Embed 作成 ──
            embed_color = WARN_COLORS.get(max_level, 0xC8C8CB) if not is_cancelled else 0x00FF00
            embed = discord.Embed(
                title=title,
                description=description,
                color=embed_color,
            )
            footer_parts = []
            if is_test:
                footer_parts.append("※これはテスト通知です。")
            if footer_parts:
                embed.set_footer(text=" | ".join(footer_parts))

            # ── GIS地図描画（試験導入、2026-09-16〜） ──
            # notify_tsunami（P2P地震情報経由）とは別に、気象庁配信の
            # 津波予報・警報（本メソッド）でもGIS地図を添付するよう追加した
            # （2026-09-15の実装漏れ。notify_tsunamiにしか配線しておらず、
            # 気象庁形式の通知では地図が添付されない不具合があった）。
            # level_height_areas（{震度コード: {予想高さ: [区域名]}}）を
            # 平坦化し、{区域名: grade文字列} に変換して再利用する
            # （区域名の抽出処理自体は上のループで既に完了しているため、
            # ここで二重にループし直さない）。
            #
            # 【2026-09-26 不具合修正】level=1（津波予報。若干の海面変動）
            # がlevel_to_gradeに含まれておらず、area_gradesから除外されて
            # いたため、津波予報のみが発表された場合（他に警報・注意報の
            # 区域が1つも無い場合）はarea_gradesが空になり、
            # render_tsunami_map()がNoneを返して地図が一切添付されない
            # 不具合があった（Embed本文には引き続き表示されるため一見
            # 気づきにくい）。津波予報も他の3段階と同様に地図の対象に含める
            # よう修正した（色は上のWARN_COLORS/TSUNAMI_COLOR_FORECASTと
            # 同じものをrender_tsunami_map側の_TSUNAMI_GRADE_COLORSにも
            # 追加済み）。
            gis_file = None
            if not is_cancelled:
                level_to_grade = {5: "MajorWarning", 4: "Warning", 2: "Watch", 1: "Forecast"}
                area_grades = {
                    area_name: grade
                    for lv, grade in level_to_grade.items()
                    for area_name in [n for names in level_height_areas.get(lv, {}).values() for n in names]
                }
                gis_image_bytes = await asyncio.to_thread(render_tsunami_map, area_grades)
                if gis_image_bytes:
                    gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                    embed.set_image(url="attachment://gis_map.png")

            # 【2026-12-06 修正】Discord への送信は背景で先に開始し、読み上げ・EWS 信号音は送信を
            # 待たずに進める。送信結果は最後に回収し、失敗なら従来どおり例外にする（末尾の except が
            # 失敗記録とログを行う）。以前は「送信 → 音声」の直列で、送信が最終的に失敗すると
            # 読み上げと EWS 信号音が丸ごとスキップされ、再送の間も音声が待たされていた。
            send_kwargs = {"embed": embed}
            if gis_file:
                send_kwargs["file"] = gis_file
            pending_send = DeferredSend(send_with_retry(channel, _label="津波", **send_kwargs))
            timer.mark("prepare")        # 開始 → 送信の開始（主に地図の描画）

            # ── 読み上げ・音声 ──
            # 【2026-09-06 修正】notify_tsunami と同じ理由で、地震情報用
            # チャイム（WARN_MP3: vxse51/52/5c）の再生を廃止した。津波情報
            # 発表時に鳴らす音声は「読み上げ」と「EWS警告音」のみとする。
            speak_ok, ews_ok = self._decide_alert(state_from_jma_forecast(detail), is_test)
            if speak_ok:
                if is_cancelled:
                    await self.speak_local(cancel_speech)
                else:
                    speak_label = WARN_LABEL.get(max_level, "津波情報")
                    await self.speak_local(_YOMI.render("TSUNAMI_JMA_ISSUED", {
                        "情報名": title, "区分": speak_label,
                    }))

            # ── EWS（緊急警報放送）信号音 ──
            # 【2026-09-01 追加】notify_tsunami と同じ理由・同じ仕組みで
            # 追加。max_level（5=大津波警報, 4=津波警報）を
            # TSUNAMI_GRADE_ORDER の文字列表現に変換した上で
            # _should_play_ews に渡す（_should_play_ews / _play_ews_signal
            # のdocstring参照）。is_test時は本番のEWS状態を汚染しない
            # よう、判定を経ずに毎回鳴らす。
            ews_grade_map = {5: "MajorWarning", 4: "Warning"}
            ews_grade = ews_grade_map.get(max_level)
            if EWS_ENABLE and not is_cancelled and ews_grade and ews_ok:
                await self._play_ews_signal(ews_grade)

            # ── 送信結果の回収（読み上げ・EWS のあと） ──
            send_error = await pending_send.wait()
            if send_error is not None:
                raise send_error
            timer.send_done(pending_send)
            if not is_test:
                record_delivery(True, "津波予報")
                record_notification("津波予報", title)
            logger.info(f"津波予報/警報通知完了: {title} max_level={max_level}")

        except Exception as e:
            record_delivery(False, "津波予報", str(e))
            logger.error(f"notify_tsunami_forecast エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    # ===============================
    # 津波予報の有効期限（Head.ValidDateTime）
    # ===============================
    def _validity_tracker(self) -> ValidityTracker:
        """有効期限の管理表。__init__ を通らない生成（テスト等）でも使えるよう遅延生成する。"""
        return self.__dict__.setdefault("_validity", ValidityTracker())

    def _validity_event(self) -> asyncio.Event:
        return self.__dict__.setdefault("_validity_wakeup", asyncio.Event())

    def _track_forecast_validity(self, event_id, valid_at, max_level: int,
                                 is_cancelled: bool, report_time: str) -> None:
        """
        届いた津波予報・警報・注意報に応じて、有効期限を登録・取り消しする。
        津波予報で期限があれば登録（同じ EventID の古い期限は上書き）。注意報・警報への切り替え・
        解除・期限が無い電文なら、その EventID の期限を取り消す（期限切れの通知は出ない）。
        """
        action = decide_validity_action(event_id, valid_at, max_level, is_cancelled,
                                        datetime.now(JST))
        tracker = self._validity_tracker()
        if action == ACTION_REGISTER:
            tracker.register(ValidityEntry(
                event_id=str(event_id), valid_at=valid_at,
                title=WARN_LABEL_FORECAST, report_text=report_time,
            ))
            self._validity_event().set()
            logger.info(f"津波予報の有効期限を登録: EventID={event_id} "
                        f"期限={valid_at.isoformat()}")
        elif action == ACTION_CANCEL and tracker.cancel(str(event_id)):
            self._validity_event().set()
            logger.info(f"津波予報の有効期限を取り消し: EventID={event_id} "
                        f"（続報で注意報・警報への切り替え・解除・期限なしのいずれか）")

    async def _validity_worker(self) -> None:
        """
        登録された有効期限になったら notify_tsunami_validity_expired を呼ぶ常駐タスク。
        次の期限までの時間だけ待ち（期限の登録・取り消しがあれば起こされて計算し直す）、
        時計の補正に備えて最長60秒で見直す。登録が無い間は起こされるまで待つだけで、負荷はない。
        """
        tracker = self._validity_tracker()
        wakeup = self._validity_event()
        while not self.bot.is_closed():
            try:
                wakeup.clear()
                delay = tracker.seconds_until_next(datetime.now(JST))
                try:
                    await asyncio.wait_for(
                        wakeup.wait(), timeout=None if delay is None else min(delay, 60.0),
                    )
                except asyncio.TimeoutError:
                    pass
                for entry in tracker.pop_due(datetime.now(JST)):
                    await self.notify_tsunami_validity_expired(entry)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error(f"津波予報の有効期限ワーカーでエラー:\n{traceback.format_exc()}")
                await asyncio.sleep(5)  # 想定外の例外が続いても、busy loop にならないようにする

    async def notify_tsunami_validity_expired(self, entry: ValidityEntry, is_test: bool = False) -> None:
        """津波予報の有効期限が来たことを、津波チャンネルへ通知し、読み上げる。"""
        channel = self.tsunami_channel or self.channel
        if not channel:
            return
        try:
            message = "津波予報の有効期間が終了しました"
            embed = discord.Embed(
                title=("【テスト】 " if is_test else "") + message,
                description=(
                    f"**発表時刻:** {entry.report_text}\n"
                    f"**有効期限:** {format_valid_until(entry.valid_at)}"
                ),
                color=0xC8C8CB,  # 解除/なし と同じグレー
            )
            if is_test:
                embed.set_footer(text="※これはテスト通知です。")
            await send_with_retry(channel, _label="津波", embed=embed)
            if not is_test:
                record_delivery(True, "津波予報")
                record_notification("津波予報", message)
            logger.info(f"津波予報の有効期間終了を通知: EventID={entry.event_id}")

            await self.speak_local(_YOMI.render("TSUNAMI_JMA_VALIDITY_END", {
                "情報名": entry.title, "有効期限": format_valid_spoken(entry.valid_at),
            }))
        except Exception as e:
            record_delivery(False, "津波予報", str(e))
            logger.error(f"notify_tsunami_validity_expired エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    # ===============================
    # 【2026-09-01 移設】notify_hypocenter_update / notify_nankai_trough は
    # cogs/other.py（OtherInfoCog）へ移設した。理由: これら2つの情報種別は
    # 内容としては地震情報の一種で、津波固有の処理（津波高さ・到達予想
    # 時刻等）を一切含まないため、津波専用のTsunamiCogよりも、地震のその他
    # 特別情報を扱うOtherInfoCogに置く方が実態に合っていると判断した
    # （送信先チャンネルも self.tsunami_channel から self.other_channel に
    # 変更済み。OtherInfoCog.notify_quake_advisory と同じ運用に統一）。
    # フェッチ自体（tsunami/data/list.jsonのポーリング）は上記
    # fetch_tsunami_observation に残したままで、通知処理のみ
    # self.bot.get_cog("OtherInfoCog") 経由でクロスCog呼び出ししている
    # （fetch_tsunami_observation内のコメント参照）。
    # ===============================
