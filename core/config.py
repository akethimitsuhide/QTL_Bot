"""
core/config.py
===============
QTL_Bot の全環境変数・グローバル設定値を1箇所に集約するモジュール。

【設計方針】
- .env の読み込みと全ての os.getenv() 呼び出しはこのファイルのみで行う。
- 他のモジュール（cogs/*.py, core/*.py）は
  `from core.config import CHANNEL_ID, QUAKE_MIN_SCALE, ...`
  のように必要な定数だけを import する。
- 循環importを避けるため、このファイルは logger 以外の
  他モジュール（cogs等）に依存してはならない。

【bot.py からの移行元】
元 bot.py の 1〜90行目付近（import 直後〜Bot初期化前）に相当。
"""
import os
import logging

from core.env_loader import load_env_files
from core.channels import parse_channel_ids

# ===============================
# ロガー（設定値読み込み時のログ出力用）
# ===============================
# 本格的なハンドラー設定は core/logging_setup.py の setup_logging() が行う。
# ここでは「モジュール名 QTLBot」のロガーを取得するだけ。
logger = logging.getLogger("QTLBot")

# ===============================
# .env 読み込み
# ===============================
# 【2026-08-27 変更】.env整理案⑩により、.env本体に加えてカテゴリ別
# ファイル（.env.kyoshin 等、存在すれば）も自動的に追加読み込みする
# ようになった。読み込み処理自体は core/env_loader.py に集約している
# （詳細・優先順位のルールはそちらのdocstring参照）。
load_env_files()


# ===============================
# 環境変数ヘルパー
# ===============================
def _require_env(key: str) -> str:
    value = os.getenv(key)
    if not value:
        logger.critical(f"環境変数 {key} が設定されていません。.env を確認してください。")
        raise SystemExit(1)
    return value


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, str(default)))
    except ValueError:
        return default


def _getenv_nonempty(key: str, default: str) -> str:
    """
    os.getenv() の空文字フォールバック問題を回避するヘルパー。

    .env に `KEY=`（値が空）とだけ書かれている場合、os.getenv(key, default)
    は「キーが存在する」とみなして空文字列を返してしまい、default 側へ
    フォールバックしない。特にチャンネルID系の多段フォールバック
    （例: EEW_CHANNEL_ID未設定→CHANNEL_IDを使う、という設計）では、
    .env.example をそのまま .env にコピーしただけの状態（各行が
    `KEY=` の空値）で int() 変換が失敗し Bot が起動できなくなる。
    このヘルパーは値が空文字列の場合も「未設定」として扱い、
    default 引数（＝呼び出し側で組み立てた次のフォールバック値）を返す。
    """
    value = os.getenv(key)
    if value is None or value.strip() == "":
        return default
    return value


def _channel_ids(*keys: str) -> list[int]:
    """
    チャンネルID（カンマ区切りで複数可）を、keys の順に見て最初に「空でない」ものから読む。
    例: _channel_ids("EEW_CHANNEL_ID", "CHANNEL_ID") は、EEW_CHANNEL_ID が設定されていればそれ、
    空・未設定なら CHANNEL_ID を使う（従来の多段フォールバックと同じ）。
    数字以外の語は警告を出して無視する（Bot は止まらない。CHANNEL_ID だけは必須のため別に検査する）。
    """
    for key in keys:
        raw = _getenv_nonempty(key, "")
        if not raw:
            continue
        ids, rejected = parse_channel_ids(raw)
        for token in rejected:
            logger.warning(f"{key} に無効なチャンネルIDがあります（無視します）: {token!r}")
        if ids:
            return ids
    return []


def _first(ids: list[int]) -> int:
    """複数指定の先頭のID（従来の単一IDとしての互換用。未設定は 0）。"""
    return ids[0] if ids else 0


_BOOL_TRUE = ("1", "true", "yes")
_BOOL_FALSE = ("0", "false", "no", "off")


def _env_bool(key: str, default: bool) -> bool:
    v = os.getenv(key, "")
    if not v:
        return default
    s = v.strip().lower()
    if s in _BOOL_TRUE:
        return True
    # 【2026-10-26 追加】"ture" のような綴りミスは、従来は黙って False（無効）扱いになり、
    # 機能が動かない原因に気づけなかった。判定結果は変えず、認識できない値だけ警告する。
    if s and s not in _BOOL_FALSE:
        logging.getLogger("QTLBot").warning(
            f"環境変数 {key}={v!r} は真偽値として認識できないため false 扱いにします "
            f"(有効にするには true / 1 / yes、無効にするには false / 0 / no / off)"
        )
    return False


def _env_hex_color(key: str, default: int) -> int:
    """
    16進カラーコード（例: "0x3098BD" / "#3098BD" / "3098BD"）を
    int（discord.Embed の color 引数にそのまま渡せる形式）に変換する。

    "0x" プレフィックス・"#" プレフィックスのどちらでも受け付ける
    （HTML/CSS で見慣れた "#RRGGBB" 表記でも .env に書けるようにするため）。
    未設定・空文字・不正な値の場合は default（＝現行の配色）にフォール
    バックし、ここで起動を止めることはしない（配色設定の誤りで Bot が
    起動しなくなるのは過剰なため、警告ログを出して安全側の既定値を使う）。
    """
    v = os.getenv(key, "").strip()
    if not v:
        return default
    v = v.removeprefix("0x").removeprefix("0X").removeprefix("#")
    try:
        return int(v, 16)
    except ValueError:
        logger.warning(
            f"{key} の値 {os.getenv(key)!r} は16進カラーコードとして解釈できません。"
            f"デフォルト値 (0x{default:06X}) を使用します。"
        )
        return default


# ===============================
# ロギング設定
# ===============================
LOG_MAX_BYTES             = int(os.getenv("LOG_MAX_BYTES", "10485760"))   # 10 MB
LOG_BACKUP_COUNT          = int(os.getenv("LOG_BACKUP_COUNT", "7"))
# 圧縮済みログ（.gz）を残す日数。1以上なら日数で消し、世代数（LOG_BACKUP_COUNT）は見ない。
# 0（既定）なら従来どおり世代数で消す。履歴機能（地震情報・EEW・通知）はログから読むため、
# 履歴を長く残したいときはこちらを設定する（core/log_archive.py）。
LOG_KEEP_DAYS             = max(0, int(os.getenv("LOG_KEEP_DAYS", "0")))
LOG_LEVEL                 = os.getenv("LOG_LEVEL", "INFO")
LOG_LEVEL_FILE            = os.getenv("LOG_LEVEL_FILE", LOG_LEVEL)
LOG_LEVEL_CONSOLE         = os.getenv("LOG_LEVEL_CONSOLE", LOG_LEVEL)
LOG_DUPLICATE_THRESHOLD   = int(os.getenv("LOG_DUPLICATE_THRESHOLD", "60"))
LOG_SUPPRESS_HTTP_SUCCESS = os.getenv("LOG_SUPPRESS_HTTP_SUCCESS", "true").lower() == "true"

# 【2026-10-26 追加】強震モニタ・揺れ検知（kyoshin*.py）のログだけに適用する最低ログレベル。
# 既定 INFO は従来どおり。WARNING にすると揺れ検知の INFO ログ（イベントのマージ・初回通知など）を
# 出さず、WARNING / ERROR のみ残す。他モジュールのログには影響しない。
KYOSHIN_LOG_LEVEL         = os.getenv("KYOSHIN_LOG_LEVEL", "INFO")

# 【2026-08-29 追加】ログファイルの出力先パス。
# 従来は core/logging_setup.py 内で "qtlbot.log"（相対パス）を直接
# 指定していたため、systemdサービス化等で WorkingDirectory の設定を
# 誤ると、意図しないディレクトリにログが書き込まれる（最悪、権限エラーで
# ログ自体が書けなくなる）事故が起こりうる状態だった。
# LOG_FILE_PATH が未設定の場合は、プロジェクトルート
# （このファイルの1階層上 = core/ の親ディレクトリ）基準の絶対パスを
# デフォルト値とすることで、実行時のカレントディレクトリに依存しない
# 挙動を保証する。値が空文字列（.env に `LOG_FILE_PATH=` とだけ書かれた
# 状態）の場合も「未設定」として扱うため _getenv_nonempty を使う。
_PROJECT_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_FILE_PATH = _getenv_nonempty(
    "LOG_FILE_PATH", os.path.join(_PROJECT_ROOT_DIR, "qtlbot.log")
)

# ===============================
# Discord 基本設定
# ===============================
BOT_TOKEN = _require_env("BOT_TOKEN")

_channel_id_raw = _require_env("CHANNEL_ID")
# CHANNEL_ID はカンマ区切りで複数指定できる（先頭が従来の CHANNEL_ID。core/channels.py 参照）
CHANNEL_IDS, _bad_channel_ids = parse_channel_ids(_channel_id_raw)
if _bad_channel_ids or not CHANNEL_IDS:
    logger.critical(
        f"CHANNEL_ID は数値（複数ならカンマ区切り）で指定してください（現在の値: {_channel_id_raw!r}）"
    )
    raise SystemExit(1)
CHANNEL_ID = CHANNEL_IDS[0]

# ===============================
# 音声設定（AquesTalkPi / ScratchTTS）
# ===============================
# TTS_ENGINE: "aquestalk"（デフォルト、ローカルのAquesTalkPiバイナリを使用）
#             または "scratchtts"（Scratch の音声合成APIをネットワーク経由で使用）
TTS_ENGINE = os.getenv("TTS_ENGINE", "aquestalk").strip().lower()
if TTS_ENGINE not in ("aquestalk", "scratchtts"):
    logger.warning(f"TTS_ENGINE の値が不正です（{TTS_ENGINE!r}）。aquestalk にフォールバックします")
    TTS_ENGINE = "aquestalk"

_raw_aquestalk = os.getenv("AQUESTALK_PATH", "").strip().rstrip("/")
if _raw_aquestalk:
    if os.path.isdir(_raw_aquestalk):
        _raw_aquestalk = os.path.join(_raw_aquestalk, "AquesTalkPi")
        logger.info(
            f"AQUESTALK_PATH にディレクトリが指定されています。"
            f"実行ファイルを自動補完しました: {_raw_aquestalk}"
        )
    if not os.path.isfile(_raw_aquestalk):
        logger.warning(f"AQUESTALK_PATH のファイルが見つかりません: {_raw_aquestalk} → 音声機能を無効化します")
        _raw_aquestalk = ""
    elif not os.access(_raw_aquestalk, os.X_OK):
        logger.warning(f"AQUESTALK_PATH に実行権限がありません: {_raw_aquestalk} → 音声機能を無効化します")
        logger.warning("  修正するには: chmod +x " + _raw_aquestalk)
        _raw_aquestalk = ""
AQUESTALK_PATH  = _raw_aquestalk or None
AQUESTALK_SPEED = int(os.getenv("AQUESTALK_SPEED", "150"))
AUDIO_PLAYER    = os.getenv("AUDIO_PLAYER", "aplay")

# ScratchTTS のピッチシフト（core/tts_engines.py._pitch_shift_ffmpeg）で
# 使用する ffmpeg の実行コマンド（またはフルパス）。
# デフォルトはコマンド名のみとし、OSのPATHから解決させる
# （Raspberry Pi OS 等、`apt install ffmpeg` で標準的にPATHへ入る
# 環境を主に想定）。PATHが通っていない・別名でインストールされている
# 等の環境では、ここに絶対パスを指定することで対応できる。
# 【2026-08-04】入力音声のサンプルレート取得は ffprobe ではなく
# Python標準の wave モジュールで完結させる方針としたため、
# ffprobe（FFPROBE_PATH）への依存は撤廃した。ScratchTTSのレスポンスが
# WAV形式でない場合はピッチシフト自体を諦める（元音声のまま再生する）。
FFMPEG_PATH  = os.getenv("FFMPEG_PATH", "ffmpeg")

if TTS_ENGINE == "aquestalk" and not AQUESTALK_PATH:
    logger.info("AQUESTALK_PATH 未設定のため音声読み上げ機能は無効です（TTS_ENGINE=aquestalk）")

# ── ScratchTTS（Scratch音声合成API） ──
# エンドポイント仕様: https://synthesis-service.scratch.mit.edu/synth
#   ?locale=<言語ロケール>&gender=<female|male>&text=<喋る内容>
# ネットワーク経由のためレイテンシがAquesTalkPiより大きく、
# 外部サービスの可用性に依存する点に留意（fetch失敗時は読み上げをスキップする）。
SCRATCHTTS_URL    = os.getenv("SCRATCHTTS_URL", "https://synthesis-service.scratch.mit.edu/synth")
SCRATCHTTS_LOCALE = os.getenv("SCRATCHTTS_LOCALE", "ja-JP")
SCRATCHTTS_GENDER = os.getenv("SCRATCHTTS_GENDER", "female").strip().lower()
if SCRATCHTTS_GENDER not in ("female", "male"):
    logger.warning(f"SCRATCHTTS_GENDER の値が不正です（{SCRATCHTTS_GENDER!r}）。female にフォールバックします")
    SCRATCHTTS_GENDER = "female"
SCRATCHTTS_TIMEOUT_SEC = float(os.getenv("SCRATCHTTS_TIMEOUT_SEC", "10"))
# 読み上げ音量の倍率。Scratch 本体は読み上げを 250% で再生するため、既定は 2.5。
SCRATCHTTS_VOLUME = min(10.0, max(0.1, _env_float("SCRATCHTTS_VOLUME", 2.5)))
# 読み上げの速さの倍率（1.0 で取得した音声のまま。声の高さは変わらない）。
SCRATCHTTS_SPEED = min(2.0, max(0.8, _env_float("SCRATCHTTS_SPEED", 1.15)))

# ===============================
# チャンネル ID 設定
# ===============================
# 各 *_CHANNEL_IDS は、カンマ区切りで複数指定された場合の全ID（core/channels.py の resolve_channels で
# 解決し、複数あれば全チャンネルへ同時に送る）。*_CHANNEL_ID は従来の互換用に、その先頭のID（未設定は 0）。
EEW_CHANNEL_IDS       = _channel_ids("EEW_CHANNEL_ID", "CHANNEL_ID")
QUAKE_CHANNEL_IDS     = _channel_ids("QUAKE_CHANNEL_ID", "CHANNEL_ID")
TSUNAMI_CHANNEL_IDS   = _channel_ids("TSUNAMI_CHANNEL_ID", "CHANNEL_ID")
OTHER_CHANNEL_IDS     = _channel_ids("OTHER_CHANNEL_ID", "CHANNEL_ID")
P2P_EEW_CHANNEL_IDS   = _channel_ids("P2P_EEW_CHANNEL_ID", "EEW_CHANNEL_ID", "CHANNEL_ID")
KYOSHIN_CHANNEL_IDS   = _channel_ids("KYOSHIN_CHANNEL_ID", "OTHER_CHANNEL_ID", "CHANNEL_ID")
ADMIN_CHANNEL_IDS     = _channel_ids("ADMIN_CHANNEL_ID")
VOLCANO_CHANNEL_IDS   = _channel_ids("VOLCANO_CHANNEL_ID", "CHANNEL_ID")
USGS_CHANNEL_IDS      = _channel_ids("USGS_CHANNEL_ID", "QUAKE_CHANNEL_ID", "CHANNEL_ID")
DIGEST_CHANNEL_IDS    = _channel_ids("DIGEST_CHANNEL_ID", "CHANNEL_ID")
QUAKE_SUMMARY_CHANNEL_IDS = _channel_ids("QUAKE_SUMMARY_CHANNEL_ID", "QUAKE_CHANNEL_ID", "CHANNEL_ID")

EEW_CHANNEL_ID       = _first(EEW_CHANNEL_IDS)
QUAKE_CHANNEL_ID     = _first(QUAKE_CHANNEL_IDS)
TSUNAMI_CHANNEL_ID   = _first(TSUNAMI_CHANNEL_IDS)
OTHER_CHANNEL_ID     = _first(OTHER_CHANNEL_IDS)
P2P_EEW_CHANNEL_ID   = _first(P2P_EEW_CHANNEL_IDS)
KYOSHIN_CHANNEL_ID   = _first(KYOSHIN_CHANNEL_IDS)
ADMIN_CHANNEL_ID     = _first(ADMIN_CHANNEL_IDS)
VOLCANO_CHANNEL_ID   = _first(VOLCANO_CHANNEL_IDS)
USGS_CHANNEL_ID      = _first(USGS_CHANNEL_IDS)
DIGEST_CHANNEL_ID    = _first(DIGEST_CHANNEL_IDS)
QUAKE_SUMMARY_CHANNEL_ID = _first(QUAKE_SUMMARY_CHANNEL_IDS)

# ===============================
# USGS 地震情報設定
# ===============================
USGS_ENABLED               = _env_bool("USGS_ENABLED", True)
USGS_MAGNITUDE_MIN         = float(os.getenv("USGS_MAGNITUDE_MIN", "5.0"))
USGS_FETCH_INTERVAL        = int(os.getenv("USGS_FETCH_INTERVAL", "600"))
USGS_REGION_LAT_MIN        = float(os.getenv("USGS_REGION_LAT_MIN", "20"))
USGS_REGION_LAT_MAX        = float(os.getenv("USGS_REGION_LAT_MAX", "50"))
USGS_REGION_LON_MIN        = float(os.getenv("USGS_REGION_LON_MIN", "120"))
USGS_REGION_LON_MAX        = float(os.getenv("USGS_REGION_LON_MAX", "180"))
USGS_NOTIFICATION_COOLDOWN = int(os.getenv("USGS_NOTIFICATION_COOLDOWN", "300"))

# ===============================
# リソース監視設定
# ===============================
RESOURCE_MONITORING_ENABLED = _env_bool("RESOURCE_MONITORING_ENABLED", True)
RESOURCE_CHECK_INTERVAL     = _env_int("RESOURCE_CHECK_INTERVAL", 3600)

# Web Dashboard のグラフ・履歴表示（/status/history）用のスナップショット
# 記録間隔・保持件数。RESOURCE_CHECK_INTERVAL（ログ出力用、デフォルト
# 1時間）とは別に、グラフとして見るには細かい間隔での記録が望ましい
# ため、専用の設定値を用意した。デフォルトは300秒（5分）間隔 ×
# 288件 = 24時間分。メモリ上のリングバッファ（deque）にのみ保持し、
# 外部DB等は使用しない（Bot再起動でリセットされる）。
STATUS_HISTORY_INTERVAL = _env_int("STATUS_HISTORY_INTERVAL", 300)
STATUS_HISTORY_MAXLEN   = _env_int("STATUS_HISTORY_MAXLEN", 288)

# ===============================
# ウォッチドッグ（systemd 連携・沈黙検知）【2026-12-06 追加】
# ===============================
# WATCHDOG_ENABLE: 監視ループを動かす。systemd 配下（WatchdogSec 設定あり）なら、イベントループが
#   生きている間だけ定期的に WATCHDOG=1 を送る（固まったら systemd が再起動する）。systemd 配下で
#   なくても、P2P の沈黙検知とイベントループ遅延の警告は動く。
# WATCHDOG_SILENCE_SEC: 接続中の P2P から、この秒数のあいだ何も届かなければ管理者へ通知する（0 で無効）。
# WATCHDOG_LOOP_LAG_WARN_SEC: イベントループの遅れがこの秒数を超えたら警告ログを出す（0 で無効）。
WATCHDOG_ENABLE            = _env_bool("WATCHDOG_ENABLE", True)
WATCHDOG_SILENCE_SEC       = max(0, _env_int("WATCHDOG_SILENCE_SEC", 900))
WATCHDOG_LOOP_LAG_WARN_SEC = max(0.0, _env_float("WATCHDOG_LOOP_LAG_WARN_SEC", 5.0))
DISK_WARNING_THRESHOLD      = _env_int("DISK_WARNING_THRESHOLD", 80)
DISK_ERROR_THRESHOLD        = _env_int("DISK_ERROR_THRESHOLD", 90)

# ===============================
# Web Dashboard 設定
# ===============================
# 有効化。既定は false（.env.example と同じ）。"true" と書いたときだけ有効
# （1 / yes は有効にならない。ポートを意図せず開かないための従来どおりの挙動）。
WEB_DASHBOARD_ENABLED = os.getenv("WEB_DASHBOARD_ENABLED", "false").strip().lower() == "true"

WEB_DASHBOARD_PORT = int(os.getenv("WEB_DASHBOARD_PORT", "8080"))

# バインドアドレス。既定は 127.0.0.1（ローカルホストのみ）。
# LAN 内の別端末から見たい場合などは .env で WEB_DASHBOARD_HOST=0.0.0.0 等を指定する。
WEB_DASHBOARD_HOST = os.getenv("WEB_DASHBOARD_HOST", "127.0.0.1").strip()

# アクセスを許可するクライアント IP のカンマ区切りリスト（CIDR 表記も可。例: "192.168.1.0/24"）。
# 空（未設定）なら IP 制限は行わず、WEB_DASHBOARD_HOST 側の制御のみに委ねる。
_raw_allowed_ips = os.getenv("WEB_DASHBOARD_ALLOWED_IPS", "").strip()
WEB_DASHBOARD_ALLOWED_IPS = [
    ip.strip() for ip in _raw_allowed_ips.split(",") if ip.strip()
] if _raw_allowed_ips else []

# アクセストークン（任意）。設定すると /health 以外の全ページ・API で認証が必要になる。
#   - curl 等: Authorization: Bearer <トークン> ヘッダー
#   - ブラウザ: /login でトークンを入力 → セッションクッキー（7日間）
# 空（未設定）なら認証なし。詳細は core/dashboard_auth.py。
WEB_DASHBOARD_TOKEN = os.getenv("WEB_DASHBOARD_TOKEN", "").strip()

# ===============================
# ヘルスチェック設定
# ===============================
HEALTH_CHECK_TIMEOUT   = 5
HEALTH_CHECK_CACHE_TTL = 30
ERROR_NOTIFICATION_TTL = 3600

# ===============================
# EEW フィルター（Wolfx）
# ===============================
EEW_MIN_INTENSITY = _env_int("EEW_MIN_INTENSITY", 0)

# ===============================
# 地震通知フィルター
# ===============================
QUAKE_MIN_SCALE              = _env_int("QUAKE_MIN_SCALE", 0)
QUAKE_MIN_MAG                = float(os.getenv("QUAKE_MIN_MAG", "0.0"))
QUAKE_MIN_DEPTH              = _env_int("QUAKE_MIN_DEPTH", 0)
QUAKE_MAX_DEPTH              = _env_int("QUAKE_MAX_DEPTH", 9999)
QUAKE_ENABLE_SCALE_PROMPT    = _env_bool("QUAKE_ENABLE_SCALE_PROMPT", True)
QUAKE_ENABLE_DESTINATION     = _env_bool("QUAKE_ENABLE_DESTINATION", True)
QUAKE_ENABLE_SCALE_AND_DEST  = _env_bool("QUAKE_ENABLE_SCALE_AND_DEST", True)
QUAKE_ENABLE_DETAIL_SCALE    = _env_bool("QUAKE_ENABLE_DETAIL_SCALE", True)
QUAKE_ENABLE_FOREIGN         = _env_bool("QUAKE_ENABLE_FOREIGN", True)
QUAKE_ENABLE_OTHER           = _env_bool("QUAKE_ENABLE_OTHER", True)

# 各地の震度に関する情報で、最大震度より1階級小さい震度を観測した
# 観測点数がこの件数以上の場合、都道府県ごとに1地点だけを代表として
# 表示し「（以下略）」を付けて省略する（通知文の肥大化防止）。
QUAKE_INTENSITY_COLLAPSE_THRESHOLD = _env_int("QUAKE_INTENSITY_COLLAPSE_THRESHOLD", 10)

# 緊急地震速報（EEW）で、警報対象の府県予報区数（region_map.json変換後）
# がこの件数以上の場合、pref_region_map.json でさらに地方予報区へ変換して
# 通知・読み上げる（例: 「北海道道南,北海道道央,...,千葉」10件以上
# → 「北海道,東北,関東」）。
EEW_REGION_COLLAPSE_THRESHOLD = _env_int("EEW_REGION_COLLAPSE_THRESHOLD", 10)

# EEW 読み上げテンプレート（.env.yomiage。書式・タグは core/yomiage.py 参照）。
# 未設定・空の場合は core.yomiage.EEW_DEFAULTS（従来と同じ文言）を使う。
YOMI_EEW_FIRST_WARN = _getenv_nonempty("YOMI_EEW_FIRST_WARN", "")
YOMI_EEW_FIRST_FORECAST = _getenv_nonempty("YOMI_EEW_FIRST_FORECAST", "")
YOMI_EEW_UPDATE_WARN = _getenv_nonempty("YOMI_EEW_UPDATE_WARN", "")
YOMI_EEW_UPDATE_INTENSITY = _getenv_nonempty("YOMI_EEW_UPDATE_INTENSITY", "")
YOMI_EEW_UPDATE_HYPO = _getenv_nonempty("YOMI_EEW_UPDATE_HYPO", "")
YOMI_EEW_CANCEL = _getenv_nonempty("YOMI_EEW_CANCEL", "")

# 地震情報 読み上げテンプレート（同上）
YOMI_QUAKE_SCALE_PROMPT = _getenv_nonempty("YOMI_QUAKE_SCALE_PROMPT", "")
YOMI_QUAKE_DESTINATION = _getenv_nonempty("YOMI_QUAKE_DESTINATION", "")
YOMI_QUAKE_SCALE_DEST_STRONG = _getenv_nonempty("YOMI_QUAKE_SCALE_DEST_STRONG", "")
YOMI_QUAKE_SCALE_DEST = _getenv_nonempty("YOMI_QUAKE_SCALE_DEST", "")
YOMI_QUAKE_FOREIGN = _getenv_nonempty("YOMI_QUAKE_FOREIGN", "")
YOMI_QUAKE_OTHER = _getenv_nonempty("YOMI_QUAKE_OTHER", "")

# 津波 読み上げテンプレート（同上）
YOMI_TSUNAMI_P2P_ISSUED = _getenv_nonempty("YOMI_TSUNAMI_P2P_ISSUED", "")
YOMI_TSUNAMI_P2P_ISSUED_PLAIN = _getenv_nonempty("YOMI_TSUNAMI_P2P_ISSUED_PLAIN", "")
YOMI_TSUNAMI_P2P_CANCEL = _getenv_nonempty("YOMI_TSUNAMI_P2P_CANCEL", "")
YOMI_TSUNAMI_JMA_ISSUED = _getenv_nonempty("YOMI_TSUNAMI_JMA_ISSUED", "")
YOMI_TSUNAMI_JMA_CANCEL = _getenv_nonempty("YOMI_TSUNAMI_JMA_CANCEL", "")
YOMI_TSUNAMI_JMA_VALIDITY_END = _getenv_nonempty("YOMI_TSUNAMI_JMA_VALIDITY_END", "")
YOMI_TSUNAMI_COASTAL = _getenv_nonempty("YOMI_TSUNAMI_COASTAL", "")
YOMI_TSUNAMI_OFFSHORE = _getenv_nonempty("YOMI_TSUNAMI_OFFSHORE", "")
YOMI_TSUNAMI_TIDE_TIME = _getenv_nonempty("YOMI_TSUNAMI_TIDE_TIME", "")

# 長周期地震動・その他／USGS／火山 読み上げテンプレート（同上）
YOMI_OTHER_LONG_PERIOD = _getenv_nonempty("YOMI_OTHER_LONG_PERIOD", "")
YOMI_OTHER_ADVISORY = _getenv_nonempty("YOMI_OTHER_ADVISORY", "")
YOMI_OTHER_HYPO_UPDATE = _getenv_nonempty("YOMI_OTHER_HYPO_UPDATE", "")
YOMI_OTHER_NANKAI = _getenv_nonempty("YOMI_OTHER_NANKAI", "")
YOMI_OTHER_KANCHI = _getenv_nonempty("YOMI_OTHER_KANCHI", "")
YOMI_USGS_QUAKE = _getenv_nonempty("YOMI_USGS_QUAKE", "")
YOMI_VOLCANO_INFO = _getenv_nonempty("YOMI_VOLCANO_INFO", "")
YOMI_VOLCANO_ERUPTION_FLASH = _getenv_nonempty("YOMI_VOLCANO_ERUPTION_FLASH", "")
YOMI_VOLCANO_ERUPTION_WARNING = _getenv_nonempty("YOMI_VOLCANO_ERUPTION_WARNING", "")

# ===============================
# 津波・その他通知フィルター
# ===============================
# 通知種類ごとの ON/OFF（false にすると、その種類の Discord 通知・読み上げ・効果音をすべて止める）。
# 他の種類（TSUNAMI_ENABLE・ENABLE_LONG_PERIOD・ENABLE_ADVISORY・USGS_ENABLED・
# KYOSHIN_NOTIFY_ENABLE・JISHIN_KANCHI_ENABLE）も同じ考え方で、既存の設定をそのまま使う。
EEW_ENABLE         = _env_bool("EEW_ENABLE", True)
QUAKE_ENABLE       = _env_bool("QUAKE_ENABLE", True)
VOLCANO_ENABLE     = _env_bool("VOLCANO_ENABLE", True)
TSUNAMI_ENABLE     = _env_bool("TSUNAMI_ENABLE", True)
ENABLE_LONG_PERIOD = _env_bool("ENABLE_LONG_PERIOD", True)
# 推計震度分布図（気象庁HP。250mメッシュ）を「その他」チャンネルへ地図付きで通知する（2026-11-14追加）
ENABLE_ESTIMATED_INTENSITY = _env_bool("ENABLE_ESTIMATED_INTENSITY", True)
# 一覧（list.json）の確認間隔（秒、最小30）。変化が無いときは条件付きGETで本文は転送されない
ESTIMATED_INTENSITY_POLL_SECONDS = max(30, _env_int("ESTIMATED_INTENSITY_POLL_SECONDS", 60))
ENABLE_ADVISORY    = _env_bool("ENABLE_ADVISORY", True)
ENABLE_TSUNAMI_OBS = _env_bool("ENABLE_TSUNAMI_OBS", True)
ENABLE_KYOSHIN     = _env_bool("ENABLE_KYOSHIN", True)

# ===============================
# EWS（緊急警報放送）信号音
# ===============================
# 津波警報・大津波警報（津波注意報・津波予報は対象外）が発表・更新された際に、
# 昭和60年郵政省告示第405号に準拠したAFSK緊急警報信号音を生成・再生する機能。
# 外部WAVファイルへは出力せず、メモリ上で生成したPCMデータを直接再生する
# （詳細は core/ews_signal.py 参照）。
EWS_ENABLE        = _env_bool("EWS_ENABLE", False)
# 告示別表第1号の地域符号キー（例: "全国共通", "東京都", "熊本県" 等）。
# core/ews_signal.py の REGION_CODES に定義されていないキーを指定した場合は
# "全国共通" にフォールバックする。
EWS_REGION        = _getenv_nonempty("EWS_REGION", "全国共通")
# 信号送信ブロック数（1ブロック=58bit、約0.9秒）。値が大きいほど信号音が長くなる。
EWS_BLOCKS        = _env_int("EWS_BLOCKS", 6)
# 前置・後置固定音（1024Hz単一正弦波）の長さ（秒）。
EWS_PRETONE_SEC    = float(os.getenv("EWS_PRETONE_SEC", "0.2"))
EWS_POSTTONE_SEC   = float(os.getenv("EWS_POSTTONE_SEC", "0.2"))

# ===============================
# 強震モニタ画像解析（Kyoshin）詳細設定
# ===============================
# 画像取得・解析パイプラインの各段階（グリッド分割 → 全セル震度化 →
# 時系列上昇幅の追跡 → 近隣同時上昇の検証 → 通知）を個別に
# チューニングできるようにする。値の意味は cogs/kyoshin_monitor.py
# 冒頭のdocstring、および core/kyoshin_detector.py の DetectorConfig を参照。
#
# 【2026-07-22 検知アルゴリズムの方針転換】
# 当初は「HSVマスクで抽出したアクティブセルを8近傍で連結成分化し、
# 最小サイズ以上・複数フレーム持続で確定させる」(ClusterTracker)方式
# だったが、これは震度の絶対値が静的に隣接しているかしか見ておらず、
# 単一観測点由来のGIF圧縮ノイズが偶然2〜3セルにまたがるだけで
# 誤検知に至るケースが多発した。
# ingen084氏の記事(https://qiita.com/ingen084/items/82985e8d3227c97c608d)
# が提唱する「観測点ごとの震度の時系列上昇幅を追跡し、近隣観測点も
# 同時に上昇しているか」という動的な変化ベースの判定（
# core.kyoshin_detector.EventManager.ingest()に実装済み）の方が、
# 静的な絶対値の隣接判定よりも本物の地震と単発ノイズを区別する
# 能力が高いと判断し、こちらを検知の主軸に切り替えた。
# ClusterTracker関連の設定(旧KYOSHIN_MIN_CLUSTER_SIZE / 
# KYOSHIN_REQUIRED_FRAMES)は廃止した。
#
# 【2026-07-23 検知終了ロジックの根本的な再設計】
# 「一度検知すると通知が止まらない」バグが3回にわたり形を変えて
# 再発した。原因は「震度が高いというだけで無条件に上昇中とみなす
# 救済ロジック(旧KYOSHIN_HIGH_VALUE_BYPASS_SHINDO)」と「観測点ごとの
# 複雑な動的延長タイマー(旧KYOSHIN_STALE_AFTER_SEC等)」の組み合わせが
# 構造的に「自己終息しない状態」を生み出しやすい設計だったこと。
# 救済ロジックを完全に撤廃し（上昇判定は基準値との差分のみで行う。
# 震度が一定のまま推移すれば基準値も収束し、差分は自然にゼロへ近づく
# ため、上昇判定自体が放っておいても自己終息する）、イベントの生死は
# 「イベントに属するいずれかの観測点で最後に本物の上昇があった時刻」
# という単一の値(last_rise_at)だけで判定するよう単純化した。
# 旧KYOSHIN_HIGH_VALUE_BYPASS_SHINDO・旧KYOSHIN_STALE_AFTER_SECは廃止し、
# 単一のKYOSHIN_EVENT_TIMEOUT_SECに統合した。
KYOSHIN_IMAGE_DELAY_SEC      = _env_int("KYOSHIN_IMAGE_DELAY_SEC", 6)         # 秒。NIED側の配信遅延を見込んで遡る基準秒数
KYOSHIN_IMAGE_STEP_SEC       = _env_int("KYOSHIN_IMAGE_STEP_SEC", 3)          # 秒。画像が見つからない場合にさらに遡るステップ幅
KYOSHIN_IMAGE_MAX_RETRY      = _env_int("KYOSHIN_IMAGE_MAX_RETRY", 4)         # 回。画像検索の最大リトライ回数
# 【2026-12-19 追加】latest.json が示す最新画像から何秒前の画像を取得するか（0〜30）。
# 配信元(NIED)は、最新の画像を書き込み途中のまま返すことがある（0バイト、または4096バイトで
# 途切れた GIF）。実測（HTTP 200・X-Cache-Status: HIT。取得の直後の再取得でも直らない）で、
# 最新から0〜4秒前の画像は約3割が不正、5秒前の画像は60回中0回だった。完成後の画像を最初に
# 取得するための遅延で、検知・通知がその分だけ遅れる。0 にすると従来どおり最新を取得する。
KYOSHIN_LATEST_LAG_SEC       = max(0, min(30, _env_int("KYOSHIN_LATEST_LAG_SEC", 5)))

# 【2026-10-05 再設計】強震モニタ・長周期地震動モニタ・振動レベルの受信と通知を
# cogs/kyoshin_monitor.py に集約した（以前は EewCog.vibration_monitor_loop が
# EEW発表時の通知を、KyoshinMonitorCog が画像解析検知時の通知をそれぞれ別経路で
# 取得・送信していた）。旧 KYOSHIN_POLL_INTERVAL_SEC / KYOSHIN_NOTIFY_INTERVAL_SEC は
# 廃止し、次の設定に置き換えた。
#
# 受信（有効/無効と間隔）
#   モニタ系（強震モニタ jma_s / 長周期地震動モニタ LMoni abrspmx_s）は1秒以上、
#   振動レベル（kwatch-24h.net）は2秒以上の間隔を空けて受信する。下限未満の値は
#   下限に切り上げる。jma_s は画像解析による揺れ検知にも使う。
#   振動レベルが KYOSHIN_VIBRATION_DETECT_LEVEL 以上のときも「揺れを検知」と判定する。
# 通知
#   通知間隔は、有効な受信のうち最短の受信間隔（1秒以上）。3つの受信のうち
#   どれか1つでも有効なら通知機能を使える。EEW発表中は EEW 通知を優先し、
#   検知による通知は EEW の最終報・キャンセル報（または通知上限時間）まで中断する
#   （検知自体は続ける）。
KYOSHIN_RECV_JMA_S_ENABLE         = _env_bool("KYOSHIN_RECV_JMA_S_ENABLE", True)
KYOSHIN_RECV_LMONI_ENABLE         = _env_bool("KYOSHIN_RECV_LMONI_ENABLE", True)
KYOSHIN_RECV_VIBRATION_ENABLE     = _env_bool("KYOSHIN_RECV_VIBRATION_ENABLE", True)
KYOSHIN_RECV_IMAGE_INTERVAL_SEC   = max(1.0, _env_float("KYOSHIN_RECV_IMAGE_INTERVAL_SEC", 1.0))
KYOSHIN_RECV_VIBRATION_INTERVAL_SEC = max(2.0, _env_float("KYOSHIN_RECV_VIBRATION_INTERVAL_SEC", 2.0))
KYOSHIN_VIBRATION_DETECT_LEVEL    = max(1, _env_int("KYOSHIN_VIBRATION_DETECT_LEVEL", 100))
KYOSHIN_NOTIFY_ENABLE             = _env_bool("KYOSHIN_NOTIFY_ENABLE", True)
KYOSHIN_NOTIFY_ON_EEW             = _env_bool("KYOSHIN_NOTIFY_ON_EEW", True)
KYOSHIN_NOTIFY_ON_DETECT          = _env_bool("KYOSHIN_NOTIFY_ON_DETECT", True)

# 【2026-09-22 追加】強震モニタの画像解析検知の通知時にも、EEW発表時の
# 振動モニタ（cogs/eew.py vibration_monitor_loop）と同じ「振動レベル音」
# （lv100 / lv1000 / lv2000）を鳴らすか。レベル判定は共通
# （core.kyoshin_shared.vibration_tier）。
KYOSHIN_DETECT_VIBRATION_SOUND = _env_bool("KYOSHIN_DETECT_VIBRATION_SOUND", True)

# HSVマスク処理で「揺れ候補ピクセル」とみなす実震度の下限値。
# core.kyoshin_shared.estimate_max_shindo_from_image
# （EEW発表時トリガーの振動モニタ機能）が引き続き使用する。
KYOSHIN_ACTIVE_SHINDO_FLOOR  = float(os.getenv("KYOSHIN_ACTIVE_SHINDO_FLOOR", "0.5"))

# 「上昇トリガー」とみなす実震度の上昇幅（基準値との差分）。
# ingen084氏の記事の核心となるパラメータ。単一観測点の震度が
# この幅以上急上昇した場合にのみ「候補」として扱う（絶対値ではなく
# 変化量を見ることで、常に薄く色が乗っているセルなどの静的ノイズを
# 自然に除外できる）。震度の絶対値による無条件の救済判定は行わない
# （震度が高止まりし続ける限り真であり続けてしまい、「検知が終わらない
# バグ」の直接原因になるため）。
#
# 【2026-08 一時的な引き上げ（0.5→1.0）】
# 実観測点データ方式への移行により、旧・画像ピクセルグリッド方式
# （N×Nピクセルの最大値、MIN_ACTIVE_PIXELS>=2フィルタ付き＝平滑化
# された低ノイズ信号）から、各観測点1ピクセルのみをそのまま使う
# 方式（平滑化なし＝高ノイズ信号）に変わった。0.5は低ノイズ信号
# 向けに調整された値だったため、高ノイズ信号に対しては閾値が
# 低すぎて誤検知が多発した。恒久対策（観測点座標周辺の複数ピクセル
# を平均・中央値で平滑化するパッチサンプリング等）を検討するまでの
# 一時的な緩和措置として1.0に引き上げる。
KYOSHIN_RISE_THRESHOLD = float(os.getenv("KYOSHIN_RISE_THRESHOLD", "1.0"))

# 【2026-09-09 追加】パッチサンプリング（恒久対策）
# 上記KYOSHIN_RISE_THRESHOLD=1.0・KYOSHIN_NEIGHBOR_TRIGGER_COUNT=3への
# 引き上げは「観測点座標周辺の複数ピクセルを平均・中央値で平滑化する
# パッチサンプリング等の恒久対策を検討するまでの一時的な緩和措置」と
# 明記されていた対策そのもの。core/kyoshin_stations.py の
# make_patch_shindo_sampler 参照。
#
# 0（既定）を指定すると単一ピクセル方式（従来通り、2026-08〜の挙動）
# のまま。1以上を指定すると、観測点のピクセル位置を中心とした
# (2*KYOSHIN_PATCH_RADIUS+1)^2 の正方形パッチ内の各ピクセルを個別に
# 震度へ変換し、その中央値/平均をその観測点の震度として採用する
# （半径1＝3x3、半径2＝5x5、…）。
#
# 【デフォルトを0（無効）にしている理由】
# パッチが大きいほど観測点あたりのcolor2position()呼び出し回数が
# (2r+1)^2倍に増え、Raspberry Pi等の非力なハードウェアではCPU負荷
# （decode+sampling時間。KYOSHIN_SLOW_FETCH_THRESHOLD_SECのWARNINGログで
# 実測できる）に無視できない影響を与えうる。既存の検知動作を
# 意図せず変えないため、既定では無効のままとし、実機で
# KYOSHIN_SLOW_FETCH_THRESHOLD_SECのログを見ながら段階的に有効化・
# チューニングできるようにしている。
KYOSHIN_PATCH_RADIUS = _env_int("KYOSHIN_PATCH_RADIUS", 0)
# "median"（既定、外れ値に強い）または "mean"。
KYOSHIN_PATCH_AGGREGATION = os.getenv("KYOSHIN_PATCH_AGGREGATION", "median")

# ===============================
# 強震モニタ: 実観測点データソース（2026-08〜）
# ===============================
# 画像ピクセルの疑似グリッド分割方式から、実際の観測点データ
# （ingen084氏の kyoshin-monitor-observation-points リポジトリが
# 配布する intensity-points.json）を用いる方式に切り替えた。
# 参考実装: https://github.com/akethimitsuhide/kyoshin-monitor-python
# （フォーク元: https://github.com/t0729/kyoshin-monitor-python）
#
# 起動時にキャッシュファイルが無い/古い場合はソースURLから取得し、
# 以後 KYOSHIN_STATIONS_REFRESH_SEC 秒ごとにバックグラウンドで
# 再取得・キャッシュ更新する（観測点データは「やや古い」ことがある
# 前提のため、定期的に追従する設計）。
KYOSHIN_STATIONS_SOURCE_URL = os.getenv(
    "KYOSHIN_STATIONS_SOURCE_URL",
    "https://raw.githubusercontent.com/ingen084/kyoshin-monitor-observation-points/refs/heads/master/intensity-points.json",
)
KYOSHIN_STATIONS_CACHE_PATH = os.getenv("KYOSHIN_STATIONS_CACHE_PATH", "kyoshin_stations_cache.json")
# 【2026-11 追加】強震モニタ・長周期地震動モニタのメンテナンスモード（/qtl_maintenance）の状態ファイル。
# Bot を再起動しても状態（期限を含む）を引き継ぐ。core/maintenance.py 参照。
KYOSHIN_MAINTENANCE_STATE_PATH = os.getenv("KYOSHIN_MAINTENANCE_STATE_PATH", "kyoshin_maintenance_state.json")
KYOSHIN_STATIONS_REFRESH_SEC = _env_int("KYOSHIN_STATIONS_REFRESH_SEC", 3600)  # 秒。1時間ごとに再フェッチ

# 近隣観測点として扱う件数（K近傍方式）。画像ピクセルグリッドの8近傍に
# 相当する概念だが、実観測点は分布密度が地域によって大きく異なる
# （都市部は密、山間部・離島は疎）ため、固定半径ではなく件数固定の
# K近傍方式を採用する。
KYOSHIN_NEIGHBOR_K = _env_int("KYOSHIN_NEIGHBOR_K", 6)

# 基準値(baseline)は「過去10〜25秒前」の範囲内サンプルの平均で計算する
# （参考: https://qiita.com/ingen084/items/82985e8d3227c97c608d
#  のHTML実装が採用するbaselineAvg方式）。単一の「N秒前ちょうどの値」
# より、ノイズ1点に基準値が左右されにくく安定する。
KYOSHIN_BASELINE_WINDOW_START_SEC = float(os.getenv("KYOSHIN_BASELINE_WINDOW_START_SEC", "10.0"))
KYOSHIN_BASELINE_WINDOW_END_SEC   = float(os.getenv("KYOSHIN_BASELINE_WINDOW_END_SEC", "25.0"))

# 【2026-09-06 追加】起動直後のウォームアップ期間（秒）。
# 起動直後は観測点のhistoryが浅く、基準値(baseline)が
# KYOSHIN_BASELINE_WINDOW_END_SEC秒分の実サンプルに基づいた平均ではなく
# 「履歴中の最古の1点」にフォールバックせざるを得ない（詳細は
# core/kyoshin_detector.py の Station.baseline_average 参照）。
# 起動からこの秒数が経過し、基準値計算に十分な履歴が貯まるまでは、
# 揺れ検知イベントの新規生成・確定を抑制する
# （観測点ごとの震度履歴の蓄積＝ingest自体は起動直後から通常通り行う）。
# 未設定時はKYOSHIN_BASELINE_WINDOW_END_SECと同じ値を使う
# （基準値が実サンプルに基づくようになるタイミングと一致するため）。
# 固定値で上書きしたい場合のみ本変数を設定する。0以下を指定すると
# ウォームアップを無効化し、従来通り起動直後から検知を行う。
KYOSHIN_STARTUP_WARMUP_SEC = float(
    os.getenv("KYOSHIN_STARTUP_WARMUP_SEC", str(KYOSHIN_BASELINE_WINDOW_END_SEC))
)

# 観測点ごとに保持する震度履歴の長さ（秒）。KYOSHIN_BASELINE_WINDOW_END_SEC
# より短くすると基準値の計算に必要なサンプルが欠落するため、
# 通常はBASELINE_WINDOW_END_SECと同じか、それ以上の値にすること。
KYOSHIN_HISTORY_WINDOW_SEC = float(os.getenv("KYOSHIN_HISTORY_WINDOW_SEC", "25.0"))

# 上昇トリガーが立った観測点について、K近傍（KYOSHIN_NEIGHBOR_K）の
# 観測点のうち何点が「同時に」上昇トリガーを満たしていれば本物の
# 揺れとみなすか。ingen084氏の記事における「周囲の観測点も上昇して
# いた場合、揺れている、という判定を行う」の実装部分。値を上げる
# ほど、より広範囲で同時多発的な上昇でないと確定しなくなり、
# 誤検知に対して厳しくなる（その分、検知の即応性・感度は下がる）。
#
# 【2026-08 一時的な引き上げ（2→3、K=6中）】
# 実観測点データのK近傍は、都市部を中心に画像上でわずか数ピクセル
# しか離れていないケースが過半数を占めることが判明した
# （K近傍ペア9,792件中、4〜6px以内が62.8%、2〜3px以内が22.0%）。
# 強震モニタ画像は離散観測点を空間補間して描画していると考えられ、
# 数ピクセル程度の近接では色ノイズが独立ではなく相関しやすい。
# そのため「K近傍のうち2点」という以前の閾値では、単一のノイズ源が
# 複数の近隣観測点を同時に「上昇」させてしまい、空間クロスバリ
# デーションが機能しない誤検知が多発した。恒久対策（観測点座標
# 周辺の複数ピクセルを平均・中央値で平滑化するパッチサンプリング等）
# を検討するまでの一時的な緩和措置として、K=6中3点（過半数）に
# 引き上げる。この分、M2・最大震度1程度の小規模地震で検知漏れが
# 増える可能性があるが、現状は誤検知過多の方が優先度の高い問題と
# 判断した。
KYOSHIN_NEIGHBOR_TRIGGER_COUNT = _env_int("KYOSHIN_NEIGHBOR_TRIGGER_COUNT", 3)

# 【2026-12-20 追加】距離重み付けスコアによる空間検証（KyoshinEewViewer の検知エンジンの考え方を参考に）。
# 従来の「近隣K点のうちN点が同時に上昇」に加えて、半径60km以内の近隣を距離で重み付けし、
# 上昇した近隣を加点・上昇していない近隣を減点したスコアが閾値以上のときだけ確定する。
# 近すぎる観測点（画像上で数ピクセルしか離れておらず、色ノイズが相関する）は重みを下げ、
# 遠くの観測点が無反応なら減点するため、単一のノイズ源が近隣を同時に上昇させる誤検知を抑える。
# 従来の判定に対する追加の絞り込みなので、検知は減る方向にだけ働く（小さな地震の検知漏れが
# 増える可能性がある）。false にすると従来の判定のみに戻る。core/kyoshin_detector.py 参照。
KYOSHIN_NEIGHBOR_SCORING = _env_bool("KYOSHIN_NEIGHBOR_SCORING", True)
# スコアの閾値の係数（有効な近隣の重み合計に掛ける）。大きいほど厳しく（誤検知が減り、検知漏れが増える）。
KYOSHIN_SCORE_THRESHOLD_RATIO = max(0.0, _env_float("KYOSHIN_SCORE_THRESHOLD_RATIO", 0.333333))

# 【2026-12-20 追加】揺れ検知のアルゴリズム。"kevi"（既定）は、KyoshinEewViewer（ingen084氏）の記事・
# ソース（2022年12月時点）に沿った方式: 直近約10秒の上昇幅を見て、半径50km以内の近い順に最大12点の
# 近隣のうち一定数が上昇していれば揺れと判定し、検知時の震度に応じた期限で終了を管理する。
# "legacy" は従来の判定（基準値との差分・K近傍・距離重み付けスコア）で、KYOSHIN_RISE_THRESHOLD・
# KYOSHIN_NEIGHBOR_K・KYOSHIN_NEIGHBOR_TRIGGER_COUNT・KYOSHIN_NEIGHBOR_SCORING・
# KYOSHIN_EVENT_TIMEOUT_SEC などは legacy のときだけ使う。core/kyoshin_detector.py の docstring 参照。
KYOSHIN_DETECT_ALGORITHM = os.getenv("KYOSHIN_DETECT_ALGORITHM", "kevi").strip().lower()
if KYOSHIN_DETECT_ALGORITHM not in ("kevi", "legacy"):
    KYOSHIN_DETECT_ALGORITHM = "kevi"
# kevi: 自観測点が揺れの候補になる上昇幅（直近約10秒の最新値 − 最古値）。大きいほど厳しい。
KYOSHIN_KEVI_TRIGGER_DIFF = max(0.0, _env_float("KYOSHIN_KEVI_TRIGGER_DIFF", 1.1))
# kevi: 近隣が「上昇した」とみなす上昇幅。大きいほど厳しい。
KYOSHIN_KEVI_NEIGHBOR_DIFF = max(0.0, _env_float("KYOSHIN_KEVI_NEIGHBOR_DIFF", 0.5))
# kevi: 上昇した近隣として最低限必要な点数（有効な近隣の 1/3 が、これより多ければそちらを使う）。
KYOSHIN_KEVI_NEIGHBOR_MIN_COUNT = max(1, _env_int("KYOSHIN_KEVI_NEIGHBOR_MIN_COUNT", 4))

# イベントの生死を決めるたった1つの値。イベントに属するいずれかの
# 観測点で最後に「本物の上昇トリガー」が立ってから、この秒数が
# 経過したら、震度の絶対値に関わらずイベントを終了する。
# 値を大きくすると「揺れが収まったと判定するまでの猶予」が長くなる
# （誤って早期に打ち切るリスクは下がるが、本当に収まった後も通知が
# 続く時間は長くなる）。
KYOSHIN_EVENT_TIMEOUT_SEC = float(os.getenv("KYOSHIN_EVENT_TIMEOUT_SEC", "25.0"))   # 2026-10-29: 45→25

# 通知を送信する最小フェーズ（定性的な強さの下限）。
# 【2026-10-17変更】4段階: Weak（弱い揺れ）< Medium（揺れ）< Strong（強い揺れ）
# < Stronger（非常に強い揺れ）。旧設定の "Weaker" は "Weak" と同じ扱い。
# 例えば "Medium" を指定すると、Weak 相当のイベントは検知はするが
# Discord 通知は送らない（誤検知抑制・通知過多防止のための調整用）。
KYOSHIN_MIN_NOTIFY_PHASE     = os.getenv("KYOSHIN_MIN_NOTIFY_PHASE", "Weak")

# 通知を送るために必要な最小の検出観測点（グリッドセル）数を、
# 震度帯によって切り替える（震度が低いほど誤検知の可能性が高いため、
# より多くの観測点での同時検出を要求する）。
# 【2026-10-17】フェーズが「弱い揺れ」（Weak）の場合はこちら。
KYOSHIN_MIN_STATIONS_SHINDO0 = _env_int("KYOSHIN_MIN_STATIONS_SHINDO0", 4)
# フェーズが「揺れ」（Medium）以上の場合はこちら。
KYOSHIN_MIN_STATIONS_SHINDO1 = _env_int("KYOSHIN_MIN_STATIONS_SHINDO1", 2)

# デバッグ用: アクティブセルが1件以上あったフレームの元画像をローカルに
# 一時保存するか。誤検知の事後検証用。常時有効にするとディスクを
# 圧迫するため、通常運用では false を推奨。
KYOSHIN_DEBUG_SAVE_IMAGE     = _env_bool("KYOSHIN_DEBUG_SAVE_IMAGE", False)
KYOSHIN_DEBUG_IMAGE_DIR      = os.getenv("KYOSHIN_DEBUG_IMAGE_DIR", "./kyoshin_debug_images")

# 【2026-08-29 追加】強震モニタのポーリング処理（画像ダウンロード・
# デコード・観測点ピクセルサンプリング）にかかった時間を計測し、
# この秒数を超えた場合のみ WARNING ログを出す閾値。
# KYOSHIN_RECV_IMAGE_INTERVAL_SEC（既定1.0秒）ごとに毎回実行される処理
# であり、Raspberry Pi等の低スペック環境で処理時間がポーリング間隔に
# 近づく・超えることがないかを、実測に基づいて把握するために追加した
# （cogs/kyoshin_monitor.py._fetch_current_shindo_map 参照）。
# 毎回DEBUGログには常時出力するため、閾値を超えた場合のみ運用上
# 気づきやすいWARNINGレベルでも出す、という2段構えにしている。
KYOSHIN_SLOW_FETCH_THRESHOLD_SEC = float(os.getenv("KYOSHIN_SLOW_FETCH_THRESHOLD_SEC", "0.5"))

# 【2026-09-09 追加／2026-10-27 変更】不正な画像（0バイト・途中で切れたGIF等）の
# 集計ウィンドウ（秒）。配信元(NIED)は HTTP 200 のまま不正な画像を散発的に
# 返す（2026-10 の実測で約1%、再取得しても直らない。2026-12-19 の実測では、最新の画像を直後に
# 取得すると約3割が不正で、原因は書き込み途中の画像の取得。KYOSHIN_LATEST_LAG_SEC 参照）。毎回WARNINGを出すとログノイズで
# 本当の異常が埋もれるため、このウィンドウ内の「不正件数 / 取得件数」を集計し、
# 下記の閾値を超えたときだけWARNINGを出す（それ未満はDEBUGの集計1行のみ。
# 1件ごとの詳細は常にDEBUG。cogs/kyoshin_monitor.py._record_decode_result 参照）。
KYOSHIN_DECODE_FAILURE_LOG_INTERVAL_SEC = _env_int("KYOSHIN_DECODE_FAILURE_LOG_INTERVAL_SEC", 300)
# WARNINGを出す不正画像の割合（0.0〜1.0）。既定0.2＝ウィンドウ内の2割以上。
# 通常の散発（約1〜4%）では出ず、配信停止・仕様変更など連続的な異常のときだけ出る。
KYOSHIN_DECODE_FAILURE_WARN_RATIO = max(0.0, min(1.0, _env_float("KYOSHIN_DECODE_FAILURE_WARN_RATIO", 0.2)))
# WARNINGを出す最小の不正件数（取得件数が少ないウィンドウでの誤警告防止）。
KYOSHIN_DECODE_FAILURE_WARN_MIN_COUNT = max(1, _env_int("KYOSHIN_DECODE_FAILURE_WARN_MIN_COUNT", 5))

# ===============================
# EEW / API エラー挙動設定
# ===============================
WOLFX_HEARTBEAT_TIMEOUT = _env_int("WOLFX_HEARTBEAT_TIMEOUT", 90)
FETCH_FAILURE_THRESHOLD = _env_int("FETCH_FAILURE_THRESHOLD", 3)
FETCH_BACKOFF_SECONDS   = _env_int("FETCH_BACKOFF_SECONDS", 60)

# ===============================
# P2P地震情報 WebSocket 障害時のフォールバック（2026-10-01 追加）
# ===============================
# P2P地震情報 WebSocket への再接続が P2P_FAILOVER_THRESHOLD 回連続で失敗
# （切断・接続タイムアウト）した場合、地震情報（震度速報・震源に関する
# 情報・各地の震度に関する情報）を気象庁の公開データの定期取得に切り替える。
# 切り替え後も WebSocket の再接続は並行して続け、接続が
# P2P_FAILOVER_RECOVERY_SECONDS 秒以上安定したらフォールバックを停止する。
# 同じ内容（震源要素・震度分布）の地震情報が取得元をまたいで重複通知
# されないよう、通知前に内容（core/quake_failover.py QuakeContentDedupe）で
# 照合する。詳細は README.md「P2P地震情報の障害時フォールバック」参照。
P2P_FAILOVER_ENABLE           = _env_bool("P2P_FAILOVER_ENABLE", True)
P2P_FAILOVER_THRESHOLD        = max(1, _env_int("P2P_FAILOVER_THRESHOLD", 5))
P2P_FAILOVER_RECOVERY_SECONDS = max(5, _env_int("P2P_FAILOVER_RECOVERY_SECONDS", 60))
# 接続回数に関わらず、WebSocket に接続できていない状態（再接続の待ち時間・接続
# 試行中を含む）がこの秒数続いたらフォールバックに入る（2026-10-02追加。0=切断
# した瞬間に開始）。接続失敗の連続回数（P2P_FAILOVER_THRESHOLD）の条件と併用し、
# どちらか早い方で開始する。再接続は 5→10→20→40→60秒と待ち時間が延びるため、
# 回数だけだと2026-10-01の障害では開始まで約2分かかり、その間の地震情報が
# 通知されなかった。
# 【2026-11-14変更】既定を 10 → 0（切断した瞬間に開始）に変更。通知漏れを減らすため。
P2P_FAILOVER_DISCONNECT_SECONDS = max(0, _env_int("P2P_FAILOVER_DISCONNECT_SECONDS", 0))
# 切断・接続失敗のあとに WebSocket が再接続できても、この秒数が経つまでは代替取得を
# 続ける（2026-11-14追加。0=従来どおり P2P_FAILOVER_RECOVERY_SECONDS だけで停止）。
# 再接続直後の P2P が不安定な場合や、切断中に取りこぼした情報の拾い直しのため。
# 起動時に接続できた場合（失敗が1回も無い場合）には適用しない。同じ内容は
# QuakeContentDedupe で重複通知されない。
P2P_FAILOVER_HOLD_SECONDS = max(0, _env_int("P2P_FAILOVER_HOLD_SECONDS", 600))
QUAKE_FAILOVER_POLL_SECONDS   = max(5, _env_int("QUAKE_FAILOVER_POLL_SECONDS", 10))
# Quake.One の list.json の取得間隔（秒。2026-10-05追加）。既定6秒＝10回/分。
# これより短い値（10回/分を超える頻度）は指定できず、6秒に切り上げる。
# 新着の詳細（info.json 等）の取得は数えない。
QUAKE_ONE_POLL_SECONDS        = max(6.0, _env_float("QUAKE_ONE_POLL_SECONDS", 6.0))
# フォールバックが通知対象にする情報の新しさ（分）。発表がこれより古い情報は、
# 障害前に P2P で通知済みとみなして通知しない（初回取得時に過去の地震が
# まとめて再通知されるのを防ぐ）。障害が長引く場合は増やす（最小1。
# 重複照合の保持時間6時間より短くすること）。
P2P_FAILOVER_CATCHUP_MINUTES  = max(1, _env_int("P2P_FAILOVER_CATCHUP_MINUTES", 30))
# 取得元の優先順（カンマ区切り）。先頭から順に試し、最初に応答した
# 取得元の結果を使う。指定できる値: quake_one（Quake.One Static API）,
# jma_json（気象庁HP JSON）, jma_xml（気象庁XML。2026-10-17から既定の対象外）
# 【2026-10-17変更】既定を quake_one,jma_json に変更（Quake.One を優先。一覧が小さく
# 気象庁への取得負荷も増えない。jma_xml は既定から除外。必要なら明示的に指定できる）
QUAKE_FAILOVER_SOURCES = [
    s.strip().lower()
    for s in _getenv_nonempty("QUAKE_FAILOVER_SOURCES", "quake_one,jma_json").split(",")
    if s.strip()
]

# ===============================
# キュー設定
# ===============================
SPEECH_QUEUE_MAXSIZE = _env_int("SPEECH_QUEUE_MAXSIZE", 200)
MP3_QUEUE_MAXSIZE    = _env_int("MP3_QUEUE_MAXSIZE", 50)

# ===============================
# !status / /qtl_status 表示設定
# ===============================
STATUS_SHOW_CPU    = _env_bool("STATUS_SHOW_CPU", True)
STATUS_SHOW_MEM    = _env_bool("STATUS_SHOW_MEM", True)
STATUS_SHOW_DISK   = _env_bool("STATUS_SHOW_DISK", True)
STATUS_SHOW_UPTIME = _env_bool("STATUS_SHOW_UPTIME", True)

# ===============================
# Discord 送信の再送
# ===============================
# 通知の送信が一時的な失敗（503・ネットワークエラー・タイムアウト等）になったときの
# 総試行回数（初回を含む）。1 で再送なし。範囲は 1〜5。詳細は core/discord_send.py。
DISCORD_SEND_RETRY_ATTEMPTS = max(1, min(5, _env_int("DISCORD_SEND_RETRY_ATTEMPTS", 3)))

# ===============================
# Webhook 通知（Discord / Slack）
# ===============================
# WEBHOOK_URLS: 追加の通知先 Webhook URL（カンマ区切りで複数可）。空なら無効。
#   URL は秘密情報（知っていれば誰でも投稿できる）。ログには出さない。
# WEBHOOK_EVENTS: 送る種別。all（既定）または eew,quake,tsunami,volcano,usgs,kanchi,other
# 検証・送信は core/webhook_notify.py。
WEBHOOK_URLS = os.getenv("WEBHOOK_URLS", "")
WEBHOOK_EVENTS = os.getenv("WEBHOOK_EVENTS", "all")
# 種別ごとの Webhook URL（カンマ区切りで複数可）。書いた URL には、その種別だけが届く
# （WEBHOOK_EVENTS の設定に関わらず）。WEBHOOK_URLS と併用でき、同じ URL が両方にあっても
# 1つの通知につき1回しか送らない。
WEBHOOK_URLS_EEW = os.getenv("WEBHOOK_URLS_EEW", "")
WEBHOOK_URLS_QUAKE = os.getenv("WEBHOOK_URLS_QUAKE", "")
WEBHOOK_URLS_TSUNAMI = os.getenv("WEBHOOK_URLS_TSUNAMI", "")
WEBHOOK_URLS_VOLCANO = os.getenv("WEBHOOK_URLS_VOLCANO", "")
WEBHOOK_URLS_USGS = os.getenv("WEBHOOK_URLS_USGS", "")
WEBHOOK_URLS_KANCHI = os.getenv("WEBHOOK_URLS_KANCHI", "")
WEBHOOK_URLS_OTHER = os.getenv("WEBHOOK_URLS_OTHER", "")

# ===============================
# !status / /qtl_status の実行権限
# ===============================
# モード: admin（管理者のみ・既定）/ all（全ユーザー）/ role（指定ロール＋管理者）
# 履歴オプション（/qtl_status history:...）は本体とは独立に設定できる。
# 不正値・role でロールID未設定の場合は admin に倒す（core/command_access.py）。
from core.command_access import parse_access_mode, parse_role_ids, effective_mode  # noqa: E402

QTL_STATUS_ROLE_IDS = parse_role_ids(os.getenv("QTL_STATUS_ROLE_IDS"), "QTL_STATUS_ROLE_IDS")
QTL_STATUS_ACCESS = effective_mode(
    parse_access_mode(os.getenv("QTL_STATUS_ACCESS"), "QTL_STATUS_ACCESS"),
    QTL_STATUS_ROLE_IDS, "QTL_STATUS_ACCESS",
)
QTL_STATUS_HISTORY_ROLE_IDS = parse_role_ids(
    os.getenv("QTL_STATUS_HISTORY_ROLE_IDS"), "QTL_STATUS_HISTORY_ROLE_IDS"
)
QTL_STATUS_HISTORY_ACCESS = effective_mode(
    parse_access_mode(os.getenv("QTL_STATUS_HISTORY_ACCESS"), "QTL_STATUS_HISTORY_ACCESS"),
    QTL_STATUS_HISTORY_ROLE_IDS, "QTL_STATUS_HISTORY_ACCESS",
)

# /qtl_logs（ログの表示）。ログには内部の情報が含まれるため、既定は管理者のみ。
# 表示時は Webhook URL・トークンらしき文字列を伏せ字にするが、ロールの範囲は慎重に決めること。
# /qtl_estimated（過去の推計震度分布図の閲覧）の実行権限（2026-11-14追加）。仕組みは /qtl_logs と同じ
QTL_ESTIMATED_ROLE_IDS = parse_role_ids(os.getenv("QTL_ESTIMATED_ROLE_IDS"), "QTL_ESTIMATED_ROLE_IDS")
QTL_ESTIMATED_ACCESS = effective_mode(
    parse_access_mode(os.getenv("QTL_ESTIMATED_ACCESS"), "QTL_ESTIMATED_ACCESS"),
    QTL_ESTIMATED_ROLE_IDS, "QTL_ESTIMATED_ACCESS",
)
QTL_LOGS_ROLE_IDS = parse_role_ids(os.getenv("QTL_LOGS_ROLE_IDS"), "QTL_LOGS_ROLE_IDS")
QTL_LOGS_ACCESS = effective_mode(
    parse_access_mode(os.getenv("QTL_LOGS_ACCESS"), "QTL_LOGS_ACCESS"),
    QTL_LOGS_ROLE_IDS, "QTL_LOGS_ACCESS",
)

# ===============================
# 購読通知（/qtl_notify: ユーザーごとの地域・震度フィルタ付き DM／メンション）
# ===============================
# 各ユーザーが /qtl_notify で都道府県・最小震度・通知方法を自分で設定し、地震情報
# （震度速報・各地の震度に関する情報）と緊急地震速報（予報・警報）を DM または
# チャンネルのメンションで受け取る。false にすると機能ごと無効（コマンドも登録しない）。
SUBSCRIBE_ENABLE = _env_bool("SUBSCRIBE_ENABLE", True)
# 購読設定の保存先（JSON。ユーザー ID と購読内容が入るため 0600 で作成される。
# *.json は Git 管理外）。空なら <プロジェクト>/data/subscriptions.json。
SUBSCRIBE_FILE = _getenv_nonempty(
    "SUBSCRIBE_FILE", os.path.join(_PROJECT_ROOT_DIR, "data", "subscriptions.json")
)
# 購読できる人数の上限（超えると新規登録だけ断る）
SUBSCRIBE_MAX_USERS = max(1, _env_int("SUBSCRIBE_MAX_USERS", 200))
# /qtl_notify を実行できる範囲（本人の設定だけを変えるため既定は all）
QTL_SUBSCRIBE_ROLE_IDS = parse_role_ids(os.getenv("QTL_SUBSCRIBE_ROLE_IDS"), "QTL_SUBSCRIBE_ROLE_IDS")
QTL_SUBSCRIBE_ACCESS = effective_mode(
    parse_access_mode(os.getenv("QTL_SUBSCRIBE_ACCESS", "all"), "QTL_SUBSCRIBE_ACCESS"),
    QTL_SUBSCRIBE_ROLE_IDS, "QTL_SUBSCRIBE_ACCESS",
)

# ===============================
# 外部 API エンドポイント
# ===============================
WOLFX_WSS = "wss://ws-api.wolfx.jp/jma_eew"
P2P_WSS   = "wss://api.p2pquake.net/v2/ws"
P2P_API   = "https://api.p2pquake.net/v2/history"

# 【2026-09-13 廃止】P2P地震情報CDNの動的地図画像添付機能
# （core/p2p_image.py の P2PImageMixin）は、気象庁シェープファイル/
# GeoJSONベースの独自地図描画機能（試験導入予定）に置き換えるため
# 廃止した。P2P_IMAGE_ATTACH_ENABLED・P2P_IMAGE_CDN_CONCURRENCY は
# それに伴い削除済み。既存の .env にこれらのキーが残っていても、
# 単に参照されなくなるだけで無害（未知のキーは無視される）。

# ===============================
# 震度色（Embed / 今後のGIS地図描画で共通利用予定）
# ===============================
# core/constants.py の SHINDO_COLORS はこれらの値から組み立てられる。
# 気象庁の公式配色ではなく本Bot独自の配色のため、環境に合わせて
# ユーザーがカスタマイズできるよう .env で上書き可能にした
# （2026-09-13）。未設定時は従来通りの配色がそのまま使われる。
# 値は "0x3098BD" "#3098BD" "3098BD" のいずれの表記でもよい。
SHINDO_COLOR_UNKNOWN  = _env_hex_color("SHINDO_COLOR_UNKNOWN",  0x62626B)  # 不明・震度0
SHINDO_COLOR_1        = _env_hex_color("SHINDO_COLOR_1",        0x3098BD)  # 震度1
SHINDO_COLOR_2        = _env_hex_color("SHINDO_COLOR_2",        0x4CD0A7)  # 震度2
SHINDO_COLOR_3        = _env_hex_color("SHINDO_COLOR_3",        0xF6CB51)  # 震度3
SHINDO_COLOR_4        = _env_hex_color("SHINDO_COLOR_4",        0xFF9939)  # 震度4
SHINDO_COLOR_5_LOWER  = _env_hex_color("SHINDO_COLOR_5_LOWER",  0xE52A18)  # 震度5弱
SHINDO_COLOR_5_UPPER  = _env_hex_color("SHINDO_COLOR_5_UPPER",  0xC31B1B)  # 震度5強
SHINDO_COLOR_6_LOWER  = _env_hex_color("SHINDO_COLOR_6_LOWER",  0xA30A6B)  # 震度6弱
SHINDO_COLOR_6_UPPER  = _env_hex_color("SHINDO_COLOR_6_UPPER",  0x86046E)  # 震度6強
SHINDO_COLOR_7        = _env_hex_color("SHINDO_COLOR_7",        0x54068E)  # 震度7

# ===============================
# 津波色設定（Embed / GIS地図描画で共通利用、2026-09-14〜）
# ===============================
# 従来 cogs/tsunami.py にハードコードされていた津波情報のEmbed色を
# こちらに集約し、震度色と同様に .env で上書き可能にした。
# GIS地図描画（core/gis_render.py の render_tsunami_map）の津波予報区
# 沿岸線の色分けにも同じ値を使う。
TSUNAMI_COLOR_MAJOR_WARNING = _env_hex_color("TSUNAMI_COLOR_MAJOR_WARNING", 0xD344FC)  # 大津波警報
TSUNAMI_COLOR_WARNING       = _env_hex_color("TSUNAMI_COLOR_WARNING",       0xF93022)  # 津波警報
TSUNAMI_COLOR_WATCH         = _env_hex_color("TSUNAMI_COLOR_WATCH",         0xEEDB2D)  # 津波注意報
# 津波予報（若干の海面変動。気象庁の警報コード71/72/73）専用の色
# （2026-09-26追加）。従来 cogs/tsunami.py の notify_tsunami_forecast内に
# ハードコードされていたEmbed色（0x80FFFF、水色）をこちらへ集約し、他の
# 3段階と同様に.envで上書き可能にした。GIS地図描画（render_tsunami_map）
# 側でも同じ値を使う（従来はこの段階だけGIS地図の対象外になっており、
# 津波予報のみが発表された場合に地図が描画されない不具合があったため、
# 対象に追加した際にあわせて色も導入した）。
TSUNAMI_COLOR_FORECAST      = _env_hex_color("TSUNAMI_COLOR_FORECAST",      0x80FFFF)  # 津波予報
TSUNAMI_COLOR_UNKNOWN       = _env_hex_color("TSUNAMI_COLOR_UNKNOWN",       0x56BCFC)  # 不明・その他

# ===============================
# GIS地図描画設定（試験導入、2026-09-13〜）
# ===============================
# core/gis_data.py（外部データのダウンロード・キャッシュ）・
# core/gis_render.py（Pillowによる地図画像生成）参照。
# 廃止したP2P地震情報CDNの動的地図画像添付機能の置き換えとして、
# 気象庁のシェープファイル形式のGISデータ（有志によりGeoJSON化された
# もの、CC-BY-4.0）を用いて震源・震度分布等を独自に描画する。
#
# デフォルト無効（EWS_ENABLEと同じオプトイン方式）。試験導入のため。
GIS_MAP_ENABLE = _env_bool("GIS_MAP_ENABLE", False)

# ダウンロードしたGeoJSON・観測点一覧のキャッシュ先ディレクトリ。
# GeoJSON配布元はCC-BY-4.0のためリポジトリへの誤コミットを避けたく、
# このディレクトリは.gitignoreに登録している。LOG_FILE_PATHと同様、
# 未設定時はプロジェクトルート基準の絶対パスとし、実行時のカレント
# ディレクトリに依存しないようにする。
GIS_MAP_DATA_DIR = _getenv_nonempty(
    "GIS_MAP_DATA_DIR", os.path.join(_PROJECT_ROOT_DIR, "data", "gis")
)

# 緊急地震速報（警報）の発表地域の塗り色・輪郭色、およびPLUM法時の
# 震源ドーナツマークの色（共通の「警戒色」として1つの変数で管理）。
# デフォルトは赤。ユーザーが.envで変更可能（値の表記は震度色と同じ
# "0xFF0000" / "#FF0000" / "FF0000" のいずれでもよい）。
GIS_MAP_WARNING_COLOR = _env_hex_color("GIS_MAP_WARNING_COLOR", 0xFF0000)

# 【2026-10-05追加】地図の配色テーマ（light / dark / highlight）。
#   light     : 従来の配色（クリーム色の陸・水色の海）
#   dark      : 暗色の陸・海、明るい境界線
#   highlight : 陸・海・境界線を淡いグレー系にして、震度・警報の塗り分けを際立たせる
# 不正な値は light にする。
GIS_MAP_THEME = (_getenv_nonempty("GIS_MAP_THEME", "light") or "light").strip().lower()
if GIS_MAP_THEME not in ("light", "dark", "highlight"):
    GIS_MAP_THEME = "light"

# 【2026-10-05追加】震度アイコン（観測点マーカー・震度速報の区域アイコン）の見た目。
# 角丸の半径・縁の太さはアイコン一辺に対する比率。縁はアイコンの外側に描く。
#   GIS_ICON_CORNER_RADIUS_RATIO : 角の丸さ（0=四角、既定0.15、上限0.5=円）
#   GIS_ICON_BORDER_RATIO        : 縁の太さ（既定0.1=アイコンの1/10、0=縁なし）
#   GIS_ICON_BORDER_SATURATION   : 縁の色＝アイコン色の彩度に掛ける係数（既定0.6、0〜1。1=同じ彩度）
#   GIS_ICON_TEXT_COLORS         : 震度ごとの文字色（例 "1:FFFFFF,5-:000000"）。
#                                  キーは 0,1,2,3,4,5-,5+,6-,6+,7。未指定の震度は従来どおり黒に近い色
GIS_ICON_CORNER_RADIUS_RATIO = min(0.5, max(0.0, _env_float("GIS_ICON_CORNER_RADIUS_RATIO", 0.15)))
GIS_ICON_BORDER_RATIO        = min(0.5, max(0.0, _env_float("GIS_ICON_BORDER_RATIO", 0.1)))
GIS_ICON_BORDER_SATURATION   = min(1.0, max(0.0, _env_float("GIS_ICON_BORDER_SATURATION", 0.6)))


def _parse_icon_text_colors(raw: str) -> dict:
    """"1:FFFFFF,5-:000000" 形式を {"1": 0xFFFFFF, "5-": 0x000000} に変換する（不正な項目は無視）。"""
    result: dict = {}
    for item in raw.split(","):
        if ":" not in item:
            continue
        label, _, value = item.partition(":")
        label = label.strip()
        value = value.strip().lstrip("#")
        if value.lower().startswith("0x"):
            value = value[2:]
        try:
            if label and len(value) == 6:
                result[label] = int(value, 16)
        except ValueError:
            continue
    return result


GIS_ICON_TEXT_COLORS = _parse_icon_text_colors(os.getenv("GIS_ICON_TEXT_COLORS", ""))

# 【2026-10-30追加】EEW地図のP波・S波の円（予報円）。デフォルト無効（実際のEEWで確認してから有効化）。
# 震源の深さと発生からの経過秒数を気象庁の走時表（既定JMA2001A。core/travel_time.py）に当てはめ、
# P波・S波の到達距離を円で描く（core/eew_wave.py）。仮定震源要素（PLUM法）・震源不明・
# 深さ不明・経過秒数が上限超えの場合は描かない。GIS_MAP_ENABLE=true が前提。
#   EEW_WAVE_CIRCLE_ENABLE          : 有効にする
#   EEW_WAVE_CIRCLE_TIME_BASE       : 経過秒数の基準時刻。render=地図を描く時刻（既定）／
#                                     announce=気象庁の発表時刻（得られなければ render で代用）
#   EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC : 地震発生からこの秒数を超えた情報には円を描かない（既定180秒。
#                                     announce 基準でも、発生から現在までで判定する）
#   EEW_WAVE_TABLE_MODEL            : 走時表のモデル。jma2001a（既定）／jma2020a／jma2020b／jma2020c
#                                     （core/wave_table_model.py。不正な値は jma2001a）
#   EEW_WAVE_TABLE_FILE             : JMA2001A の走時表ファイル（標高0m）。既定 data/tjma/tjma2001h/tjma2001h.+00000
#   EEW_WAVE_TABLE_DIR              : JMA2020系の走時表フォルダ（tjma2020a 等。標高0mは tjma2020a.-00000）の親。既定 data/tjma
#   EEW_WAVE_P_COLOR / EEW_WAVE_S_COLOR : 円の色
EEW_WAVE_CIRCLE_ENABLE = _env_bool("EEW_WAVE_CIRCLE_ENABLE", False)
EEW_WAVE_CIRCLE_TIME_BASE = (_getenv_nonempty("EEW_WAVE_CIRCLE_TIME_BASE", "render") or "render").strip().lower()
if EEW_WAVE_CIRCLE_TIME_BASE not in ("render", "announce"):
    EEW_WAVE_CIRCLE_TIME_BASE = "render"
EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC = max(10.0, _env_float("EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC", 180.0))
EEW_WAVE_TABLE_FILE = _getenv_nonempty(
    "EEW_WAVE_TABLE_FILE",
    os.path.join(_PROJECT_ROOT_DIR, "data", "tjma", "tjma2001h", "tjma2001h.+00000"),
)
from core.wave_table_model import normalize_model as normalize_wave_table_model  # noqa: E402
EEW_WAVE_TABLE_MODEL = normalize_wave_table_model(os.getenv("EEW_WAVE_TABLE_MODEL", ""))
EEW_WAVE_TABLE_DIR = _getenv_nonempty("EEW_WAVE_TABLE_DIR", os.path.join(_PROJECT_ROOT_DIR, "data", "tjma"))
EEW_WAVE_P_COLOR = _env_hex_color("EEW_WAVE_P_COLOR", 0x1E78FF)
EEW_WAVE_S_COLOR = _env_hex_color("EEW_WAVE_S_COLOR", 0xFF6A00)

# ===============================
# 地震情報 履歴（qtlbot.logベース、地図・表での閲覧機能）
# ===============================
# core/quake_history_log.py 参照。Web Dashboard（/status/quake_history,
# /quake_map）が qtlbot.log* をスキャンして返す際の最大件数（クエリ
# パラメータ ?limit= で上書きされない場合のデフォルト）。
QUAKE_HISTORY_DEFAULT_LIMIT = _env_int("QUAKE_HISTORY_DEFAULT_LIMIT", 500)

# qtlbot.log* のスキャンはファイルサイズ次第で時間がかかりうるため、
# /status/quake_history への短時間の連続アクセスで毎回スキャンし直す
# ことがないよう、この秒数だけ結果をキャッシュする。
QUAKE_HISTORY_CACHE_TTL_SEC = _env_int("QUAKE_HISTORY_CACHE_TTL_SEC", 30)

# --backfill_quake_history （core/quake_history_backfill.py）専用の設定。
# P2P地震情報 API の /v2/history は実運用上 offset+limit がある程度を
# 超えると空配列になる（無制限に過去へ遡れるAPIではない）ため、
# 際限なくページングし続けないための安全な上限として使う。
QUAKE_HISTORY_BACKFILL_MAX_ITEMS = _env_int("QUAKE_HISTORY_BACKFILL_MAX_ITEMS", 1000)
QUAKE_HISTORY_BACKFILL_PAGE_SIZE = _env_int("QUAKE_HISTORY_BACKFILL_PAGE_SIZE", 100)
# ページ取得ごとの待機秒数（API・回線への配慮。連続リクエストを避ける）。
QUAKE_HISTORY_BACKFILL_REQUEST_DELAY_SEC = float(
    os.getenv("QUAKE_HISTORY_BACKFILL_REQUEST_DELAY_SEC", "0.5")
)

# ===============================
# APM (Application Performance Monitoring) 設定
# ===============================
# Mackerel の APM（トレーシング）連携。OpenTelemetry (OTLP) 経由で送信する。
# デフォルトは無効。有効にする場合は下記の環境変数と、
# requirements.txt の "APM (Mackerel連携)" セクションのパッケージが必要。
#
# 値は Mackerel 公式ドキュメント
# (https://mackerel.io/ja/docs/entry/tracing/installations/python) の
# 記載に基づく。APM_OTLP_ENDPOINT は /v1/traces を含む完全な URL を指定すること
# （core/apm.py 側でパスを追加結合しないため、末尾は必ず /v1/traces にする）。
APM_ENABLED            = _env_bool("APM_ENABLED", False)
APM_SERVICE_NAME       = os.getenv("APM_SERVICE_NAME", "QTL_Bot")
APM_MACKEREL_API_KEY   = os.getenv("APM_MACKEREL_API_KEY", "")
APM_OTLP_ENDPOINT      = os.getenv("APM_OTLP_ENDPOINT", "https://otlp-vaxila.mackerelio.com/v1/traces")
APM_OTLP_API_KEY_HEADER = os.getenv("APM_OTLP_API_KEY_HEADER", "Mackerel-Api-Key")

# ===============================
# 週間/月間ダイジェスト設定（2026-08〜）
# ===============================
# 定期的に「先週/先月の地震活動まとめ」Embedを自動投稿する機能。
# 各Cogの累積受信カウント（SystemCog._merged_recv_count()）の
# 前回ダイジェスト実行時からの差分を集計するため、Bot再起動を
# 挟んでもカウントの二重計上・欠落は基本的に発生しない
# （再起動でカウンタ自体が0にリセットされた場合のみ、その回の
# ダイジェストは実態より少なく出ることがある。詳細は
# cogs/system.py の digest_worker 参照）。
DIGEST_ENABLED  = _env_bool("DIGEST_ENABLED", False)
# "weekly" または "monthly"
DIGEST_INTERVAL = os.getenv("DIGEST_INTERVAL", "weekly")
# weekly時のみ使用。0=月曜, 1=火曜, ... 6=日曜（Python標準のdatetime.weekday()に準拠）
DIGEST_WEEKDAY  = _env_int("DIGEST_WEEKDAY", 0)
# 投稿時刻（24時間制、0〜23）。monthly時は毎月1日のこの時刻に投稿する
DIGEST_HOUR     = _env_int("DIGEST_HOUR", 9)

# ===============================
# 日次・週次の地震サマリー（2026-10-27〜）
# ===============================
# 地震の中身（最大震度・主な地震・震度別件数・日別の推移）を要約する。上のダイジェスト（通知種別ごとの
# 件数）とは独立。集計元は qtlbot.log の QUAKE_RECORD_V1（core/quake_history_log.py）。
# 日次は前日1日分、週次は直前の7日分（どちらも暦日の区切り）。既定は無効。
QUAKE_SUMMARY_DAILY_ENABLE  = _env_bool("QUAKE_SUMMARY_DAILY_ENABLE", False)
QUAKE_SUMMARY_WEEKLY_ENABLE = _env_bool("QUAKE_SUMMARY_WEEKLY_ENABLE", False)
# 投稿時刻（"HH:MM"）。形式不正は 00:05。日次エラーサマリー（00:00）と重ならない既定にしている
QUAKE_SUMMARY_TIME          = os.getenv("QUAKE_SUMMARY_TIME", "00:05")
# 週次の投稿曜日（0=月曜 〜 6=日曜）。範囲外は月曜
_quake_summary_weekday      = _env_int("QUAKE_SUMMARY_WEEKLY_WEEKDAY", 0)
QUAKE_SUMMARY_WEEKLY_WEEKDAY = _quake_summary_weekday if 0 <= _quake_summary_weekday <= 6 else 0
# 「主な地震」に載せる件数（1〜10）
QUAKE_SUMMARY_TOP_N         = max(1, min(10, _env_int("QUAKE_SUMMARY_TOP_N", 5)))
# 日次で、通知した国内の地震が0件の日は投稿しない（週次は0件でも投稿する）
QUAKE_SUMMARY_SKIP_EMPTY    = _env_bool("QUAKE_SUMMARY_SKIP_EMPTY", True)

# ===============================
# P2P地震感知情報（code=9611）設定（2026-08〜）
# ===============================
# JMA発表の公式情報ではなく、P2P地震情報が独自に「体感報告の集積」等から
# 推定する非公式な速報値。信頼度（レベル1〜4。数値が大きいほど信頼度が高い。
# 1が最も低く、4が最も高い）が低い場合は誤報の可能性があるため、閾値で
# 通知を絞れるようにしている。
JISHIN_KANCHI_ENABLE = _env_bool("JISHIN_KANCHI_ENABLE", False)
JISHIN_KANCHI_CHANNEL_IDS = _channel_ids("JISHIN_KANCHI_CHANNEL_ID", "QUAKE_CHANNEL_ID", "CHANNEL_ID")
JISHIN_KANCHI_CHANNEL_ID = _first(JISHIN_KANCHI_CHANNEL_IDS)
# 通知する最小レベル（数値が大きいほど信頼度が高い）。この値以上の
# レベルのみ通知する。例: 3を指定するとレベル3・4のみ通知し、
# レベル1・2（信頼度が低い）は抑制する。1〜4で指定（既定1=全レベル通知）。
# 【2026-10-27追加】信頼度の低い感知情報を抑制する用途の設定はこちら。
_jishin_kanchi_min_level = _env_int("JISHIN_KANCHI_MIN_LEVEL", 1)
JISHIN_KANCHI_MIN_LEVEL = max(1, min(4, _jishin_kanchi_min_level))
# 通知する最大レベル。この値以下のレベルのみ通知する（既定4=全レベル通知）。
# 【2026-10-27訂正】従来の説明は「数値が大きいほど信頼度が低い」と逆に書かれていた
# （実際は大きいほど高い）。このため、低い値（例: 2）を指定すると信頼度の高い
# レベル3・4が抑制される。通常は既定の4のまま使い、信頼度で絞るなら MIN_LEVEL を使う。
JISHIN_KANCHI_MAX_LEVEL = _env_int("JISHIN_KANCHI_MAX_LEVEL", 4)
# 通知する最小件数（count）。ノイズ的な少数件の感知報告を抑制したい
# 場合に引き上げる。
JISHIN_KANCHI_MIN_COUNT = _env_int("JISHIN_KANCHI_MIN_COUNT", 1)
# 音声読み上げ・効果音再生の有効化（AudioMixin経由）
JISHIN_KANCHI_SPEECH_ENABLE = _env_bool("JISHIN_KANCHI_SPEECH_ENABLE", True)
JISHIN_KANCHI_SOUND_ENABLE  = _env_bool("JISHIN_KANCHI_SOUND_ENABLE", True)
# 再生する効果音ファイル名（mp3、Bot実行ディレクトリ直下に配置する想定。
# 他の効果音と同じ参照方式）。既定はEEW系と同じvxse53.mp3を流用する
# （専用音源が用意できるまでの暫定値）。
JISHIN_KANCHI_SOUND_FILE = os.getenv("JISHIN_KANCHI_SOUND_FILE", "vxse53.mp3")

# 【2026-08-23 追加、2026-08-27 仕様変更で完全廃止】
# 以前は「読み上げは件数(count)が本設定値以上増えるたびに再トリガー」
# という仕様だったが、繰り返し鳴ってうるさいとの指摘を受け、音声読み
# 上げ・効果音とも「第一報（started_atを初めて見たとき）の1回のみ」に
# 統一した（cogs/jishin_kanchi.py の _judge_audio_triggers 参照）。
# 旧仕様専用のJISHIN_KANCHI_SPEECH_COUNT_STEPはどこからも参照されなく
# なったため、2026-08-27に完全削除した（.env整理案①）。既存の .env に
# この変数が残っていても python-dotenv は未知のキーを単に無視するだけ
# なのでエラーにはならない。

# イベント状態（次に読み上げる件数のしきい値等）を保持しておく期限。
# この秒数以上更新が無いイベントは、内部状態から削除する
# （メモリの際限ない増加を防ぐための単純なTTLベースの掃除）。
JISHIN_KANCHI_EVENT_STATE_TTL_SEC = _env_int("JISHIN_KANCHI_EVENT_STATE_TTL_SEC", 3600)

# 【2026-08-30 追加】同一イベント（started_at）のテキスト通知（Embed
# 送信）を実際に行う最短間隔（秒）。第一報は必ず送信するが、2回目以降の
# 更新は、前回実際に送信してからこの秒数未満しか経っていない場合は
# 送信自体をスキップする。
#
# 追加の経緯: 感知報告が増えるたびにP2P側から更新レコードが配信され
# 続けるが、これに間引きをかけていなかったため、大規模・関東の地震
# （＝感知報告が短時間に大量発生する地震）で、同じチャンネルに
# 数十件規模の「地震感知情報」Embedが数秒おきに連続投稿される実害が
# 確認された（cogs/jishin_kanchi.py._judge_event_notification 参照）。
# これは地図画像添付タスクの同時多発によるCDNセマフォ占有問題
# （2026-08-30の別修正で対応済み）とは独立した、チャンネルの
# 可読性・通知の煩雑さに関する問題であり、本設定で間引く。
#
# 値を大きくするほど更新頻度は下がる（＝チャンネルは静かになるが、
# 最新の件数への反映が遅れる）。0以下を指定すると事実上無効化
# （毎回送信＝従来動作）になる。
JISHIN_KANCHI_MIN_UPDATE_INTERVAL_SEC = float(
    os.getenv("JISHIN_KANCHI_MIN_UPDATE_INTERVAL_SEC", "10")
)
