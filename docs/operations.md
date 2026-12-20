# 運用リファレンス

依存パッケージの管理、起動前の診断、Web ダッシュボード、Discord コマンド、起動オプションの詳細です。

[← README に戻る](../README.md)

---

## 依存パッケージの管理

| ファイル | 役割 |
|:---|:---|
| `requirements.txt` | 最低限必要な版（下限）の指定。開発用ツール（pytest・flake8 など）を含む |
| `requirements.lock` | 版を推移的依存まで固定したもの（開発用ツールは含まない）。`pip-audit` で既知の脆弱性が無いことを確認した版（更新履歴はファイル冒頭） |

- 本番機のセットアップは `pip install -r requirements.lock` を使う（版が変わって挙動が変わるのを防ぐ）。
- `requirements.lock` の行末の `; python_version >= "3.13"` は環境マーカーで、該当しない Python では無視される。

### 起動前の自己診断（`--doctor`）
```bash
python3 bot.py --doctor
```
Bot を起動せずに、動かない原因・期待どおりにならない原因を一覧する（読み取り専用。設定ファイルは変更せず、外部への通信もしない。トークンは表示しない）。

| 区分 | 内容 |
| :--- | :--- |
| 基本環境 | Python の版、依存パッケージ、ディスクの空き、フォルダの書き込み権限 |
| 設定ファイル | `.env` の有無・`BOT_TOKEN`・チャンネルID・ファイル権限、`.env.example` との差分 |
| 読み上げテンプレート | `.env.yomiage` の未知のタグ・`[ ]` の対応ミス・項目名の打ち間違い（「もしかして」つき）・引用符なしの `#`・`${`、設定済みテンプレートの展開例 |
| 音声・地図・ダッシュボード | AquesTalkPi／ffmpeg／プレーヤー、GIS データ、ダッシュボードのポートと公開設定 |
| 実行状態 | すでに Bot が稼働していないか（PID ファイル） |

`[ NG ]` は動かない原因（終了コード 1）、`[WARN]` は動くが確認してほしい内容、`[INFO]` は参考情報。systemd の `ExecStartPre=/usr/bin/python3 bot.py --doctor` にも使える。

### 脆弱性・版ずれの確認（`--audit_deps`）
```bash
pip install pip-audit              # 初回のみ（requirements には含まない任意ツール）
python3 bot.py --audit_deps
```
- `.env` が無くても実行できる。Bot 本体は起動しない。
- 実際にインストールされている版が `requirements.lock` と異なる場合は一覧表示する（情報表示のみ）。
- `pip-audit` で、ロックされた各パッケージを既知の脆弱性情報（PyPI の脆弱性DB）と照合する。PyPI への問い合わせを行うため、数十秒かかる。
- 終了コード: `0`=問題なし / `1`=脆弱性あり / `2`=確認できなかった（`pip-audit` 未導入・通信失敗など）。cron で定期実行して終了コードを確認する使い方ができる。
  ```bash
  # 例: 毎週月曜 9:00 に確認し、結果をファイルへ
  0 9 * * 1 cd ~/QTL_Bot && python3 bot.py --audit_deps >> ~/qtl_audit.log 2>&1
  ```

### 版を更新するとき
1. 新しい版を試し、`pytest` と実機で動作確認する。
2. `requirements.lock` の版番号を書き換える（推移的依存も、`pip install` で入った版に合わせる）。
3. `python3 bot.py --audit_deps` で脆弱性が無いことを確認する。
4. コミットする。

## Web Dashboard

`WEB_DASHBOARD_ENABLED=true` で有効化する（既定 `127.0.0.1:8080`）。

| エンドポイント | 内容 |
|:---|:---|
| `GET /status` | 稼働状況の JSON（`system`・`eew`・`api_status`・`recv_count`・`monitoring`・`tasks`・`delivery`・`gateway`・`memory_usage_mb`・`latency`・`watchdog` など）。`ping_ms` は Discord ゲートウェイ切断中は `null`。`gateway` は Discord との接続状態（`connected`）と、起動後の切断履歴（開始・復旧・継続時間。新しい順で最大20件）・累計切断回数・合計時間・最長時間で、`/dashboard` の「Discord接続」と「Discord 切断履歴」に表示される（メモリ上のみ、Bot 再起動でリセット） |
| `GET /health` | 軽量ヘルスチェック（`{"status": "online"}`） |
| `GET /health/full` | Wolfx・JMA・P2P（・USGS）の疎通確認（`overall_status`・各 API の `ok`／`latency_ms`／`error`）。30秒キャッシュ。P2P ハブの受信タスクが止まっているときも `overall_status` は `degraded` になる |
| `GET /metrics` | Prometheus テキスト形式のメトリクス（通知の各段階の所要時間・P2P ハブの状態・イベントループの遅れ・メモリ）。`/health` と違い**認証対象**で、Bearer トークンで scrape できる（下記「監視」） |
| `GET /status/history` | CPU・メモリ・ディスク・受信件数の推移（`STATUS_HISTORY_INTERVAL` 秒ごと、メモリ上のみ）。`?format=csv` で CSV（UTF-8 BOM付き） |
| `GET /status/notifications` | 実際に送信した通知の履歴（`?limit=N`。`qtlbot.log` にも記録され再起動後も残る） |
| `GET /status/quake_history`・`/status/eew_history` | `qtlbot.log` ベースの地震情報・EEW の履歴（座標つき）。EEW は Wolfx 由来のデータを含みうるため、第三者が独立して使えるデータ源としては公開しない（[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) の 3.4） |
| `GET /quake_map` | 地震情報・EEW の履歴を地図（Leaflet）と表で閲覧（日付・震度で絞り込み。国境・区域データ `GET /status/gis_countries`・`/status/gis_local_areas` を背景に使う。経度は日本を中心に太平洋側へ連続させた座標系（西経30度〜東経330度）で扱い、日付変更線をまたいでも陸地・震源が途切れない。背景データは geometry のみ・座標4桁に丸めて gzip し、プロセス内にキャッシュして配信する） |
| `GET /logs` | ログの閲覧画面（ファイル一覧・末尾N件・レベルとキーワードで絞り込み・`.gz` のダウンロード）。Webhook URL・トークンらしき文字列は伏せ字にして表示する |
| `GET /status/logs`・`/status/logs/view?file=&tail=&level=&q=` | 上の画面が使う JSON。`file` は一覧にあるファイル名との完全一致のみ（パスは入力から組み立てない） |
| `GET /logs/download?file=` | 圧縮済み（`.gz`）ログのダウンロード。伏せ字にはしない（元のファイルそのもの）。現在のログ・圧縮待ちは対象外 |
| `GET /estimated` | 推計震度分布図の閲覧画面。気象庁HPの一覧（約340件）から地震を選ぶと、**GeoJSON の背景地図（Leaflet）の上に推計震度分布図（メッシュ画像）を重ねて表示**し、ホイール・ピンチ・ドラッグで拡大・縮小・移動できる。震源の×印・凡例・重ねる図の濃さ（スライダー、既定0.6）・日付や震央地名での絞り込み・`#<データID>` での共有リンクに対応。区域の境界線は画像の上に描く。画像の一部が取れなかったときは枚数を表示する。外部の地図サーバーにはアクセスしない（背景は `/status/gis_countries`・`/status/gis_local_areas`） |
| `GET /status/estimated_list`・`/status/estimated_detail?id=`・`/status/estimated_tile?id=&mesh=`・`/status/estimated_map?id=` | 上の画面が使う API。一覧は JSON（`?limit=` 最大400）、`estimated_detail` は地図の部品（各メッシュの緯度経度範囲・震源・凡例。JSON）、`estimated_tile` は気象庁のメッシュ画像（透過PNG）の中継（ブラウザは CSP により気象庁へ直接つなげないため。PNG の署名を確認し、直近120枚をキャッシュ、気象庁への同時取得は4枚まで）、`estimated_map` は Discord 通知と同じサーバーで描いた1枚絵（直近8件をキャッシュ、同時に作るのは1件・90秒で打ち切り）。`id` は一覧にあるデータID、`mesh` はその地震のメッシュとの完全一致のみ（URL・パスは入力から組み立てない）。`GIS_MAP_ENABLE=false` のとき `estimated_map` は 404（一覧・`estimated_detail`・`estimated_tile` は使える）。認証・IP許可リストは他の `/status/*` と同じ |
| `GET /dashboard` | 上記を可視化する HTML ページ（ステータス、推移グラフ、通知履歴、CSV ダウンロード） |
| `GET /assets/<ファイル>` | 画面用の CSS・JS（許可リストのファイルのみ。下記） |

```bash
curl http://localhost:8080/status | jq
curl http://localhost:8080/health/full | jq
```

### 画面（`web/`）・テーマ・スマホ対応
`/dashboard`・`/quake_map`・`/logs`・`/estimated` の HTML・CSS・JS は `web/` フォルダの別ファイル（`web/*.html`・`web/css/`・`web/js/`・`web/vendor/`）。`git pull` で `web/` ごと更新されるので、`cogs/system.py` を触らずに見た目を変えられる。

- **テーマ**: ダーク／ライト／自動（OS の設定に従う）。ページ右上の「テーマ」ボタンで切り替え、選択はそのブラウザにだけ保存される。色は `web/css/common.css` の CSS 変数だけで決まり、グラフ（Chart.js）・地図（Leaflet）もこの変数に連動する。
- **スマホ対応**: 画面幅 640px 以下で、1 列表示・タップしやすい大きさのボタン（44px）・表の横スクロールと重要でない列の非表示・ノッチ付き端末の余白に対応。非表示のタブでは自動更新を止め、Raspberry Pi への無駄なアクセスを減らす。
- **外部 CDN を使わない**: Chart.js 4.5.1・Leaflet 1.9.4 を `web/vendor/` に固定の版で同梱（版・ハッシュ・更新手順は `web/vendor/VENDORED.md`）。CDN の改ざん・停止・追跡の影響を受けず、LAN 内だけでも動く。

### ダッシュボードのセキュリティ
`web/` の中身を「フォルダごと公開」する作りにはしていない（パスの組み立て 1 か所の誤りが `.env` などの漏えいにつながるため）。`core/web_static.py` が次の方針で配信する。

- **許可リスト方式**: 配信するのは `core/web_static.py` の `PAGES`・`ASSETS` に書かれたファイルだけ。リクエストのパスは辞書のキーと文字列として一致するか調べるだけで、ファイルパスの組み立てには使わない（`..`・`%2e%2e`・二重エンコード・NUL 文字等を送られても 404）。ディレクトリ一覧も無い。`.env`・`bot.py`・`web/` 内の許可外ファイルは、どんなパスでも返らない。
- **キャッシュ**: 画面（HTML）と自前の JS・CSS は `Cache-Control: private, no-cache`（毎回 ETag で再検証し、変更が無ければ 304 で本文は転送されない）。版を固定して同梱した `web/vendor/`（Leaflet・Chart.js）だけ `max-age=3600`。すでに古い版をキャッシュしたブラウザ向けに、`estimated.html` は `estimated.css?v=2`・`estimated.js?v=2` を参照する（`?v=` は配信側では無視される）。
- **実行できるものを配信しない**: PHP 等のサーバー側スクリプトの実行機構・アップロード機能は存在しない。Bot が返すのは、許可リストのファイルのバイト列と JSON のみ。シンボリックリンクも辿らない。
- **全レスポンスにセキュリティヘッダー**: CSP（`script-src 'self'`・インラインスクリプト禁止・外部接続禁止・フレーム埋め込み禁止）、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer` 等。404・認証失敗・想定外の例外（汎用の 500。内部情報は返さない）にも付き、`Server` ヘッダーでライブラリの版も出さない。
- **XSS 対策**: 外部から受け取った文字列（震源地名・通知タイトル・気象庁のコメント等）は HTML 文字列にせず、DOM API（テキストノード）で表示する。さらに CSP により、万一インラインスクリプトが注入されても実行されない。
- **認証**: `WEB_DASHBOARD_TOKEN`・`WEB_DASHBOARD_ALLOWED_IPS` は、画面・`/assets/*`・JSON のすべてに同じように効く。ダッシュボードの内容に `.env`・トークン・Webhook URL は含まれない（実際にサーバーを起動して確認するテスト `tests/test_dashboard_security.py` あり）。
- **総当たり対策**: 同一IPからの認証失敗が5回続くと5分間ブロック（429）する。`/login` のフォームに加え、`Authorization: Bearer` ヘッダーでの失敗も同じ回数に数える（ブロック中は正しいトークンでも通らない。成功すると回数はリセットされる）。Cookie によるブラウザの通常アクセスは数えない。
- **起動前の確認**: `python3 bot.py --doctor` が `web/` のファイル不足やダッシュボードの公開設定（外部公開なのに認証なし等）を警告する。

### Discord コマンド
| コマンド | 種別 | 権限 | 説明 |
|:---|:---|:---|:---|
| `!status` | プレフィックス | `QTL_STATUS_ACCESS`（既定: 管理者） | Bot の稼働状態を Embed で表示 |
| `/qtl_status` | スラッシュ | `QTL_STATUS_ACCESS`（既定: 管理者） | `!status` と同じ内容 |
| `/qtl_status history:地震情報の履歴` | スラッシュ | `QTL_STATUS_HISTORY_ACCESS`（既定: 管理者） | 直近の地震情報を表示（`count` で 1〜10 件、既定 5 件）。実行者本人にのみ表示 |
| `/qtl_status history:緊急地震速報(EEW)の履歴` | スラッシュ | `QTL_STATUS_HISTORY_ACCESS`（既定: 管理者） | 直近の EEW を表示（同一イベントは最新の報にまとめる）。実行者本人にのみ表示 |
| `/qtl_logs` | スラッシュ | `QTL_LOGS_ACCESS`（既定: 管理者） | ログの末尾を表示（`lines` 1〜200・`level`・`keyword`・`generation`: 0=現在、1=ひとつ前の圧縮済み…）。Webhook URL・トークンらしき文字列は伏せ字。長いときは `.txt` で添付。実行者本人にのみ表示 |
| `/qtl_estimated` | スラッシュ | `QTL_ESTIMATED_ACCESS`（既定: 管理者） | 気象庁HPの一覧（約340件）から過去の推計震度分布図を選んで表示。`event` の候補は新しい順で、日付・震央地名の入力で絞り込める（Discordの仕様で候補は最大25件）。実行者本人にのみ表示。同時に描画するのは1件、同じユーザーは20秒に1回まで（Raspberry Pi の負荷対策） |
| `/qtl_notify add` | スラッシュ | `QTL_SUBSCRIBE_ACCESS`（既定: 全員） | 通知を受け取る都道府県を追加（最大10件。候補から選べる）。サーバー内でのみ実行でき、応答は実行者本人にのみ表示。以降の `/qtl_notify` も同様（3秒に1回まで。`test` のみ30秒に1回） |
| `/qtl_notify remove` | スラッシュ | `QTL_SUBSCRIBE_ACCESS`（既定: 全員） | 追加した都道府県を外す（候補は自分が追加した都道府県だけ） |
| `/qtl_notify set` | スラッシュ | `QTL_SUBSCRIBE_ACCESS`（既定: 全員） | 最小震度（震度1〜7。既定: 震度4）・通知方法（DM／メンション／両方。既定: DM）・対象の情報（地震情報・緊急地震速報）を変更。項目を省略すると現在の設定を表示 |
| `/qtl_notify show` | スラッシュ | `QTL_SUBSCRIBE_ACCESS`（既定: 全員） | 自分の設定を表示。直近の DM を送れなかった場合は警告も表示 |
| `/qtl_notify test` | スラッシュ | `QTL_SUBSCRIBE_ACCESS`（既定: 全員） | 自分に DM のテスト通知を送る（DM を受け取れるかの確認） |
| `/qtl_notify off` | スラッシュ | `QTL_SUBSCRIBE_ACCESS`（既定: 全員） | 購読をやめ、保存した設定を削除 |
| `/qtl_config list` | スラッシュ | 管理者のみ | 再起動なしで変更できる設定と現在値を表示（実行者本人にのみ表示） |
| `/qtl_config set` | スラッシュ | 管理者のみ | 設定を変更し `.env` に保存する。再起動は不要（実行者本人にのみ表示） |
| `/qtl_maintenance start` | スラッシュ | 管理者のみ | 強震モニタ・長周期地震動モニタのメンテナンスモードを開始する。`duration`（例: `2h`・`90m`・`1d`・`1h30m`・`2時間`）を省略すると手動で解除するまで続く（実行者本人にのみ表示） |
| `/qtl_maintenance end` | スラッシュ | 管理者のみ | メンテナンスモードを手動で解除し、リクエストを再開する（実行者本人にのみ表示） |
| `/qtl_maintenance status` | スラッシュ | 管理者のみ | メンテナンスモードの状態（終了予定・残り時間・開始した利用者）を表示（実行者本人にのみ表示） |

履歴は `qtlbot.log*` から復元する（Web ダッシュボードの `/status/quake_history`・`/status/eew_history` と同じデータ）。

表示内容: システムリソース／EEW 状態／各 API の受信状況／タスク稼働状態／通知先チャンネルマッピング／フィルター設定。

### 起動オプション
| オプション | 内容 |
|:---|:---|
| `--starter` | 対話式セットアップウィザード（`.env` を生成） |
| `--merge_env [--yes]` | `.env` へ不足項目を追加 |
| `--test_yomiage` | 読み上げテンプレートのテスト再生。Discord に接続せず、引数なしで全項目の展開例を一覧、`<項目名>` でその項目を実際に音声再生、`all` で全項目、`--blank <タグ>` でタグを空にした場合、`--no-play` で文だけ表示 |
| `--doctor` | 起動前の自己診断（Python・依存パッケージ・`.env` の必須項目・`.env.yomiage` の書式ミスと展開例・音声/GIS/ダッシュボードの前提条件・二重起動）。読み取り専用で外部通信なし。NG があれば終了コード 1 |
| `--check_env` | `.env.example` とコードの整合性チェック |
| `--audit_deps` | `requirements.lock` の版ずれ確認と既知の脆弱性の照合（要 `pip install pip-audit`） |
| `--refresh_gis_data` | GIS データの強制再取得 |
| `--backfill_quake_history` | 過去の地震情報を P2P API から `qtlbot.log` へ補完 |
| `--test_*` | CLI テスト（[開発者向け情報](development.md) の「CLIテスト」） |

## 監視（ウォッチドッグ・通知遅延）

「プロセスは生きているのに何も通知できない」「接続は維持されているのに P2P から何も届かない」といった、ログにも通知にも現れにくい障害に自分で気付くための仕組みと、通知がどれだけ遅れているかを実機の数字で見るための仕組み。

### ウォッチドッグ（`core/watchdog.py`）

`WATCHDOG_ENABLE=true`（既定）のとき、Bot 起動時に監視ループを1本動かす。依存の追加はない。

| 機能 | 内容 |
|:---|:---|
| systemd 連携 | systemd 配下で `WatchdogSec=` を設定している場合だけ動く。起動時に `READY=1`、イベントループが応答している間は定期的に `WATCHDOG=1`（周期は最大10秒、`WatchdogSec` が短いときはその半分以下）、終了時に `STOPPING=1` を送る。イベントループが固まると `WATCHDOG=1` が止まり、`WatchdogSec` の経過後に systemd が再起動する。P2P ハブの監督タスクが停止したままのときも、生存通知を止めて再起動に任せる。`systemctl status` の `Status:` 欄に P2P の接続状態と最終受信からの秒数を表示する |
| P2P の沈黙検知 | 接続中なのに `WATCHDOG_SILENCE_SEC`（既定900秒）のあいだ P2P から何も届かなければ、ERROR ログで管理者チャンネルへ通知する（継続中は1回だけ。再開すると INFO で知らせる）。未接続はハブ自身のフォールバック・通知の担当なので対象外 |
| ループ遅延の警告 | 監視ループの周期が `WATCHDOG_LOOP_LAG_WARN_SEC`（既定5秒）以上遅れたら警告ログ（同期処理でループが塞がれているサイン。1分に1回まで） |

systemd のユニットファイルの設定例:

```ini
[Service]
Type=notify
NotifyAccess=main
WatchdogSec=60
Restart=always
RestartSec=5
ExecStartPre=/usr/bin/python3 bot.py --doctor
ExecStart=/usr/bin/python3 bot.py
```

- `Type=notify` なら、`READY=1` を受け取るまで起動完了とみなさない。`Type=simple` のままでも、`WatchdogSec=` と `NotifyAccess=main` があればウォッチドッグは動く（`READY=1` は無視される）。
- `WatchdogSec` は、起動処理や重い同期処理でループが止まりうる時間より長くする（60秒以上を推奨）。systemd 配下でない場合、systemd 連携は何もせず、沈黙検知とループ遅延の警告だけ動く。
- 沈黙検知が誤検知になる環境では、`/metrics` の `qtl_p2p_hub_ignored_messages_total`（対象外として破棄した受信数）の増え方を見て、`WATCHDOG_SILENCE_SEC` を大きくするか 0 にして無効化する。

### 通知遅延の計測と `/metrics`

EEW・地震情報・津波の通知で、段階ごとの所要時間をメモリ上のリングバッファ（種類×段階ごとに直近200件）に記録する。Bot の再起動でリセットされ、外部 DB や追加の依存は使わない。テスト通知（`--test_*`・`/qtl_test` 等）は記録しない。

| 段階（`stage`） | 意味 |
|:---|:---|
| `source_delay` | 発表時刻から、Bot が処理を始めるまで。Bot の外側の遅れ・受信の遅れを含む**参考値**（時計のずれで負になる値や1時間超は記録しない。P2P の EEW は `issue.time` の意味が仕様で未確認） |
| `prepare` | 処理の開始から、Discord 送信の開始まで（主に地図の描画にかかる時間） |
| `audio_queued` | 処理の開始から、読み上げをキューへ積み終えるまで（EEW・地震情報） |
| `send` | Discord への送信そのもの（再送の待ちを含む）にかかった時間。送信に失敗したものは含めない |

`kind` は `eew`・`quake`・`tsunami`。`GET /status` の `latency` で直近200件の p50／p95／max／last を、`GET /metrics` で Prometheus の summary 形式（分位点は直近200件、`_sum`・`_count` は起動からの累計）を確認できる。このほか `/metrics` には、P2P ハブの状態（`qtl_p2p_hub_task_alive`・`qtl_p2p_hub_connected`・`qtl_p2p_hub_silence_seconds`・`qtl_p2p_hub_messages_total{type}` など）、`qtl_event_loop_lag_seconds`、`qtl_process_resident_memory_bytes`、`qtl_uptime_seconds` がある。

```bash
# 動作確認（WEB_DASHBOARD_TOKEN を設定している場合）
curl -H "Authorization: Bearer <トークン>" http://localhost:<WEB_DASHBOARD_PORT>/metrics
```

```yaml
# Prometheus の scrape 設定例
scrape_configs:
  - job_name: qtl_bot
    metrics_path: /metrics
    authorization:
      credentials: <WEB_DASHBOARD_TOKEN>
    static_configs:
      - targets: ["<ホスト>:<WEB_DASHBOARD_PORT>"]
```

`prepare` が大きければ地図の描画が通知を遅らせている（GIS_MAP の設定や描画の同時実行数を見直す）、`send` が大きければ Discord 側・回線側の遅れ、`source_delay` が大きければ取得元の遅れ、というように、遅れの原因を切り分けられる。

## 揺れ検知の誤検知の調べ方

揺れ検知（強震モニタ画像の解析）が誤検知したと思うときは、ログに残る次の 2 種類の行を見る。震度の値そのものは出さず、上昇幅（基準値との差）と点数だけを記録する。

```bash
grep -h "揺れ検知イベント" qtlbot.log | tail -20
```

| ログ | 意味 |
|:--|:--|
| `揺れ検知イベントを生成しました id=… 起点=… 上昇幅=… 近隣の上昇=a/b（観測点:上昇幅, …） フェーズ=…` | どの観測点が起点で、K 近傍 b 点のうち何点が同時に上昇していたか。誤検知では、上昇幅が小さい、近隣の上昇が最小限（`KYOSHIN_NEIGHBOR_TRIGGER_COUNT` ぎりぎり）、近隣が画像上で近接している、といった特徴が出やすい |
| `揺れ検知イベントを終了しました id=… 継続=…秒 観測点=…点 フェーズ=…` | イベントの継続時間と、参加した観測点数。短時間で観測点が少ないものは、ノイズの疑いが強い |

起点の観測点コードは、`kyoshin_stations_cache.json` で位置と名称を引ける。誤検知の疑いがあるときは、同じ時刻の `KyoshinEewViewer` の検知有無とあわせて記録しておく。
