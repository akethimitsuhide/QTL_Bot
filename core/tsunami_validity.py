"""
core/tsunami_validity.py
=========================
津波予報（気象庁HPのJSON、VTSE41）の有効期間（Head.ValidDateTime）の扱い（純関数・単純なクラスのみ）。

【背景】
津波予報（若干の海面変動）だけは、解除の電文が発表されず、Head.ValidDateTime（有効期限）が
過ぎることで終了する。津波警報・注意報は解除の電文で終わり、ValidDateTime は付かない。
そこで、津波予報の通知には有効期限を表示し、期限になったら「有効期間が終了しました」と通知する。

【方針】
- 期限の管理は EventID 単位。同じ津波（同じ EventID）の続報が届いたら、古い期限は取り消し、
  新しい ValidDateTime で数え直す（register は同じ EventID を上書きする）。
- 同じ EventID が津波注意報・津波警報へ切り替わった、または解除された場合は、期限切れの通知を
  出さない（decide_validity_action が cancel を返す）。
- 状態は保存しない（Bot の再起動で消える）。再起動後に新しく届いた津波予報だけが対象。
- 有効期限がすでに過ぎている津波予報（遅れて取得した古い情報など）は、期限切れの通知対象にしない。
- Discord・core.config には依存しない（環境変数なしで単体テストできる）。
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

JST = timezone(timedelta(hours=9))

# decide_validity_action の戻り値
ACTION_REGISTER = "register"   # 期限を登録（既にあれば上書き）する
ACTION_CANCEL = "cancel"       # その EventID の期限を取り消す（無ければ何もしない）
ACTION_IGNORE = "ignore"       # 何もしない（EventID が無く、対象を特定できない）

# 津波予報（若干の海面変動）の危険度。cogs/tsunami.py の WARN_LEVELS と同じ値
FORECAST_LEVEL = 1


def parse_valid_datetime(raw) -> Optional[datetime]:
    """
    Head.ValidDateTime（ISO 8601。例: "2026-12-01T15:00:00+09:00"）を JST の aware な
    datetime にする。値が無い・解釈できない場合は None。タイムゾーンが無ければ JST とみなす。
    """
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=JST)
    return dt.astimezone(JST)


def format_valid_until(dt: datetime) -> str:
    """Embed 用の表記。例: 2026年12月1日15時00分まで"""
    dt = dt.astimezone(JST)
    return f"{dt.year}年{dt.month}月{dt.day}日{dt.hour}時{dt.minute:02d}分まで"


def format_valid_spoken(dt: datetime) -> str:
    """読み上げテンプレートの {有効期限} 用。年は読まない。例: 12月1日15時00分"""
    dt = dt.astimezone(JST)
    return f"{dt.month}月{dt.day}日{dt.hour}時{dt.minute:02d}分"


def decide_validity_action(event_id, valid_at: Optional[datetime], max_level: int,
                           is_cancelled: bool, now: datetime) -> str:
    """
    届いた津波予報・警報・注意報の電文に対して、有効期限の管理をどうするかを決める。

    - 登録: 津波予報だけ（最大の危険度が予報）で、ValidDateTime があり、まだ過ぎていない
    - 取り消し: 上記以外（注意報・警報への切り替え、解除、有効期限が無い・既に過ぎている電文）。
      同じ EventID に以前の期限が登録されていれば消す
    - 無視: EventID が無い（どの津波か特定できない）
    """
    if not event_id:
        return ACTION_IGNORE
    if (is_cancelled or max_level != FORECAST_LEVEL
            or valid_at is None or valid_at <= now):
        return ACTION_CANCEL
    return ACTION_REGISTER


@dataclass(frozen=True)
class ValidityEntry:
    """期限切れを通知するために覚えておく、1つの津波予報の情報。"""
    event_id: str
    valid_at: datetime     # 有効期限（JST の aware）
    title: str             # 通知・読み上げに使う情報名（例: 津波予報）
    report_text: str       # 発表時刻の表示文字列（例: 2026年11月30日13時00分頃）


class ValidityTracker:
    """EventID ごとの有効期限を覚えておき、期限が来たものを取り出す。"""

    def __init__(self) -> None:
        self._entries: dict[str, ValidityEntry] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, event_id: str) -> Optional[ValidityEntry]:
        return self._entries.get(event_id)

    def register(self, entry: ValidityEntry) -> None:
        """期限を登録する。同じ EventID があれば上書きする（＝古い期限の取り消し）。"""
        self._entries[entry.event_id] = entry

    def cancel(self, event_id: str) -> bool:
        """期限を取り消す。登録されていて取り消した場合のみ True。"""
        return self._entries.pop(event_id, None) is not None

    def pop_due(self, now: datetime) -> list[ValidityEntry]:
        """有効期限が now 以前のものを、期限の早い順に取り出す（取り出したものは消える）。"""
        due = sorted((e for e in self._entries.values() if e.valid_at <= now),
                     key=lambda e: e.valid_at)
        for entry in due:
            del self._entries[entry.event_id]
        return due

    def seconds_until_next(self, now: datetime) -> Optional[float]:
        """いちばん近い期限までの秒数（0以上）。登録が無ければ None。"""
        if not self._entries:
            return None
        nearest = min(e.valid_at for e in self._entries.values())
        return max(0.0, (nearest - now).total_seconds())
