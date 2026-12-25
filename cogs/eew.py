"""
cogs/eew.py
===========
緊急地震速報（EEW）専用の Cog。

【新設の経緯】
令和8年熊本地震では、緊急地震速報と地震情報（震度速報・各地の震度等）が
ほぼ同時に、かつ短時間に大量発生した。従来は両方が同じ QuakeEewCog・
同じ音声キューを共有していたため、片方の情報を読み上げ中にもう片方の
重要な情報が来ても、キューの末尾に積まれて再生が遅れる問題があった。

このCogは EEW（Wolfx WebSocket / P2P EEW WebSocket）のみを扱い、
地震情報（震度速報・各地の震度・P2P地震情報ポーリング）は
cogs/quake.py の QuakeInfoCog が別Cogとして扱う。
音声再生は cogs/audio_shared.py の AudioCog に委譲し（AudioClientMixin
経由）、両Cogが同じ音声キューを共有することで、優先度に基づいた
一貫した順序で再生されるようにする。

【この Cog が担当する機能】
- Wolfx WebSocket からの EEW（緊急地震速報）受信・通知・読み上げ・MP3再生
- P2P EEW WebSocket（緊急地震速報（警報）専用・常時稼働）
- EEW発生時の強震モニタ監視ループ（振動レベル・画像・MP3アラート）

【他モジュールとの依存関係】
- core.config      : 環境変数由来の設定値（チャンネルID・フィルター等）
- core.constants   : INT_MAP, SHINDO_COLORS, REGION_MAP
- core.helpers     : safe_int, safe_float, safe_bool, truncate_embed_description
- core.audio.AudioClientMixin : speak_local, play_mp3（AudioCog に委譲）
- core.ws_helpers  : ws_connect_loop（WebSocket自動再接続の共通ループ）
- core.kyoshin_shared : DualImageFetcher, fetch_vibration_level, shindo_to_color,
                        estimate_max_shindo_from_image（強震モニタ監視ループ用）
- core.gis_render.render_eew_warn_map / render_shindo_map : GIS地図描画
  （試験導入、2026-09-13〜。GIS_MAP_ENABLE=false・外部データ未取得時は
   Noneを返すのでその場合は画像添付を省略するだけでよい）
"""
import discord
from discord.ext import commands
import aiohttp
import json
import asyncio
import traceback
import time
from collections import OrderedDict
from datetime import datetime
import logging

from core.discord_send import DeferredSend, send_with_retry
from core import runtime_settings as rs  # 通知の ON/OFF は実行時の値を読む
from core.channels import resolve_channels
from core.config import (
    CHANNEL_IDS, EEW_CHANNEL_IDS, P2P_EEW_CHANNEL_IDS,
    KYOSHIN_CHANNEL_IDS, OTHER_CHANNEL_IDS,
    WOLFX_WSS,
    ENABLE_KYOSHIN,
    EEW_REGION_COLLAPSE_THRESHOLD,
    YOMI_EEW_FIRST_WARN, YOMI_EEW_FIRST_FORECAST, YOMI_EEW_UPDATE_WARN,
    YOMI_EEW_UPDATE_INTENSITY, YOMI_EEW_UPDATE_HYPO, YOMI_EEW_CANCEL,
    EEW_WAVE_CIRCLE_ENABLE, EEW_WAVE_CIRCLE_TIME_BASE, EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC,
    EEW_WAVE_TABLE_FILE, EEW_WAVE_TABLE_MODEL, EEW_WAVE_TABLE_DIR,
)
from core.constants import INT_MAP, SHINDO_COLORS, REGION_MAP, collapse_regions_if_needed
from core.yomiage import EEW_DEFAULTS, EEW_TAGS, TemplateSet, build_eew_values
from core.helpers import (
    safe_int, safe_float, safe_bool, truncate_embed_description,
    shindo_code_from_max_label,
)
from core.audio import AudioClientMixin
from core.notification_log import record_notification
from core.attribution import WOLFX_ATTRIBUTION
from core.delivery_stats import record_delivery
from core.metrics import NotifyTimer
from core.eew_history_log import build_eew_record, format_eew_record_log_line
from core.eew_convert import (
    convert_p2p_eew_to_wolfx, extract_alert_regions,
    build_forecast_groups, format_forecast_section, merge_forecast_groups,
    build_region_shindo_map, eew_warn_advisory_note, should_process_eew,
)
from core.gis_render import render_eew_warn_map, render_shindo_map, warmup_overseas_cache
from core.eew_wave import build_wave_overlay
from core.wave_table_model import get_wave_table, model_label
from core.gis_data import ensure_gis_data_ready
from core.gis_discord import build_gis_message_kwargs
from core.ws_helpers import ws_connect_loop

logger = logging.getLogger("QTLBot")

# EEW第一報からの強震モニタ通知の最長時間（秒）。最終報・キャンセル報が届かなくても解除する
EEW_MONITOR_MAX_SEC = 300



# 読み上げテンプレート（.env.yomiage。未設定・書式ミスは従来の文言）。
# 設定ミスの警告はモジュール読み込み時に1回だけ出る。
_YOMI = TemplateSet(
    EEW_DEFAULTS, EEW_TAGS,
    {
        "EEW_FIRST_WARN": YOMI_EEW_FIRST_WARN,
        "EEW_FIRST_FORECAST": YOMI_EEW_FIRST_FORECAST,
        "EEW_UPDATE_WARN": YOMI_EEW_UPDATE_WARN,
        "EEW_UPDATE_INTENSITY": YOMI_EEW_UPDATE_INTENSITY,
        "EEW_UPDATE_HYPO": YOMI_EEW_UPDATE_HYPO,
        "EEW_CANCEL": YOMI_EEW_CANCEL,
    },
    warn=logger.warning,
)


def _set_eew_footer(embed: discord.Embed, source: str, is_test: bool) -> None:
    """Wolfx 由来の入手元表示と、テスト通知の注記をフッターに付ける。"""
    notes = []
    if source == "wolfx":
        notes.append(WOLFX_ATTRIBUTION)
    if is_test:
        notes.append("※これはテスト通知です。")
    if notes:
        embed.set_footer(text="\n".join(notes))


class EewCog(commands.Cog, AudioClientMixin):
    """緊急地震速報（EEW）を扱う Cog。"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # ── チャンネル（on_ready で解決） ──
        self.channel         = None
        self.eew_channel     = None
        self.p2p_eew_channel = None
        self.kyoshin_channel = None
        self.other_channel   = None

        # ── HTTPセッション（この Cog 専用。強震モニタ画像取得に使用） ──
        self.session: aiohttp.ClientSession | None = None
        self.headers = {"Accept-Encoding": "identity"}

        # ソースごと（wolfx / p2p_eew）に、EventIDごとの最大Serialを
        # 個別に記録する。あくまで「同一ソースからの重複/逆行メッセージ」
        # を弾くための管理であり、ソースをまたいだ重複排除には使わない。
        #
        # 【2026-08-23 修正の経緯】
        # 以前はソースをまたいだ単一の辞書 {event_id: max_serial} を
        # Wolfx・P2P両方のハンドラで共有していた。これは「同じEventIDの
        # EEWを両ソースがほぼ同時に配信してきた場合の二重通知防止」を
        # 意図した設計だったが、実際にはWolfxとP2P地震情報は同一の
        # EventIDに対して独立にSerial番号を採番しており、両者の値は
        # 対応しない（例: 実際の茨城県南部の地震で、Wolfx側がSerial=2に
        # 進んだ直後にP2P側のSerial=1が届いたところ、共有辞書の
        # 「既知の最大Serial=2」より小さいとみなされ「重複/逆行」として
        # 弾かれてしまい、以降そのイベントのP2P EEWが一切通知されなく
        # なるという実害が発生した）。
        #
        # ソースごとに辞書を分離することで、各ソース内部での重複/逆行
        # メッセージの抑制（本来の目的）は維持しつつ、一方のソースの
        # 採番が他方の処理を誤って抑制する問題を解消する。
        self.eew_max_serial_seen: dict[str, dict[str, int]] = {
            "wolfx": {}, "p2p_eew": {},
        }
        # 【2026-10-16】取得元ごとの「通知済みキャンセル報のEventID」。キャンセル報は
        # 直前の報と同じSerialで届くため、Serialの大小ではなくEventIDで重複を抑制する
        # （core.eew_convert.should_process_eew 参照）。
        self.eew_cancelled_seen: dict[str, OrderedDict] = {
            "wolfx": OrderedDict(), "p2p_eew": OrderedDict(),
        }
        self.recent_eews: dict = {}
        self.recent_eews_max_size = 50
        self.last_eew_data = None
        self.last_eew_event_id = None  # !status 等からの参照互換用

        # ── EventID単位の警報対象地域・状態管理 ──
        # 複数のEEWが同時進行しているとき、last_eew_data / last_warn_areas /
        # audio_flags を単一の値で共有すると別のEEW同士で状態が混線してしまう
        # ため、EventIDをキーにした辞書で独立管理する。
        # cumulative_warn_areas: そのEEWで過去に一度でも警報(Type=="警報")対象
        #   になった地域名（REGION_MAP変換後）の累積セット。予想震度の
        #   発表・未発表の入れ替わりで一時的に要素が欠けても、このセットが
        #   縮小することはなく、常に「今までで一番広い範囲」を保持する。
        self.eew_state: dict[str, dict] = {}
        self._eew_state_max_size = 50
        # 【2026-10-27追加】EventIDごとの「直近の（キャンセル報ではない）報」の震源要素。
        # キャンセル報の地図描画用。recent_eews / eew_state は300秒で破棄され、
        # recent_eews はキャンセル報のdataで上書きもされるため、別に保持する。
        self._last_eew_report: dict[str, dict] = {}
        self.monitored_event_id = None
        # 【2026-10-05】EEW発表中の強震モニタ・振動レベル通知は KyoshinMonitorCog に集約した
        # （monitored_event_id を見て通知する）。このタスクは、最終報・キャンセル報が届かない場合に
        # EEW_MONITOR_MAX_SEC 秒で monitored_event_id を解除するだけの軽量なタイマー。
        self.eew_monitor_timeout_task: asyncio.Task | None = None
        # 【2026-10-01追加】Wolfx WebSocket 接続ループのタスク。on_ready は
        # Discordゲートウェイの再接続（セッション無効化後の再IDENTIFY等）の
        # たびに再発火することがあり、ガード無しだとその都度接続ループが
        # 増殖して Wolfx への多重接続・EEWの多重処理になるため、タスクを保持して
        # 二重起動を防ぐ（他Cogの on_ready と同じ方式）。
        self._wolfx_ws_task: asyncio.Task | None = None

        # ── 受信統計（!status 用） ──
        self._last_recv: dict[str, datetime | None] = {
            "wolfx":   None,
            "p2p_eew": None,
        }
        self._recv_count: dict[str, int] = {k: 0 for k in self._last_recv}

        # ── Wolfx 接続状態管理 ──
        self._wolfx_last_recv: datetime | None = None
        self._wolfx_last_eew_recv: datetime | None = None
        self._wolfx_last_heartbeat: float | None = None
        self._wolfx_ws_alive: bool = False
        self._wolfx_heartbeat_timeout_warned: bool = False

    # ===============================
    # Cog起動・終了
    # ===============================

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            headers=self.headers,
            timeout=aiohttp.ClientTimeout(total=30, connect=10, sock_read=20),
            connector=aiohttp.TCPConnector(limit=50, ttl_dns_cache=300),
        )
        logger.info("EewCog: aiohttp セッションを作成しました")
        await ensure_gis_data_ready(self.session, "EewCog")
        # 【2026-10-03追加】海外・遠方の震源のEEWで、最初の海外向け地図の描画が
        # 国境データの読み込み（数秒）でイベントループを塞がないよう、起動時に
        # 別スレッドで事前に読み込む（失敗しても起動は続行する）。
        await asyncio.to_thread(warmup_overseas_cache)

    async def cog_unload(self):
        for bg_task in (self.eew_monitor_timeout_task, self._wolfx_ws_task):
            if bg_task and not bg_task.done():
                bg_task.cancel()

        if self.session and not self.session.closed:
            await self.session.close()
            logger.info("EewCog: aiohttp セッションを閉じました")

    @commands.Cog.listener()
    async def on_ready(self):
        self.channel         = resolve_channels(self.bot, CHANNEL_IDS)
        self.eew_channel     = resolve_channels(self.bot, EEW_CHANNEL_IDS, self.channel)
        self.other_channel   = resolve_channels(self.bot, OTHER_CHANNEL_IDS, self.channel)
        self.p2p_eew_channel = resolve_channels(self.bot, P2P_EEW_CHANNEL_IDS, self.eew_channel)
        self.kyoshin_channel = resolve_channels(self.bot, KYOSHIN_CHANNEL_IDS, self.other_channel)

        if self._wolfx_ws_task is None or self._wolfx_ws_task.done():
            self._wolfx_ws_task = self.bot.loop.create_task(self.connect_eew_ws())

        # P2P地震情報（code=556, EEW）の受信は core.p2p_ws_hub.P2PWebSocketHub
        # が一元管理する接続から配信される（bot.py 側で hub.register("eew", ...)
        # により self.handle_p2p_eew が登録される）。このCog自身では
        # WebSocket接続を保持しない。

        logger.info("EewCog: on_ready 完了")

    def _reset_wolfx_ws_state(self):
        """Wolfx WebSocket 接続状態をリセット（再接続時に呼び出し）"""
        self._wolfx_last_heartbeat = None
        self._wolfx_last_recv = None
        self._wolfx_last_eew_recv = None
        self._wolfx_ws_alive = False
        self._wolfx_heartbeat_timeout_warned = False

    # ===============================
    # WebSocket（Wolfx EEW）
    # ===============================
    async def connect_eew_ws(self):
        async def _handle(ws):
            self._reset_wolfx_ws_state()

            async for msg in ws:
                try:
                    data = json.loads(msg)
                    msg_type = data.get("type", "").lower()

                    # heartbeat packet: WebSocket alive signal
                    if msg_type == "heartbeat":
                        self._wolfx_last_heartbeat = time.monotonic()
                        self._wolfx_ws_alive = True
                        self._wolfx_heartbeat_timeout_warned = False
                        logger.debug(f"Wolfx heartbeat received (ts={data.get('timestamp')})")
                        continue

                    # EEW packet
                    if msg_type != "jma_eew":
                        continue

                    event_id = data.get("EventID")
                    serial   = int(data.get("Serial", 0))
                    now = datetime.now()
                    self._wolfx_last_recv = now
                    self._wolfx_last_eew_recv = now
                    self._wolfx_ws_alive = True
                    self._wolfx_heartbeat_timeout_warned = False
                    self._last_recv["wolfx"] = self._wolfx_last_recv
                    self._recv_count["wolfx"] += 1
                    logger.info(f"EEW 検知: EventID={event_id} Serial={serial}")
                    wolfx_seen = self.eew_max_serial_seen["wolfx"]
                    is_cancel = bool(data.get("isCancel", False))
                    if should_process_eew(wolfx_seen, self.eew_cancelled_seen["wolfx"],
                                          event_id, serial, is_cancel):
                        if is_cancel:
                            logger.info(f"EEW キャンセル報を検知: EventID={event_id} Serial={serial}")
                        await self.notify_eew(data, source="wolfx")
                    else:
                        logger.debug(
                            f"EEW 重複/逆行のためスキップ: EventID={event_id} "
                            f"Serial={serial} (既知の最大Serial={wolfx_seen.get(event_id, 0)})"
                        )
                except Exception:
                    logger.error(f"EEW 処理エラー:\n{traceback.format_exc()}")

        await ws_connect_loop(
            self.bot.is_closed, WOLFX_WSS, "Wolfx EEW", _handle,
            on_disconnect=self._reset_wolfx_ws_state,
        )

    # ===============================
    # WebSocket（P2P地震情報 code=556, ハブ経由）
    # ===============================
    async def handle_p2p_eew(self, data: dict) -> None:
        """
        core.p2p_ws_hub.P2PWebSocketHub から code=556（緊急地震速報（警報））
        のメッセージを受け取るハンドラ。

        【移行前との違い】
        以前はこのCog自身が P2P_WSS への WebSocket 接続を保持し
        （connect_p2p_eew_ws）、受信ループの中で code フィルタリングも
        行っていた。WebSocket移行により、接続・code フィルタリング・
        重複排除（id/_idベース）は core.p2p_ws_hub.P2PWebSocketHub が
        一元的に行うようになったため、このメソッドは「556のデータを
        受け取った後の処理」のみを担当する。
        """
        try:
            wolfx_data = self._convert_p2p_eew_to_wolfx(data)
            if not wolfx_data:
                return
            event_id = wolfx_data.get("EventID")
            serial   = wolfx_data.get("Serial", 1)
            self._last_recv["p2p_eew"] = datetime.now()
            self._recv_count["p2p_eew"] += 1
            logger.info(f"P2P EEW 検知: EventID={event_id} Serial={serial}")
            p2p_seen = self.eew_max_serial_seen["p2p_eew"]
            is_cancel = bool(wolfx_data.get("isCancel", False))
            if should_process_eew(p2p_seen, self.eew_cancelled_seen["p2p_eew"],
                                  event_id, serial, is_cancel):
                if is_cancel:
                    logger.info(f"P2P EEW キャンセル報を検知: EventID={event_id} Serial={serial}")
                await self.notify_eew(wolfx_data, source="p2p_eew")
            else:
                logger.debug(
                    f"P2P EEW 重複/逆行のためスキップ: EventID={event_id} "
                    f"Serial={serial} (既知の最大Serial={p2p_seen.get(event_id, 0)})"
                )
        except Exception:
            logger.error(f"P2P EEW メッセージ処理エラー:\n{traceback.format_exc()}")

    def _convert_p2p_eew_to_wolfx(self, p2p_data: dict) -> dict | None:
        """
        P2P地震情報の緊急地震速報（code=556）を Wolfx 形式に変換する。

        実装本体は core.eew_convert.convert_p2p_eew_to_wolfx に切り出した
        （2026-08 リファクタリング。cogs/eew.py の肥大化対策として、
        Cogの状態に依存しない純粋な変換ロジックをモジュール分割した）。
        呼び出し方法・戻り値の仕様は変更していない。フィールド仕様の
        詳細コメントは core/eew_convert.py 側を参照。
        """
        return convert_p2p_eew_to_wolfx(p2p_data)

    # ===============================
    # 警報対象地域の累積管理
    # ===============================
    def _extract_alert_regions(self, data: dict) -> set:
        """
        Wolfx形式のEEWデータから、警報(Type in ("警報","到達済"))対象の
        地域名（REGION_MAP変換後）の集合を抽出する。

        実装本体は core.eew_convert.extract_alert_regions に切り出した
        （2026-08 リファクタリング）。
        """
        return extract_alert_regions(data, REGION_MAP)

    # キャンセル報の地図に使う「直近の報」を保持する時間（秒）。recent_eews の300秒より長く取り、
    # キャンセル報がやや遅れて届いても震源を描けるようにする。
    _LAST_REPORT_TTL_SEC = 1800

    def _remember_last_eew_report(self, event_id, data: dict, serial: int, now: float) -> None:
        """
        キャンセル報ではない報を受けるたびに、EventIDごとの直近の震源要素を保持する。
        Serial が保持中のものより小さい（順序が前後して届いた）報では上書きしない。
        """
        if not event_id:
            return
        self._last_eew_report = {
            eid: v for eid, v in self._last_eew_report.items()
            if now - v["at"] < self._LAST_REPORT_TTL_SEC
        }
        prev = self._last_eew_report.get(event_id)
        if prev is not None and serial < prev["serial"]:
            return
        while event_id not in self._last_eew_report and len(self._last_eew_report) >= self.recent_eews_max_size:
            oldest = min(self._last_eew_report, key=lambda eid: self._last_eew_report[eid]["at"])
            del self._last_eew_report[oldest]

        lat = data.get("Latitude", -200)
        lon = data.get("Longitude", -200)
        has_coord = (
            isinstance(lat, (int, float)) and isinstance(lon, (int, float))
            and lat != -200 and lon != -200
        )
        self._last_eew_report[event_id] = {
            "serial": serial,
            "at": now,
            "lonlat": (lon, lat) if has_coord else None,
            "is_plum": bool(data.get("isAssumption", False)),
        }

    def _update_cumulative_warn_areas(self, event_id: str, data: dict, now: float) -> set:
        """
        EventIDごとに、警報対象地域の「これまでで一番広い範囲」を保持・更新する。

        WarnArea は予想震度の発表・未発表の切り替わりで要素が増減することが
        あり、単純に「今回のdataだけ」を見て通知本文を作ると対象地域が
        減ったように見えてしまう。そこで、一度でも警報対象になった地域は
        そのEEW（EventID）が終息するまで保持し続け、常に累積の和集合を返す。
        """
        state = self.eew_state.setdefault(event_id, {
            "cumulative_warn_areas": set(),
            "last_warn_areas": set(),
            "audio_flags": {"warning": False, "int3": False, "first": False, "final": False, "cancel": False},
            "audio_warn_areas": set(),
            "prev_data": None,
        })
        state["_touched"] = now

        current_regions = self._extract_alert_regions(data)
        state["cumulative_warn_areas"] |= current_regions
        return state["cumulative_warn_areas"]

    @staticmethod
    def _build_wave_overlay(data: dict, is_test: bool):
        """
        P波・S波の円（core.eew_wave.WaveOverlay）を作る。走時表が無い・円が描けない場合は None。
        走時表の初回読み込みを含むため、asyncio.to_thread から呼ぶこと。
        """
        return build_wave_overlay(
            data,
            get_wave_table(EEW_WAVE_TABLE_MODEL, EEW_WAVE_TABLE_FILE, EEW_WAVE_TABLE_DIR),
            basis=EEW_WAVE_CIRCLE_TIME_BASE,
            max_elapsed=EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC,
            test_mode=is_test,
            label=model_label(EEW_WAVE_TABLE_MODEL),
        )

    async def notify_eew(self, data, is_test=False, channel_override=None,
                         start_monitor=True, source: str = "wolfx"):
        """
        EEW を Discord に通知する。

        Parameters
        ----------
        source : EEW の取得元。チャンネル選択に使用。
            "wolfx"   → eew_channel
            "p2p_eew" → p2p_eew_channel
        channel_override : 明示的にチャンネルを指定する場合（後方互換）
        """
        _source_channel_map = {
            "wolfx":   self.eew_channel,
            "p2p_eew": self.p2p_eew_channel,
        }
        channel = channel_override or _source_channel_map.get(source, self.eew_channel) or self.channel
        if not channel:
            return
        if not rs.get("EEW_ENABLE") and not is_test:
            return                      # EEW の通知を止める設定（EEW_ENABLE=false）

        # 購読通知（/qtl_notify）。速報性を優先し、Embed・地図の生成より前に別タスクで始める。
        # 訓練報・テスト通知は対象外。SubscribeCog が無効・未登録なら何もしない。
        # Wolfx 由来の情報は購読の仕組みで配信しない（利用規約の「独立した配信サービス」対策）。
        # 購読へ渡すのは、P2P地震情報から独自に取得した EEW（警報）だけ。
        if source == "p2p_eew" and not is_test and not data.get("isTraining"):
            try:
                _sub_cog = self.bot.get_cog("SubscribeCog")
                if _sub_cog is not None:
                    _sub_cog.schedule_eew(data, channel)
            except Exception:
                logger.error(f"購読通知の起動に失敗:\n{traceback.format_exc()}")

        # 通知の遅延の計測（処理の開始を基準にする。テスト通知は記録しない）
        timer = NotifyTimer("eew", enabled=not is_test, published_text=data.get("AnnouncedTime"))

        try:
            event_id = data.get("EventID")
            serial = int(data.get("Serial", 1))
            is_final = data.get("isFinal", False)
            is_cancel = data.get("isCancel", False)

            now = datetime.now().timestamp()

            # ===============================
            # LRU キャッシュ管理（メモリリーク対策）
            # ===============================
            self.recent_eews = {
                eid: (d, t) for eid, (d, t) in self.recent_eews.items()
                if now - t < 300
            }

            while len(self.recent_eews) >= self.recent_eews_max_size:
                oldest_eid = min(
                    self.recent_eews.keys(),
                    key=lambda eid: self.recent_eews[eid][1]
                )
                logger.debug(f"recent_eews LRU削除: {oldest_eid} (最大数{self.recent_eews_max_size}に達した)")
                del self.recent_eews[oldest_eid]

            self.recent_eews[event_id] = (data, now)

            # ===============================
            # EventID単位の累積警報対象地域を更新
            # ===============================
            self.eew_state = {
                eid: st for eid, st in self.eew_state.items()
                if eid in self.recent_eews
            }
            while len(self.eew_state) >= self._eew_state_max_size:
                oldest_eid = min(
                    self.eew_state.keys(),
                    key=lambda eid: self.eew_state[eid].get("_touched", 0)
                )
                del self.eew_state[oldest_eid]

            cumulative_warn_areas = self._update_cumulative_warn_areas(event_id, data, now)
            if not is_cancel:
                self._remember_last_eew_report(event_id, data, serial, now)

            if start_monitor and serial == 1 and self.monitored_event_id is None and ENABLE_KYOSHIN:
                self.monitored_event_id = event_id
                if self.eew_monitor_timeout_task:
                    self.eew_monitor_timeout_task.cancel()
                self.eew_monitor_timeout_task = asyncio.create_task(self._eew_monitor_timeout(event_id))
                logger.info(f"EEW 第一報検知 → 強震モニタ通知（KyoshinMonitorCog）に切り替え (EventID={event_id})")

            if is_cancel:
                origin_time = data.get("OriginTime", "不明")
                title = "緊急地震速報 (キャンセル報)"
                if is_test:
                    title = "【テスト】" + title

                embed = discord.Embed(title=title, color=0x00FF00, timestamp=datetime.now())
                # P2P地震情報のキャンセル報は発生時刻を含まない（"不明"になる）ため、その場合は省く
                origin_line = f"**発生時刻： {origin_time}**\n" if origin_time != "不明" else ""
                embed.description = f"{origin_line}先程の緊急地震速報はキャンセルされました。"
                _set_eew_footer(embed, source, is_test)

                # 【2026-10-27追加】同じEventIDの直近の報（キャンセル報の直前に発表された報）の
                # 震源要素で、震源のバツ印（PLUM法はドーナツ）だけの地図を描画する。
                # 地域ごとの予想震度・警報地域の塗りつぶしは行わない（取り消された速報の
                # 塗り分けを残すと誤解を招くため）。保持している報が無い（起動前の報・
                # 保持期限切れ）、または震源の座標が無い場合は、地図なしで通知する。
                gis_images = []
                last_report = self._last_eew_report.get(event_id)
                if last_report and last_report["lonlat"]:
                    gis_images.append(await asyncio.to_thread(
                        render_shindo_map,
                        region_shindo=None,
                        hypocenter_lonlat=last_report["lonlat"],
                        is_plum=last_report["is_plum"],
                        enlarge_hypocenter_mark=True,
                    ))
                # 【2026-12-06 修正】通常報と同じく、送信は背景で先に開始し、読み上げ・キャンセル音は
                # 送信の成否・遅延に左右されないようにする（送信結果は音声のあとで回収）。
                pending_send = DeferredSend(send_with_retry(channel, _label="EEW", **build_gis_message_kwargs(gis_images, embed)))
                if event_id == self.monitored_event_id:
                    self.monitored_event_id = None
                    if self.eew_monitor_timeout_task:
                        self.eew_monitor_timeout_task.cancel()
                try:
                    # キャンセル報の読み上げ（EEW_CANCEL。警報の読み上げと同じ高優先度）
                    await self.speak_local(
                        _YOMI.render("EEW_CANCEL", build_eew_values(data, [])), 1
                    )
                    # キャンセル音（eewC）。play_eew_sound にキャンセル用の分岐があるが、
                    # ここで return するため従来は到達しない死んだコードだった
                    await self.play_eew_sound(data)
                finally:
                    send_error = await pending_send.wait()
                if send_error is not None:
                    record_delivery(False, "EEW", str(send_error))
                    raise send_error
                if not is_test:
                    record_delivery(True, "EEW")
                    record_notification("EEW", title, data.get("Hypocenter", ""))
                return

            summary_embed = None   # 複数EEW中のまとめ Embed（本体 Embed の前に送る）
            if len(self.recent_eews) > 1:
                embed_summary = discord.Embed(title="複数の緊急地震速報が発表されています", color=0xFF0000, timestamp=datetime.now())
                embed_summary.set_footer(text=WOLFX_ATTRIBUTION)
                summary_desc = ""
                sorted_eews = sorted(self.recent_eews.items(), key=lambda x: x[1][1])
                merged_warn_regions = set()
                any_warn = False
                max_warn_shindo_code = None
                for eid, (old_data, _) in sorted_eews:
                    title_text = old_data.get('Title', '緊急地震速報')
                    s = int(old_data.get("Serial", 1))
                    f = old_data.get("isFinal", False)
                    serial_text = "最終報" if f else f"第{s}報"
                    hypo = old_data.get("Hypocenter", "不明")
                    max_int = old_data.get("MaxIntensity", "不明")

                    if old_data.get("isAssumption", False):
                        mag = "推定なし"
                    else:
                        mag = old_data.get("Magnitude") or old_data.get("Magunitude") or "不明"

                    depth_text = str(old_data.get("Depth", "不明")).replace("km", "").strip()
                    depth_display = "推定なし" if old_data.get("isAssumption", False) else f"約{depth_text}km"

                    summary_desc += f"**{title_text} ({serial_text})**\n震源地: {hypo} / 予想最大震度: {max_int} / M{mag} / 深さ: {depth_display}\n\n"

                    if old_data.get("isWarn"):
                        any_warn = True
                        # 複数EEW中、警報が発表されているものの予想最大震度の
                        # うち最も大きい値を注意喚起文の判定に使う（安全側）。
                        warn_code = shindo_code_from_max_label(max_int)
                        if warn_code is not None and (
                            max_warn_shindo_code is None or warn_code > max_warn_shindo_code
                        ):
                            max_warn_shindo_code = warn_code
                    eid_state = self.eew_state.get(eid)
                    if eid_state:
                        merged_warn_regions |= eid_state["cumulative_warn_areas"]
                    else:
                        merged_warn_regions |= self._extract_alert_regions(old_data)

                notes = []
                if any_warn:
                    notes.append(eew_warn_advisory_note(max_warn_shindo_code))
                    if any(
                        safe_bool(d.get("isSea", False)) and safe_float(
                            d.get("Magnitude") or d.get("Magunitude") or 0
                        ) >= 6.8 and safe_int(str(d.get("Depth", "999")).replace("km", "").strip()) <= 151
                        for _, (d, _) in sorted_eews if not d.get("isAssumption", False)
                    ):
                        notes.append("**⚠ 念の為海岸から離れてください**")
                if notes:
                    summary_desc += "\n".join(notes) + "\n"

                if merged_warn_regions:
                    summary_desc += "\n**【強い揺れが予想される地域】**\n"
                    for region in sorted(merged_warn_regions):
                        summary_desc += f"■ {region}　"

                # 【2026-08-27 追加】単一EEW通知と同様、地域ごとの予想震度も
                # 「強い揺れが予想される地域」の下に表示する。複数EEWを
                # 横断してマージし、同じ地域が複数のEEWで異なる予想震度に
                # なっている場合はより大きい方を採用する（merge_forecast_groups参照）。
                warn_areas_list = [
                    (d.get("WarnArea", []), d.get("isAssumption", False))
                    for _, (d, _) in sorted_eews
                ]
                merged_forecast_groups = merge_forecast_groups(warn_areas_list, INT_MAP)
                summary_desc += format_forecast_section(merged_forecast_groups, INT_MAP)

                # Discord API の制限（4096文字）に対応した正確な切り詰め
                # （単一EEW通知のdescriptionと同様。複数EEW×地域ごとの
                # 予想震度は行数が非常に多くなり得るため必須）
                summary_desc = truncate_embed_description(
                    summary_desc.strip(),
                    max_chars=4096,
                    suffix="\n\n（地域が多いため一部省略）"
                )
                embed_summary.description = summary_desc
                summary_embed = embed_summary   # 送信は本体 Embed と合わせて背景で行う（下の DeferredSend）

            title_text = data.get('Title', '緊急地震速報')
            serial_text = "最終報" if is_final else f"第{serial}報"
            title = f"{title_text} ({serial_text})"
            if is_test:
                title = "【テスト】" + title

            origin_time = data.get("OriginTime", "不明")
            hypo = data.get("Hypocenter", "不明")
            is_plum = data.get("isAssumption", False)

            if is_plum:
                hypo += " (※PLUM法による予測)"
                mag = "推定なし"
                depth_str = "推定なし"
                depth = -1
            else:
                mag = data.get("Magnitude") or data.get("Magunitude") or "不明"
                depth_str = str(data.get("Depth", "不明")).replace("km", "").strip()
                depth = safe_int(depth_str)

            max_int_str = data.get("MaxIntensity", "不明")
            # 「5弱以上」等、末尾に「以上」が付く表記（P2Pの scaleTo=99 由来）も
            # 元の階級のコードとして扱う（2026-09-22。色・注意喚起文の取りこぼし防止）
            max_int_val = shindo_code_from_max_label(max_int_str)
            color = SHINDO_COLORS.get(max_int_val, 0x62626B)

            embed = discord.Embed(title=title, color=color, timestamp=datetime.now())

            if is_plum:
                depth_display = depth_str
            elif depth == 0:
                depth_display = "ごく浅い"
            else:
                depth_display = f"約{depth_str}km"

            description = (
                f"**発生時刻： {origin_time}**\n"
                f"**震源地： {hypo}**\n"
                f"**予想最大震度： {max_int_str}**\n"
                f"**マグニチュード： M{mag}**\n"
                f"**深さ： {depth_display}**"
            )

            notes = []
            if data.get("isWarn"):
                notes.append(eew_warn_advisory_note(max_int_val))

            if not is_plum:
                is_sea = safe_bool(data.get("isSea", False))
                if is_sea and safe_float(mag) >= 6.8 and safe_int(depth) <= 151:
                    notes.append("**⚠念の為海岸から離れてください。**")

                if safe_int(depth) >= 151:
                    notes.append("**⚠震源が深いため、遠方でも揺れる可能性があります。**")

            if notes:
                description += "\n\n" + "\n".join(notes)

            warn_areas = data.get("WarnArea", [])
            if cumulative_warn_areas:
                display_regions = collapse_regions_if_needed(
                    cumulative_warn_areas, EEW_REGION_COLLAPSE_THRESHOLD
                )
                description += "\n\n**【強い揺れが予想される地域】**\n"
                for region in display_regions:
                    description += f"■ {region}　"

            if warn_areas:
                is_assumption = data.get("isAssumption", False)
                forecast_groups = build_forecast_groups(warn_areas, INT_MAP, is_assumption=is_assumption)
                description += format_forecast_section(forecast_groups, INT_MAP)

            description = truncate_embed_description(
                description,
                max_chars=4096,
                suffix="\n\n（地域が多いため一部省略）"
            )

            embed.description = description
            _set_eew_footer(embed, source, is_test)

            # ── GIS地図描画（試験導入、2026-09-13〜） ──
            # isWarn（警報）の場合は発表地域（cumulative_warn_areas。
            # REGION_MAP変換後の府県予報区名、上記【強い揺れが予想される
            # 地域】と同じ集合）を塗りつぶし。それ以外（予報）の場合は
            # 地域ごとの予想震度（WarnAreaのShindo1/2、REGION_MAP変換前の
            # 生の地域名）で塗り分ける。震源はどちらもバツ印（PLUM法の
            # 場合はドーナツ）。GIS_MAP_ENABLE=false・外部データ未取得・
            # 描画対象が何もない場合は各render関数がNoneを返すので、
            # その場合は画像添付自体を単に省略する。
            lat = data.get("Latitude", -200)
            lon = data.get("Longitude", -200)
            hypo_lonlat = (lon, lat) if lat != -200 and lon != -200 else None

            #
            # 【2026-09-22 変更】警報（isWarn）の場合は、発表地域の地図に
            # 加えて、地域ごとの予想震度の地図（予報と同じ描画）も2枚目として
            # 添付する。震源のバツ印は表示範囲に応じて1.5〜2.0倍に拡大して
            # 描画する（enlarge_hypocenter_mark / core.gis_render._zoom_mark_scale）。
            region_shindo = (
                build_region_shindo_map(warn_areas, INT_MAP, is_assumption=is_plum,
                                        known_names=REGION_MAP)
                if warn_areas else None
            )

            # 【2026-10-30追加】P波・S波の円（予報円）。EEW_WAVE_CIRCLE_ENABLE=true のときだけ。
            # 全EEW画像に同じ円を重ねる。仮定震源要素（PLUM法）・震源不明・深さ不明・
            # 経過秒数が上限超え・走時表が無い場合は None（円なし）。走時表の初回読み込みと
            # 計算はイベントループを止めないようスレッドで行う。計算の失敗で通知を止めない。
            wave_overlay = None
            if EEW_WAVE_CIRCLE_ENABLE and hypo_lonlat and not is_plum:
                try:
                    wave_overlay = await asyncio.to_thread(
                        self._build_wave_overlay, data, is_test,
                    )
                except Exception:
                    logger.error("EEW波面円の計算エラー（円なしで続行します）", exc_info=True)
            gis_images = []
            if data.get("isWarn"):
                gis_images.append(await asyncio.to_thread(
                    render_eew_warn_map,
                    warn_region_names=cumulative_warn_areas,
                    hypocenter_lonlat=hypo_lonlat,
                    is_plum=is_plum,
                    wave_overlay=wave_overlay,
                ))
                # 地域別震度が無い場合、render_shindo_map は震源のみの地図に
                # なり1枚目と重複するため、描画自体を行わない。
                if region_shindo:
                    gis_images.append(await asyncio.to_thread(
                        render_shindo_map,
                        region_shindo=region_shindo,
                        hypocenter_lonlat=hypo_lonlat,
                        is_plum=is_plum,
                        enlarge_hypocenter_mark=True,
                        wave_overlay=wave_overlay,
                    ))
            else:
                gis_images.append(await asyncio.to_thread(
                    render_shindo_map,
                    region_shindo=region_shindo,
                    hypocenter_lonlat=hypo_lonlat,
                    is_plum=is_plum,
                    enlarge_hypocenter_mark=True,
                    wave_overlay=wave_overlay,
                ))

            # 【2026-12-06 修正】Discord への送信は背景で先に開始し、読み上げ・効果音は送信を
            # 待たずに進める。以前は「送信 → 音声」の直列で、送信が最終的に失敗すると例外で
            # 末尾の except に飛び、読み上げ・効果音が丸ごとスキップされていた（Discord 障害・
            # 回線の部分断のとき、受信できているのに警報音声だけ鳴らない）。再送や discord.py
            # のタイムアウトの間も音声が待たされていた。送信結果は音声のあとで回収し、失敗なら
            # 従来どおり記録して再送出する（呼び出し側の例外の流れは変えない）。
            main_kwargs = build_gis_message_kwargs(gis_images, embed)

            async def _send_all():
                # 複数EEW中は、まとめ Embed → 本体 Embed の順を保つ。まとめ Embed の失敗は本体 Embed の
                # 送信を妨げない（以前は例外で本体 Embed も音声も飛んでいた。失敗は下で警告ログに残す）。
                if summary_embed is not None:
                    try:
                        await send_with_retry(channel, _label="EEW", embed=summary_embed)
                    except Exception as e:
                        logger.warning(f"EEW まとめ通知の送信に失敗しました（本体の通知は続行）: {type(e).__name__}: {e}")
                await send_with_retry(channel, _label="EEW", **main_kwargs)

            pending_send = DeferredSend(_send_all())
            timer.mark("prepare")        # 開始 → 送信の開始（主に地図の描画）

            if (is_final or is_cancel) and event_id == self.monitored_event_id:
                self.monitored_event_id = None
                if self.eew_monitor_timeout_task:
                    self.eew_monitor_timeout_task.cancel()
            # generate_and_speak_eew と play_eew_sound はどちらも
            # self.eew_state[event_id] の同じフィールド（last_warn_areas /
            # prev_data）を参照・更新する。以前は generate_and_speak_eew を
            # asyncio.create_task で非同期実行していたため、play_eew_sound
            # が先に完了して state を書き換えてしまい、generate_and_speak_eew
            # 側の「前回との比較」が常に「変化なし」に潰れてしまう競合状態
            # (race condition) があった（例: 警報対象地域が拡大しても
            # 「緊急地震速報。○○では強い揺れに警戒してください」が
            # 一切読み上げられず、high_alert.mp3 だけが鳴る）。
            # 読み上げ判定（何をどう読むか）を先に確定・実行し、
            # その後に効果音を鳴らす順序に統一することで、
            # 両者が同じ state を同時に触らないようにする。
            try:
                await self.generate_and_speak_eew(data, cumulative_warn_areas, is_test=is_test)
                timer.mark("audio_queued")   # 開始 → 読み上げをキューへ積み終えるまで
                await self.play_eew_sound(data, cumulative_warn_areas)
            finally:
                send_error = await pending_send.wait()
            if send_error is not None:
                record_delivery(False, "EEW", str(send_error))
                raise send_error
            timer.send_done(pending_send)
            if not is_test:
                record_delivery(True, "EEW")
                record_notification("EEW", title, hypo if isinstance(hypo, str) else "")
                # 【2026-09-09 追加】EEW の履歴閲覧
                # （/qtl_status の EEW 履歴）向けに、record_notification
                # とは別に、緯度経度等を含む機械可読な1行をqtlbot.logへ
                # 追記する。詳細はcore/eew_history_log.py参照。
                # is_cancel（キャンセル報）はbuild_eew_record側でNoneを
                # 返すため自然にスキップされる（このif分岐に来る時点で
                # is_cancelはFalse確定だが、念のためbuild_eew_record側にも
                # ガードを残している）。
                eew_record = build_eew_record(data, title)
                if eew_record is not None:
                    logger.info(format_eew_record_log_line(eew_record))

        except Exception as e:
            record_delivery(False, "EEW", str(e))
            logger.error(f"notify_eew エラー:\n{traceback.format_exc()}")

    # ===============================
    # 読み上げエンジン
    # ===============================
    async def generate_and_speak_eew(self, data, cumulative_warn_areas: set | None = None,
                                     is_test: bool = False):
        """QuakeTsunami_antei.html の generateAndPlaySpeech をPythonで再現"""
        event_id = data.get("EventID")
        serial = int(data.get("Serial", 1))
        is_warn = data.get("isWarn", False)
        hypo = data.get("Hypocenter", "不明")
        max_int_str = data.get("MaxIntensity", "")

        state = self.eew_state.get(event_id)
        prev_data = state.get("prev_data") if state else None

        current_warn_areas = cumulative_warn_areas
        if current_warn_areas is None:
            current_warn_areas = self._update_cumulative_warn_areas(event_id, data, datetime.now().timestamp())

        prev_warn_areas = state.get("last_warn_areas", set()) if state else set()

        area_increased = bool(current_warn_areas - prev_warn_areas)
        warn_area_display = collapse_regions_if_needed(
            current_warn_areas, EEW_REGION_COLLAPSE_THRESHOLD
        )
        values = build_eew_values(data, list(warn_area_display))

        text = ""
        priority = 3
        replace_key = None   # 推定震度・震源の更新は、同じ EventID の再生待ちの古い更新と置き換える

        # 【2026-11修正】Wolfx と P2P の両経路から同じ第1報が届くと、2回目も「初報」として
        # 読み上げ直していた（実機の警報で「緊急地震速報。…」が2回読まれた）。すでに同じ種別
        # （警報/予報）の第1報を読み上げ済みなら、初報としては読まず、通常の差分判定（地域の
        # 拡大・震度や震源の変化）に回す。警報/予報の種別が違う第1報は従来どおり初報として読む。
        # テスト通知（同じ EventID を繰り返し使う）には適用しない。
        is_repeated_first = (
            not is_test and serial == 1 and prev_data is not None
            and prev_data.get("Serial") is not None and int(prev_data.get("Serial", 0)) == 1
            and bool(prev_data.get("isWarn", False)) == bool(is_warn)
        )

        if prev_data is None or (serial == 1 and not is_repeated_first):
            if is_warn:
                priority = 1
                text = _YOMI.render("EEW_FIRST_WARN", values)
            else:
                priority = 3
                text = _YOMI.render("EEW_FIRST_FORECAST", values)

        else:
            prev_max_int = prev_data.get("MaxIntensity", "")
            prev_hypo = prev_data.get("Hypocenter", "")
            intensity_changed = self._is_intensity_changed_significantly(prev_max_int, max_int_str)

            if is_warn and area_increased:
                priority = 1
                text = _YOMI.render("EEW_UPDATE_WARN", values)

            elif intensity_changed:
                priority = 2
                text = _YOMI.render("EEW_UPDATE_INTENSITY", values)
                replace_key = f"eew-update:{event_id}"

            elif hypo != prev_hypo:
                priority = 3
                text = _YOMI.render("EEW_UPDATE_HYPO", values)
                replace_key = f"eew-update:{event_id}"

        if text:
            if replace_key is not None:
                await self.speak_local(text, priority, replace_key=replace_key)
            else:
                await self.speak_local(text, priority)

        if state is not None:
            state["last_warn_areas"] = set(current_warn_areas)
            state["prev_data"] = data.copy()
        self.last_eew_data = data.copy()

    def _is_intensity_changed_significantly(self, prev: str, current: str) -> bool:
        order = [
            "不明", "1", "2", "3", "4", "5弱", "推定5弱以上", "5弱以上",
            "5強", "5強以上", "6弱", "6弱以上", "6強", "6強以上", "7", "7以上",
        ]
        try:
            idx_prev = order.index(prev)
            idx_cur = order.index(current)
            return abs(idx_cur - idx_prev) >= 1
        except ValueError:
            return True

    # ===============================
    # EEW 音声再生ロジック
    # ===============================
    async def play_eew_sound(self, data, cumulative_warn_areas: set | None = None):
        """
        EEW 用の効果音（MP3）を鳴らすかどうかだけを判定する。

        読み上げ（generate_and_speak_eew）が使う state["last_warn_areas"] /
        state["prev_data"] は一切更新しない。これらは「次に読み上げる時に
        何と比較するか」を決める読み上げ専用の状態であり、効果音の再生判定
        （state["audio_flags"] と state["audio_warn_areas"]）とは独立させる
        ことで、どちらの処理が先に完了しても互いの判定に影響しないようにする。
        （両者が同じフィールドを共有していたことで、地域拡大時に
        「緊急地震速報。○○では強い揺れに警戒してください」が読み上げられず
        high_alert.mp3 だけが鳴る不具合があった。）
        """
        is_cancel = data.get("isCancel", False)
        serial = int(data.get("Serial", 1))
        is_final = data.get("isFinal", False)
        is_warn = data.get("isWarn", False)
        event_id = data.get("EventID")
        max_int_str = data.get("MaxIntensity", "不明")

        state = self.eew_state.setdefault(event_id, {
            "cumulative_warn_areas": set(),
            "last_warn_areas": set(),
            "audio_flags": {"warning": False, "int3": False, "first": False, "final": False, "cancel": False},
            "audio_warn_areas": set(),
            "prev_data": None,
        })
        state.setdefault("audio_warn_areas", set())
        audio_flags = state["audio_flags"]

        self.last_eew_event_id = event_id

        if is_cancel:
            if not audio_flags.get("cancel"):
                await self.play_mp3("eewC")
                audio_flags["cancel"] = True
                logger.debug("音声: eewC (キャンセル)")
            return

        current_warn_areas = cumulative_warn_areas
        if current_warn_areas is None:
            current_warn_areas = self._update_cumulative_warn_areas(event_id, data, datetime.now().timestamp())

        should_play_high_alert = False
        if is_warn:
            if not audio_flags.get("warning"):
                should_play_high_alert = True
                audio_flags["warning"] = True
            else:
                new_areas = current_warn_areas - state["audio_warn_areas"]
                if new_areas:
                    should_play_high_alert = True
                    logger.info(f"警報地域が追加されました: {new_areas}")

        if should_play_high_alert:
            await self.play_mp3("high_alert")
            if serial == 1:
                # 【2026-11修正】初報の効果音を鳴らした印。別経路から同じ第1報が届いたとき、
                # 続けて low_alert（初報）が鳴らないようにする。
                audio_flags["first"] = True
            state["audio_warn_areas"] = set(current_warn_areas)
            logger.debug(f"音声: high_alert (地域数: {len(current_warn_areas)})")
            return

        max_int_code = shindo_code_from_max_label(max_int_str)
        if not is_warn and max_int_code is not None and max_int_code >= 30:
            if not audio_flags.get("int3"):
                await self.play_mp3("eew3")
                audio_flags["int3"] = True
                if serial == 1:
                    audio_flags["first"] = True   # high_alert と同様（別経路の同じ初報で low_alert を重ねない）
                logger.debug("音声: eew3 (震度3以上)")
                return

        if is_final and not audio_flags.get("final"):
            await self.play_mp3("saisyu")
            audio_flags["final"] = True
            logger.debug("音声: saisyu (最終報)")

        elif serial > 1:
            await self.play_mp3("koushin")
            logger.debug("音声: koushin (更新)")

        elif serial == 1 and not audio_flags.get("first"):
            await self.play_mp3("low_alert")
            audio_flags["first"] = True
            logger.debug("音声: low_alert (初報)")

        state["prev_data"] = data.copy()
        self.last_eew_data = data.copy()

    # ===============================
    # 強震モニタ監視ループ（振動レベル + 強震モニタ画像 + 長周期地震動モニタ画像）
    # ===============================
    async def _eew_monitor_timeout(self, target_event_id):
        """
        EEW第一報から EEW_MONITOR_MAX_SEC 秒が経っても最終報・キャンセル報が届かない場合に、
        monitored_event_id を解除する（解除されると KyoshinMonitorCog はEEW通知を止める）。
        最終報・キャンセル報が先に届いた場合は呼び出し側がこのタスクをキャンセルする。
        """
        try:
            await asyncio.sleep(EEW_MONITOR_MAX_SEC)
        except asyncio.CancelledError:
            return
        if self.monitored_event_id == target_event_id:
            self.monitored_event_id = None
            logger.info(
                f"EEW 強震モニタ通知を終了 (EventID={target_event_id}, {EEW_MONITOR_MAX_SEC}秒経過)"
            )
