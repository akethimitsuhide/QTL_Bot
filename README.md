# QTL_Bot - Discord 地震・津波・火山情報通知 Bot

気象庁（JMA）・P2P地震情報・Wolfx・USGS などから、**緊急地震速報（EEW）・地震情報・津波情報・火山情報**を取得し、Discord へ自動通知する Bot です。Raspberry Pi での常時運用を想定した、軽量・低依存の Python 実装です。

> **ご注意**: 通知には遅延・誤り・欠落が生じることがあり、公式の警報や避難情報に代わるものではありません。人命や安全に関わる判断の唯一の情報源にせず、気象庁などの公的機関の最新情報を確認してください。EEW の取得元の1つである Wolfx は、政府機関などとは無関係の独立した非公式プロジェクトです。

## 主な特徴

- **多重化された情報源**: EEW は Wolfx と P2P の両方を受信。P2P 障害時は気象庁 JSON などから代替取得し、通知漏れを防ぎます。
- **通知の質**: 二重通知・二重読み上げを防止し、読み上げ（AquesTalkPi 等）・効果音・EWS 信号音にも対応します。
- **地図付き通知**: 震源・震度分布・津波予報区などの地図を Pillow だけで描画して添付できます（`shapely` 等は不要）。
- **運用しやすさ**: 対話式セットアップ、起動前の自己診断（`--doctor`）、Web ダッシュボード、エラーの管理者通知を備えます。常時運用向けに、systemd ウォッチドッグ連携・P2P の沈黙検知・通知遅延の計測（`/metrics`）も既定で動きます。
- **個人向け通知**: ユーザーごとに都道府県・震度を設定して DM／メンションで受け取れる購読機能（`/qtl_notify`）があります。

---

## クイックスタート

**必要なもの**: Python 3.11 以上 / Discord アカウントと、Bot を追加するサーバーの「サーバー管理」権限

### 1. インストール
```bash
git clone https://github.com/akethimitsuhide/QTL_Bot.git
cd QTL_Bot
pip install -r requirements.lock   # 本番機で動作確認した版を固定（推奨）
```
> `pip install -r requirements.txt` は下限指定のみ（最新版を入れたい場合・開発用ツールも入る）です。任意パッケージ（pygame・psutil など）や `.env` の手動作成は [セットアップ（詳細）](docs/setup.md) を参照してください。

### 2. Discord Bot を作成して招待
1. [Discord Developer Portal](https://discord.com/developers/applications) で「New Application」を作成します。
2. 左メニュー「Bot」→「Reset Token」でトークンを取得します。**`BOT_TOKEN` そのものなので、パスワード同様に扱い、公開しないでください。**
3. 同じページの「Privileged Gateway Intents」で **MESSAGE CONTENT INTENT** と **SERVER MEMBERS INTENT** を ON にして保存します。
4. 「OAuth2」→「URL Generator」で SCOPES に `bot`、BOT PERMISSIONS に必要な権限（簡単にするなら `Administrator`）を選び、生成された URL からサーバーへ追加します。

### 3. 初期設定（`.env` の生成）
```bash
python3 bot.py --starter
```
トークンと通知先チャンネルIDなど最低限の項目だけを質問し、`.env` を生成します（既存の `.env` は `.env.bak.<タイムスタンプ>` へバックアップ）。手動で行う場合は `cp .env.example .env` のうえ、`BOT_TOKEN` と `CHANNEL_ID` を設定します。

<details>
<summary>チャンネルIDの調べ方・通知先の振り分け</summary>

Discord の設定「詳細設定」で「開発者モード」を ON にし、チャンネルを右クリック（スマホは長押し）→「IDをコピー」で取得します。

必須なのは `CHANNEL_ID`（通知先のテキストチャンネル）だけです。`EEW_CHANNEL_ID`・`QUAKE_CHANNEL_ID`・`TSUNAMI_CHANNEL_ID` などを設定すると種別ごとに通知先を分けられ、未設定のものはすべて `CHANNEL_ID` にフォールバックします。カンマ区切りで複数チャンネルへ同時送信もできます。詳細は [環境変数リファレンス](docs/configuration.md) を参照してください。
</details>

### 4. 診断して起動
```bash
python3 bot.py --doctor   # 起動前の自己診断（読み取り専用。[ NG ] があれば原因を表示）
python3 bot.py            # 起動
```

### 5. 必要に応じて追加設定（すべて任意）

| やりたいこと | 設定 | 詳細 |
|:---|:---|:---|
| 地図画像を添付する | `.env` に `GIS_MAP_ENABLE=true`（初回は外部データを自動取得） | [機能の詳細仕様](docs/features.md) |
| 音声で読み上げる | AquesTalkPi（または ScratchTTS）を用意し、`pygame` を導入 | [環境変数リファレンス](docs/configuration.md) |
| Web ダッシュボードを使う | `WEB_DASHBOARD_ENABLED=true`（既定 `127.0.0.1:8080`） | [運用リファレンス](docs/operations.md) |
| エラーを管理者へ通知する | `ADMIN_CHANNEL_ID` を設定 | [環境変数リファレンス](docs/configuration.md) |
| 設定ファイルに不足項目を追加する | `python3 bot.py --merge_env` | [運用リファレンス](docs/operations.md) |

> 既存の `.env` に、`.env.example` の新しい項目を足したいときは `--merge_env`（追記のみ・既存値は変更しない）を使います。

---

## 主な機能

既定で有効なものと、設定で有効にするものを分けて示します。各機能の挙動・既定値・制約は [機能の詳細仕様](docs/features.md) にまとめています。

### 既定で有効

| 機能 | できること |
|:---|:---|
| **緊急地震速報（EEW）** | Wolfx と P2P の EEW を受信し、予想最大震度・地域ごとの予想震度・推奨行動を通知・読み上げ。キャンセル報にも対応 |
| **地震情報** | 震度速報・震源に関する情報・各地の震度・遠地地震などを通知。震度・M・深さ・種別でフィルタ可能 |
| **P2P 障害時の代替取得** | P2P が切断したら、Quake.One・気象庁 JSON から代替取得して通知（内容が同じなら重複しない） |
| **津波情報** | 津波警報・注意報・予報、沿岸・沖合の観測、満潮時刻・到達予想時刻を通知。津波予報の有効期間の終了も通知 |
| **火山情報** | 火山情報・噴火速報・噴火警報を気象庁 JSON から通知 |
| **USGS・その他** | 海外の地震（USGS）、長周期地震動、後発地震注意情報、南海トラフ臨時情報、推計震度分布図 |
| **強震モニタ** | 強震モニタ画像の解析・振動レベルによる「揺れの検知」通知（EEW 発表中は EEW を優先）。**配信元（防災科研）の利用条件は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) の 3.2 を確認してください** |
| **購読通知** | `/qtl_notify` で、自分の都道府県・最小震度の地震情報・EEW（P2P地震情報の警報のみ）を DM／メンションで受け取る |
| **自己監視** | systemd へ生存通知（`WatchdogSec=` 設定時）、P2P の沈黙検知（管理者へ通知）、イベントループ遅延の警告、通知の各段階の所要時間の計測（[運用リファレンス](docs/operations.md)） |

### 設定で有効にする（既定は無効）

| 機能 | 有効化 | 概要 |
|:---|:---|:---|
| **GIS 地図描画** | `GIS_MAP_ENABLE=true` | 震源・震度分布・津波予報区などの地図を通知に添付。テーマ（`light`／`dark`／`highlight`）選択可 |
| **P波・S波の円（予報円）** | `EEW_WAVE_CIRCLE_ENABLE=true` | EEW の地図に気象庁の走時表に基づく円を重ねる（走時表ファイルの配置が必要） |
| **EWS 信号音** | `EWS_ENABLE=true` | 津波警報・大津波警報の発表時に緊急警報放送の信号音を再生 |
| **Web ダッシュボード** | `WEB_DASHBOARD_ENABLED=true` | 稼働状況・履歴・地震の地図・ログ・推計震度分布図をブラウザで閲覧（トークン認証・IP 許可リスト対応） |
| **地震感知情報** | `JISHIN_KANCHI_ENABLE=true` | P2P 独自の速報値（code=9611）を通知 |
| **地震サマリー・ダイジェスト** | `QUAKE_SUMMARY_*_ENABLE`／`DIGEST_ENABLED` | 日次・週次の地震サマリー、週間／月間の通知件数ダイジェスト |
| **Webhook 通知** | `WEBHOOK_URLS` | Discord／Slack の Webhook へも同時に送信（種別ごとの宛先指定も可） |
| **APM（Mackerel）** | `APM_ENABLED=true` | OpenTelemetry による HTTP リクエストのトレース |

<details>
<summary>情報源と通知の流れ（概要）</summary>

| 情報源 | 用途 | 方式 |
|:---|:---|:---|
| P2P地震情報 | 地震情報・津波・EEW・地震感知情報 | WebSocket 1本（自動再接続） |
| Wolfx | EEW | WebSocket |
| 気象庁 | 津波・火山・長周期・推計震度・走時表 | HTTP ポーリング |
| Quake.One | 地震情報の代替取得（**非商用に限り利用可**。商用で運用する場合は `QUAKE_FAILOVER_SOURCES=jma_json` にする） | HTTP |
| 防災科研（強震モニタ）・kwatch-24h | 揺れの検知・振動レベル | 画像・値の取得 |
| USGS | 海外の地震 | HTTP |

起動時に取得した既存情報は記録のみで通知せず、再起動のたびに過去の情報が再通知されることはありません。

各情報源の利用条件・出典の表記は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) にまとめています。
</details>

---

## よく使うコマンド

### Discord コマンド

| コマンド | 権限（既定） | 内容 |
|:---|:---|:---|
| `!status` ／ `/qtl_status` | 管理者 | Bot の稼働状態を表示（`/qtl_status` は `history` で地震情報・EEW の履歴も表示） |
| `/qtl_notify add／remove／set／show／test／off` | 全員 | 自分の購読（都道府県・最小震度・通知方法）を設定。応答は本人にだけ表示 |
| `/qtl_config list／set` | 管理者 | 再起動なしで設定を変更し、`.env` に保存 |
| `/qtl_logs` | 管理者 | ログの末尾を表示（秘密情報は伏せ字） |
| `/qtl_estimated` | 管理者 | 過去の推計震度分布図を選んで表示 |
| `/qtl_maintenance start／end／status` | 管理者 | 強震モニタ配信元のメンテナンス中、リクエスト送信を止める |

権限は `QTL_STATUS_ACCESS`・`QTL_LOGS_ACCESS`・`QTL_SUBSCRIBE_ACCESS` などの環境変数で変更できます。全コマンドの引数・制限は [運用リファレンス](docs/operations.md) を参照してください。

### 運用コマンド（CLI）

| コマンド | 内容 |
|:---|:---|
| `python3 bot.py` | 通常起動 |
| `python3 bot.py --starter` | 対話式セットアップ（`.env` を生成） |
| `python3 bot.py --doctor` | 起動前の自己診断（NG があれば終了コード 1。systemd の `ExecStartPre` にも使える） |
| `python3 bot.py --merge_env [--yes]` | `.env.example` にあって `.env` に無い項目を追加 |
| `python3 bot.py --check_env` | `.env.example` とコードの整合性を確認 |
| `python3 bot.py --audit_deps` | `requirements.lock` の版ずれと既知の脆弱性を確認（要 `pip install pip-audit`） |
| `python3 bot.py --refresh_gis_data` | GIS データを強制再取得 |
| `python3 bot.py --backfill_quake_history` | 過去の地震情報を P2P API から履歴ログへ補完 |
| `python3 bot.py --test_yomiage` | 読み上げテンプレートの展開例を確認・テスト再生（Discord へは接続しない） |
| `python3 bot.py --test_<対象> <JSON>` | サンプル JSON で通知を実チャンネルに送って確認（[CLIテスト](docs/development.md)） |

---

## Web ダッシュボード（任意）

`.env` に `WEB_DASHBOARD_ENABLED=true` を設定すると、既定で `http://127.0.0.1:8080` で利用できます。

| 画面 | 内容 |
|:---|:---|
| `/dashboard` | ステータス・推移グラフ・通知履歴・Discord 接続状態と切断履歴 |
| `/quake_map` | 地震情報の履歴を地図と表で閲覧 |
| `/estimated` | 推計震度分布図を、拡大・縮小できる地図の上に表示 |
| `/logs` | ログの閲覧・絞り込み・圧縮済みログのダウンロード |

JSON API（`/status`・`/health` など）もあり、`curl http://localhost:8080/status | jq` で確認できます。他の端末から使う場合は `WEB_DASHBOARD_TOKEN`（トークン認証）か `WEB_DASHBOARD_ALLOWED_IPS` の設定が必要です（未設定なら `/health` 以外は同じマシンからのみ）。画面は許可リスト方式で配信し、`.env` やトークンはどのパスからも返りません。詳細は [運用リファレンス](docs/operations.md) を参照してください。

---

## トラブルシューティング

まず `python3 bot.py --doctor` で原因を一覧できます。個別の症状は次のとおりです（ダッシュボード有効時）。

| 症状 | 確認 |
|:---|:---|
| EEW が届かない | `curl http://localhost:8080/status \| jq '.eew'`。`wolfx` の `ws_status` が `timeout` なら再接続待ち。`p2p_eew` の `recv_count` が増えていれば P2P は正常 |
| タスクが止まっている | `curl http://localhost:8080/status \| jq '.tasks'`。`[NG] エラー停止` なら Bot を再起動 |
| USGS が届かない | `curl http://localhost:8080/status \| jq '.monitoring.usgs'`。`enabled` が false なら `USGS_ENABLED=true` |
| 火山情報が届かない | `VOLCANO_CHANNEL_ID`（未設定は `CHANNEL_ID`）と送信権限を確認。`tail -f qtlbot.log \| grep -i volcano`（no change の確認には `LOG_LEVEL_FILE=DEBUG`） |
| メモリが多い | `/status` の `memory_usage_mb`（目安 80〜100MB 程度。大きく超える場合は要調査） |

<details>
<summary>購読通知（<code>/qtl_notify</code>）が届かない</summary>

- `/qtl_notify show` で設定（地域・最小震度・通知方法・対象の情報）を確認します。
- DM の場合は `/qtl_notify test` で確認します。届かなければ、サーバーのプライバシー設定で「ダイレクトメッセージを許可」にします（`show` に警告が出ていれば、直近の DM が失敗しています）。
- メンションは、最後にコマンドを実行したサーバーの通知チャンネルにだけ届きます。
- 同じ地震・EEW イベントは、震度が上がったときだけ再通知します。津波情報・火山情報は対象外です。
- `SUBSCRIBE_ENABLE=false` だとコマンド自体が登録されません。
</details>

<details>
<summary>強震モニタの揺れ検知が通知されない</summary>

1. `ENABLE_KYOSHIN=true` と Pillow の導入（`pip list | grep -i pillow`）を確認します。
2. 観測点データの取得を確認します（`grep -i KyoshinStations qtlbot.log`）。取得に一度も成功していないと、検知は実質無効です。
3. 検知の状態を確認します（`grep -i kyoshin qtlbot.log`）。イベントが生成されているのに通知が来ないときは `KYOSHIN_MIN_STATIONS_SHINDO0`／`SHINDO1`・`KYOSHIN_MIN_NOTIFY_PHASE` を確認します。
4. 通知設定（`KYOSHIN_NOTIFY_ENABLE`・`KYOSHIN_NOTIFY_ON_DETECT`・`KYOSHIN_NOTIFY_ON_EEW`、`KYOSHIN_RECV_*` が1つ以上有効か）を確認します。EEW 通知中は検知通知が中断されます。
5. 配信元（防災科研）がメンテナンス中なら `/qtl_maintenance start` でリクエストを止めます。解除し忘れは `/qtl_maintenance status` で確認します。

残りの手順は [トラブルシューティング（詳細）](docs/troubleshooting.md) を参照してください。
</details>

---

## ドキュメント一覧

| ドキュメント | 内容 |
|:---|:---|
| [セットアップ（詳細）](docs/setup.md) | 必須・任意パッケージ、`.env` の手動作成、`--merge_env`・`--check_env` |
| [機能の詳細仕様](docs/features.md) | EEW・地震情報・津波・フォールバック・強震モニタ・GIS 地図・予報円・購読通知の詳細 |
| [環境変数リファレンス](docs/configuration.md) | `.env`・`.env.kyoshin`・`.env.yomiage` の全項目と既定値 |
| [運用リファレンス](docs/operations.md) | 依存パッケージの管理、`--doctor`・`--audit_deps`、Web ダッシュボード、Discord コマンド、起動オプション |
| [トラブルシューティング（詳細）](docs/troubleshooting.md) | 症状別の確認手順 |
| [開発者向け情報](docs/development.md) | bandit、CLI テスト、pytest、仕様メモ、ディレクトリ構成・Cog 責務一覧 |
| [サードパーティの権利表示・利用条件](THIRD_PARTY_NOTICES.md) | 外部データ・外部サービス・依存パッケージのライセンス、気象庁・防災科研などの利用条件、気象業務法の留意点 |

---

## 開発者向け情報

```bash
pip install -r requirements.txt     # 開発用ツール（pytest など）も入る
python3 -m pytest tests/ -q         # 単体テスト（Discord 接続・環境変数は不要）
pip install bandit && bandit -r . --ini .bandit   # 静的セキュリティ解析
```

<details>
<summary>設計方針</summary>

- **軽量・低依存**: 長期稼働を重視し、過剰な抽象化や依存の追加を避ける（地図描画は Pillow のみ）。
- **Cog と core の分離**: 受信・通知は `cogs/`、変換・判定・描画などの純関数は `core/`（Discord 非依存でテストしやすい）。
- **環境変数の集約**: `os.getenv()` は `core/config.py` に集約する。
- **障害時は縮退**: 外部サービスが落ちても他の通知を止めない（失敗は再試行・代替取得・保留で吸収）。
</details>

<details>
<summary>Cog 責務一覧</summary>

| Cog | ファイル | 主な責務 |
|:---|:---|:---|
| `ApmCog` | `cogs/apm.py` | OpenTelemetry 計装・Mackerel OTLP 送信（既定無効） |
| `AudioCog` | `cogs/audio_shared.py` | 読み上げ・MP3 再生の実体 |
| `EewCog` | `cogs/eew.py` | Wolfx WebSocket・P2P EEW の受信・通知、EEW 発表中の状態管理 |
| `QuakeInfoCog` | `cogs/quake.py` | P2P 地震情報の受信・通知、障害時の代替取得 |
| `QuakeSummaryCog` | `cogs/quake_summary.py` | 日次・週次の地震サマリーの投稿（既定無効） |
| `JishinKanchiCog` | `cogs/jishin_kanchi.py` | P2P 地震感知情報（既定無効） |
| `TsunamiCog` | `cogs/tsunami.py` | P2P 津波情報の受信、気象庁津波 JSON のポーリング、EWS 信号音 |
| `VolcanoCog` | `cogs/volcano.py` | 火山情報・噴火速報・噴火警報のポーリング |
| `UsgsCog` | `cogs/usgs.py` | USGS のポーリング・海外地震の通知 |
| `OtherInfoCog` | `cogs/other.py` | 長周期地震動・後発地震注意情報・南海トラフ・震源要素更新・推計震度分布図 |
| `SubscribeCog` | `cogs/subscribe.py` | 購読通知（`/qtl_notify`）のコマンドと DM／メンション配信 |
| `SystemCog` | `cogs/system.py` | Web Dashboard・`!status`・エラー通知・リソース監視・ダイジェスト |
| `KyoshinMonitorCog` | `cogs/kyoshin_monitor.py` | 強震モニタ・LMoni・振動レベルの受信と通知、画像解析検知 |

主要な処理の対応表は [開発者向け情報](docs/development.md) を参照してください。
</details>

<details>
<summary>ディレクトリ構成（概要）</summary>

```
QTL_Bot/
├── bot.py            エントリーポイント（Cog 登録・起動）
├── cogs/             機能ごとの Cog（受信・通知）
├── core/             共通基盤（設定・変換・描画・ログ・CLI など）
├── web/              ダッシュボードの画面（HTML・CSS・JS。Chart.js・Leaflet を同梱）
├── tests/            pytest
├── docs/             詳細ドキュメント
├── .env.example / .env.kyoshin.example / .env.yomiage.example
├── requirements.txt / requirements.lock
├── LICENSE / THIRD_PARTY_NOTICES.md  ライセンス・外部データの利用条件
└── region_map.json など  地域名変換用のデータ
```
モジュールごとの役割は [開発者向け情報](docs/development.md) の「ディレクトリ構成」を参照してください。
</details>

---

## Wolfx の再配信許諾と出典表示（運用者向け・必ず確認）

> **本 Bot は、Wolfx への再配信の許諾申請を必要としない使い方を前提に作っています。**
> **認証なしで、外部の人やプログラムが Wolfx 由来の EEW データを取得できる機能はありません。**

[Wolfx Project 利用規約](https://wolfx.jp/legal/terms)（最終更新 2026-12-24）に合わせて、次のようにしています。

- Wolfx 由来の EEW は、**購読通知（`/qtl_notify`）で配信しません**。購読に使う EEW は、P2P地震情報から独自に受け取る警報だけです。
- Web ダッシュボードと API は、**EEW の履歴を返しません**。
- 認証も IP 制限も設定していないダッシュボードは、**同じマシン以外から開けません**。
- EEW の Embed・`/qtl_status`・ダッシュボードに、入手元を表示します。

次のような使い方に変える場合は、**この前提が成り立たず、事前の許諾が必要になる可能性があります**。許諾の要否は実際の用途で判断されるため、迷う場合は Wolfx（contact@wolfx.jp）へ確認してください。

- 他の人に継続的に情報を届けることを主な目的とする配信サービスとして運営する。
- コードを変更して、Wolfx 由来のデータを API やミラーで提供したり、他のアプリのデータ源にしたりする。

読み上げや Webhook の通知先を他の人が利用する場合は、その場所にも入手元を載せてください。詳しくは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) の 3.4 にまとめています。

---

## ライセンス

QTL_Bot 本体は [MIT License](LICENSE) です。

外部データ・外部サービス・依存パッケージのライセンスと利用条件（気象庁の出典・加工の明記、防災科研 強震モニタの利用条件、気象業務法に関する留意点など）は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) にまとめています。実行時に取得する地図データ・走時表はリポジトリに含めません（`data/gis/`・`data/tjma/` は `.gitignore` で除外）。

## 謝辞
- 気象庁（JMA）API・防災情報・地震波走時表（JMA2001A・JMA2020A/B/C。出典: 気象庁ホームページ「走時表・射出角表・速度構造データファイル」）
- Wolfx EEW 配信サービス（[Wolfx Project 利用規約](https://wolfx.jp/legal/terms)）
- P2P 地震情報
- 米国地質調査所（USGS）
- Quake.One
- [Ichihai1415/JMA-GIS-GeoJSON](https://github.com/Ichihai1415/JMA-GIS-GeoJSON)・[datasets/geo-countries](https://github.com/datasets/geo-countries)
- [ingen084/kyoshin-monitor-observation-points](https://github.com/ingen084/kyoshin-monitor-observation-points)

---

**最終更新**: 2026-12-25　**対応 Python**: 3.11+
