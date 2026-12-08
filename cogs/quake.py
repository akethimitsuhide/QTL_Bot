"""
cogs/quake.py
=============
地震情報（震度速報・各地の震度・震源に関する情報等）専用の Cog。

【新設の経緯】
令和8年熊本地震では、緊急地震速報と地震情報がほぼ同時に、かつ短時間に
大量発生した。従来は両方が同じ QuakeEewCog・同じ音声キューを共有して
いたため、片方の情報を読み上げ中にもう片方の重要な情報が来ても、
キューの末尾に積まれて再生が遅れる問題があった。

このCogは P2P地震情報 API のポーリング・地震情報の通知・読み上げ・
MP3再生のみを扱う。EEW（緊急地震速報）は cogs/eew.py の EewCog が
別Cogとして扱う。音声再生は cogs/audio_shared.py の AudioCog に委譲し
（AudioClientMixin 経由）、両Cogが同じ音声キューを共有することで、
優先度に基づいた一貫した順序で再生されるようにする。

【この Cog が担当する機能】
- P2P地震情報 WebSocket（code=551, core.p2p_ws_hub 経由）からの地震情報通知
- P2P WebSocket の障害時（連続接続失敗が閾値に達した間）、気象庁HPのJSON・
  気象庁XMLからの代替取得による地震情報通知（2026-10-01〜。
  core/quake_failover.py 参照。取得元をまたいだ同一内容の重複通知は、
  震源要素・震度分布の内容照合（QuakeContentDedupe）で防ぐ）

【WebSocket移行について（2026-08 feature/p2p-websocket-migration）】
従来は本Cog自身が /v2/history を3秒間隔でポーリングしていたが、
core.p2p_ws_hub.P2PWebSocketHub が保持する単一WebSocket接続から
code=551 のメッセージを受け取る方式に移行した（handle_p2p_quake）。
ポーリングは廃止したが、Bot起動直後は「起動前から存在していた最新の
地震情報を誤って新着として通知してしまう」のを防ぐため、on_ready 時に
一度だけ /v2/history を参照して last_quake_id を初期化する
（_init_last_quake_id）。

【他モジュールとの依存関係】
- core.config      : 環境変数由来の設定値（チャンネルID・フィルター等）
- core.constants   : INT_MAP, SHINDO_COLORS, QUAKE_TYPE_MAP, TSUNAMI_MAP
- core.helpers     : format_jma_time
- core.audio.AudioClientMixin : speak_local, play_mp3（AudioCog に委譲）
- core.gis_render.render_shindo_map / is_outside_japan_bbox / render_overseas_map :
  GIS地図描画（試験導入、2026-09-13〜。GIS_MAP_ENABLE=false・外部データ
  未取得時はNoneを返すのでその場合は画像添付を省略するだけでよい）。
  震源が日本国外の場合はrender_overseas_mapに切り替える（2026-09-15〜。
  2026-09-26に地理院タイル重ね合わせ〈旧core.gis_tile_render〉を廃止し、
  同期関数・同モジュール内に統合）

【2026-09-13 廃止】P2P地震情報CDNの動的地図画像添付（core.p2p_image.
P2PImageMixin）は、気象庁シェープファイル/GeoJSONベースの地図描画機能
（試験導入予定）に置き換えるため廃止した。core/p2p_image.py 自体も
削除済み。
"""
import discord
from discord.ext import commands
import aiohttp
import asyncio
import time
import traceback
from datetime import datetime
import logging

from core.discord_send import DeferredSend, send_with_retry
from core import runtime_settings as rs  # 通知フィルターは実行時の値を読む（再起動不要で変更可能）
from core.channels import resolve_channels
from core.config import (
    CHANNEL_IDS, QUAKE_CHANNEL_IDS,
    EWS_ENABLE, EWS_REGION, EWS_BLOCKS, EWS_PRETONE_SEC, EWS_POSTTONE_SEC,
    QUAKE_INTENSITY_COLLAPSE_THRESHOLD,
    P2P_FAILOVER_ENABLE, QUAKE_FAILOVER_POLL_SECONDS, QUAKE_FAILOVER_SOURCES, QUAKE_ONE_POLL_SECONDS,
    P2P_FAILOVER_CATCHUP_MINUTES,
    YOMI_QUAKE_SCALE_PROMPT, YOMI_QUAKE_DESTINATION, YOMI_QUAKE_SCALE_DEST_STRONG,
    YOMI_QUAKE_SCALE_DEST, YOMI_QUAKE_FOREIGN, YOMI_QUAKE_OTHER,
)
from core.constants import (
    INT_MAP, SHINDO_COLORS, QUAKE_TYPE_MAP, TSUNAMI_MAP, TSUNAMI_GRADE_ORDER,
    PREFECTURE_MAP, group_points_by_scale, scale_one_level_down,
)
from core.helpers import format_jma_time, format_latlon
from core.audio import AudioClientMixin
from core.yomiage import QUAKE_DEFAULTS, QUAKE_TAGS, TemplateSet
from core.ews_signal import generate_ews_pcm
from core.notification_log import record_notification
from core.delivery_stats import record_delivery
from core.metrics import NotifyTimer
from core.quake_history_log import build_quake_record, format_quake_record_log_line
from core.gis_render import (
    render_shindo_map, is_outside_japan_bbox, render_overseas_map, _STATION_ZOOM_MIN_SHINDO,
)
from core.gis_data import ensure_gis_data_ready
from core.gis_discord import build_gis_message_kwargs
from core.quake_failover import (
    QuakeContentDedupe, QuakeFailoverController, build_sources, fingerprint_from_p2p,
)

logger = logging.getLogger("QTLBot")

# 読み上げテンプレート（.env.yomiage。未設定・書式ミスは従来の文言）。
# 設定ミスの警告はモジュール読み込み時に1回だけ出る。
_YOMI = TemplateSet(
    QUAKE_DEFAULTS, QUAKE_TAGS,
    {
        "QUAKE_SCALE_PROMPT": YOMI_QUAKE_SCALE_PROMPT,
        "QUAKE_DESTINATION": YOMI_QUAKE_DESTINATION,
        "QUAKE_SCALE_DEST_STRONG": YOMI_QUAKE_SCALE_DEST_STRONG,
        "QUAKE_SCALE_DEST": YOMI_QUAKE_SCALE_DEST,
        "QUAKE_FOREIGN": YOMI_QUAKE_FOREIGN,
        "QUAKE_OTHER": YOMI_QUAKE_OTHER,
    },
    warn=logger.warning,
)


class QuakeInfoCog(commands.Cog, AudioClientMixin):
    """地震情報（震度速報・各地の震度等）を扱う Cog。"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

        self.channel       = None
        self.quake_channel = None

        self.session: aiohttp.ClientSession | None = None
        self.headers = {"Accept-Encoding": "identity"}

        self.last_quake_id = None

        self._last_zencyu_time: datetime | None = None

        # ── EWS（緊急警報放送）信号音の重複再生防止 ──
        # 同一の地震について ScalePrompt → Destination → DetailScale と
        # 複数回notify_quakeが呼ばれるたびにEWS信号音が毎回鳴ってしまう
        # バグへの対応（2026-08 精査で発見）。P2P地震情報には各報を横断する
        # 共通IDが無いため、「発生時刻 + 震源地名」を地震そのものの同一性を
        # 判定する簡易キーとして使う。値には「そのキーで最後にEWSを再生した
        # 際の津波区分」を保持し、区分が Warning→MajorWarning のように
        # エスカレーションした場合のみ再度鳴らす（同じ区分の繰り返し通知
        # では鳴らさない）。Bot再起動でリセットされるが、EEW側の
        # eew_max_serial_seen と同様に運用上問題ない設計とする
        # （README記載の定期再起動運用を前提）。
        self._ews_last_grade_by_event: dict[str, str] = {}

        self._last_recv: dict[str, datetime | None] = {"quake": None}
        self._recv_count: dict[str, int] = {"quake": 0}

        # 【2026-10-01追加】取得元（P2P WebSocket / 気象庁JSON / 気象庁XML）を
        # またいだ同一内容の地震情報の重複通知防止。通知済みの内容指紋を保持し、
        # 判定→通知→記録を1つの Lock で直列化する（P2Pのハンドラと
        # フォールバックのポーリングタスクが並行して同じ内容を処理し、
        # どちらも「未通知」と判定して二重に送ってしまうのを防ぐ）。
        self._quake_dedupe = QuakeContentDedupe()
        self._quake_notify_lock = asyncio.Lock()
        self._failover: QuakeFailoverController | None = None
        self._failover_task: asyncio.Task | None = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            headers=self.headers,
            timeout=aiohttp.ClientTimeout(total=30, connect=10, sock_read=20),
            connector=aiohttp.TCPConnector(limit=50, ttl_dns_cache=300),
        )
        logger.info("QuakeInfoCog: aiohttp セッションを作成しました")
        await ensure_gis_data_ready(self.session, "QuakeInfoCog")

    async def cog_unload(self):
        if self._failover_task and not self._failover_task.done():
            self._failover_task.cancel()
        if self.session and not self.session.closed:
            await self.session.close()
            logger.info("QuakeInfoCog: aiohttp セッションを閉じました")

    @commands.Cog.listener()
    async def on_ready(self):
        self.channel       = resolve_channels(self.bot, CHANNEL_IDS)
        self.quake_channel = resolve_channels(self.bot, QUAKE_CHANNEL_IDS, self.channel)

        # P2P地震情報（code=551）の受信は core.p2p_ws_hub.P2PWebSocketHub が
        # 一元管理する接続から配信される（bot.py 側で
        # hub.register("quake", self.handle_p2p_quake) により登録される）。
        # ここでは起動前から存在していた最新情報を誤って新着扱いしないよう、
        # last_quake_id のみ一度初期化しておく。
        if self.last_quake_id is None:
            await self._init_last_quake_id()

        # 【2026-10-01追加】P2P WebSocket 障害時の代替取得。on_ready は
        # Discordゲートウェイの再接続で再発火することがあるため、タスクを
        # 保持して二重起動を防ぐ。
        hub = getattr(self.bot, "p2p_hub", None)
        if P2P_FAILOVER_ENABLE and hub is not None \
                and (self._failover_task is None or self._failover_task.done()):
            sources = build_sources(QUAKE_FAILOVER_SOURCES, QUAKE_ONE_POLL_SECONDS)
            if sources:
                self._failover = QuakeFailoverController(
                    get_session=lambda: self.session,
                    handler=self.handle_failover_quake,
                    sources=sources,
                    poll_seconds=QUAKE_FAILOVER_POLL_SECONDS,
                    is_closed_fn=self.bot.is_closed,
                    catchup_minutes=P2P_FAILOVER_CATCHUP_MINUTES,
                )
                hub.add_failover_listener(self._failover.set_active)
                if hub.failover_active:
                    self._failover.set_active(True)
                self._failover_task = self.bot.loop.create_task(self._failover.run())
                logger.info(
                    "QuakeInfoCog: P2P障害時の代替取得を準備しました "
                    f"(取得元: {', '.join(s.name for s in sources)})"
                )
            else:
                logger.warning("QuakeInfoCog: QUAKE_FAILOVER_SOURCES に有効な取得元が無いため代替取得は無効です")

        logger.info("QuakeInfoCog: on_ready 完了")

    async def _init_last_quake_id(self):
        """
        Bot起動直後、/v2/history を一度だけ参照して last_quake_id を
        初期化する。WebSocket移行前はポーリングループの初回実行時に
        これを行っていたが、ポーリング自体を廃止したため on_ready から
        明示的に1回だけ呼び出す。

        ここで初期化しておかないと、起動前から存在していた最新の地震情報を
        「起動後に届いた新着メッセージ」と誤認して重複通知してしまう
        （WebSocketは接続後、直近の履歴を送ってくることがあるため）。

        失敗しても致命的ではない（次にWebSocket経由で新しい地震情報が
        来た時点で last_quake_id が更新されるだけ）ため、例外はログのみ
        で握りつぶす。
        """
        try:
            async with self.session.get(
                "https://api.p2pquake.net/v2/history?codes=551&limit=1",
            ) as resp:
                if resp.status == 200:
                    data_list = await resp.json()
                    if data_list:
                        self.last_quake_id = data_list[0].get("id")
                        logger.info(
                            f"_init_last_quake_id: 起動時の既存最新情報を記録"
                            f"（通知はしない） id={self.last_quake_id}"
                        )
        except Exception as e:
            logger.warning(f"_init_last_quake_id: 初期化に失敗しました（続行します）: {e}")

    async def handle_p2p_quake(self, data: dict) -> None:
        """
        core.p2p_ws_hub.P2PWebSocketHub から code=551（地震情報）の
        メッセージを受け取るハンドラ。

        【移行前との違い】
        以前は /v2/history を3秒間隔でポーリングしていた（fetch_quake）。
        WebSocket移行により、接続・code フィルタリング・重複排除
        （id ベース）は core.p2p_ws_hub.P2PWebSocketHub が一元的に
        行うようになったため、このメソッドは「551のデータを受け取った
        後の通知処理」のみを担当する。
        """
        try:
            # 【2026-08-02 修正】P2P地震情報WebSocket APIは、メッセージに
            # よって "id" ではなく "_id"（MongoDBのObjectID形式）を
            # 使うことが実際に確認された（jmaxml-seis-parser-go経由の
            # DetailScale等）。core.p2p_ws_hub 側は元々 id/_id 両対応
            # だったが、このメソッドは "id" のみを見ていたため、
            # "_id" しか持たないメッセージで id=None と誤認識し、
            # 地図画像URLの生成（notify_quake内のquake_id取得）や
            # 重複判定に失敗していた。
            data_id = data.get("id") or data.get("_id")

            if data_id is None:
                # 本来 P2P地震情報 API の JMAQuake（551）は id が必須項目のはず
                # だが、実運用で id が取得できないメッセージが実際に届いた
                # （2026-08-02, 地図画像が表示されないインシデント）。
                # 原因調査のため、受信した生データ全体をログに残す。
                # なお、この時点で最終防衛ラインとして通知自体は継続する
                # （id が無くても data 自体は有効な地震情報である可能性が
                # 高く、通知を止めるとユーザーへの情報提供が遅れるため）。
                # ただし重複排除ができないリスクがあるため、疑わしい
                # メッセージとして必ず警告を残す。
                logger.warning(
                    f"handle_p2p_quake: 受信データに id が含まれていません。"
                    f"原因調査用の生データ: {data!r}"
                )

            if self.last_quake_id is None:
                if data_id is not None:
                    self.last_quake_id = data_id
                    logger.info(f"handle_p2p_quake: 起動時の既存最新情報を記録（通知はしない） id={data_id}")
                else:
                    # 起動直後の最初のメッセージがidなしだった場合、
                    # last_quake_idをNoneのままにしておく。ここでNone以外の
                    # 値（例えば固定のダミー文字列等）を入れてしまうと、
                    # 次に来る正常なid付きメッセージ（＝実際の新着情報）が
                    # 「id != last_quake_id」の判定を通過して通知される。
                    # つまり実質的には「起動直後にidなしメッセージが来た場合、
                    # 次に来る有効なid付きメッセージから通常運用を開始する」
                    # 挙動になる。
                    logger.warning(
                        "handle_p2p_quake: 起動時最初の受信メッセージにidが"
                        "ありません。次の有効なメッセージまで初期化を待機します"
                    )
                return

            if data_id is not None and data_id == self.last_quake_id:
                # ハブ側で既にid単位の重複排除は行われているはずだが、
                # 念のためこの階層でも同一IDの連続処理を防ぐ。
                # data_id が None の場合はこの等値比較で誤って
                # スキップされないよう明示的に除外する
                # （None == None は常に真になってしまうため、
                # 「idが無い通知が繰り返し来た場合に2件目以降が
                # 誤って握りつぶされる」事故を防ぐ）。
                return

            if data_id is not None:
                self.last_quake_id = data_id
            self._last_recv["quake"] = datetime.now()
            self._recv_count["quake"] += 1
            logger.info(f"P2P地震情報取得: id={data_id}")
            await self._notify_quake_deduped(data)

        except Exception:
            logger.error(f"handle_p2p_quake エラー:\n{traceback.format_exc()}")

    async def handle_failover_quake(self, data: dict, source_label: str) -> None:
        """
        core.quake_failover.QuakeFailoverController から、P2P WebSocket 障害時の
        代替取得元（気象庁HPのJSON・XML）で得た地震情報（P2P形式に変換済み）を
        受け取るハンドラ。P2P経由で通知済みの内容と同じものは通知しない。
        """
        self._last_recv["quake"] = datetime.now()
        self._recv_count["quake"] += 1
        logger.info(f"代替取得の地震情報: source={source_label} id={data.get('id')}")
        await self._notify_quake_deduped(data, source_label=source_label)

    async def _notify_quake_deduped(self, data: dict, source_label: str | None = None) -> bool:
        """
        同じ内容（震源要素・震度分布）の地震情報が既に通知済みなら通知せず、
        そうでなければ notify_quake で通知して内容を記録する。通知した場合 True。
        （取得元をまたいだ重複通知の防止。判定・通知・記録は Lock で直列化する）
        """
        async with self._quake_notify_lock:
            fp = None
            try:
                fp = fingerprint_from_p2p(data)
            except Exception:
                logger.warning(
                    f"地震情報の内容照合に失敗したため重複判定なしで通知します:\n{traceback.format_exc()}"
                )
            if fp is not None and self._quake_dedupe.is_duplicate(fp, time.monotonic()):
                logger.info(
                    f"同一内容の地震情報が通知済みのためスキップしました "
                    f"(source={source_label or 'P2P地震情報'}, id={data.get('id') or data.get('_id')})"
                )
                return False
            note = f"※P2P地震情報の障害のため{source_label}から取得" if source_label else None
            await self.notify_quake(data, extra_note=note)
            if fp is not None:
                self._quake_dedupe.record(fp, time.monotonic())
            return True

    @staticmethod
    def _passes_quake_filters(issue_type: str, eq: dict, hypo: dict) -> bool:
        """チャンネル向け通知のフィルター（種別・最小震度・M・深さ）を通過するか。"""
        type_filter_map = {
            "ScalePrompt":       rs.get("QUAKE_ENABLE_SCALE_PROMPT"),
            "Destination":       rs.get("QUAKE_ENABLE_DESTINATION"),
            "ScaleAndDestination": rs.get("QUAKE_ENABLE_SCALE_AND_DEST"),
            "DetailScale":       rs.get("QUAKE_ENABLE_DETAIL_SCALE"),
            "Foreign":           rs.get("QUAKE_ENABLE_FOREIGN"),
            "Other":             rs.get("QUAKE_ENABLE_OTHER"),
        }
        if not type_filter_map.get(issue_type, True):
            return False

        max_scale_val = eq.get("maxScale", -1)
        if max_scale_val != -1 and max_scale_val < rs.get("QUAKE_MIN_SCALE"):
            return False

        mag_val = hypo.get("magnitude", -1)
        if mag_val != -1 and mag_val < rs.get("QUAKE_MIN_MAG"):
            return False

        depth_val = hypo.get("depth", -1)
        if depth_val != -1:
            if depth_val < rs.get("QUAKE_MIN_DEPTH") or depth_val > rs.get("QUAKE_MAX_DEPTH"):
                return False
        return True

    def _schedule_subscribers(self, data, issue_type, points, channel, mention_ok: bool) -> None:
        """購読通知（SubscribeCog）へ渡す。SubscribeCog が無効・未登録なら何もしない。失敗しても本体の通知は続ける。"""
        try:
            cog = self.bot.get_cog("SubscribeCog")
            if cog is not None:
                cog.schedule_quake(data, issue_type, points, channel, mention_ok)
        except Exception:
            logger.error(f"購読通知の起動に失敗:\n{traceback.format_exc()}")

    async def notify_quake(self, data, is_test=False, extra_note=None, skip_speech=False):
        if not rs.get("QUAKE_ENABLE") and not is_test:
            return                      # 地震情報の通知を止める設定（QUAKE_ENABLE=false）
        channel = self.quake_channel or self.channel
        if not channel:
            return

        if isinstance(data, list) and data:
            data = data[0]

        if data.get("_source") == "JMA":
            data = self._convert_jma_quake_to_p2p(data)

        # 通知の遅延の計測（処理の開始を基準にする。テスト通知は記録しない）
        timer = NotifyTimer("quake", enabled=not is_test,
                            published_text=(data.get("issue") or {}).get("time"))

        issue_type = data.get("issue", {}).get("type", "Other")
        eq = data.get("earthquake", {})
        hypo = eq.get("hypocenter", {})
        points = data.get("points", [])
        # 震度別グルーピング（震度速報の都道府県別/各地の震度に関する情報の
        # 観測点別リスト表示、両方で使う共通データ）
        points_by_scale = group_points_by_scale(points)

        if not is_test:
            passes_filters = self._passes_quake_filters(issue_type, eq, hypo)
            # 購読通知（/qtl_notify）はチャンネル向けの通知フィルターとは独立に判定する
            # （本人が決めた地域・震度で DM を受け取れるように）。メンションは、
            # チャンネルへ通知本体が出る場合（passes_filters）だけ行う。
            self._schedule_subscribers(data, issue_type, points, channel, passes_filters)
            if not passes_filters:
                return

        source = data.get("issue", {}).get("source", "P2P地震情報")

        max_scale_val = eq.get("maxScale", -1)
        max_scale_str = INT_MAP.get(max_scale_val, "不明")
        color = SHINDO_COLORS.get(max_scale_val, 0x62626B)

        comments = data.get("comments", {}).get("freeFormComment", "")
        is_volcano = "大規模な噴火が発生しました" in comments

        title = f"{QUAKE_TYPE_MAP.get(issue_type, '地震情報')}"
        if is_volcano:
            title = "大規模噴火に関する情報"
        if is_test:
            title = "【テスト】" + title

        embed = discord.Embed(title=title, color=color, timestamp=datetime.now())

        name = hypo.get("name") or "調査中"
        mag = hypo.get("magnitude", -1)
        depth = hypo.get("depth", -1)
        latitude = hypo.get("latitude", -200)
        longitude = hypo.get("longitude", -200)

        mag_str = f"M{mag}" if mag != -1 else "調査中"
        if depth == 0:
            depth_str = "ごく浅い"
        elif depth != -1:
            depth_str = f"約{depth}km"
        else:
            depth_str = "調査中"

        occur_time = format_jma_time(eq.get("time", "不明"))

        name_display = "調査中" if issue_type == "ScalePrompt" else name
        # 「震源に関する情報」（Destination）の場合、震源地の横に緯度経度を
        # 常に付記する（要件2）。以前は「地図画像の取得に失敗した場合のみ」
        # 付記する案もあったが、地図画像自体が非同期・遅延取得（成否が
        # 送信時点で未確定）だったため、常時付記する方針にしていた。
        # 2026-09-13にP2P地図画像添付機能自体を廃止した後も、緯度経度の
        # 表示自体は単体で有用なため、この方針は変更していない。
        show_latlon_in_name = (
            issue_type == "Destination"
            and latitude != -200 and longitude != -200
        )
        latlon_text = format_latlon(latitude, longitude) if show_latlon_in_name else ""
        name_field = f"{name_display}（{latlon_text}）" if latlon_text else name_display

        show_intensity = issue_type != "Destination"
        desc_lines = [
            f"**発表機関： {source}**",
            f"**発生時刻： {occur_time}**",
            f"**震源地： {name_field}**",
        ]
        if show_intensity:
            desc_lines.append(f"**最大震度： {max_scale_str}**")
        desc_lines += [
            f"**マグニチュード： {mag_str}**",
            f"**深さ： {depth_str}**",
        ]
        description = "\n".join(desc_lines)

        dom_tsunami = eq.get("domesticTsunami", "None")
        # 【2026-08-03 追加】P2P地震情報の domesticTsunami は速報段階の
        # 推定値であり、Warning が返っても実際に気象庁から「津波警報」が
        # 正式発表されているとは限らない。TSUNAMI_MAP をそのまま使うと
        # 「津波警報」と断定的に表記してしまうため、Watch/Warning は
        # まとめて「津波警報・注意報を発表中」という控えめな表現に
        # 差し替える（NonEffective 等、他の値は TSUNAMI_MAP のまま）。
        if dom_tsunami in ("Watch", "Warning"):
            tsunami_display = "津波警報・注意報を発表中"
        else:
            tsunami_display = TSUNAMI_MAP.get(dom_tsunami, '情報なし')
        description += f"\n\n{tsunami_display}"

        # ── 震度一覧 ──
        # 要件1（震度速報）・要件3（各地の震度に関する情報、最大震度3以上）で
        # 震度一覧を表示する。地図画像がembedに埋め込まれる形式に戻したため、
        # 表示位置は「津波の有無の記述から1行空けた直後、画像より上」に
        # 配置する（画像はembedのimageフィールドとして本文の外側に表示
        # されるため、実質的に description の最後に置けば画像の上になる）。
        intensity_text = ""
        if issue_type == "ScalePrompt":
            intensity_text = self._build_intensity_list_text(points_by_scale)
        elif issue_type in ("ScaleAndDestination", "DetailScale") and max_scale_val >= 30:
            min_scale = scale_one_level_down(max_scale_val)
            intensity_text = self._build_intensity_list_text(
                points_by_scale, min_scale=min_scale,
                points=points, collapse_scale=min_scale,
                collapse_threshold=QUAKE_INTENSITY_COLLAPSE_THRESHOLD,
            )
        if intensity_text:
            description += f"\n\n{intensity_text}"

        correct = data.get("issue", {}).get("correct")
        if correct and correct not in ("Unknown",):
            correction_messages = {
                "ScaleOnly": "震度が更新されました",
                "DestinationOnly": "震源が更新されました",
                "ScaleAndDestination": "震度・震源が更新されました"
            }
            correction_text = correction_messages.get(correct)
            if correction_text:
                description += f"\n\n**[訂正] {correction_text}**"

        if comments:
            description += f"\n\n{comments}"

        embed.description = description

        footer_parts = [extra_note] if extra_note else []
        if is_test:
            footer_parts.append("※これはテスト通知です。")
        if footer_parts:
            embed.set_footer(text=" | ".join(footer_parts))

        # ── GIS地図描画（試験導入、2026-09-13〜） ──
        # 震度速報（ScalePrompt）は区域単位の points（addrが地域名）
        # しか持たないため区域塗りつぶし、それ以外の種別で points が
        # あれば観測点単位（addrが観測点名）とみなしマーカー表示、
        # pointsが無くても震源情報だけあればバツ印のみ描画する。
        # 観測点マーカーの場合、震度3以上の観測点があれば拡大表示に
        # 加えて全観測点を見渡せる通常表示も2枚目として添付する
        # （2026-09-18追加。_render_quake_gis_map は0〜2枚のPNGを
        # リストで返す）。GIS_MAP_ENABLE=false・外部データ未取得・
        # 描画対象が何も無い場合は空リストになるので、その場合は
        # 画像添付自体を単に省略する（通知本体の送信は妨げない）。
        gis_images = await self._render_quake_gis_map(issue_type, points, latitude, longitude)
        send_kwargs = build_gis_message_kwargs(gis_images, embed)

        # 【2026-12-06 修正】Discord への送信は背景で先に開始し、読み上げ・効果音・EWS 信号音は
        # 送信を待たずに進める。送信結果は関数の最後で回収する。以前は「送信 → 音声」の直列で、
        # 送信が最終的に失敗すると例外で音声（津波警報時の EWS 信号音を含む）が丸ごとスキップされ、
        # 再送の間も音声が待たされていた。
        # notify_quake は他のCogと異なりメソッド全体を包むtry/exceptを持たない設計のため、
        # 失敗時は記録のうえ従来どおり元の例外を再送出する（呼び出し元の _notify_quake_deduped は
        # 例外のとき内容を「通知済み」に記録しない＝代替取得元からの再試行が効く。この挙動は維持）。
        pending_send = DeferredSend(send_with_retry(channel, _label="地震情報", **send_kwargs))
        timer.mark("prepare")            # 開始 → 送信の開始（主に地図の描画）

        if issue_type == "ScalePrompt" and max_scale_val >= 55:
            now_dt = datetime.now()
            cooldown_ok = (
                self._last_zencyu_time is None
                or (now_dt - self._last_zencyu_time).total_seconds() >= 900
            )
            if cooldown_ok:
                self._last_zencyu_time = now_dt
                async def _play_zencyu_delayed():
                    await asyncio.sleep(2.5)
                    await self.play_mp3("zencyu")
                    logger.info(f"zencyu.mp3 再生: maxScale={max_scale_val} ({max_scale_str})")
                self.bot.loop.create_task(_play_zencyu_delayed())
            else:
                remain = 900 - int((now_dt - self._last_zencyu_time).total_seconds())
                logger.debug(f"zencyu.mp3 クールダウン中 (あと{remain}秒)")

        # 読み上げ用の発生時刻（「8時20分頃」。分からなければ空）
        speak_time = ""
        if occur_time and "時" in occur_time and "分頃" in occur_time:
            try:
                speak_time = occur_time[occur_time.index("日") + 1:]
            except Exception:
                speak_time = ""

        tsunami_speak = ""
        tsunami_speak_map = {
            "MajorWarning": "現在、大津波警報を発表中です。",
            # 【2026-08-03 追加】Watch/Warning はまとめて「津波予報等を
            # 発表中」という控えめな表現にする（通知本文の変更と同じ理由）。
            "Warning":      "現在、津波予報等を発表中です。",
            "Watch":        "現在、津波予報等を発表中です。",
            "NonEffective": "この地震で、若干の海面変動があるかもしれませんが、被害の心配はありません。",
            "None":         "この地震による津波の心配はありません。",
        }
        if dom_tsunami in tsunami_speak_map:
            tsunami_speak = tsunami_speak_map[dom_tsunami]

        # 最大震度を観測した都道府県／地点（読み上げテンプレートのタグ用）。
        # 要件1: 震度速報の区域名はprefecture_map.jsonで都道府県名に変換し、
        # 重複を排除して読み上げる。
        # 要件3: 最大震度を観測した地点名を読み上げ文言に含める。
        max_addrs = points_by_scale.get(max_scale_val, [])
        if not max_addrs and max_scale_val == 45:
            # 46（推定5弱以上）は45と同階級として扱う
            max_addrs = points_by_scale.get(46, [])
        prefectures = []
        seen_pref = set()
        for addr in max_addrs:
            pref = PREFECTURE_MAP.get(addr)
            if not pref or pref in seen_pref:
                continue
            seen_pref.add(pref)
            prefectures.append(pref)
        pref_text = "、".join(prefectures) if prefectures else "調査中"
        max_addr_text = "、".join(max_addrs) if max_addrs else "調査中"

        values = {
            "情報名": title,
            "発生時刻": speak_time,
            "震源": name,
            "最大震度": max_scale_str,
            "深さ": depth_str,
            "マグニチュード": mag_str,
            "津波": tsunami_speak,
            "観測都道府県": pref_text,
            "最大震度観測地点": max_addr_text,
            "遠地地震文": "遠地地震がありました。" if is_volcano else "海外で規模の大きな地震がありました。",
        }
        if issue_type == "ScalePrompt":
            yomi_key = "QUAKE_SCALE_PROMPT"
        elif issue_type == "Destination":
            yomi_key = "QUAKE_DESTINATION"
        elif issue_type in ("ScaleAndDestination", "DetailScale"):
            yomi_key = "QUAKE_SCALE_DEST_STRONG" if max_scale_val >= 30 else "QUAKE_SCALE_DEST"
        elif issue_type == "Foreign":
            yomi_key = "QUAKE_FOREIGN"
        else:
            yomi_key = "QUAKE_OTHER"
        speak_text = _YOMI.render(yomi_key, values)

        if not skip_speech:
            await self.speak_local(speak_text)
            timer.mark("audio_queued")   # 開始 → 読み上げをキューへ積み終えるまで

        if not skip_speech:
            await self.play_quake_sound(data)

        # ── EWS（緊急警報放送）信号音 ──
        # 津波警報・大津波警報（津波注意報・津波予報は対象外）が発表・
        # 更新された際に、AFSK緊急警報信号音を鳴らす。CLIテスト実行時
        # (is_test=True) は実際の警報ではないため対象外とする。
        # 【2026-08 修正】同一の地震について複数回notify_quakeが呼ばれる
        # （ScalePrompt→Destination→DetailScale等）たびに毎回鳴っていた
        # バグを修正。_should_play_ews で「未再生、またはエスカレーション」
        # の場合のみ True を返す。
        if EWS_ENABLE and not is_test and dom_tsunami in ("Warning", "MajorWarning"):
            if self._should_play_ews(eq, hypo, dom_tsunami):
                await self._play_ews_signal(dom_tsunami)

        # ── 送信結果の回収（音声・EWS のあと） ──
        send_error = await pending_send.wait()
        if send_error is not None:
            record_delivery(False, "地震情報", str(send_error))
            raise send_error
        timer.send_done(pending_send)
        if not is_test:
            record_delivery(True, "地震情報")
            record_notification("地震情報", title, name_field)
            # 【2026-09-06 追加】Web Dashboardの地図・表での履歴閲覧
            # （/quake_map, /status/quake_history）向けに、record_notification
            # とは別に、緯度経度等を含む機械可読な1行をqtlbot.logへ追記する。
            # record_notificationはメモリ上のリングバッファ（最大50件、
            # Bot再起動でリセット）のため、qtlbot.logのローテーション込みの
            # 保持期間全体をカバーする履歴が必要な用途にはこちらを使う
            # （詳細はcore/quake_history_log.py参照）。
            quake_record = build_quake_record(data, title)
            if quake_record is not None:
                logger.info(format_quake_record_log_line(quake_record))

    async def _render_quake_gis_map(self, issue_type: str, points: list, latitude, longitude) -> list:
        """
        地震情報通知向けのGIS地図画像（PNG bytes）のリストを生成する
        （GIS地図描画機能、試験導入。core/gis_render.py参照）。0〜2枚を
        返す（呼び出し側は core.gis_discord.build_gis_message_kwargs()
        にそのまま渡せばよい）。

        - issue_type == "ScalePrompt"（震度速報）: points は区域単位
          （addrが core.gis_data の local_areas.geojson の区域名と一致
          する想定）のため、区域を震度で塗りつぶす（1枚のみ）。
        - それ以外の種別で points があれば、観測点単位（addrが
          stations.json の観測点名と一致する想定）とみなし、観測点
          ごとのマーカーを描画する。震度3以上の観測点が1件でもあれば、
          その周辺への拡大表示（1枚目）に加えて、震度3未満の場合と
          同じ拡大縮小方法（全観測点を見渡せる通常表示）の画像も
          2枚目として添付する（2026-09-18追加。「拡大表示しか無く
          全体像が分かりにくい」との指摘のため。震度3以上の観測点が
          無い場合は両者が同じ画像になるため1枚のみ返す）。
        - points が無くても、震源の緯度経度が有効であればバツ印のみの
          地図を返す（震度分布が不明な情報種別＝Destination等向け）。
        - 震源が日本国外（遠地地震に関する情報＝Foreign 等）の場合は、
          日本限定の区域データでは震源位置を表現できないため、世界の
          国境データを使う render_overseas_map に切り替える
          （2026-09-15追加、2026-09-26に地理院タイル重ね合わせを廃止し
          独自ベクター地図化。この場合は1枚のみ）。

        GIS_MAP_ENABLE=false・外部データ未取得・描画対象が何もない
        場合は空リストを返す（core.gis_render.render_shindo_map 参照）。
        """
        hypo_lonlat = None
        if latitude != -200 and longitude != -200:
            hypo_lonlat = (longitude, latitude)

        region_shindo = None
        station_shindo = None
        if points:
            shindo_map = {
                p.get("addr"): p.get("scale")
                for p in points
                if p.get("addr") and p.get("scale") is not None
            }
            # 【2026-10-02追加】震度速報に限らず、points がすべて区域単位
            # （isArea=True。Quake.One経由の「細分区域別の震度」等）の場合も
            # 区域の塗りつぶしにする（観測点名として扱うと一致せず描画されない）。
            # P2P地震情報では isArea=True は震度速報の points にのみ使われる。
            points_are_areas = all(p.get("isArea") for p in points)
            if issue_type == "ScalePrompt" or points_are_areas:
                region_shindo = shindo_map
            else:
                station_shindo = shindo_map

        # 【2026-10-16修正】震源が国外の場合も、震度の区域・観測点を渡す。従来は震源の
        # バツ印だけを描画していたため、カムチャツカ半島付近の地震の「各地の震度に関する
        # 情報」で、日本で観測した震度（観測点）が地図に一切描画されなかった。
        if hypo_lonlat and is_outside_japan_bbox(*hypo_lonlat):
            overseas = await asyncio.to_thread(
                render_overseas_map, hypo_lonlat,
                region_shindo=region_shindo, station_shindo=station_shindo,
            )
            return [overseas] if overseas else []

        primary = await asyncio.to_thread(
            render_shindo_map,
            region_shindo=region_shindo,
            station_shindo=station_shindo,
            hypocenter_lonlat=hypo_lonlat,
            show_region_icons=bool(region_shindo),
        )
        images = [primary] if primary else []

        has_strong_station = station_shindo and any(
            code >= _STATION_ZOOM_MIN_SHINDO for code in station_shindo.values()
        )
        if has_strong_station:
            normal_view = await asyncio.to_thread(
                render_shindo_map,
                station_shindo=station_shindo,
                hypocenter_lonlat=hypo_lonlat,
                station_zoom_priority=False,
            )
            if normal_view:
                images.append(normal_view)

        return images

    def _should_play_ews(self, eq: dict, hypo: dict, dom_tsunami: str) -> bool:
        """
        同一の地震について EWS 信号音を再度鳴らすべきかを判定する。

        P2P地震情報の各報（ScalePrompt/Destination/DetailScale等）は
        同一の地震でもレポートごとに異なる id を持ち、EEWのEventIDに
        相当する共通識別子が無い。そのため「発生時刻 + 震源地名」を
        簡易的な同一性キーとして使う（同一地震であれば通常この組は
        変化しない）。

        判定ルール:
        - このキーで一度もEWSを鳴らしていなければ True（初回は必ず鳴らす）
        - 既に鳴らした際の津波区分より今回の区分の方が深刻
          （Warning → MajorWarning 等）であれば True（エスカレーションは
          再度知らせる必要があるため）
        - それ以外（同一区分の繰り返し、または既にMajorWarning発表済みの
          ままWarning相当の更新が来た場合等）は False
        """
        event_key = f"{eq.get('time', '')}_{hypo.get('name', '')}"
        prev_grade = self._ews_last_grade_by_event.get(event_key)

        if prev_grade is None:
            self._ews_last_grade_by_event[event_key] = dom_tsunami
            return True

        try:
            prev_rank = TSUNAMI_GRADE_ORDER.index(prev_grade)
            curr_rank = TSUNAMI_GRADE_ORDER.index(dom_tsunami)
        except ValueError:
            # 未知の区分値の場合は安全側に倒して鳴らす
            self._ews_last_grade_by_event[event_key] = dom_tsunami
            return True

        if curr_rank < prev_rank:
            # 順位が若いほど深刻（MajorWarning=0 < Warning=1）
            self._ews_last_grade_by_event[event_key] = dom_tsunami
            logger.info(
                f"EWS: 同一地震({event_key})で津波区分がエスカレーション "
                f"({prev_grade} → {dom_tsunami}) のため再度信号音を再生します"
            )
            return True

        logger.debug(
            f"EWS: 同一地震({event_key})・区分据え置き "
            f"({prev_grade} → {dom_tsunami}) のため信号音の再生をスキップします"
        )
        return False

    async def _play_ews_signal(self, dom_tsunami: str) -> None:
        """
        core.ews_signal.generate_ews_pcm でメモリ上にPCMを生成し、
        外部ファイルへ一切出力せずそのまま再生する。
        PCM生成・再生とも重い処理ではないが、万一失敗しても
        notify_quake 本体の通知・読み上げ自体は既に完了しているため、
        例外はログに留め呼び出し元へは伝播させない。
        """
        try:
            pcm_bytes = generate_ews_pcm(
                region_key=EWS_REGION,
                blocks=EWS_BLOCKS,
                pre_tone_sec=EWS_PRETONE_SEC,
                post_tone_sec=EWS_POSTTONE_SEC,
            )
            logger.info(f"EWS信号音を再生します（domesticTsunami={dom_tsunami}, region={EWS_REGION}）")
            await self.play_ews_pcm(pcm_bytes, label=f"ews_{dom_tsunami}")
        except Exception:
            logger.error(f"EWS信号音の生成・再生でエラー:\n{traceback.format_exc()}")

    def _convert_jma_quake_to_p2p(self, data: dict) -> dict:
        """
        JMA形式の地震情報をP2P地震情報形式に変換する（プレースホルダー）。

        現時点で "_source": "JMA" を付与するデータ源が実装されていないため、
        本来は未到達コードだが、将来この経路が使われた際に AttributeError
        で notify_quake 全体がクラッシュしないよう、最低限のフォールバックを行う。
        """
        logger.warning(
            "_convert_jma_quake_to_p2p: JMA形式データの変換処理が未実装のため、"
            "受け取ったデータをそのまま返します（本来のP2P形式と構造が異なる可能性があります）"
        )
        return data

    async def play_quake_sound(self, data):
        issue_type = data.get("issue", {}).get("type", "Other")
        if issue_type == "ScalePrompt":
            await self.play_mp3("vxse51")
        elif issue_type == "Destination":
            await self.play_mp3("vxse52")
        else:
            await self.play_mp3("vxse53")

    @staticmethod
    def _build_intensity_list_text(points_by_scale: dict[int, list[str]],
                                    min_scale: int | None = None,
                                    points: list[dict] | None = None,
                                    collapse_scale: int | None = None,
                                    collapse_threshold: int = 10) -> str:
        """
        points_by_scale（{scale: [addr,...]}）から、
        「■ 震度○\n　地点1\n　地点2」形式のテキストブロックを、
        震度の高い順に連結して組み立てる。

        min_scale を指定すると、その震度未満の階級は出力しない
        （各地の震度に関する情報で「最大震度〜1階級下まで」に絞る用途）。

        collapse_scale で指定した震度階級（通常は「最大震度より1階級
        小さい震度」）の観測点数が collapse_threshold 件以上ある場合、
        通知文が過度に長くなるのを防ぐため、都道府県ごとに1地点だけを
        代表として選び、末尾に「（以下略）」を付けて省略する。
        この省略には points（P2P地震情報APIの生points配列、
        pref フィールドを含む）が必要なため、points が渡されない場合は
        省略処理を行わず全件表示する（安全側のフォールバック）。
        """
        from core.constants import SCALE_ORDER, INT_MAP

        # collapse_scale の観測点数が閾値以上の場合、都道府県ごとに
        # 1地点へ集約した addr リストを作る。それ以外の階級は
        # points_by_scale の値をそのまま使う。
        collapsed_addrs: dict[int, list[str]] = {}
        collapsed_note: dict[int, bool] = {}
        if (
            collapse_scale is not None
            and points
            and len(points_by_scale.get(collapse_scale, [])) >= collapse_threshold
        ):
            # pref（都道府県名）ごとに、最初に出現した1地点のaddrのみを残す。
            # 元データの順序を維持するため、辞書の挿入順をそのまま使う。
            pref_to_addr: dict[str, str] = {}
            for p in points:
                if p.get("scale") != collapse_scale:
                    continue
                pref = p.get("pref")
                addr = p.get("addr")
                if not pref or not addr:
                    continue
                if pref not in pref_to_addr:
                    pref_to_addr[pref] = addr
            collapsed_addrs[collapse_scale] = list(pref_to_addr.values())
            collapsed_note[collapse_scale] = True

        blocks = []
        for scale_val in SCALE_ORDER:
            if scale_val in collapsed_addrs:
                addrs = collapsed_addrs[scale_val]
            else:
                addrs = points_by_scale.get(scale_val)
            if not addrs:
                continue
            if min_scale is not None and scale_val < min_scale:
                continue
            label = INT_MAP.get(scale_val, str(scale_val))
            lines = [f"■ 震度{label}"]
            lines += [f"　{addr}" for addr in addrs]
            if collapsed_note.get(scale_val):
                lines.append("（以下略）")
            blocks.append("\n".join(lines))
        return "\n".join(blocks)
