"""
cogs/subscribe.py
==================
ユーザーごとの地域フィルタ付き通知（購読）— スラッシュコマンドと配信。

【コマンド】/qtl_notify （すべて本人にだけ見える ephemeral。他人の設定は一切見えない）
  add <都道府県>     通知を受け取る都道府県を追加（最大 MAX_PREFECTURES 件）
  remove <都道府県>  追加した都道府県を外す
  set                最小震度・通知方法（DM / メンション / 両方）・対象の情報を変更
  show               自分の設定を表示
  test               自分に DM のテスト通知を送る（DM を受け取れるかの確認）
  off                購読をやめる（設定を削除）

【配信】他の Cog から次を呼ぶ（いずれも通知本体を遅らせないよう別タスクで実行する）。
  schedule_quake(...)  地震情報（震度速報・震度に関する情報）
  schedule_eew(...)    EEW（予報・警報）。キャンセル報は通知済みの人にだけ DM
判定・保存・重複防止は core/subscriptions.py（Discord 非依存・単体テスト済み）。

【プライバシー・セキュリティ】
- コマンドの応答は常に ephemeral。管理者にも他人の設定を一覧する手段は無い（件数のみ）。
- ログ・エラー通知にはユーザー ID・購読内容を出さない（件数のみ）。
- メンションは、設定したサーバーのチャンネルにだけ行う。メンションされると、その
  チャンネルを見られる他の人にも「その地域・震度の通知を希望している」ことが推測される
  ため、設定時にその旨を必ず本人へ伝える（既定は DM）。
- メンション送信では allowed_mentions で対象ユーザーだけを許可する（everyone・ロールは不可）。
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
import traceback
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands

from core.command_access import is_allowed, member_access_info
from core.config import (
    QTL_SUBSCRIBE_ACCESS, QTL_SUBSCRIBE_ROLE_IDS, SUBSCRIBE_FILE, SUBSCRIBE_MAX_USERS,
)
from core.constants import INT_MAP, PREFECTURE_MAP, QUAKE_TYPE_MAP, SHINDO_COLORS
from core.helpers import format_jma_time
from core.subscriptions import (
    MAX_PREFECTURES, MODE_BOTH, MODE_DM, MODE_LABELS, MODE_MENTION, SCALE_LABELS,
    SubscriberGate, Subscription, SubscriptionStore, match_eew, match_quake,
    normalize_prefecture, search_prefectures,
)

logger = logging.getLogger("QTLBot")

# 地震情報の重複防止の保持時間（同じ地震の続報は数時間にわたることがある）／EEW の保持時間
_QUAKE_GATE_TTL_SEC = 6 * 3600
_EEW_GATE_TTL_SEC = 1800
# DM の同時送信数（Discord のレート制限は discord.py が吸収するが、一斉送信を避ける）
_DM_CONCURRENCY = 8
# 1通のメッセージに入れるメンションの最大数（本文 2000 文字の制限内に収める）
_MENTIONS_PER_MESSAGE = 60

MENTION_NOTICE = (
    "⚠ メンション通知を選ぶと、通知が届いたとき、そのチャンネルを見られる他のメンバーにも"
    "「この人がその地域・震度の通知を希望している」ことが分かります。"
    "他の人に知られたくない場合は DM を選んでください。"
)
DM_HINT = "DM が届かない場合は、サーバーのプライバシー設定で「ダイレクトメッセージを許可」にしてください。"


def _scale_label(code: int) -> str:
    return SCALE_LABELS.get(code, INT_MAP.get(code, str(code)))


class SubscribeCog(commands.Cog):
    """地域・震度を指定した通知の購読（DM / メンション）。"""

    qtl_notify = app_commands.Group(
        name="qtl_notify",
        description="地域・震度を指定した通知（DM / メンション）を設定します",
        guild_only=True,
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.store = SubscriptionStore(SUBSCRIBE_FILE, SUBSCRIBE_MAX_USERS)
        self._quake_gate = SubscriberGate(_QUAKE_GATE_TTL_SEC)
        self._eew_gate = SubscriberGate(_EEW_GATE_TTL_SEC)
        self._dm_failed: set[int] = set()          # 直近の DM 送信に失敗した人（本人の show にだけ反映）
        self._tasks: set[asyncio.Task] = set()

    async def cog_load(self):
        self.store.load()
        logger.info(f"SubscribeCog: 購読者 {self.store.count()} 人を読み込みました")

    async def cog_unload(self):
        for t in list(self._tasks):
            t.cancel()

    # ===============================
    # 共通
    # ===============================
    def _allowed(self, user) -> bool:
        is_admin, role_ids = member_access_info(user)
        return is_allowed(QTL_SUBSCRIBE_ACCESS, QTL_SUBSCRIBE_ROLE_IDS,
                          is_admin=is_admin, member_role_ids=role_ids)

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if not self._allowed(interaction.user):
            await interaction.response.send_message("このコマンドを実行する権限がありません。", ephemeral=True)
            return False
        return True

    @staticmethod
    async def _reply(interaction: discord.Interaction, text: str) -> None:
        # 応答は常に本人にだけ見える（他のユーザーに設定が漏れない）
        await interaction.response.send_message(text, ephemeral=True)

    def _working_copy(self, user_id: int, guild_id: int | None) -> Subscription:
        """保存済みの設定の複製（無ければ新規）。保存に成功するまで本体を書き換えない。"""
        cur = self.store.get(user_id)
        sub = (dataclasses.replace(cur, prefectures=list(cur.prefectures))
               if cur else Subscription(user_id=user_id))
        sub.guild_id = guild_id
        return sub

    async def _persist(self, interaction: discord.Interaction, sub: Subscription) -> bool:
        try:
            if not self.store.upsert(sub):
                await self._reply(interaction, "購読者数が上限に達しているため、新しく登録できません。管理者に連絡してください。")
                return False
        except OSError:
            logger.error("購読設定の保存に失敗しました（ディスク容量・権限を確認してください）")
            await self._reply(interaction, "設定を保存できませんでした。時間をおいて再度お試しください。")
            return False
        return True

    # ===============================
    # コマンド
    # ===============================
    @qtl_notify.command(name="add", description="通知を受け取る都道府県を追加します")
    @app_commands.describe(prefecture="都道府県（候補から選べます。例: 岩手県）")
    @app_commands.checks.cooldown(1, 3.0, key=lambda i: i.user.id)
    async def slash_add(self, interaction: discord.Interaction, prefecture: str):
        if not await self._guard(interaction):
            return
        pref = normalize_prefecture(prefecture)
        if pref is None:
            await self._reply(interaction, "都道府県名を認識できませんでした。候補から選んでください。")
            return
        sub = self._working_copy(interaction.user.id, interaction.guild_id)
        if pref in sub.prefectures:
            await self._reply(interaction, f"{pref} はすでに追加されています。\n\n{sub.describe()}")
            return
        if len(sub.prefectures) >= MAX_PREFECTURES:
            await self._reply(interaction, f"追加できる都道府県は最大 {MAX_PREFECTURES} 件です。"
                                           "/qtl_notify remove で外してから追加してください。")
            return
        is_new = self.store.get(sub.user_id) is None
        sub.prefectures.append(pref)
        if not await self._persist(interaction, sub):
            return
        extra = ("\n\n初期設定は「震度4以上・DM・地震情報と緊急地震速報」です。"
                 "/qtl_notify set で変更できます。" if is_new else "")
        await self._reply(interaction, f"{pref} を追加しました。\n\n{sub.describe()}{extra}")

    @slash_add.autocomplete("prefecture")
    async def _ac_add(self, interaction: discord.Interaction, current: str):
        if not self._allowed(interaction.user):
            return []
        return [app_commands.Choice(name=p, value=p) for p in search_prefectures(current)]

    @qtl_notify.command(name="remove", description="追加した都道府県を外します")
    @app_commands.describe(prefecture="外す都道府県")
    @app_commands.checks.cooldown(1, 3.0, key=lambda i: i.user.id)
    async def slash_remove(self, interaction: discord.Interaction, prefecture: str):
        if not await self._guard(interaction):
            return
        pref = normalize_prefecture(prefecture)
        cur = self.store.get(interaction.user.id)
        if cur is None or pref not in cur.prefectures:
            await self._reply(interaction, "その都道府県は追加されていません。/qtl_notify show で確認できます。")
            return
        sub = self._working_copy(interaction.user.id, interaction.guild_id)
        sub.prefectures.remove(pref)
        if not await self._persist(interaction, sub):
            return
        note = "\n\n※ 対象の地域が空のため、通知は届きません。" if not sub.prefectures else ""
        await self._reply(interaction, f"{pref} を外しました。\n\n{sub.describe()}{note}")

    @slash_remove.autocomplete("prefecture")
    async def _ac_remove(self, interaction: discord.Interaction, current: str):
        if not self._allowed(interaction.user):
            return []
        cur = self.store.get(interaction.user.id)           # 本人の設定だけを候補にする
        if cur is None:
            return []
        kw = (current or "").strip()
        return [app_commands.Choice(name=p, value=p) for p in cur.prefectures if not kw or kw in p][:25]

    @qtl_notify.command(name="set", description="最小震度・通知方法・対象の情報を変更します")
    @app_commands.describe(
        min_scale="この震度以上のときに通知します",
        mode="通知方法（DM は本人だけに届きます。メンションは他の人にも見えます）",
        eew="緊急地震速報（予報・警報）を通知するか",
        quake="地震情報（震度速報・震度に関する情報）を通知するか",
    )
    @app_commands.choices(
        min_scale=[app_commands.Choice(name=f"{label}以上", value=code) for code, label in SCALE_LABELS.items()],
        mode=[app_commands.Choice(name=MODE_LABELS[m], value=m) for m in (MODE_DM, MODE_MENTION, MODE_BOTH)],
    )
    @app_commands.checks.cooldown(1, 3.0, key=lambda i: i.user.id)
    async def slash_set(self, interaction: discord.Interaction, min_scale: int | None = None,
                        mode: str | None = None, eew: bool | None = None, quake: bool | None = None):
        if not await self._guard(interaction):
            return
        if min_scale is None and mode is None and eew is None and quake is None:
            cur = self.store.get(interaction.user.id)
            await self._reply(interaction, (cur.describe() + "\n\n変更するには項目を指定してください。")
                              if cur else "まだ購読していません。/qtl_notify add で都道府県を追加してください。")
            return
        sub = self._working_copy(interaction.user.id, interaction.guild_id)
        if min_scale is not None and min_scale in SCALE_LABELS:
            sub.min_scale = min_scale
        if mode in (MODE_DM, MODE_MENTION, MODE_BOTH):
            sub.mode = mode
        if eew is not None:
            sub.eew = eew
        if quake is not None:
            sub.quake = quake
        if not await self._persist(interaction, sub):
            return
        notes = []
        if sub.wants_mention():
            notes.append(MENTION_NOTICE)
        if sub.wants_dm():
            notes.append(DM_HINT + "（/qtl_notify test で確認できます）")
        if not sub.prefectures:
            notes.append("対象の地域がまだありません。/qtl_notify add で追加してください。")
        await self._reply(interaction, "設定を更新しました。\n\n" + sub.describe()
                          + ("\n\n" + "\n".join(notes) if notes else ""))

    @qtl_notify.command(name="show", description="自分の購読設定を表示します（本人にだけ表示されます）")
    @app_commands.checks.cooldown(1, 3.0, key=lambda i: i.user.id)
    async def slash_show(self, interaction: discord.Interaction):
        if not await self._guard(interaction):
            return
        cur = self.store.get(interaction.user.id)
        if cur is None:
            await self._reply(interaction, "まだ購読していません。/qtl_notify add で都道府県を追加してください。")
            return
        text = cur.describe()
        if cur.wants_dm() and interaction.user.id in self._dm_failed:
            text += "\n\n⚠ 直近の DM を送れませんでした。" + DM_HINT
        await self._reply(interaction, text)

    @qtl_notify.command(name="test", description="自分に DM のテスト通知を送ります")
    @app_commands.checks.cooldown(1, 30.0, key=lambda i: i.user.id)
    async def slash_test(self, interaction: discord.Interaction):
        if not await self._guard(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        embed = discord.Embed(
            title="【テスト】購読通知",
            description="これは QTL_Bot の購読通知のテストです。このメッセージが届いていれば、DM を受け取れます。",
            color=0x3098BD, timestamp=datetime.now())
        ok = await self._send_dm(interaction.user.id, embed)
        await interaction.followup.send(
            "テスト通知を DM に送りました。" if ok else "DM を送れませんでした。" + DM_HINT, ephemeral=True)

    @qtl_notify.command(name="off", description="購読をやめます（保存した設定を削除します）")
    @app_commands.checks.cooldown(1, 3.0, key=lambda i: i.user.id)
    async def slash_off(self, interaction: discord.Interaction):
        if not await self._guard(interaction):
            return
        try:
            removed = self.store.delete(interaction.user.id)
        except OSError:
            logger.error("購読設定の削除に失敗しました（ディスク容量・権限を確認してください）")
            await self._reply(interaction, "設定を削除できませんでした。時間をおいて再度お試しください。")
            return
        self._dm_failed.discard(interaction.user.id)
        await self._reply(interaction, "購読をやめ、保存した設定を削除しました。" if removed else "購読していません。")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CommandOnCooldown):
            msg = f"続けて実行できません。{error.retry_after:.0f}秒後にもう一度お試しください。"
        else:
            logger.error(f"/qtl_notify のエラー: {type(error).__name__}")
            msg = "エラーが発生しました。時間をおいて再度お試しください。"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    # ===============================
    # 配信（他の Cog から呼ぶ）
    # ===============================
    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def schedule_quake(self, data: dict, issue_type: str, points: list, channel, mention_ok: bool) -> None:
        """地震情報の購読配信を別タスクで始める（通知本体を待たせない）。mention_ok は本体の通知を送るか。"""
        if self.store.count():
            self._spawn(self._guarded(self._dispatch_quake(data, issue_type, points, channel, mention_ok), "地震情報"))

    def schedule_eew(self, data: dict, channel) -> None:
        """EEW の購読配信を別タスクで始める。キャンセル報は通知済みの人にだけ DM する。"""
        if self.store.count():
            self._spawn(self._guarded(self._dispatch_eew(data, channel), "EEW"))

    @staticmethod
    async def _guarded(coro, label: str) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error(f"購読通知（{label}）の配信でエラー:\n{traceback.format_exc()}")

    async def _dispatch_quake(self, data: dict, issue_type: str, points: list, channel, mention_ok: bool) -> None:
        eq = data.get("earthquake", {}) or {}
        event_key = "q:" + str(eq.get("time", ""))[:16]          # 同じ地震を分単位で同一視する
        now = time.time()
        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        dm_jobs: list[tuple[int, discord.Embed]] = []
        mention_ids: list[int] = []
        for sub in self.store.all():
            m = match_quake(sub, issue_type, points, PREFECTURE_MAP)
            if m is None:
                continue
            use_dm = sub.wants_dm()
            use_mention = bool(sub.wants_mention() and mention_ok and guild_id is not None and sub.guild_id == guild_id)
            if not (use_dm or use_mention):
                continue
            if not self._quake_gate.should_notify(event_key, sub.user_id, m.max_scale, now):
                continue
            if use_dm:
                dm_jobs.append((sub.user_id, self._quake_embed(data, issue_type, m.by_pref, m.max_scale)))
            if use_mention:
                mention_ids.append(sub.user_id)
        sent = await self._send_dms(dm_jobs)
        sent_m = await self._send_mentions(channel, mention_ids, QUAKE_TYPE_MAP.get(issue_type, "地震情報"))
        if dm_jobs or mention_ids:
            logger.info(f"購読通知（地震情報）: DM {sent}/{len(dm_jobs)}件、メンション {sent_m}/{len(mention_ids)}件")

    async def _dispatch_eew(self, data: dict, channel) -> None:
        event_key = "e:" + str(data.get("EventID", ""))
        now = time.time()
        if data.get("isCancel"):
            # キャンセル報: すでに通知した人にだけ DM でキャンセルを伝える
            jobs = []
            for uid in self._eew_gate.users_notified(event_key, now):
                sub = self.store.get(uid)
                if sub and sub.wants_dm():
                    jobs.append((uid, discord.Embed(
                        title="【購読通知】緊急地震速報 キャンセル",
                        description="先程の緊急地震速報はキャンセルされました。",
                        color=0x00FF00, timestamp=datetime.now())))
            self._eew_gate.forget(event_key)
            sent = await self._send_dms(jobs)
            if jobs:
                logger.info(f"購読通知（EEWキャンセル）: DM {sent}/{len(jobs)}件")
            return

        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        dm_jobs: list[tuple[int, discord.Embed]] = []
        mention_ids: list[int] = []
        warn = False
        for sub in self.store.all():
            m = match_eew(sub, data, PREFECTURE_MAP)
            if m is None:
                continue
            use_dm = sub.wants_dm()
            use_mention = bool(sub.wants_mention() and guild_id is not None and sub.guild_id == guild_id)
            if not (use_dm or use_mention):
                continue
            if not self._eew_gate.should_notify(event_key, sub.user_id, (int(m.is_warn), m.max_scale), now):
                continue
            warn = warn or m.is_warn
            if use_dm:
                dm_jobs.append((sub.user_id, self._eew_embed(data, m)))
            if use_mention:
                mention_ids.append(sub.user_id)
        sent = await self._send_dms(dm_jobs)
        sent_m = await self._send_mentions(channel, mention_ids, "緊急地震速報（警報）" if warn else "緊急地震速報（予報）")
        if dm_jobs or mention_ids:
            logger.info(f"購読通知（EEW）: DM {sent}/{len(dm_jobs)}件、メンション {sent_m}/{len(mention_ids)}件")

    # ---- 本文 ----
    @staticmethod
    def _pref_lines(by_pref: dict[str, int], suffix: str = "") -> str:
        ordered = sorted(by_pref.items(), key=lambda kv: (-kv[1], kv[0]))
        return "\n".join(f"{p}: {_scale_label(s)}{suffix}" for p, s in ordered)

    def _quake_embed(self, data: dict, issue_type: str, by_pref: dict[str, int], max_scale: int) -> discord.Embed:
        eq = data.get("earthquake", {}) or {}
        hypo = eq.get("hypocenter", {}) or {}
        mag = hypo.get("magnitude", -1)
        name = "調査中" if issue_type == "ScalePrompt" else (hypo.get("name") or "調査中")
        embed = discord.Embed(
            title=f"【購読通知】{QUAKE_TYPE_MAP.get(issue_type, '地震情報')}",
            color=SHINDO_COLORS.get(max_scale, 0x62626B), timestamp=datetime.now())
        embed.add_field(name="対象の地域", value=self._pref_lines(by_pref), inline=False)
        embed.add_field(name="発生時刻", value=format_jma_time(eq.get("time", "不明")), inline=True)
        embed.add_field(name="震源地", value=name, inline=True)
        embed.add_field(name="マグニチュード", value=f"M{mag}" if mag not in (-1, None) else "調査中", inline=True)
        embed.set_footer(text="購読設定に基づく通知です（/qtl_notify で変更・解除）")
        return embed

    def _eew_embed(self, data: dict, m) -> discord.Embed:
        embed = discord.Embed(
            title=f"【購読通知】緊急地震速報（{'警報' if m.is_warn else '予報'}）",
            color=0xFF0000 if m.is_warn else 0xFFA500, timestamp=datetime.now())
        if m.is_warn:
            embed.description = "**強い揺れに警戒してください。**"
        if m.basis == "area":
            embed.add_field(name="対象の地域", value=self._pref_lines(m.by_pref, "程度"), inline=False)
        else:
            embed.add_field(name="対象の地域", value="震央が購読地域内です（地域ごとの予想震度は未発表）", inline=False)
        embed.add_field(name="予想最大震度", value=str(data.get("MaxIntensity", "不明")), inline=True)
        embed.add_field(name="震源", value=str(data.get("Hypocenter", "不明")), inline=True)
        mag = data.get("Magunitude") or data.get("Magnitude")
        embed.add_field(name="マグニチュード", value=f"M{mag}" if mag not in (None, "", -1, "不明") else "不明", inline=True)
        embed.set_footer(text="購読設定に基づく通知です（/qtl_notify で変更・解除）")
        return embed

    # ---- 送信 ----
    async def _send_dm(self, user_id: int, embed: discord.Embed) -> bool:
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(embed=embed)
            self._dm_failed.discard(user_id)
            return True
        except discord.NotFound:
            # アカウントが削除済み。残しておく理由が無いので設定ごと消す（個人情報を持ち続けない）
            try:
                self.store.delete(user_id)
            except OSError:
                pass
            return False
        except discord.Forbidden:
            self._dm_failed.add(user_id)           # DM を拒否している。本人が show で気づけるようにする
            return False
        except discord.HTTPException as e:
            logger.debug(f"購読通知の DM 送信に失敗: {type(e).__name__}")
            return False

    async def _send_dms(self, jobs: list[tuple[int, discord.Embed]]) -> int:
        if not jobs:
            return 0
        sem = asyncio.Semaphore(_DM_CONCURRENCY)

        async def one(uid: int, embed: discord.Embed) -> bool:
            async with sem:
                return await self._send_dm(uid, embed)

        results = await asyncio.gather(*(one(u, e) for u, e in jobs), return_exceptions=True)
        return sum(1 for r in results if r is True)

    async def _send_mentions(self, channel, user_ids: list[int], label: str) -> int:
        """通知のあったチャンネルへ、対象ユーザーだけにメンションする（地域・震度は書かない）。"""
        if not user_ids or channel is None:
            return 0
        sent = 0
        for i in range(0, len(user_ids), _MENTIONS_PER_MESSAGE):
            chunk = user_ids[i:i + _MENTIONS_PER_MESSAGE]
            try:
                # send_with_retry は Webhook 転送の経路を持つため使わない（ユーザー ID を外部へ出さない）
                await channel.send(
                    content=f"🔔 {label}（購読設定による通知）: " + " ".join(f"<@{u}>" for u in chunk),
                    allowed_mentions=discord.AllowedMentions(
                        users=[discord.Object(id=u) for u in chunk], roles=False, everyone=False),
                )
                sent += len(chunk)
            except Exception as e:
                logger.warning(f"購読通知のメンション送信に失敗: {type(e).__name__}")
        return sent
