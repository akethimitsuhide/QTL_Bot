# 開発者向け情報

静的解析（bandit）、CLI テスト、単体テスト（pytest）、仕様メモ、ディレクトリ構成・Cog 責務一覧です。

[← README に戻る](../README.md)

---

### コードの静的セキュリティ解析（bandit）
自作コード（`bot.py`・`cogs/`・`core/`）の危険な書き方を [bandit](https://bandit.readthedocs.io/) で点検できる（開発用。本番機には不要）。

```bash
pip install bandit
bandit -r . --ini .bandit       # 指摘が 0 件なら "No issues identified."
```

- `.bandit` で `tests/` を対象外にしている（pytest の `assert`（B101）などは正しい書き方のため）。`--ini .bandit` を付けずに実行すると `tests/` も検査され、大量の B101 が出る。
- 誤検知で、理由を説明できるものだけ、該当行に `# nosec Bxxx - 理由` を付けて除外している（`core/delivery_stats.py`・`core/notification_log.py` の記録失敗の握りつぶし、`core/dependency_audit.py` の固定引数での `subprocess`、`core/log_mask.py` の変数名の正規表現、`cogs/system.py` の `0.0.0.0` 判定）。新しく付けるときも理由を必ず書く。
- 外部から取得した XML（気象庁防災情報XML）は `core/quake_failover.py` の `parse_xml_safe()` 経由でのみパースする。DTD／ENTITY 宣言（Billion laughs 等の資源枯渇攻撃）と UTF-16/32 の XML は破棄し、サイズは `XML_MAX_BYTES`（2MB）で制限する。追加依存（`defusedxml`）は使わない。

## CLIテスト

実際の Bot プロセス上で、サンプル JSON を使って特定の Cog の通知ロジック（Embed 生成・読み上げ・効果音）だけを動かし、実チャンネルで確認できる。

```bash
python3 bot.py --test_<対象> <JSONファイルパス>
```

Bot は通常通り起動し、全 Cog の `on_ready` 完了後にテストを1回実行して終了する。通知には「【テスト】」の接頭辞と「※これはテスト通知です。」のフッターが付く（`is_test` 未対応の関数は JSON のタイトル系フィールドへ接頭辞を動的に付与する）。Web Dashboard は起動しないため、本番プロセスとのポート競合は起きない。

### 対象の自動判定（`--test_auto`）
どの `--test_<対象>` を使うか分からない JSON は、構造から判定して実行できる。

```bash
python3 bot.py --test_auto path/to/downloaded.json
```

候補が1件なら自動実行、0件なら「判定不能」と表示して何もせず、2件以上なら候補を表示して実行しない。

### 一括実行（`--test_all`）
```bash
python3 bot.py --test_all tests/fixtures/
```
`<fixtures_dir>/<対象>_sample.json` を探して存在するものだけ順に実行する（無い対象は SKIP、壊れた JSON もその対象だけスキップ）。最後に OK／NG／SKIP のサマリーを表示する。`ews` は JSON 不要で常に実行される。

### 入力 JSON の扱い
- **配列形式**: P2P の `/v2/history` や気象庁の `list.json` の応答は `[ {...} ]` の配列。そのまま保存した JSON は、先頭の1件を取り出して使う（2件以上なら注意を表示）。空配列・オブジェクト以外はエラー終了する。
- **取り違えの検知**: 対象が期待するフィールドが JSON に無い場合は警告を出す（実行は続ける）。
- **打ち間違いの防止**: `--test` で始まる未知の引数は、Bot を起動せず候補付きで終了する（終了コード2）。引数の前方一致（省略形）は使えないので、`--test_eew_p2p` などは正式名で指定する。
- **fixtures**: `*.json` は `.gitignore` の対象のため `tests/fixtures/` はリポジトリに含まれない。気象庁の実データ（`list.json` から辿れる詳細 JSON）や過去の通知の元データを自分で保存して使う。

### 対応している `--test_<対象>`
| 対象 | 呼び出し先 | 入力 JSON |
|:---|:---|:---|
| `eew` | `EewCog.notify_eew` | Wolfx 形式（変換済みのフラット形式） |
| `eew_p2p` | `EewCog.notify_eew`（`convert_p2p_eew_to_wolfx` で変換後） | P2P の生EEW（code=556） |
| `quake` | `QuakeInfoCog.notify_quake` | P2P 地震情報（code=551）／気象庁HP JSON の地震情報（震度速報・震源・各地の震度等）／Quake.One の `info.json`（同じフォルダに `smallScalePoints.json` があれば細分区域別の震度も読む）。後ろ2つは代替取得と同じ変換を通す |
| `tsunami` | `TsunamiCog.notify_tsunami` | P2P 津波情報（code=552） |
| `tsunami_forecast` | `TsunamiCog.notify_tsunami_forecast` | 気象庁 VTSE41（津波予報・警報） |
| `tsunami_observation_coastal` | `TsunamiCog.notify_tsunami_observation_coastal` | 気象庁 VTSE51（津波観測） |
| `tsunami_observation_offshore` | `TsunamiCog.notify_tsunami_observation_offshore` | 気象庁 VTSE52（沖合の津波観測） |
| `tsunami_observation_tide` | `TsunamiCog.notify_tsunami_observation_tide` | 各地の満潮時刻・津波到達予想時刻 |
| `tsunami_observation` | `TsunamiCog.notify_tsunami_observation` | 上記以外の観測系（汎用フォールバック） |
| `nankai_trough` | `OtherInfoCog.notify_nankai_trough` | 南海トラフ地震臨時情報の詳細 JSON |
| `hypocenter_update` | `OtherInfoCog.notify_hypocenter_update` | 震源要素更新のお知らせの詳細 JSON |
| `other_long_period` / `other_long_period_detail` | `OtherInfoCog.notify_long_period` | 長周期地震動の list の1エントリ／詳細 JSON |
| `other_quake_advisory` / `other_quake_advisory_detail` | `OtherInfoCog.notify_quake_advisory` | `quake/data/list.json` の1エントリ／詳細 JSON |
| `jishin_kanchi` | `JishinKanchiCog.notify_jishin_kanchi` | P2P 地震感知情報（code=9611） |
| `volcano` | `VolcanoCog._notify_volcano` | 火山情報の詳細 JSON |
| `volcano_eruption` / `volcano_warning` | `VolcanoCog._notify_eruption` / `_notify_warning` | `eruption.json`／`warning.json` の1エントリ |
| `usgs` | `UsgsCog.notify_usgs_quake` | USGS GeoJSON の feature |
| `ews` | `QuakeInfoCog._play_ews_signal` | 不要。`--test_ews [Warning\|MajorWarning]`（既定 MajorWarning） |

```bash
python3 bot.py --test_eew tests/fixtures/eew_sample.json
python3 bot.py --test_ews Warning
```

火山情報・噴火速報・噴火警報・USGS の通知関数は `is_test` を持たないため、テスト実行時の通知も通知履歴に記録される。

### 単体テスト（pytest）
Discord 接続や環境変数なしで動くテストが `tests/` にある（テストデータは `*.json` が `.gitignore` 対象のため、テストコード内の辞書で持つ）。

```bash
python3 -m pytest tests/ -q
```

引数なしの `python3 -m pytest` でも、`pytest.ini` の `testpaths` により `tests/` だけが対象になる（`core/test_runner.py` は CLI テスト用のモジュールで、pytest のテストではない）。

| 分野 | ファイル | 対象 |
|:---|:---|:---|
| EEW・通知の判定 | `test_eew_cancel.py`・`test_eew_cancel_map.py`・`test_eew_dual_source_dedupe.py`・`test_eew_forecast_label.py`・`test_eew_region_resolve.py`・`test_notify_enable.py`・`test_jishin_kanchi_level_filter.py`・`test_usgs_dedupe.py` | キャンセル報・Wolfx と P2P の二重通知／二重読み上げの防止・予想震度の見出し・地域名の解決・通知種類ごとの ON/OFF・地震感知情報のレベル絞り込み・USGS の重複防止 |
| 取得・P2P 障害時の代替取得 | `test_quake_failover.py`・`test_quake_test_input.py`・`test_fetch_retry.py`・`test_fetch_network_errors.py`・`test_ws_helpers.py`・`test_startup_guard.py`・`test_quake_summary.py` | 代替取得と取得した XML の安全確認（DTD/ENTITY・UTF-16/32 の拒否）・取得失敗時の再試行と上限・想定内のネットワークエラーの扱い・WebSocket 再接続ループ・起動時の既存情報の扱い・地震サマリーの集計 |
| 津波 | `test_tsunami_speech.py`・`test_tsunami_alert_wiring.py`・`test_tsunami_yomiage.py`・`test_tsunami_validity.py` | 読み上げ文・二重読み上げ防止（P2P・気象庁の両経路から届いても二重にならないこと）・テンプレート・津波予報の有効期限（表示・続報での数え直し・注意報/警報/解除での取り消し・期限切れ通知） |
| 読み上げ | `test_yomiage.py`・`test_eew_yomiage_integration.py`・`test_quake_yomiage_integration.py`・`test_yomiage_other_cogs.py`・`test_yomiage_test.py`・`test_speech_queue_order.py`・`test_speech_replace_key.py`・`test_advisory_speech_priority.py`・`test_mp3_queue_priority.py`・`test_proc_util.py` | テンプレートの展開・検証・既定の文言が変わらないこと・`--test_yomiage`・読み上げキューの取り出し順・推定震度の更新読み上げの置き換え（古い待機分の読み飛ばし）・後発地震注意情報の読み上げ優先度・効果音（MP3）キューの優先度と更新音の積み増し抑制・音声の合成・再生プロセスのタイムアウトと kill、再生時間の推定、固まったプレイヤーで音声ワーカーが止まらないこと |
| GIS 地図・予報円 | `test_gis_finalize.py`・`test_gis_long_period_area.py`・`test_gis_overseas_switch.py`・`test_gis_station_star.py`・`test_gis_theme_icon.py`・`test_gis_thread_safety.py`・`test_gis_wave_overlay.py`・`test_travel_time.py`・`test_wave_table_model.py`・`test_eew_wave.py`・`test_eew_wave_integration.py`・`test_estimated_intensity.py` | 遠地地震向け地図への自動切り替え・テーマ／震度アイコン・描画倍率のスレッド分離・長周期の区域塗り・P波・S波の円（走時表・描かない条件・ズーム）・推計震度分布図 |
| 強震モニタ | `test_kyoshin_decode_failure.py`・`test_kyoshin_kevi.py`・`test_kyoshin_latest_lag.py`・`test_kyoshin_log_filter.py`・`test_kyoshin_maintenance.py`・`test_kyoshin_notify.py`・`test_kyoshin_notify_loop.py`・`test_kyoshin_phase.py`・`test_kyoshin_score.py`・`test_maintenance.py` | 受信・通知の集約・揺れの強さの段階・KyoshinEewViewer 方式の検知（上昇幅・近隣の必要数・期限・統合・異常値除外）・距離重み付けスコアによる空間検証（合成データ）・画像のデコード失敗・最新から N 秒前の画像の取得・通知ループのエラー処理・ログ抑制・メンテナンスモード（状態管理と `/qtl_maintenance`） |
| Web ダッシュボード | `test_dashboard_auth.py`・`test_dashboard_gis_payload.py`・`test_dashboard_logs.py`・`test_dashboard_security.py`・`test_web_static.py`・`test_estimated_web.py` | トークン認証・静的配信（許可リスト・`.env` を狙うパス探索の拒否）・秘密が返らないこと・セキュリティヘッダー・ログ閲覧 API・推計震度分布図 API・地図データ |
| Discord コマンド・設定 | `test_command_access.py`・`test_qtl_logs_command.py`・`test_status_history_view.py`・`test_runtime_settings.py`・`test_env_writer.py`・`test_channels.py` | `/qtl_status`・`/qtl_logs` の権限と表示・`/qtl_config`（再起動不要の設定変更）・`.env` の安全な書き換え・通知チャンネルの複数指定 |
| 購読通知 | `test_subscriptions.py`・`test_subscribe_cog.py` | 都道府県・震度の判定（地震情報・EEW）・保存（0600・破損時の退避・人数上限）・重複防止・ephemeral 応答と他人の設定を見せないこと・DM／メンション配信・ログに ID を出さないこと |
| 送信・Webhook・ログ・監視 | `test_discord_send.py`・`test_webhook_notify.py`・`test_webhook_event_urls.py`・`test_log_archive.py`・`test_log_mask.py`・`test_error_notify_handler.py`・`test_error_notify_queue.py`・`test_gateway_history.py`・`test_apm_expected_errors.py`・`test_deferred_send.py`・`test_notify_audio_independent_of_send.py`・`test_p2p_hub_supervisor.py`・`test_system_p2p_hub_status.py`・`test_metrics.py`・`test_watchdog.py` | 送信の再送（nonce 固定・指数バックオフ）・Webhook 通知・ログの圧縮保存と伏せ字・ERROR ログの管理者通知・回線断時の保留とまとめ送信・ゲートウェイ切断履歴・APM の想定内エラー・背景送信（送信が失敗・遅延しても EEW・地震情報・津波の音声が鳴ること、例外の流れが従来どおりであること）・P2P ハブの監督と稼働表示・遅延統計と /metrics の形式、sd_notify・沈黙検知・ループ遅延の警告、通知処理が各段階の遅延を記録すること |
| CLI・環境・依存 | `test_env_merge.py`・`test_env_bool.py`・`test_doctor.py`・`test_dependency_audit.py`・`test_test_runner_input.py` | `--merge_env`・真偽値の綴りミス警告・`--doctor`・`--audit_deps`・CLI テストの入力 JSON |

## 仕様メモ

### 火山情報
| 種別 | URL |
|:---|:---|
| 火山情報リスト | `https://www.jma.go.jp/bosai/volcano/data/info.json` |
| 火山情報詳細 | `https://www.jma.go.jp/bosai/volcano/data/info/{eventId}.json` |
| 噴火速報リスト | `https://www.jma.go.jp/bosai/volcano/data/eruption.json` |
| 噴火警報リスト | `https://www.jma.go.jp/bosai/volcano/data/warning.json` |

- **差分検知**: `info.json` の各エントリの `eventId` が新規、または `reportDatetime` が更新されたものを通知する。噴火速報・噴火警報はリストの末尾（最新）の `eventId` の変化で判定する。
- **噴火警戒レベルの色**: L1（活火山であることに留意）紫、L2（火口周辺規制）赤、L3（入山規制）橙、L4（居住地域避難準備）黄、L5（居住地域への避難）青。

### 津波情報の色
Embed の色と GIS 地図の沿岸線色は `TSUNAMI_COLOR_*` で設定できる（既定: 大津波警報 `0xD344FC`、津波警報 `0xF93022`、津波注意報 `0xEEDB2D`、津波予報 `0x80FFFF`、不明 `0x56BCFC`、解除は緑）。

## コード構成

### ディレクトリ構成
```
QTL_Bot/
├── bot.py                    エントリーポイント（Cog 登録・起動）
├── requirements.txt
├── pytest.ini                pytest の設定（テスト対象を tests/ に限定）
├── .bandit                   bandit（静的セキュリティ解析）の設定（tests/ を除外）
├── .env.example / .env.kyoshin.example / .env.yomiage.example
├── region_map.json           EEWの警報地域名 → 表示用地域名
├── prefecture_map.json       区域名 → 都道府県名（震度速報の読み上げ等）
├── pref_region_map.json      府県予報区名 → 地方予報区名（EEWの集約表示）
├── epsp_area.csv             P2P地震情報の地域コード → 地域名
├── hokkaido_bosaitaiou_area.png / nankai_bosaitaiou_area.png   後発地震・南海トラフ情報の区域図
├── web/                      ダッシュボードの画面（HTML・CSS・JS。web/vendor/ に Chart.js・Leaflet を同梱）
├── cogs/
│   ├── apm.py                ApmCog: Mackerel APM 連携
│   ├── audio_shared.py       AudioCog: 音声読み上げ・MP3再生の実体（EewCog/QuakeInfoCog が共有）
│   ├── eew.py                EewCog: 緊急地震速報（Wolfx/P2P）
│   ├── quake.py              QuakeInfoCog: 地震情報・P2P障害時のフォールバック
│   ├── tsunami.py            TsunamiCog: 津波情報・観測・予報、EWS 信号音
│   ├── quake_summary.py      QuakeSummaryCog: 日次・週次の地震サマリー投稿（既定無効）
│   ├── jishin_kanchi.py      JishinKanchiCog: P2P地震感知情報
│   ├── subscribe.py          SubscribeCog: 購読通知（/qtl_notify）の設定コマンドと、地震情報・EEW の DM／メンション配信
│   ├── volcano.py            VolcanoCog: 火山情報・噴火速報・噴火警報
│   ├── usgs.py               UsgsCog: USGS 海外地震情報
│   ├── other.py              OtherInfoCog: 長周期地震動・気象庁その他情報
│   ├── system.py             SystemCog: !status・Web Dashboard・エラー監視・リソース監視・ダイジェスト
│   └── kyoshin_monitor.py    KyoshinMonitorCog: 強震モニタ・振動レベルの受信・通知・画像解析検知
├── core/
│   ├── config.py             環境変数の読み込み・定数
│   ├── constants.py          震度色・各種ラベル
│   ├── env_loader.py         .env と .env.kyoshin・.env.yomiage の読み込み
│   ├── env_starter.py        --starter（対話式セットアップ）
│   ├── env_merge.py          --merge_env
│   ├── env_audit.py          --check_env
│   ├── doctor.py             --doctor（起動前の自己診断）
│   ├── test_runner.py        --test_*（CLI テスト）
│   ├── logging_setup.py      ログ設定（起動時・ローテーション時の圧縮保存・重複抑制）
│   ├── log_archive.py        ログの圧縮（.gz）・保持（日数/世代数）・圧縮済みの読み出し
│   ├── log_mask.py           ログ表示時の秘密情報の伏せ字
│   ├── log_view.py           ログの一覧・末尾N件・絞り込み（/logs と /qtl_logs が共用）
│   ├── command_access.py        !status / /qtl_status の実行権限判定
│   ├── subscriptions.py         購読設定の保存・震度/地域の判定・重複防止（Discord 非依存・純関数中心）
│   ├── dashboard_auth.py        Web ダッシュボードのトークン認証（Bearer・ログイン・クッキー）
│   ├── discord_send.py          Discord 送信の再送ヘルパー（一時的な失敗のみ再送）・DeferredSend（送信を背景で先に開始し、読み上げ・効果音を待たせない）
│   ├── webhook_notify.py        Webhook 通知（Discord / Slack・複数宛先・種別別の宛先）
│   ├── channels.py           通知チャンネルの複数指定（カンマ区切り）・複数チャンネルへの同時送信
│   ├── web_static.py         ダッシュボードの静的ファイル配信（許可リスト方式）・セキュリティヘッダー
│   ├── estimated_web.py      ダッシュボードの推計震度分布図 API（/status/estimated_list・/status/estimated_map）
│   ├── yomiage_test.py       --test_yomiage（読み上げテンプレートのテスト再生）
│   ├── runtime_settings.py      再起動不要で変更できる設定の定義・現在値・変更処理（/qtl_config）
│   ├── env_writer.py            .env の指定キーだけを安全に書き換える
│   ├── dependency_audit.py      --audit_deps（版ずれ確認・脆弱性照合）
│   ├── status_history_view.py   /qtl_status 履歴オプションの表示整形
│   ├── error_notify_handler.py  ERROR ログ → 管理者チャンネル通知のログハンドラー
│   ├── error_notify_queue.py    回線断で送れなかったエラー通知の保留キュー・接続系例外の判定
│   ├── gateway_history.py       Discord ゲートウェイの切断・復旧の履歴（ダッシュボード表示用）
│   ├── qtlbot_log_files.py   qtlbot.log と圧縮済み・圧縮待ちの列挙
│   ├── pid_guard.py          二重起動の防止
│   ├── cog_utils.py          Cog 共通のユーティリティ
│   ├── helpers.py            共通ヘルパー（時刻整形・震度変換など）
│   ├── audio.py              AudioMixin／AudioClientMixin（読み上げ・MP3・EWS のキュー）
│   ├── tts_engines.py        TTS エンジン（AquesTalkPi／ScratchTTS）
│   ├── metrics.py            通知の各段階の所要時間の統計（直近200件）と、/metrics（Prometheus テキスト形式）の組み立て
│   ├── watchdog.py           systemd ウォッチドッグ連携（sd_notify）・P2P の沈黙検知・イベントループ遅延の警告
│   ├── proc_util.py          外部プロセス（AquesTalkPi・ffmpeg・再生プレイヤー）の待機をタイムアウト付きで行い、時間切れ・キャンセル時に kill して回収
│   ├── ews_signal.py         EWS の AFSK 信号音の合成
│   ├── ws_helpers.py         WebSocket 自動再接続の共通ループ（切断時は接続時間をログに出す。接続できなかった場合のみ「再接続失敗 #N」）
│   ├── p2p_ws_hub.py         P2P WebSocket の一元接続・code 別配信（監督付きで起動。想定外の例外で止まっても再開する）
│   ├── quake_failover.py     P2P 障害時の代替取得（気象庁JSON/XML・Quake.One）と重複防止
│   ├── startup_guard.py      起動時の「既存情報」判定の補助
│   ├── eew_convert.py        P2P EEW → Wolfx 形式の変換、予想震度の整形（純関数）
│   ├── travel_time.py        走時表（JMA2001A / JMA2020系共通形式）の読み込みと「経過秒数 → P波・S波の到達距離」の逆引き（純関数）
│   ├── wave_table_model.py   予報円に使う走時表モデル（jma2001a / jma2020a・b・c）の選択と、モデルごとのキャッシュ
│   ├── eew_wave.py           P波・S波の円の材料（経過秒数・描かない条件・円周の頂点）（純関数）
│   ├── tsunami_speech.py     津波の読み上げ文・状態変化の分類・二重読み上げ防止（純関数）
│   ├── tsunami_validity.py   津波予報の有効期限（ValidDateTime）の解釈・表示・期限の管理（純関数・単純なクラス）
│   ├── yomiage.py            読み上げテンプレート（.env.yomiage）の展開・検証（純関数。全分野のテンプレートの既定値を持つ）
│   ├── jishin_kanchi_convert.py  地震感知情報の信頼度変換（純関数）
│   ├── epsp_area.py          地域コード → 地域名
│   ├── gis_data.py           GIS データの取得・キャッシュ・簡略化国境の生成
│   ├── gis_render.py         GIS 地図の描画（Pillow）
│   ├── estimated_intensity.py  推計震度分布図（気象庁HP）の一覧解析・メッシュ範囲・取得
│   ├── gis_discord.py        複数の地図画像を Embed にする kwargs 組み立て
│   ├── notification_log.py   通知履歴（メモリ＋qtlbot.log）
│   ├── quake_summary.py      日次・週次の地震サマリーの集計・スケジュール計算・Embed 組み立て
│   ├── quake_history_log.py / eew_history_log.py   地震情報・EEW 履歴の記録と読み出し
│   ├── quake_history_backfill.py   --backfill_quake_history
│   ├── delivery_stats.py     通知送信の成功率の統計
│   ├── kyoshin_shared.py     震度色分け・画像取得・振動レベル取得の共通処理
│   ├── kyoshin_stations.py   実観測点データの取得・K近傍・色→震度変換
│   ├── kyoshin_image_analyzer.py   画像→震度変換（EEW 時の最大震度推定）
│   ├── kyoshin_detector.py   揺れ検知イベントの状態機械（EventManager）
│   ├── kyoshin_image_monitor.py    イベントと連動した画像監視ループ
│   └── maintenance.py        強震モニタ・長周期地震動モニタのメンテナンスモード（期間の解釈・状態の保存・期限での自動解除）
└── tests/                    pytest（上記「単体テスト」）
```

### Cog 責務一覧
| Cog | ファイル | 主な責務 |
|:---|:---|:---|
| `ApmCog` | `cogs/apm.py` | OpenTelemetry 計装・Mackerel OTLP 送信（既定無効） |
| `AudioCog` | `cogs/audio_shared.py` | 読み上げ・MP3 再生の実体 |
| `EewCog` | `cogs/eew.py` | Wolfx WebSocket・P2P EEW の受信・通知、EEW 発表中の状態管理（`monitored_event_id`） |
| `QuakeInfoCog` | `cogs/quake.py` | P2P 地震情報の受信・通知、障害時の代替取得 |
| `QuakeSummaryCog` | `cogs/quake_summary.py` | 日次・週次の地震サマリーの投稿（既定無効。集計は `core/quake_summary.py`） |
| `JishinKanchiCog` | `cogs/jishin_kanchi.py` | P2P 地震感知情報（既定無効） |
| `TsunamiCog` | `cogs/tsunami.py` | P2P 津波情報の受信、気象庁津波 JSON のポーリング、EWS 信号音 |
| `VolcanoCog` | `cogs/volcano.py` | 火山情報・噴火速報・噴火警報のポーリング |
| `UsgsCog` | `cogs/usgs.py` | USGS のポーリング・海外地震の通知 |
| `OtherInfoCog` | `cogs/other.py` | 長周期地震動・後発地震注意情報・南海トラフ・震源要素更新 |
| `SubscribeCog` | `cogs/subscribe.py` | 購読通知（`/qtl_notify`）のコマンドと、地震情報・EEW の DM／メンション配信（既定有効。判定・保存は `core/subscriptions.py`） |
| `SystemCog` | `cogs/system.py` | Web Dashboard・`!status`・エラー通知・リソース監視・ダイジェスト |
| `KyoshinMonitorCog` | `cogs/kyoshin_monitor.py` | 強震モニタ・LMoni・振動レベルの受信と通知、画像解析検知 |

### 主要な処理
| 関数・クラス | 説明 |
|:---|:---|
| `EewCog.connect_eew_ws()` / `handle_p2p_eew()` | Wolfx WebSocket の受信／P2P EEW の受信（ハブから配信） |
| `QuakeInfoCog.handle_p2p_quake()` / `TsunamiCog.handle_p2p_tsunami()` | P2P の地震情報・津波情報の受信 |
| `TsunamiCog.fetch_tsunami_observation()` | 気象庁津波 JSON のポーリング（60秒） |
| `OtherInfoCog.fetch_long_period()` / `fetch_quake_advisory()` | 長周期地震動・気象庁その他情報のポーリング |
| `OtherInfoCog.fetch_estimated_intensity()` | 推計震度分布図のポーリング・通知 |
| `UsgsCog.fetch_usgs_quake()` | USGS のポーリング |
| `VolcanoCog.fetch_volcano_info()` / `fetch_eruption_info()` / `fetch_warning_info()` | 火山情報・噴火速報・噴火警報のポーリング |
| `EewCog._eew_monitor_timeout()` | EEW 第一報から最長300秒で `monitored_event_id` を解除 |
| `SubscribeCog.schedule_quake()` / `schedule_eew()` | 地震情報・EEW の通知本体から別タスクで呼ばれ、購読者へ DM／メンションを配信（`SubscribeCog` が無効・未登録なら何もしない） |
| `match_quake()` / `match_eew()` / `SubscriberGate` | 購読条件（都道府県・最小震度）への適合判定／震度が上がったときだけ再通知する重複防止（`core/subscriptions.py`） |
| `notify_*()` | 各通知（Embed 生成・読み上げ・効果音） |
| `P2PWebSocketHub` | P2P WebSocket の一元管理と code 別配信 |
| `QuakeFailoverController` | P2P 障害時の代替取得 |
| `convert_p2p_eew_to_wolfx()` | P2P EEW → Wolfx 形式の変換（`core/eew_convert.py`） |
| `record_notification()` | 通知履歴への記録（各 Cog の `notify_*` から呼ぶ） |
| `reported_since_start()` | 発表時刻が Bot 起動後かの判定（`core/startup_guard.py`） |
| `EventManager.ingest()` / `tick()` | 強震モニタの上昇トリガー判定／K近傍の確認・イベントの生成・終了 |
