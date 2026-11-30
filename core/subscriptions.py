"""
core/subscriptions.py
======================
ユーザーごとの地域フィルタ付き通知（購読）の、設定・判定・保存・重複防止（Discord 非依存）。

【機能の概要】
- ユーザーは都道府県（最大 MAX_PREFECTURES 件）と最小震度を設定し、地震情報（震度速報・
  震度に関する情報）と EEW（予報・警報）を、DM とチャンネル内メンションの
  どちらか（または両方）で受け取れる。
- 設定の変更・表示は本人だけ（スラッシュコマンドは常に ephemeral）。

【プライバシーとセキュリティの方針】
- 保存先は 1 つの JSON ファイル。ファイルは 0600（所有者のみ読み書き）、置き場の
  ディレクトリを新規に作る場合は 0700。書き込みは一時ファイル＋ fsync ＋ os.replace の
  アトミック更新（途中で電源が落ちても壊れない）。
- ユーザー ID や購読内容を、ログ・ダッシュボード・エラー通知に出さない（件数のみ）。
- ファイルが壊れていた場合は退避して空から始める（Bot を止めない。退避ファイルも 0600）。
- 本人以外の購読を一覧・取得する API は、判定（match_*）と配信（cogs/subscribe.py）の
  内部でのみ使う。

【判定の仕様】
- 地震情報: 発表種別が ScalePrompt / ScaleAndDestination / DetailScale のとき、points の
  各地点について、都道府県（points[].pref。無ければ addr から推定）が購読地域で、震度が
  最小震度以上なら対象。
- EEW: WarnArea（警報の予想地域）があればその地域の予想震度で判定する。WarnArea が無い
  予報は、震央地名から分かる都道府県が購読地域で、予想最大震度（MaxIntensity）が最小震度
  以上のときだけ対象（沖合など都道府県を特定できない震央の予報は対象外）。
- 同じ地震・同じ EEW イベントでは、震度（EEW は警報の発表も）が前回の通知より上がった
  ときだけ再通知する（core/subscriptions.py の SubscriberGate）。
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Mapping, Optional

logger = logging.getLogger("QTLBot")

# ===============================
# 定数
# ===============================
MAX_PREFECTURES = 10            # 1人が購読できる都道府県の最大数
DEFAULT_MIN_SCALE = 40          # 既定の最小震度（震度4）
DEFAULT_MODE = "dm"             # 既定の通知方法（DM。他のユーザーから見えない）

MODE_DM = "dm"
MODE_MENTION = "mention"
MODE_BOTH = "both"
MODES = (MODE_DM, MODE_MENTION, MODE_BOTH)
MODE_LABELS = {
    MODE_DM: "DM（本人だけに届く）",
    MODE_MENTION: "チャンネルでメンション",
    MODE_BOTH: "DM とチャンネルのメンション",
}

PREFECTURES: tuple[str, ...] = (
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県",
    "茨城県", "栃木県", "群馬県", "埼玉県", "千葉県", "東京都", "神奈川県",
    "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県", "岐阜県",
    "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県",
    "奈良県", "和歌山県", "鳥取県", "島根県", "岡山県", "広島県", "山口県",
    "徳島県", "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県",
    "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
)
_PREF_SET = frozenset(PREFECTURES)

# 震度コード（P2P地震情報の scale）→ 表示名。46（推定5弱以上）は 45 として扱う。
SCALE_LABELS: dict[int, str] = {
    10: "震度1", 20: "震度2", 30: "震度3", 40: "震度4",
    45: "震度5弱", 50: "震度5強", 55: "震度6弱", 60: "震度6強", 70: "震度7",
}
SCALE_CODES = tuple(SCALE_LABELS)
_LABEL_TO_CODE = {"1": 10, "2": 20, "3": 30, "4": 40, "5弱": 45, "5強": 50,
                  "6弱": 55, "6強": 60, "7": 70}

# 地震情報のうち、購読の対象にする発表種別（震源のみの Destination 等は震度が無いため対象外）
QUAKE_ISSUE_TYPES = ("ScalePrompt", "ScaleAndDestination", "DetailScale")


# ===============================
# 都道府県・震度の正規化
# ===============================
def normalize_prefecture(text: str | None) -> Optional[str]:
    """「岩手」「岩手県」「東京」などを正式名（岩手県・東京都…）にする。不明なら None。"""
    s = unicodedata.normalize("NFKC", text or "").strip().replace(" ", "").replace("　", "")
    if not s:
        return None
    if s in _PREF_SET:
        return s
    hits = [p for p in PREFECTURES if p[:-1] == s]       # 「岩手」→「岩手県」（北海道は完全一致で上で解決）
    return hits[0] if len(hits) == 1 else None


def search_prefectures(keyword: str | None, limit: int = 25) -> list[str]:
    """オートコンプリート用。キーワードを含む都道府県を、北から順に最大 limit 件返す。"""
    kw = unicodedata.normalize("NFKC", keyword or "").strip()
    out = [p for p in PREFECTURES if not kw or kw in p]
    return out[:limit]


def prefecture_of_text(text: str | None, pref_map: Mapping[str, str] | None = None) -> Optional[str]:
    """
    地名文字列から都道府県を求める。優先順: 区域名の対応表（pref_map）→ 先頭が都道府県名。
    例: 「岩手県沿岸北部」→ 岩手県（対応表）、「石川県志賀町」→ 石川県（先頭一致）。
    都道府県を特定できない（沖合の震央地名など）場合は None。
    """
    t = (text or "").strip()
    if not t:
        return None
    if pref_map:
        mapped = pref_map.get(t)
        if mapped in _PREF_SET:
            return mapped
    for p in PREFECTURES:
        if t.startswith(p):
            return p
    return None


def scale_code(value) -> Optional[int]:
    """
    震度コード（10〜70、46 は 45）または震度ラベル（「5弱」「震度5強」「5弱以上」「5弱程度」）を
    震度コードにする。解釈できなければ None。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if value == 46:
            return 45
        return value if value in SCALE_LABELS else None
    s = unicodedata.normalize("NFKC", str(value or "")).strip()
    s = re.sub(r"^震度", "", s)
    s = re.sub(r"(以上|程度)$", "", s).strip()
    return _LABEL_TO_CODE.get(s)


# ===============================
# 購読設定
# ===============================
@dataclass(repr=False)
class Subscription:
    """1人分の購読設定。user_id を除き、内容は本人以外に表示しない。"""
    user_id: int
    guild_id: Optional[int] = None          # 設定したサーバー（メンションはこのサーバーのチャンネルにだけ行う）
    prefectures: list[str] = field(default_factory=list)
    min_scale: int = DEFAULT_MIN_SCALE
    mode: str = DEFAULT_MODE
    eew: bool = True
    quake: bool = True
    updated_at: str = ""

    def __repr__(self) -> str:
        # 誤ってログ・例外メッセージへ出ても、ユーザー ID と購読内容が漏れないようにする
        return "Subscription(<非表示>)"

    def wants_dm(self) -> bool:
        return self.mode in (MODE_DM, MODE_BOTH)

    def wants_mention(self) -> bool:
        return self.mode in (MODE_MENTION, MODE_BOTH)

    def to_dict(self) -> dict:
        return {
            "guild_id": self.guild_id, "prefectures": list(self.prefectures),
            "min_scale": self.min_scale, "mode": self.mode,
            "eew": self.eew, "quake": self.quake, "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, user_id: int, raw: Mapping) -> "Subscription":
        """保存データから復元する。不正な値は安全な既定値に直す（例外にしない）。"""
        prefs: list[str] = []
        for p in raw.get("prefectures") or []:
            n = normalize_prefecture(p if isinstance(p, str) else None)
            if n and n not in prefs:
                prefs.append(n)
        ms = scale_code(raw.get("min_scale"))
        gid = raw.get("guild_id")
        return cls(
            user_id=user_id,
            guild_id=gid if isinstance(gid, int) and not isinstance(gid, bool) else None,
            prefectures=prefs[:MAX_PREFECTURES],
            min_scale=ms if ms is not None else DEFAULT_MIN_SCALE,
            mode=raw.get("mode") if raw.get("mode") in MODES else DEFAULT_MODE,
            eew=bool(raw.get("eew", True)),
            quake=bool(raw.get("quake", True)),
            updated_at=str(raw.get("updated_at") or ""),
        )

    def describe(self) -> str:
        """本人にだけ見せる設定の説明文。"""
        prefs = "、".join(self.prefectures) if self.prefectures else "（未設定。/qtl_notify add で追加）"
        kinds = [n for n, on in (("地震情報", self.quake), ("緊急地震速報", self.eew)) if on]
        return (
            f"**対象の地域**: {prefs}\n"
            f"**最小震度**: {SCALE_LABELS.get(self.min_scale, str(self.min_scale))}以上\n"
            f"**通知方法**: {MODE_LABELS[self.mode]}\n"
            f"**対象の情報**: {'、'.join(kinds) if kinds else '（なし）'}"
        )


class SubscriptionStore:
    """購読設定の保存（JSON ファイル、0600、アトミック更新）。"""

    VERSION = 1

    def __init__(self, path: str, max_users: int = 200):
        self._path = path
        self._max_users = max_users
        self._subs: dict[int, Subscription] = {}

    # ---- 参照 ----
    def count(self) -> int:
        return len(self._subs)

    def get(self, user_id: int) -> Optional[Subscription]:
        return self._subs.get(user_id)

    def all(self) -> list[Subscription]:
        """配信判定の内部用（全員分。呼び出し側は結果を本人以外へ出してはならない）。"""
        return list(self._subs.values())

    def is_full_for(self, user_id: int) -> bool:
        """新規ユーザーを受け入れられない（上限到達）か。登録済みのユーザーは常に False。"""
        return user_id not in self._subs and len(self._subs) >= self._max_users

    # ---- 更新 ----
    def upsert(self, sub: Subscription) -> bool:
        """保存する。新規ユーザーで上限に達していれば False（保存しない）。"""
        if self.is_full_for(sub.user_id):
            return False
        sub.updated_at = datetime.now().isoformat(timespec="seconds")
        self._subs[sub.user_id] = sub
        self._save()
        return True

    def delete(self, user_id: int) -> bool:
        if user_id not in self._subs:
            return False
        del self._subs[user_id]
        self._save()
        return True

    # ---- 読み書き ----
    def load(self) -> None:
        """ファイルから読み込む。無ければ空。壊れていれば退避して空から始める。"""
        self._subs = {}
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                doc = json.load(f)
            raw_subs = doc["subscriptions"]
            if not isinstance(raw_subs, dict):
                raise ValueError("subscriptions が辞書ではありません")
            for key, raw in raw_subs.items():
                if isinstance(raw, dict) and str(key).isdigit():
                    self._subs[int(key)] = Subscription.from_dict(int(key), raw)
        except Exception as e:
            backup = f"{self._path}.corrupt-{datetime.now().strftime('%Y%m%d%H%M%S')}"
            try:
                os.replace(self._path, backup)
                os.chmod(backup, 0o600)
            except OSError:
                backup = "（退避に失敗）"
            self._subs = {}
            logger.warning(f"購読設定ファイルを読み込めなかったため退避して空から始めます: {type(e).__name__}（退避先: {backup}）")

    def _save(self) -> None:
        directory = os.path.dirname(self._path) or "."
        os.makedirs(directory, mode=0o700, exist_ok=True)
        doc = {"version": self.VERSION,
               "subscriptions": {str(uid): s.to_dict() for uid, s in sorted(self._subs.items())}}
        fd, tmp = tempfile.mkstemp(prefix=".subscriptions-", suffix=".tmp", dir=directory)   # mkstemp は 0600 で作る
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
            os.chmod(self._path, 0o600)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


# ===============================
# 判定（純関数）
# ===============================
@dataclass(frozen=True)
class QuakeMatch:
    by_pref: dict[str, int]          # 都道府県 → その地域の最大震度コード（最小震度以上のみ）
    max_scale: int


@dataclass(frozen=True)
class EewMatch:
    by_pref: dict[str, int]          # 都道府県 → 予想震度コード
    max_scale: int
    is_warn: bool
    basis: str                       # "area"（警報の予想地域）/ "hypocenter"（震央が購読地域の予報）


def _bump(by_pref: dict[str, int], pref: str, scale: int) -> None:
    if scale > by_pref.get(pref, 0):
        by_pref[pref] = scale


def match_quake(sub: Subscription, issue_type: str, points: Iterable[Mapping],
                pref_map: Mapping[str, str] | None = None) -> Optional[QuakeMatch]:
    """地震情報（震度速報・震度に関する情報）が購読条件に合うか。合えば地域別の最大震度を返す。"""
    if not sub.quake or issue_type not in QUAKE_ISSUE_TYPES or not sub.prefectures:
        return None
    wanted = set(sub.prefectures)
    by_pref: dict[str, int] = {}
    for p in points or []:
        sc = scale_code(p.get("scale"))
        if sc is None or sc < sub.min_scale:
            continue
        pref = normalize_prefecture(p.get("pref")) or prefecture_of_text(p.get("addr"), pref_map)
        if pref in wanted:
            _bump(by_pref, pref, sc)
    if not by_pref:
        return None
    return QuakeMatch(by_pref, max(by_pref.values()))


def _eew_area_scale(area: Mapping) -> Optional[int]:
    """WarnArea 1件の予想震度コード。最大震度（Shindo1）を優先し、無ければ下限（Shindo2）。「以上」は下限。"""
    s1, s2 = area.get("Shindo1"), area.get("Shindo2")
    return scale_code(s1) if scale_code(s1) is not None else scale_code(s2)


def match_eew(sub: Subscription, data: Mapping,
              pref_map: Mapping[str, str] | None = None) -> Optional[EewMatch]:
    """EEW（Wolfx 形式のデータ）が購読条件に合うか。訓練報・キャンセル報は対象外。"""
    if not sub.eew or not sub.prefectures or data.get("isTraining") or data.get("isCancel"):
        return None
    wanted = set(sub.prefectures)
    by_pref: dict[str, int] = {}
    areas = data.get("WarnArea") or []
    if areas:
        for a in areas:
            sc = _eew_area_scale(a)
            if sc is None or sc < sub.min_scale:
                continue
            pref = normalize_prefecture(a.get("Pref")) or prefecture_of_text(a.get("Chiiki"), pref_map)
            if pref in wanted:
                _bump(by_pref, pref, sc)
        basis = "area"
    else:
        pref = prefecture_of_text(data.get("Hypocenter"), pref_map)
        sc = scale_code(data.get("MaxIntensity"))
        if pref in wanted and sc is not None and sc >= sub.min_scale:
            by_pref[pref] = sc
        basis = "hypocenter"
    if not by_pref:
        return None
    return EewMatch(by_pref, max(by_pref.values()), bool(data.get("isWarn")), basis)


# ===============================
# 重複防止
# ===============================
class SubscriberGate:
    """
    「同じ地震・同じ EEW イベントで、同じ人へ何度も通知しない」ための判定。
    レベル（震度。EEW は (警報か, 震度) の組）が前回の通知より上がったときだけ True を返す。
    古いエントリは ttl_sec で破棄し、件数にも上限を設ける（メモリを増やさない）。
    """

    MAX_ENTRIES = 5000

    def __init__(self, ttl_sec: float):
        self._ttl = ttl_sec
        self._d: dict[tuple[str, int], tuple[object, float]] = {}
        self._last_purge = float("-inf")

    def _purge(self, now: float) -> None:
        """期限切れの掃除。呼ぶたびに全件を走査しないよう、一定間隔（最大60秒）に1回だけ行う。"""
        if now - self._last_purge >= min(60.0, self._ttl):
            self._last_purge = now
            self._d = {k: v for k, v in self._d.items() if now - v[1] <= self._ttl}

    def should_notify(self, event_key: str, user_id: int, level, now: float) -> bool:
        """通知すべきなら True を返し、記録を更新する。"""
        self._purge(now)
        prev = self._d.get((event_key, user_id))
        if prev is not None and now - prev[1] <= self._ttl and not level > prev[0]:
            return False
        self._d[(event_key, user_id)] = (level, now)
        while len(self._d) > self.MAX_ENTRIES:              # 上限を超えたら古い順に捨てる
            self._d.pop(next(iter(self._d)))
        return True

    def users_notified(self, event_key: str, now: float) -> list[int]:
        """このイベントですでに通知した（期限内の）ユーザー。"""
        return [uid for (k, uid), (_, ts) in self._d.items() if k == event_key and now - ts <= self._ttl]

    def forget(self, event_key: str) -> None:
        self._d = {k: v for k, v in self._d.items() if k[0] != event_key}
