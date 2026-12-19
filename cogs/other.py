"""
cogs/other.py
=============
長周期地震動、および気象庁「その他」情報（後発地震注意情報・南海トラフ地震臨時情報・
顕著な地震の震源要素更新のお知らせ）を扱う Cog。

【この Cog が担当する機能】
- 長周期地震動観測情報のポーリング（1分間隔）・通知
- 気象庁 quake API 経由での特別情報のポーリング（1分間隔）・通知
  - 北海道・三陸沖後発地震注意情報（区域図添付）
  - 南海トラフ地震臨時情報（区域図添付）
  - 顕著な地震の震源要素更新のお知らせ
- notify_hypocenter_update() / notify_nankai_trough()
  （2026-09-01、cogs/tsunami.pyから移設。下記【重複について】参照）

【Step6 時点の設計メモ、2026-09-01 追記: tsunami.py との重複に見える点について】
気象庁は「南海トラフ地震臨時情報」「顕著な地震の震源要素更新のお知らせ」を
実は2つの異なるAPIエンドポイントに重複して掲載している:
  - bosai/tsunami/data/list.json 経由 → フェッチ処理は cogs/tsunami.py の
    fetch_tsunami_observation に残したまま、通知処理のみ本Cogの
    notify_nankai_trough() / notify_hypocenter_update() へ委譲される
    （2026-09-01移設。津波固有の処理を含まず地震情報の一種であるため、
    津波専用のTsunamiCogよりも本Cogに置く方が実態に合っていると判断した。
    送信先も notify_quake_advisory と揃えて OTHER_CHANNEL_ID 系に統一）
  - bosai/quake/data/list.json 経由 → この Cog の
    notify_quake_advisory() が処理（地図画像添付・独自ttlフィルタあり）
これは元のbot.py（分割前）から存在した設計であり、Cog分割によって
新たに生まれた重複ではない。将来的に一本化する場合は、
どちらか一方の経路を正とし、他方を削除する判断が必要になる
（現時点ではどちらも独立して動作するため、実質的に同じ情報が
2回通知される可能性がある。Step7以降の検討課題）。

【他モジュールとの依存関係】
- core.config       : CHANNEL_ID, OTHER_CHANNEL_ID, ENABLE_LONG_PERIOD, ENABLE_ADVISORY
- core.constants    : LG_COLORS
- core.helpers      : safe_int, safe_float, safe_bool,
                       truncate_embed_description, format_jma_time
- core.audio.AudioMixin : speak_local, play_mp3（多重継承で利用）
"""
import os
import io
import discord
from discord.ext import commands, tasks
import aiohttp
import asyncio
import traceback
from datetime import datetime
from collections import OrderedDict, defaultdict
from typing import Optional
import logging

from core.discord_send import send_with_retry
from core import runtime_settings as rs  # 通知の ON/OFF は実行時の値を読む
from core.channels import resolve_channels
from core.config import (
    YOMI_OTHER_LONG_PERIOD, YOMI_OTHER_ADVISORY, YOMI_OTHER_HYPO_UPDATE,
    YOMI_OTHER_NANKAI, YOMI_OTHER_KANCHI,
    CHANNEL_IDS, OTHER_CHANNEL_IDS,
    SPEECH_QUEUE_MAXSIZE, MP3_QUEUE_MAXSIZE,
    ESTIMATED_INTENSITY_POLL_SECONDS, QTL_ESTIMATED_ACCESS, QTL_ESTIMATED_ROLE_IDS,
)
from core.constants import LG_COLORS
from core.helpers import format_jma_time, truncate_embed_description, parse_jma_coordinate
from core.audio import AudioMixin
from core.yomiage import OTHER_DEFAULTS, OTHER_TAGS, TemplateSet
from core.notification_log import record_notification
from core.delivery_stats import record_delivery
from core.startup_guard import reported_since_start
from core.gis_render import (
    render_shindo_map, render_long_period_map, render_long_period_area_map,
    is_outside_japan_bbox, render_overseas_map, render_estimated_intensity_map,
)
from core.gis_data import ensure_gis_data_ready
from core import estimated_intensity as ei
from core.command_access import ACCESS_ADMIN, is_allowed, member_access_info
from core.gis_discord import build_gis_message_kwargs

logger = logging.getLogger("QTLBot")


def _estimated_default_permissions(func):
    """
    /qtl_estimated: QTL_ESTIMATED_ACCESS が admin（既定）のときだけ、Discord 側の既定権限を管理者に
    限定する。それ以外のモードでは Discord 側で制限すると許可したユーザーも使えなくなるため付けない。
    実際の可否は常にコマンド内で判定する（多重防御）。
    """
    if QTL_ESTIMATED_ACCESS == ACCESS_ADMIN:
        return discord.app_commands.default_permissions(administrator=True)(func)
    return func

# 読み上げテンプレート（.env.yomiage。未設定・書式ミスは従来の文言）。
# 設定ミスの警告はモジュール読み込み時に1回だけ出る。
_YOMI = TemplateSet(
    OTHER_DEFAULTS, OTHER_TAGS,
    {
        "OTHER_LONG_PERIOD": YOMI_OTHER_LONG_PERIOD,
        "OTHER_ADVISORY": YOMI_OTHER_ADVISORY,
        "OTHER_HYPO_UPDATE": YOMI_OTHER_HYPO_UPDATE,
        "OTHER_NANKAI": YOMI_OTHER_NANKAI,
        "OTHER_KANCHI": YOMI_OTHER_KANCHI,
    },
    warn=logger.warning,
)


class OtherInfoCog(commands.Cog, AudioMixin):
    """長周期地震動・気象庁その他特別情報を扱う Cog。"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # -- チャンネル（on_ready で解決） --
        self.channel       = None
        self.other_channel = None

        # -- HTTPセッション（この Cog 専用） --
        self.session: aiohttp.ClientSession | None = None
        self.headers = {"Accept-Encoding": "identity"}

        # -- 長周期地震動の重複排除状態 --
        self.last_long_period_id = None
        self._long_period_initialized = False  # 初回ポーリング済みか（空リストでも立てる）

        # -- 推計震度分布図の重複排除状態（2026-11-14追加） --
        self._ei_state: dict = {}                    # 一覧の ETag / Last-Modified（条件付きGET用）
        self._ei_seen: dict = {}                     # 通知済み（または起動時既存）のデータID（古い順）
        self._ei_attempts: dict = {}                 # データID -> 通知に失敗した回数
        self._ei_initialized = False
        self._ei_entries: list = []                  # 直近に取得した一覧（/qtl_estimated の候補表示用）
        self._ei_command_lock = asyncio.Lock()       # /qtl_estimated・ダッシュボードの同時描画を1件に制限（Pi のメモリ保護）
        self._ei_tile_cache: OrderedDict = OrderedDict()    # (データID, メッシュ) -> PNG（ダッシュボードの地図用。最大 _EI_TILE_CACHE_MAX 枚）
        self._ei_tile_sem = asyncio.Semaphore(4)            # 気象庁へ同時に取りにいくメッシュ画像は最大4枚
        self._ei_image_cache: OrderedDict = OrderedDict()   # データID -> 地図PNG（欠けの無いものだけ。最大 _EI_IMAGE_CACHE_MAX 件）

        # -- 気象庁その他情報の重複排除状態（7日間TTL） --
        self.last_advisory_ids: dict = {}
        self._quake_advisory_initialized = False  # 初回ポーリングでは通知せずIDのみ記録

        # -- 受信統計（!status 用。将来的にSystemCogと統合予定） --
        self._last_recv = {"long_period": None, "quake_advisory": None, "estimated_intensity": None}
        self._recv_count = {"long_period": 0, "quake_advisory": 0, "estimated_intensity": 0}

        # -- 音声再生（AudioMixin が要求する属性） --
        self.speech_queue = asyncio.PriorityQueue(maxsize=SPEECH_QUEUE_MAXSIZE)
        self.speech_task: asyncio.Task | None = None
        self.mp3_queue = asyncio.Queue(maxsize=MP3_QUEUE_MAXSIZE)
        self.mp3_task: asyncio.Task | None = None
        self.audio_files = {}  # このCogは専用MP3を使わない（speak_localのみ利用）

    # ===============================
    # Cog起動・終了
    # ===============================

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            headers=self.headers,
            timeout=aiohttp.ClientTimeout(total=30, connect=10, sock_read=20),
            connector=aiohttp.TCPConnector(limit=50, ttl_dns_cache=300),
        )
        logger.info("OtherInfoCog: aiohttp セッションを作成しました")
        await ensure_gis_data_ready(self.session, "OtherInfoCog")

    async def cog_unload(self):
        for loop_task in (self.fetch_long_period, self.fetch_quake_advisory, self.fetch_estimated_intensity):
            if loop_task.is_running():
                loop_task.cancel()

        for bg_task in (self.speech_task, self.mp3_task):
            if bg_task and not bg_task.done():
                bg_task.cancel()

        if self.session and not self.session.closed:
            await self.session.close()
            logger.info("OtherInfoCog: aiohttp セッションを閉じました")

    async def _render_hypocenter_gis_map(self, lat, lon) -> bytes | None:
        """
        震源の緯度経度だけからGIS地図画像（PNG bytes）を生成する共通処理
        （2026-09-17追加。notify_long_period・notify_hypocenter_update
        で使用）。震源が日本国外の場合は render_overseas_map に切り替える
        （cogs/quake.py の _render_quake_gis_map と同じ判定方法。
        2026-09-26に地理院タイル重ね合わせを廃止し独自ベクター地図化。
        2026-10-09: 描画は同期処理のため asyncio.to_thread で実行する）。

        lat, lon が None（震源座標を取得できなかった場合）は None を返す。
        GIS_MAP_ENABLE=false・外部データ未取得の場合も各render関数が
        Noneを返すため、その場合も同様にNoneを返す。
        """
        if lat is None or lon is None:
            return None
        if is_outside_japan_bbox(lon, lat):
            return await asyncio.to_thread(render_overseas_map, (lon, lat))
        return await asyncio.to_thread(render_shindo_map, hypocenter_lonlat=(lon, lat))

    @commands.Cog.listener()
    async def on_ready(self):
        self.channel       = resolve_channels(self.bot, CHANNEL_IDS)
        self.other_channel = resolve_channels(self.bot, OTHER_CHANNEL_IDS, self.channel)

        if not self.fetch_long_period.is_running():
            self.fetch_long_period.start()

        if not self.fetch_quake_advisory.is_running():
            self.fetch_quake_advisory.start()

        if not self.fetch_estimated_intensity.is_running():
            self.fetch_estimated_intensity.start()

        if self.speech_task is None or self.speech_task.done():
            self.speech_task = self.bot.loop.create_task(self.speech_worker())

        if self.mp3_task is None or self.mp3_task.done():
            self.mp3_task = self.bot.loop.create_task(self.mp3_worker())

        logger.info("OtherInfoCog: on_ready 完了")

    # ===============================
    # ポーリング・通知
    # ===============================

    @tasks.loop(seconds=60)
    async def fetch_long_period(self):
        try:
            async with self.session.get(
                "https://www.jma.go.jp/bosai/ltpgm/data/list.json",
                ) as resp:
                if resp.status != 200:
                    return
                data = await resp.json()
                if not data:
                    # 【2026-10-09修正】平常時にlist.jsonが空リストを返す場合、従来は
                    # 初期化されないまま残り、その後の最初の本物の新規発表が
                    # 「起動時の既存情報」として記録のみ・通知なしになっていた
                    # （津波観測と同型の不具合）。空＝既存情報なしとして初期化する。
                    self._long_period_initialized = True
                    return

                latest = data[0]
                event_id = latest.get("eid")

                if not self._long_period_initialized:
                    self._long_period_initialized = True
                    if not reported_since_start(latest.get("rdt")):
                        self.last_long_period_id = event_id
                        logger.info(f"fetch_long_period: 起動時の既存最新情報を記録（通知はしない） eid={event_id}")
                        return
                    # 起動後に発表済み（起動直後の取得失敗で初期化が遅れた等）→ 下で新規として通知
                    logger.info(f"fetch_long_period: 起動後に発表された情報のため通知します eid={event_id}")

                if self.last_long_period_id != event_id:
                    self.last_long_period_id = event_id
                    await self.notify_long_period(latest)

        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            # 【2026-10-26修正】回線の一時断・DNS遅延などのネットワークエラーは、次の周期で
            # 自然に回復する想定内の事象。従来は下の汎用 except に落ちて ERROR（全文トレース）
            # となり、管理者チャンネルへの誤エラー通知も起きていた。USGS・火山と同様に
            # WARNING（トレースなし）で記録する。
            logger.warning(f"Fetch Long-Period: ネットワークエラー（次回の周期で再試行します）: {type(e).__name__}: {e}")
        except Exception:
            logger.error(f"Fetch Long-Period エラー:\n{traceback.format_exc()}")


    @fetch_long_period.before_loop
    async def before_fetch_long_period(self):
        """セッション初期化完了まで待機"""
        await self.bot.wait_until_ready()

    # ===============================
    # 推計震度分布図（2026-11-14追加。core/estimated_intensity.py 参照）
    # ===============================
    _EI_MAX_ATTEMPTS = 5          # メッシュ画像が揃わないときに通知を待つ回数（超えたら取れた分だけで通知）
    _EI_MAX_PER_CYCLE = 3         # 1回の確認で通知する最大件数（古い順）
    _EI_SEEN_MAX = 500
    _EI_TILE_CACHE_MAX = 120      # 1枚 約100KB以下（最大でも十数MB）。ダッシュボードで数件を開き直す分を想定
    _EI_IMAGE_CACHE_MAX = 8       # 1枚 約100KB。同じ地図を何度も作らないための小さなキャッシュ

    def _ei_remember(self, event_id: str) -> None:
        self._ei_seen[event_id] = True
        self._ei_attempts.pop(event_id, None)
        while len(self._ei_seen) > self._EI_SEEN_MAX:
            self._ei_seen.pop(next(iter(self._ei_seen)))

    @tasks.loop(seconds=ESTIMATED_INTENSITY_POLL_SECONDS)
    async def fetch_estimated_intensity(self):
        if not rs.get("ENABLE_ESTIMATED_INTENSITY"):
            return
        try:
            entries = await ei.fetch_entries(self.session, self._ei_state)
            if entries is None:
                return                      # 前回から変化なし（304）
            self._ei_entries = entries
            if not entries:
                self._ei_initialized = True
                return

            if not self._ei_initialized:
                self._ei_initialized = True
                # 起動前から一覧にあった分は通知せず既知にする（起動後に発表された分は通知する）
                for e in entries:
                    if not reported_since_start(e.reported_at):
                        self._ei_remember(e.id)
                logger.info(f"fetch_estimated_intensity: 起動時の既存情報 {len(self._ei_seen)} 件を記録（通知はしない）")

            new = [e for e in entries if e.id not in self._ei_seen][: self._EI_MAX_PER_CYCLE]
            for e in reversed(new):         # 古い順に通知
                n = self._ei_attempts.get(e.id, 0) + 1
                self._ei_attempts[e.id] = n
                if await self.notify_estimated_intensity(e, final_attempt=n >= self._EI_MAX_ATTEMPTS):
                    self._ei_remember(e.id)
                elif n >= self._EI_MAX_ATTEMPTS:
                    logger.warning(f"fetch_estimated_intensity: {e.id} の通知を {n} 回失敗したため断念します")
                    self._ei_remember(e.id)

        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            logger.warning(f"Fetch Estimated-Intensity: ネットワークエラー（次回の周期で再試行します）: {type(e).__name__}: {e}")
        except Exception:
            logger.error(f"Fetch Estimated-Intensity エラー:\n{traceback.format_exc()}")

    @fetch_estimated_intensity.before_loop
    async def before_fetch_estimated_intensity(self):
        await self.bot.wait_until_ready()

    async def _render_estimated(self, entry, final_attempt: bool = True):
        """
        推計震度分布図の地図PNGを作る（通知・/qtl_estimated・ダッシュボードで共用）。
        戻り値は (PNGバイト列 または None, 一部のメッシュ画像が欠けているか)。
        メッシュ画像が一部しか取れておらず final_attempt でない場合は None（呼び出し側が再試行する。
        欠けた地図を出さないため）。欠けの無い地図は小さなキャッシュに保存して再利用する。
        """
        cached = self._ei_image_cache.get(entry.id)
        if cached is not None:
            self._ei_image_cache.move_to_end(entry.id)
            return cached, False
        partial = False
        tiles = await ei.fetch_tiles(self.session, entry)
        wanted = entry.meshes[: ei.MAX_TILES]
        if wanted and len(tiles) < len(wanted):
            if not final_attempt:
                logger.info(f"推計震度分布: メッシュ画像が揃っていません（{len(tiles)}/{len(wanted)}）。次回再試行します id={entry.id}")
                return None
            partial = bool(tiles)
        image = None
        if tiles:
            tile_list = [(ei.mesh_bounds(m, entry.datum), png) for m, png in tiles.items()]
            lonlat = (entry.lon, entry.lat) if entry.lon is not None and entry.lat is not None else None
            image = await asyncio.to_thread(
                render_estimated_intensity_map, tile_list, entry.bounds, lonlat, ei.LEGEND)
        if image and not partial:
            self._ei_image_cache[entry.id] = image
            while len(self._ei_image_cache) > self._EI_IMAGE_CACHE_MAX:
                self._ei_image_cache.popitem(last=False)
        return image, partial

    async def get_estimated_entries(self) -> list:
        """推計震度分布図の一覧（新しい順）。ダッシュボード用の公開メソッド。"""
        return await self._ei_entries_for_command()

    async def get_estimated_tile(self, entry, mesh: str) -> Optional[bytes]:
        """
        ダッシュボードの地図（Leaflet）に重ねるメッシュ画像1枚を返す。entry にないメッシュ・取得失敗は None。
        ブラウザは気象庁へ直接つなげない（CSP）ため、ここで中継する。小さなキャッシュと同時取得数の上限つき。
        """
        if mesh not in entry.meshes[: ei.MAX_TILES]:
            return None
        key = (entry.id, mesh)
        cached = self._ei_tile_cache.get(key)
        if cached is not None:
            self._ei_tile_cache.move_to_end(key)
            return cached
        async with self._ei_tile_sem:
            png = await ei.fetch_tile(self.session, entry, mesh)
        if png is not None:
            self._ei_tile_cache[key] = png
            while len(self._ei_tile_cache) > self._EI_TILE_CACHE_MAX:
                self._ei_tile_cache.popitem(last=False)
        return png

    async def get_estimated_png(self, entry) -> Optional[bytes]:
        """
        指定した1件の地図PNGを返す（ダッシュボード用の公開メソッド）。作れなければ None。
        同時に作るのは1件だけ（/qtl_estimated と共通のロック。Raspberry Pi のメモリ・CPU 保護）。
        """
        async with self._ei_command_lock:
            result = await self._render_estimated(entry, final_attempt=True)
        return result[0] if result else None

    async def _prepare_estimated_intensity(self, entry, final_attempt: bool = True):
        """
        推計震度分布図の Embed と地図画像を作る。(embed, gis_images) を返す。
        メッシュ画像が揃っておらず final_attempt でない場合は None（呼び出し側が再試行する）。
        通知（notify_estimated_intensity）と /qtl_estimated が共用する。
        """
        rendered = await self._render_estimated(entry, final_attempt)
        if rendered is None:
            return None
        image, partial = rendered
        gis_images = [image] if image else []

        occurred = format_jma_time(entry.occurred_at) if entry.occurred_at else "不明"
        mag = f"M{entry.magnitude}" if entry.magnitude else "不明"
        depth = ("ごく浅い" if entry.depth is not None and entry.depth < 5
                 else f"{entry.depth:g}km" if entry.depth is not None else "不明")
        lines = [
            f"**発生時刻**: {occurred}",
            f"**震源地**: {entry.epicenter or '不明'}　**規模**: {mag}　**深さ**: {depth}",
        ]
        summary = ei.rank_summary(entry)
        if summary:
            lines.append("**推計震度ごとのメッシュ数**: " + "　".join(f"震度{lab}: {cnt:,}" for lab, cnt in summary))
        if entry.comment:
            lines.append(entry.comment)
        lines.append("※推計値のため、実際の震度と1階級程度ずれることがあります。個々のメッシュの値ではなく、"
                     "大きな震度の面的な広がりに着目してください。")
        if not gis_images:
            lines.append("（地図画像を生成できなかったため、文面のみ送信しています）")
        embed = discord.Embed(
            title="推計震度分布図",
            description=truncate_embed_description("\n".join(lines)),
            color=0x2e86c1,
        )
        footer = "出典: 気象庁ホームページ「推計震度分布図」（250mメッシュ）を加工して作成"
        if partial:
            footer += " | 一部のメッシュ画像を取得できなかったため、図に欠けがあります"
        embed.set_footer(text=footer)
        return embed, gis_images

    async def notify_estimated_intensity(self, entry, is_test: bool = False, final_attempt: bool = True) -> bool:
        """推計震度分布図を「その他」チャンネルへ地図付きで通知する。送信できたら True。"""
        if not rs.get("ENABLE_ESTIMATED_INTENSITY") and not is_test:
            return True
        channel = self.other_channel or self.channel
        if not channel:
            return False
        prepared = await self._prepare_estimated_intensity(entry, final_attempt)
        if prepared is None:
            return False
        embed, gis_images = prepared

        self._last_recv["estimated_intensity"] = datetime.now()
        self._recv_count["estimated_intensity"] += 1

        await send_with_retry(channel, _label="気象庁その他", **build_gis_message_kwargs(gis_images, embed))
        if not is_test:
            record_delivery(True, "推計震度分布図")
            record_notification("推計震度分布図", "推計震度分布図", entry.epicenter)
        return True

    # ---- /qtl_estimated（過去の推計震度分布図を選んで閲覧） ----
    @staticmethod
    def _ei_choice_label(entry) -> str:
        """候補の表示名。例: 2026-11-08 01:04 静岡県西部 M5.7 最大5強"""
        when = entry.occurred_at.replace("T", " ")[:16] if entry.occurred_at else "日時不明"
        top = ei.rank_summary(entry)
        parts = [when, entry.epicenter or "震央不明"]
        if entry.magnitude:
            parts.append(f"M{entry.magnitude}")
        if top:
            parts.append(f"最大{top[0][0]}")
        return " ".join(parts)[:100]

    async def _ei_entries_for_command(self) -> list:
        """候補用の一覧。ポーリングで取得済みならそれを使い、空のときだけその場で取得する。"""
        if not self._ei_entries:
            try:
                self._ei_entries = await asyncio.wait_for(ei.fetch_entries(self.session, {}), timeout=2.5) or []
            except Exception as e:
                logger.warning(f"/qtl_estimated: 一覧の取得に失敗: {type(e).__name__}: {e}")
        return self._ei_entries

    def _can_use_estimated_command(self, user) -> bool:
        is_admin, role_ids = member_access_info(user)
        return is_allowed(QTL_ESTIMATED_ACCESS, QTL_ESTIMATED_ROLE_IDS, is_admin=is_admin, member_role_ids=role_ids)

    @discord.app_commands.command(name="qtl_estimated", description="過去の推計震度分布図（気象庁）を選んで表示します")
    @discord.app_commands.describe(event="表示する地震（日付・震央地名で絞り込めます。空欄なら新しい順）")
    @discord.app_commands.checks.cooldown(1, 20.0, key=lambda i: i.user.id)
    @_estimated_default_permissions
    async def slash_qtl_estimated(self, interaction: discord.Interaction, event: str):
        if not self._can_use_estimated_command(interaction.user):
            await interaction.response.send_message("このコマンドを実行する権限がありません。", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        entry = next((e for e in await self._ei_entries_for_command() if e.id == event), None)
        if entry is None:
            await interaction.followup.send(
                "指定された推計震度分布図が一覧に見つかりませんでした。候補から選び直してください。", ephemeral=True)
            return
        try:
            async with self._ei_command_lock:
                prepared = await self._prepare_estimated_intensity(entry, final_attempt=True)
        except Exception:
            logger.error(f"/qtl_estimated の生成に失敗:\n{traceback.format_exc()}")
            await interaction.followup.send("推計震度分布図の生成に失敗しました。時間をおいて再度お試しください。", ephemeral=True)
            return
        embed, gis_images = prepared
        await interaction.followup.send(ephemeral=True, **build_gis_message_kwargs(gis_images, embed))

    @slash_qtl_estimated.autocomplete("event")
    async def _qtl_estimated_autocomplete(self, interaction: discord.Interaction, current: str):
        if not self._can_use_estimated_command(interaction.user):
            return []
        keyword = current.strip().lower()
        choices = []
        for entry in await self._ei_entries_for_command():
            label = self._ei_choice_label(entry)
            if keyword and keyword not in label.lower():
                continue
            choices.append(discord.app_commands.Choice(name=label, value=entry.id))
            if len(choices) >= 25:             # Discord の候補は最大25件
                break
        return choices

    @slash_qtl_estimated.error
    async def _qtl_estimated_error(self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
        if isinstance(error, discord.app_commands.CommandOnCooldown):
            msg = f"続けて実行できません。{error.retry_after:.0f}秒後にもう一度お試しください。"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return
        logger.error(f"/qtl_estimated で予期しないエラー: {error!r}")
        raise error

    @tasks.loop(seconds=60)
    async def fetch_quake_advisory(self):
        try:
            async with self.session.get(
                "https://www.jma.go.jp/bosai/quake/data/list.json",
                ) as resp:
                if resp.status != 200:
                    return
                data = await resp.json()
                if not isinstance(data, list):
                    return
                if not data:
                    # 【2026-10-09修正】空リストでも初期化済みにする（fetch_long_periodと同型）
                    self._quake_advisory_initialized = True
                    return

                ADVISORY_TTL = 7 * 24 * 3600
                now_ts = datetime.now().timestamp()
                self.last_advisory_ids = {
                    eid: ts for eid, ts in self.last_advisory_ids.items()
                    if now_ts - ts < ADVISORY_TTL
                }

                for item in data:
                    ttl = item.get("ttl", "")
                    event_id = item.get("eid") or item.get("ctt") or str(hash(str(item)))

                    if not any(keyword in ttl for keyword in [
                        "北海道・三陸沖後発地震注意情報",
                        "南海トラフ地震臨時情報",
                        "顕著な地震の震源要素更新のお知らせ"
                    ]):
                        continue

                    if event_id in self.last_advisory_ids:
                        continue

                    self.last_advisory_ids[event_id] = now_ts

                    # 初回ポーリングは「起動前から存在した情報」の可能性が高いため通知しない。
                    # IDだけ記録し、次回以降の本当の新規発生時のみ通知する。
                    # 【2026-10-09修正】発表時刻が起動後の情報は、初回ポーリングでも通知する
                    # （起動直後の取得失敗で初期化が遅れた場合の取りこぼし防止）。
                    if not self._quake_advisory_initialized and not reported_since_start(item.get("rdt")):
                        logger.info(f"fetch_quake_advisory: 起動時の既存情報を記録（通知はしない） eid={event_id}")
                        continue

                    json_filename = item.get("json")
                    if json_filename:
                        detail_url = f"https://www.jma.go.jp/bosai/quake/data/{json_filename}"
                        async with self.session.get(detail_url, timeout=aiohttp.ClientTimeout(total=25)) as detail_resp:
                            if detail_resp.status == 200:
                                detail = await detail_resp.json()
                                await self.notify_quake_advisory(list_item=item, detail_data=detail)
                            else:
                                await self.notify_quake_advisory(list_item=item)
                    else:
                        await self.notify_quake_advisory(list_item=item)

                self._quake_advisory_initialized = True

        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            # 【2026-10-26修正】回線の一時断・DNS遅延などのネットワークエラーは、次の周期で
            # 自然に回復する想定内の事象。従来は下の汎用 except に落ちて ERROR（全文トレース）
            # となり、管理者チャンネルへの誤エラー通知も起きていた。USGS・火山と同様に
            # WARNING（トレースなし）で記録する。
            logger.warning(f"Fetch Quake Advisory: ネットワークエラー（次回の周期で再試行します）: {type(e).__name__}: {e}")
        except Exception:
            logger.error(f"Fetch Quake Advisory エラー:\n{traceback.format_exc()}")



    @fetch_quake_advisory.before_loop
    async def before_fetch_quake_advisory(self):
        """セッション初期化完了まで待機"""
        await self.bot.wait_until_ready()


    async def notify_long_period(self, list_item=None, is_test=False, extra_note=None, detail_data=None):
        if not rs.get("ENABLE_LONG_PERIOD") and not is_test:
            return
        channel = self.other_channel or self.channel
        if not channel:
            return

        try:
            if detail_data is None:
                json_filename = list_item.get("json")
                if not json_filename:
                    return

                detail_url = f"https://www.jma.go.jp/bosai/ltpgm/data/{json_filename}"
                async with self.session.get(detail_url, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                    if resp.status != 200:
                        return
                    detail = await resp.json()
            else:
                # 【2026-09-18追加】CLIテスト（core/test_runner.py の
                # other_long_period_detail）から、気象庁HPで直接ダウン
                # ロードした完全な詳細JSON（Control/Head/Body形式）を
                # そのまま渡せるようにするための経路。notify_quake_advisory
                # の detail_data 引数と同じパターン。
                detail = detail_data

            source = detail.get("Control", {}).get("PublishingOffice", "気象庁")

            body = detail.get("Body", {})
            eq = body.get("Earthquake", {})
            intensity = body.get("Intensity", {}).get("Observation", {})

            origin_time = format_jma_time(eq.get("OriginTime", "不明"))

            hypo_name = eq.get("Hypocenter", {}).get("Area", {}).get("Name", "不明")
            magnitude = eq.get("Magnitude", "不明")
            max_lg = str(intensity.get("MaxLgInt", "不明"))

            depth_str = "不明"
            hypo_lat = None
            hypo_lon = None
            coord = eq.get("Hypocenter", {}).get("Area", {}).get("Coordinate", "")
            parsed_coord = parse_jma_coordinate(coord)
            if parsed_coord:
                hypo_lat, hypo_lon, depth_km = parsed_coord
                if depth_km is not None and depth_km > 0:
                    depth_str = f"{depth_km}km"

            lg_groups = defaultdict(list)
            # GIS地図（観測点マップ）用の観測点リスト [{"lat","lon","level"}]。
            # 【2026-09-22 修正】以前は地域名（Area.Name）と地域の最大階級を
            # 「観測点名→階級」として渡していたため、stations.json の名前引きで
            # 1件も一致せず観測点が描画されなかった。観測情報JSONの
            # IntensityStation[]（Name/LgInt/latlon）から、座標ごと直接組み立てる。
            lg_stations = []
            # 細分区域ごとの最大階級 {区域名: 階級}（区域塗りつぶし地図 render_long_period_area_map 用）
            region_lg = {}
            for pref in intensity.get("Pref", []):
                for area in pref.get("Area", []):
                    area_name = area.get("Name", "")
                    lg_int = area.get("MaxLgInt", "不明")
                    if lg_int != "不明" and area_name:
                        lg_groups[lg_int].append(area_name)
                        region_lg[area_name] = str(lg_int)
                    for st in area.get("IntensityStation", []) or []:
                        latlon = st.get("latlon") or {}
                        st_lg = st.get("LgInt")
                        if st_lg in (None, "") or "lat" not in latlon or "lon" not in latlon:
                            continue
                        lg_stations.append({
                            "lat": latlon["lat"], "lon": latlon["lon"], "level": str(st_lg),
                        })

            description = (
                f"**発表機関： {source}**\n"
                f"**発生時刻： {origin_time}**\n"
                f"**震源地： {hypo_name}**\n"
                f"**最大長周期地震動階級： {max_lg}**\n"
                f"**マグニチュード： M{magnitude}**\n"
                f"**深さ： 約{depth_str}**\n"
            )

            if lg_groups:
                description += "\n**各地の長周期地震動階級**"
                for lg in sorted(lg_groups.keys(), reverse=True):
                    description += f"\n■ 階級{lg}"
                    for area in sorted(lg_groups[lg]):
                        description += f"\n　{area}"

            color = LG_COLORS.get(max_lg, 0x62626B)

            embed = discord.Embed(
                title="長周期地震動に関する観測情報",
                description=description,
                color=color,
                timestamp=datetime.now()
            )

            footer = extra_note or ""
            if is_test:
                if footer:
                    footer += " | "
                footer += "※これはテスト通知です。"
            if footer:
                embed.set_footer(text=footer)

            # ── GIS地図描画（試験導入、2026-09-17〜。観測点マップは2026-09-18追加） ──
            # 1枚目: 震源のバツ印マップ（長周期地震動階級はSHINDO_COLORSの
            # 震度スケールとは別の尺度のため、震源マップ側には地域色分けを
            # 行わない）。震源が海外の場合は国土地理院タイルに自動切替。
            # 2枚目: 細分区域（Area[]）ごとの最大長周期地震動階級で区域を塗りつぶした
            # マップ（render_long_period_area_map、LG_COLORS使用。2026-11-14追加）。
            # 3枚目: 観測情報JSON内の観測点座標（IntensityStation[].latlon）
            # を使って、観測点ごとの長周期地震動階級を色分けしたマップ
            # （render_long_period_map、LG_COLORS使用。2026-09-22に
            # stations.json 依存から変更）。いずれかが存在しない/
            # GIS_MAP_ENABLE=falseの場合はNoneが返るので、その場合は
            # 該当する方の画像添付を単に省略する。
            gis_images = []
            hypo_map = await self._render_hypocenter_gis_map(hypo_lat, hypo_lon)
            if hypo_map:
                gis_images.append(hypo_map)
            hypo_lonlat = (hypo_lon, hypo_lat) if hypo_lon is not None and hypo_lat is not None else None
            area_map = await asyncio.to_thread(
                render_long_period_area_map,
                region_lg=region_lg,
                hypocenter_lonlat=hypo_lonlat,
            )
            if area_map:
                gis_images.append(area_map)
            station_map = await asyncio.to_thread(
                render_long_period_map,
                lg_stations=lg_stations,
                hypocenter_lonlat=hypo_lonlat,
            )
            if station_map:
                gis_images.append(station_map)

            await send_with_retry(channel, _label="気象庁その他", **build_gis_message_kwargs(gis_images, embed))
            if not is_test:
                record_delivery(True, "長周期地震動")
                record_notification("長周期地震動", "長周期地震動に関する観測情報", hypo_name)

            # 読み上げ用に時刻の「H時MM分頃」部分を抽出
            time_speak = ""
            if origin_time and "時" in origin_time and "分頃" in origin_time:
                try:
                    time_speak = origin_time[origin_time.index("日") + 1:]
                except ValueError:
                    logger.debug(f"長周期地震動: 発生時刻から読み上げ用の時刻を取り出せません: {origin_time!r}")

            speak_text = _YOMI.render("OTHER_LONG_PERIOD", {
                "発生時刻": time_speak, "震源": hypo_name,
                "マグニチュード": str(magnitude), "最大階級": max_lg,
            })
            await self.speak_local(speak_text)

        except Exception as e:
            record_delivery(False, "長周期地震動", str(e))
            logger.error(f"notify_long_period エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    async def notify_quake_advisory(self, list_item=None, is_test=False, extra_note=None, detail_data=None):
        if not rs.get("ENABLE_ADVISORY") and not is_test:
            return
        channel = self.other_channel or self.channel
        if not channel:
            return

        try:
            if detail_data is None:
                json_filename = list_item.get("json")
                if not json_filename:
                    return
                detail_url = f"https://www.jma.go.jp/bosai/quake/data/{json_filename}"
                async with self.session.get(detail_url, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                    if resp.status != 200:
                        return
                    detail = await resp.json()
            else:
                detail = detail_data

            source = detail.get("Control", {}).get("PublishingOffice", "気象庁")
            head = detail.get("Head", {})
            body = detail.get("Body", {})
            title_text = head.get("Title", "特別情報")
            if "顕著な地震の震源要素更新のお知らせ" in title_text:
                eq = body.get("Earthquake", {})
                origin_time = format_jma_time(eq.get("OriginTime", "不明"))

                hypo_name = eq.get("Hypocenter", {}).get("Area", {}).get("Name", "不明")
                magnitude = eq.get("Magnitude", "不明")

                depth_str = "不明"
                coord = eq.get("Hypocenter", {}).get("Area", {}).get("Coordinate_WGS", "")
                if coord and '-' in coord:
                    try:
                        depth_m = int(coord.split('-')[-1].split('/')[0])
                        depth_km = abs(depth_m) // 1000
                        if depth_km > 0:
                            depth_str = f"{depth_km}km"
                    except (ValueError, IndexError):
                        logger.debug(f"震源要素更新: 深さを解釈できません: {coord!r}")

                comment = body.get("Comments", {}).get("FreeFormComment", "")

                description = (
                    f"**発表機関： {source}**\n"
                    f"**発生時刻： {origin_time}**\n"
                    f"**震源地： {hypo_name}**\n"
                    f"**マグニチュード： M{magnitude}**\n"
                    f"**深さ： {depth_str}**\n\n"
                    f"{comment}"
                )

                embed = discord.Embed(
                    title=f"{title_text}",
                    description=description,
                    color=0xFF4500,
                    timestamp=datetime.now()
                )

            else:
                text = body.get("EarthquakeInfo", {}).get("Text", "詳細情報なし")
                embed = discord.Embed(
                    title=f"{title_text}",
                    description=f"**発表機関： {source}**\n\n{text}",
                    color=0xFF4500,
                    timestamp=datetime.now()
                )
            footer_parts = []
            # 【2026-09-01 修正】以前は os.path.dirname(os.path.abspath(__file__))
            # （1階層上）を使っており、これは cogs/other.py 自身が置かれている
            # cogs/ ディレクトリを指してしまっていた。北海道・三陸沖後発地震
            # 注意情報／南海トラフ地震臨時情報の地図画像（hokkaido_bosaitaiou_
            # area.png / nankai_bosaitaiou_area.png）は、README・.env.example
            # の案内通りプロジェクトルート（bot.pyと同じディレクトリ）に配置
            # する運用のため、画像がその通りに配置されていても cogs/ 配下を
            # 探してしまい常に「見つからない」扱いになっていた（実機テストで
            # 発見）。core/audio.py の MP3ファイルパス解決
            # （os.path.dirname を2回適用してプロジェクトルートを得るパターン）
            # と同じ方式に修正し、cogs/ からさらに1階層上（プロジェクトルート）
            # を指すようにする。
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            image_file = None
            image_filename = None

            if "北海道・三陸沖後発地震注意情報" in title_text:
                image_filename = "hokkaido_bosaitaiou_area.png"
            elif "南海トラフ地震臨時情報" in title_text:
                image_filename = "nankai_bosaitaiou_area.png"

            if image_filename:
                image_path = os.path.join(base_dir, image_filename)
                if os.path.exists(image_path):
                    # パス指定の discord.File は送信後に閉じられ、送信失敗時の再送
                    # （core/discord_send.py）ができないため、BytesIO で渡す
                    with open(image_path, "rb") as _fh:
                        image_file = discord.File(io.BytesIO(_fh.read()), filename=image_filename)
                    embed.set_image(url=f"attachment://{image_filename}")
                else:
                    footer_parts.append("地図画像が見つかりません（同じフォルダに置いてください）")

            if extra_note:
                footer_parts.append(extra_note)
            if is_test:
                footer_parts.append("※これはテスト通知です。")
            if footer_parts:
                embed.set_footer(text=" | ".join(footer_parts))
            if image_file:
                await send_with_retry(channel, _label="気象庁その他", embed=embed, file=image_file)
            else:
                await send_with_retry(channel, _label="気象庁その他", embed=embed)
            if not is_test:
                record_delivery(True, "気象庁その他")
                record_notification("気象庁その他", title_text)

            speak_text = _YOMI.render("OTHER_ADVISORY", {"情報名": title_text})
            if "顕著な地震の震源要素更新のお知らせ" in title_text:
                # origin_time は「YYYY年M月D日H時MM分頃」形式なので「H時MM分頃」部分を抽出
                time_speak = "先程"
                if origin_time and "日" in origin_time and "時" in origin_time:
                    try:
                        time_speak = origin_time[origin_time.index("日") + 1:].replace("頃", "")
                        # 例: "8時20分" → "8時20分"
                    except ValueError:
                        logger.debug(f"震源要素更新: 発生時刻から読み上げ用の時刻を取り出せません: {origin_time!r}")
                speak_text = _YOMI.render("OTHER_HYPO_UPDATE", {
                    "情報名": title_text, "発生時刻": time_speak, "震源": hypo_name,
                    "マグニチュード": str(magnitude), "深さ": depth_str,
                })
                speak_priority = 2
            else:
                # 【2026-12-19】後発地震注意情報などは、直前に積まれた震源要素更新・長周期地震動の
                # 読み上げ（優先度2）より先に読み上げる（実機で、後発地震注意情報の読み上げが
                # 直前の震源要素更新の読み上げに約9秒待たされた）。再生中のものは止めない。
                speak_priority = 1
            await self.speak_local(speak_text, priority=speak_priority)

        except Exception as e:
            record_delivery(False, "気象庁その他", str(e))
            logger.error(f"notify_quake_advisory エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    # ===============================
    # 顕著な地震の震源要素更新のお知らせ／南海トラフ地震関連情報
    # （2026-09-01: cogs/tsunami.py から移設）
    # ===============================
    # 【移設の経緯】
    # これら2つの情報種別は、気象庁の tsunami/data/list.json と
    # quake/data/list.json の両方に重複して掲載されており
    # （南海トラフ地震臨時情報／顕著な地震の震源要素更新のお知らせは
    # 意図的に2つのエンドポイントで重複配信される。本クラスの
    # notify_quake_advisory がquakeエンドポイント経由、以下の2メソッド
    # がtsunamiエンドポイント経由）、内容としては「地震情報」の一種
    # であり、津波固有の処理（津波高さ・到達予想時刻等）を一切含まない。
    # そのため、津波情報専用のTsunamiCogよりも、地震のその他特別情報を
    # 扱うOtherInfoCogに置く方が実態に合っていると判断し移設した。
    #
    # 【送信先チャンネルの変更】
    # 移設前（cogs/tsunami.py在籍時）は self.tsunami_channel 宛てだった
    # が、移設後は同じ情報種別を扱う notify_quake_advisory と揃えて
    # self.other_channel 宛てに変更した（ユーザー確認済み、2026-09-01）。
    #
    # 【呼び出し元】
    # 実際の取得・ディスパッチ処理（tsunami/data/list.json のポーリング
    # ループ、ttlによるタイトル判別）は cogs/tsunami.py の
    # fetch_tsunami_observation に残したままにしている（ネットワーク
    # フェッチ自体を重複させない・移動範囲を最小限にするため）。
    # 呼び出し側は self.bot.get_cog("OtherInfoCog") 経由でこれらの
    # メソッドを呼ぶ（cogs/tsunami.py 側のコメント参照）。
    async def notify_hypocenter_update(self, detail: dict, list_item: dict | None = None, is_test: bool = False) -> None:
        """
        顕著な地震の震源要素更新のお知らせ（VXSE61）を通知する。
        津波情報等で使われる精密な震源要素（度単位）が更新されたことを伝える情報。
        """
        channel = self.other_channel or self.channel
        if not channel:
            return
        try:
            ttl   = list_item.get("ttl", "震源要素更新のお知らせ") if list_item else "震源要素更新のお知らせ"
            title = ("【テスト】 " if is_test else "") + ttl
            head  = detail.get("Head", {})
            body  = detail.get("Body", {})
            control = detail.get("Control", {})

            publisher    = control.get("PublishingOffice", "気象庁")
            report_time  = format_jma_time(head.get("ReportDateTime", "不明"))
            target_time  = format_jma_time(head.get("TargetDateTime", ""))
            headline     = head.get("Headline", {}).get("Text", "")

            eq = body.get("Earthquake", {})
            origin_time = format_jma_time(eq.get("OriginTime", "不明"))
            hypo = eq.get("Hypocenter", {})
            hypo_name = hypo.get("Area", {}).get("Name", "不明")
            magnitude = eq.get("Magnitude", "不明")

            coord = hypo.get("Area", {}).get("Coordinate_WGS", "")
            parsed_coord = parse_jma_coordinate(coord)
            hypo_lat, hypo_lon = (parsed_coord[0], parsed_coord[1]) if parsed_coord else (None, None)

            free_form = body.get("Comments", {}).get("FreeFormComment", "")

            description = (
                f"**発表機関:** {publisher}\n"
                f"**発表時刻:** {report_time}\n"
            )
            if target_time:
                description += f"**更新時刻:** {target_time}\n"
            description += (
                f"\n**原因地震：** {hypo_name}　M{magnitude}（{origin_time}発生）\n"
            )
            if headline:
                description += f"\n{headline}\n"
            if free_form:
                description += f"\n{free_form}"

            description = truncate_embed_description(description)

            embed = discord.Embed(
                title=title,
                description=description,
                color=0x808080,
                timestamp=datetime.now(),
            )
            if is_test:
                embed.set_footer(text="※これはテスト通知です。")

            # ── GIS地図描画（試験導入、2026-09-17〜） ──
            gis_file = None
            gis_image_bytes = await self._render_hypocenter_gis_map(hypo_lat, hypo_lon)
            if gis_image_bytes:
                gis_file = discord.File(io.BytesIO(gis_image_bytes), filename="gis_map.png")
                embed.set_image(url="attachment://gis_map.png")

            if gis_file:
                await send_with_retry(channel, _label="気象庁その他", embed=embed, file=gis_file)
            else:
                await send_with_retry(channel, _label="気象庁その他", embed=embed)
            if not is_test:
                record_delivery(True, "震源要素更新")
                record_notification("震源要素更新", title)
            logger.info(f"震源要素更新通知完了: {title}")

        except Exception as e:
            record_delivery(False, "震源要素更新", str(e))
            logger.error(f"notify_hypocenter_update エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")

    async def notify_nankai_trough(self, detail: dict, list_item: dict | None = None, is_test: bool = False) -> None:
        """
        南海トラフ地震臨時情報・関連解説情報（VYSE50）を通知する。
        """
        channel = self.other_channel or self.channel
        if not channel:
            return
        try:
            ttl   = list_item.get("ttl", "南海トラフ地震に関連する情報") if list_item else "南海トラフ地震に関連する情報"
            head  = detail.get("Head", {})
            body  = detail.get("Body", {})
            control = detail.get("Control", {})

            # Head.Title 例: "南海トラフ地震臨時情報（巨大地震警戒）" / "（調査中）" / "（巨大地震注意）" / "（調査終了）"
            head_title = head.get("Title", ttl)
            title = ("【テスト】 " if is_test else "") + head_title

            publisher   = control.get("PublishingOffice", "気象庁")
            report_time = format_jma_time(head.get("ReportDateTime", "不明"))
            headline    = head.get("Headline", {}).get("Text", "")

            eq_info = body.get("EarthquakeInfo", {})
            info_serial = eq_info.get("InfoSerial", {}).get("Name", "")
            body_text   = eq_info.get("Text", "")
            next_advisory = body.get("NextAdvisory", "")

            # キーワード別の色・緊急度
            KEYWORD_COLOR = {
                "巨大地震警戒": 0xFF0000,
                "巨大地震注意": 0xFFA500,
                "調査中":     0xFFD700,
                "調査終了":   0x808080,
            }
            embed_color = KEYWORD_COLOR.get(info_serial, 0xFFA500)

            description = (
                f"**発表機関:** {publisher}\n"
                f"**発表時刻:** {report_time}\n"
            )
            if info_serial:
                description += f"**情報種別:** {info_serial}\n"
            if headline.strip():
                description += f"\n{headline.strip()}\n"
            if body_text.strip():
                description += f"\n{body_text.strip()}\n"
            if next_advisory.strip():
                description += f"\n**次回発表:** {next_advisory.strip()}"

            description = truncate_embed_description(description)

            embed = discord.Embed(
                title=title,
                description=description,
                color=embed_color,
                timestamp=datetime.now(),
            )
            if is_test:
                embed.set_footer(text="※これはテスト通知です。")

            await send_with_retry(channel, _label="気象庁その他", embed=embed)
            if not is_test:
                record_delivery(True, "南海トラフ")
                record_notification("南海トラフ", title)
            logger.info(f"南海トラフ地震関連情報通知完了: {title}")

            # 読み上げ（巨大地震警戒・注意のみ）
            if info_serial in ("巨大地震警戒", "巨大地震注意"):
                await self.speak_local(_YOMI.render("OTHER_NANKAI", {"情報種別": info_serial}), priority=1)

        except Exception as e:
            record_delivery(False, "南海トラフ", str(e))
            logger.error(f"notify_nankai_trough エラー: {e}")
            logger.error(f"詳細:\n{traceback.format_exc()}")
