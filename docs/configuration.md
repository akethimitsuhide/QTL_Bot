# 環境変数リファレンス

`.env`・`.env.kyoshin`・`.env.yomiage` で設定できる項目の一覧です。最低限必要なのは `BOT_TOKEN` と `CHANNEL_ID` だけで、他は未設定でも既定値で動作します。

[← README に戻る](../README.md)

---


### 設定ファイル
| ファイル | 役割 | 要否 |
|:---|:---|:---|
| `.env`（`.env.example` をコピー） | トークン・チャンネルID・通知フィルター等の本体設定 | 必須 |
| `.env.kyoshin`（`.env.kyoshin.example` をコピー） | 強震モニタの誤検知対策の調整値（上級者向け） | 任意（無くても既定値で動作） |
| `.env.yomiage`（`.env.yomiage.example` をコピー） | 読み上げ文のテンプレート（EEW・地震情報・津波・長周期地震動・その他・USGS・火山） | 任意（無くても従来の文言で動作） |

`.env` の読み込み後、`.env.kyoshin`・`.env.yomiage` があれば追加で読み込む（`core/env_loader.py`。同じ変数は `.env` が優先）。以下の「既定値」は `core/config.py` の値。

### Discord 設定
**複数のチャンネルへ同時に通知できる**: `CHANNEL_ID` を含む下記すべての `*_CHANNEL_ID` は、カンマ（`,`）区切りで複数指定できる（例: `EEW_CHANNEL_ID=111111111111111111,222222222222222222`。別サーバーでも可。区切りは `,` `;` 空白のどれでも可、重複は1つにまとめる）。全チャンネルへ並行して送り、一部で権限不足などが起きても他へは届く。見つからないID・数字以外の値は警告ログを出して無視する。1つだけ書いた場合は従来と同じ動作。`/qtl_config` の設定チェックにも全IDが表示される。実装は `core/channels.py`。

| 変数名 | 必須 | 既定値 | 説明 |
| :--- | :---: | :--- | :--- |
| `BOT_TOKEN` | 必須 | — | Discord Bot のトークン |
| `CHANNEL_ID` | 必須 | — | デフォルト通知チャンネル ID |
| `EEW_CHANNEL_ID` |  | CHANNEL_ID | EEW 専用チャンネル |
| `P2P_EEW_CHANNEL_ID` |  | EEW_CHANNEL_ID | P2P EEW（警報）専用チャンネル |
| `QUAKE_CHANNEL_ID` |  | CHANNEL_ID | 地震情報専用チャンネル |
| `TSUNAMI_CHANNEL_ID` |  | CHANNEL_ID | 津波警報専用チャンネル |
| `VOLCANO_CHANNEL_ID` |  | CHANNEL_ID | 火山情報専用チャンネル |
| `USGS_CHANNEL_ID` |  | QUAKE_CHANNEL_ID | USGS 通知専用チャンネル |
| `JISHIN_KANCHI_CHANNEL_ID` |  | QUAKE_CHANNEL_ID | 地震感知情報専用チャンネル |
| `OTHER_CHANNEL_ID` |  | CHANNEL_ID | その他情報（長周期地震動等） |
| `KYOSHIN_CHANNEL_ID` |  | OTHER_CHANNEL_ID | 強震モニタ専用チャンネル |
| `ADMIN_CHANNEL_ID` |  | 0（無効） | エラー通知用管理者チャンネル |

実際にどのチャンネルへ何が送られるかは、`!status`／`/qtl_status` の「通知先チャンネルマッピング」欄で確認できる。

### 通知フィルター設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `QUAKE_MIN_SCALE` | 0 | 地震通知の震度下限（0=全て / 10=震度1以上 / 30=震度3以上 / 45=震度4以上 / 50=震度5弱以上） |
| `QUAKE_MIN_MAG` | 0.0 | 地震通知のマグニチュード下限 |
| `QUAKE_MIN_DEPTH` | 0 | 地震通知の深さ下限（km） |
| `QUAKE_MAX_DEPTH` | 9999 | 地震通知の深さ上限（km） |
| `EEW_MIN_INTENSITY` | 0 | **現在未使用**（設定しても効果なし。EEWは常にすべて通知される） |
| `QUAKE_INTENSITY_COLLAPSE_THRESHOLD` | 10 | 各地の震度に関する情報で、最大震度より1階級小さい震度の観測点数がこの件数以上の場合、都道府県ごとに1地点だけを表示して「（以下略）」を付ける |
| `EEW_REGION_COLLAPSE_THRESHOLD` | 10 | EEWの警報対象府県予報区数がこの件数以上の場合、`pref_region_map.json` で地方予報区へ集約して通知・読み上げる |
| `QUAKE_ENABLE_DESTINATION` | true | 震源に関する情報（`Destination`）の通知 |
| `QUAKE_ENABLE_SCALE_AND_DEST` | true | 震度・震源に関する情報（`ScaleAndDestination`）の通知 |
| `QUAKE_ENABLE_SCALE_PROMPT` | true | 震度速報（`ScalePrompt`）の通知 |
| `QUAKE_ENABLE_DETAIL_SCALE` | true | 各地の震度に関する情報（`DetailScale`）の通知 |
| `QUAKE_ENABLE_FOREIGN` | true | 遠地地震に関する情報（`Foreign`）の通知 |
| `QUAKE_ENABLE_OTHER` | true | その他の情報（`Other`）の通知 |
| `EEW_ENABLE` | true | EEW（緊急地震速報）の通知・読み上げ・効果音の有効化 |
| `QUAKE_ENABLE` | true | 地震情報（全体）の通知の有効化。false なら下の `QUAKE_ENABLE_*` に関わらず通知しない |
| `VOLCANO_ENABLE` | true | 火山情報（火山情報・噴火速報・噴火警報）の通知の有効化 |
| `TSUNAMI_ENABLE` | true | 津波情報通知の有効化 |
| `ENABLE_ADVISORY` | true | 気象庁その他情報の有効化 |
| `ENABLE_LONG_PERIOD` | true | 長周期地震動通知の有効化 |
| `ENABLE_ESTIMATED_INTENSITY` | true | 推計震度分布図の通知の有効化（実行時に変更可） |
| `ESTIMATED_INTENSITY_POLL_SECONDS` | 60 | 推計震度分布図の一覧を確認する間隔（秒、最小30） |
| `ENABLE_TSUNAMI_OBS` | true | **現在未使用**（設定しても効果なし。津波観測情報は常に通知される） |

### USGS 地震情報設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `USGS_ENABLED` | true | USGS 地震通知機能の有効化 |
| `USGS_MAGNITUDE_MIN` | 5.0 | 通知対象のマグニチュード下限 |
| `USGS_FETCH_INTERVAL` | 600 | ポーリング間隔（秒） |
| `USGS_REGION_LAT_MIN` | 20 | 対象地域の緯度下限 |
| `USGS_REGION_LAT_MAX` | 50 | 対象地域の緯度上限 |
| `USGS_REGION_LON_MIN` | 120 | 対象地域の経度下限 |
| `USGS_REGION_LON_MAX` | 180 | 対象地域の経度上限 |
| `USGS_NOTIFICATION_COOLDOWN` | 300 | 通知済みIDを最低限保持する時間（秒）。フィードから消えたIDは、この時間の経過後に削除する |

### EEW・API 取得設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `WOLFX_HEARTBEAT_TIMEOUT` | 90 | Wolfx heartbeat タイムアウト（秒） |
| `FETCH_FAILURE_THRESHOLD` | 3 | USGS の取得が連続でこの回数失敗するとバックオフに入る |
| `FETCH_BACKOFF_SECONDS` | 60 | USGS の取得失敗時のバックオフ待機時間（秒）。バックオフ中は取得しない（既定のポーリング間隔600秒より短いため、既定では実質的な差は出ない） |
| `DISCORD_SEND_RETRY_ATTEMPTS` | 3 | Discord への通知送信が一時的に失敗したときの総試行回数（初回を含む。1〜5、1 で再送なし）。詳細は下記「Discord 送信の再送」 |
| `WEBHOOK_URLS` | （空） | 追加の通知先 Webhook URL（カンマ区切りで複数可。https の Discord / Slack のみ）。**秘密情報**。空なら無効。詳細は下記「Webhook 通知」 |
| `WEBHOOK_URLS_EEW` / `_QUAKE` / `_TSUNAMI` / `_VOLCANO` / `_USGS` / `_KANCHI` / `_OTHER` | （空） | 種別ごとの宛先（書いた URL にはその種別だけが届く）。**秘密情報**。`WEBHOOK_URLS` と併用可 |
| `WEBHOOK_EVENTS` | all | Webhook に送る種別。`all` または `eew,quake,tsunami,volcano,usgs,kanchi,other` のカンマ区切り |

### 震度色設定（Embed配色／GIS地図で共通）
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `SHINDO_COLOR_UNKNOWN` | `0x62626B` | 不明・震度0のEmbed色 |
| `SHINDO_COLOR_1` | `0x3098BD` | 震度1のEmbed色 |
| `SHINDO_COLOR_2` | `0x4CD0A7` | 震度2のEmbed色 |
| `SHINDO_COLOR_3` | `0xF6CB51` | 震度3のEmbed色 |
| `SHINDO_COLOR_4` | `0xFF9939` | 震度4のEmbed色 |
| `SHINDO_COLOR_5_LOWER` | `0xE52A18` | 震度5弱のEmbed色 |
| `SHINDO_COLOR_5_UPPER` | `0xC31B1B` | 震度5強のEmbed色 |
| `SHINDO_COLOR_6_LOWER` | `0xA30A6B` | 震度6弱のEmbed色 |
| `SHINDO_COLOR_6_UPPER` | `0x86046E` | 震度6強のEmbed色 |
| `SHINDO_COLOR_7` | `0x54068E` | 震度7のEmbed色 |

色は `0x3098BD`／`#3098BD`／`3098BD` のいずれの表記でも指定できる（不正な値は警告ログを出して既定値にフォールバックする）。

### 津波色設定（Embed配色／GIS地図で共通）
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `TSUNAMI_COLOR_MAJOR_WARNING` | `0xD344FC` | 大津波警報のEmbed色・GIS地図の沿岸線色 |
| `TSUNAMI_COLOR_WARNING` | `0xF93022` | 津波警報のEmbed色・GIS地図の沿岸線色 |
| `TSUNAMI_COLOR_WATCH` | `0xEEDB2D` | 津波注意報のEmbed色・GIS地図の沿岸線色 |
| `TSUNAMI_COLOR_FORECAST` | `0x80FFFF` | 津波予報のEmbed色・GIS地図の沿岸線色 |
| `TSUNAMI_COLOR_UNKNOWN` | `0x56BCFC` | 不明・その他のEmbed色・GIS地図の沿岸線色 |

### GIS地図描画設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `GIS_MAP_ENABLE` | false | GIS地図描画機能を有効化するか（試験導入のためデフォルト無効） |
| `GIS_MAP_DATA_DIR` | `<プロジェクトルート>/data/gis` | GeoJSON・観測点一覧のキャッシュ先ディレクトリ（`.gitignore`登録済み） |
| `GIS_MAP_WARNING_COLOR` | `0xFF0000` | EEW警報の発表地域の塗り色・輪郭色、およびPLUM法時の震源ドーナツマークの色 |
| `GIS_MAP_THEME` | `light` | 地図の配色テーマ。不正な値は`light` |
| `GIS_ICON_CORNER_RADIUS_RATIO` | `0.15` | 震度アイコン（観測点マーカー・震度速報の区域アイコン）の角の丸さ。一辺に対する角丸半径の比率（0=四角、0.5=円） |
| `GIS_ICON_BORDER_RATIO` | `0.1` | 震度アイコンの縁の太さ。一辺に対する比率（既定=アイコンの1/10）。縁はアイコンの**外側**に付く。0=縁なし |
| `GIS_ICON_BORDER_SATURATION` | `0.6` | 縁の色＝アイコン色の彩度に掛ける係数（0〜1。小さいほど灰色寄り。1=アイコンと同じ彩度） |
| `EEW_WAVE_CIRCLE_ENABLE` | false | EEWの地図にP波・S波の円を描くか（`GIS_MAP_ENABLE=true` が前提。走時表が必要） |
| `EEW_WAVE_CIRCLE_TIME_BASE` | `render` | 経過秒数の基準時刻。`render`＝地図を描く時刻／`announce`＝気象庁の発表時刻。不正な値は`render` |
| `EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC` | `180` | 地震発生からこの秒数を超えた情報には円を描かない（下限10。`announce` 基準でも、発生から現在までで判定する） |
| `EEW_WAVE_TABLE_MODEL` | `jma2001a` | 予報円の走時表モデル。`jma2001a`／`jma2020a`／`jma2020b`／`jma2020c`（不正な値は`jma2001a`。自動切り替えなし） |
| `EEW_WAVE_TABLE_FILE` | `<プロジェクトルート>/data/tjma/tjma2001h/tjma2001h.+00000` | JMA2001A走時表（標高0m）のファイル（`jma2001a` のときだけ使用） |
| `EEW_WAVE_TABLE_DIR` | `<プロジェクトルート>/data/tjma` | JMA2020系の走時表フォルダ（`tjma2020a` 等）の親フォルダ（`jma2020a/b/c` のときだけ使用） |
| `EEW_WAVE_P_COLOR` / `EEW_WAVE_S_COLOR` | `0x1E78FF` / `0xFF6A00` | P波・S波の円の色 |
| `GIS_ICON_TEXT_COLORS` | （空） | 震度ごとの文字色。`震度:RRGGBB`をカンマ区切り（震度は`0,1,2,3,4,5-,5+,6-,6+,7`）。例: `6-:FFFFFF,6+:FFFFFF,7:FFFFFF`。 |

### 地震情報履歴設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `QUAKE_HISTORY_DEFAULT_LIMIT` | 500 | `GET /status/quake_history` がデフォルトで返す最大件数（`?limit=`で上書き可） |
| `QUAKE_HISTORY_CACHE_TTL_SEC` | 30 | qtlbot.log*のスキャン結果をキャッシュする秒数 |
| `QUAKE_HISTORY_BACKFILL_MAX_ITEMS` | 1000 | `--backfill_quake_history` がP2P地震情報APIから取得する最大件数（APIの実質的な遡り可能範囲に合わせた安全上限） |
| `QUAKE_HISTORY_BACKFILL_PAGE_SIZE` | 100 | `--backfill_quake_history` の1回あたりのAPI取得件数 |
| `QUAKE_HISTORY_BACKFILL_REQUEST_DELAY_SEC` | 0.5 | `--backfill_quake_history` のページ取得ごとの待機秒数 |

### P2P地震情報 障害時フォールバック設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `P2P_FAILOVER_ENABLE` | true | P2P WebSocket の障害時に気象庁データから代替取得する機能の有効化 |
| `P2P_FAILOVER_THRESHOLD` | 5 | 連続で何回接続に失敗したらフォールバックに入るか（最小1） |
| `P2P_FAILOVER_DISCONNECT_SECONDS` | 0 | 接続できていない状態（再接続の待ち時間中を含む）がこの秒数続いたら、失敗回数に関わらずフォールバックに入る（最小0=切断した瞬間に開始） |
| `P2P_FAILOVER_RECOVERY_SECONDS` | 60 | WebSocket が何秒以上連続して接続できたら復旧とみなすか（最小5） |
| `P2P_FAILOVER_HOLD_SECONDS` | 600 | 切断・接続失敗のあと再接続できても、接続から何秒間は代替取得を続けるか（最小0。0=無効）。起動時に失敗なく接続できた場合は適用しない |
| `QUAKE_FAILOVER_POLL_SECONDS` | 10 | フォールバック中の取得間隔（秒、最小5） |
| `QUAKE_ONE_POLL_SECONDS` | 6 | Quake.One の `list.json` の取得間隔（秒）。既定6秒＝10回/分。6秒未満（10回/分を超える頻度）は指定できず6に切り上げる。詳細の取得は数えない |
| `P2P_FAILOVER_CATCHUP_MINUTES` | 30 | フォールバックが通知対象にする情報の新しさ（分、最小1）。発表がこれより古い情報は通知済みとみなして通知しない |
| `QUAKE_FAILOVER_SOURCES` | quake_one,jma_json | 取得元の優先順（カンマ区切り。`quake_one`＝Quake.One、`jma_json`＝気象庁HP JSON、`jma_xml`＝気象庁XML〔既定の対象外〕）。Quake.One は**非商用に限り利用可**（商用で運用する場合は `jma_json` だけにする。詳細は [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)） |

### P2P 地震感知情報設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `JISHIN_KANCHI_ENABLE` | false | 地震感知情報（code=9611）通知の有効化 |
| `JISHIN_KANCHI_MIN_LEVEL` | 1 | 通知する最小レベル（1〜4。**数値が大きいほど信頼度が高い**。1が最低・4が最高）。この値以上のレベルのみ通知する。信頼度の低い感知情報を抑制する用途はこちら（例: `3` でレベル3・4のみ通知） |
| `JISHIN_KANCHI_MAX_LEVEL` | 4 | 通知する最大レベル（1〜4）。この値以下のレベルのみ通知する。数値が大きいほど信頼度が高いため、低い値を指定すると高信頼度が抑制される。通常は既定の4のまま使う |
| `JISHIN_KANCHI_MIN_COUNT` | 1 | 通知する最小件数（`count`）。これ未満は通知しない |
| `JISHIN_KANCHI_SPEECH_ENABLE` | true | 音声読み上げの有効化 |
| `JISHIN_KANCHI_SOUND_ENABLE` | true | 効果音再生の有効化 |
| `JISHIN_KANCHI_SOUND_FILE` | vxse53.mp3 | 再生する効果音ファイル名（Bot実行ディレクトリ直下に配置） |
| `JISHIN_KANCHI_EVENT_STATE_TTL_SEC` | 3600 | イベント単位の状態管理（音声トリガー・画像添付・テキスト送信間引きの判定に共通利用）を、最終更新からこの秒数以上経過したら破棄する |
| `JISHIN_KANCHI_MIN_UPDATE_INTERVAL_SEC` | 10 | 同一イベントのテキスト通知（Embed送信）を実際に行う最短間隔（秒）。第一報は必ず送信するが、2回目以降の更新は前回の実際の送信からこの秒数未満しか経っていない場合は送信自体をスキップする（詳細は [機能の詳細仕様](features.md) の「P2P 地震感知情報」参照）。0以下を指定すると事実上無効化（毎回送信）される |

### 週間/月間ダイジェスト設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `DIGEST_ENABLED` | false | ダイジェスト機能の有効化 |
| `DIGEST_INTERVAL` | weekly | `weekly`（毎週） または `monthly`（毎月1日） |
| `DIGEST_WEEKDAY` | 0 | weekly時のみ使用。投稿曜日（0=月曜〜6=日曜） |
| `DIGEST_HOUR` | 9 | 投稿時刻（24時間制、0〜23） |
| `DIGEST_CHANNEL_ID` | CHANNEL_ID | ダイジェスト投稿先チャンネル |
| `QUAKE_SUMMARY_DAILY_ENABLE` | false | 日次の地震サマリー（前日1日分）を投稿する |
| `QUAKE_SUMMARY_WEEKLY_ENABLE` | false | 週次の地震サマリー（直前7日分）を投稿する |
| `QUAKE_SUMMARY_TIME` | 00:05 | 投稿時刻（`HH:MM`）。形式不正は 00:05。日次エラーサマリー（00:00）と重ならない既定 |
| `QUAKE_SUMMARY_WEEKLY_WEEKDAY` | 0 | 週次の投稿曜日（0=月曜〜6=日曜）。範囲外は月曜 |
| `QUAKE_SUMMARY_TOP_N` | 5 | 「主な地震」に載せる件数（1〜10） |
| `QUAKE_SUMMARY_SKIP_EMPTY` | true | 日次で、通知した国内の地震が0件の日は投稿しない（週次は0件でも投稿する） |
| `QUAKE_SUMMARY_CHANNEL_ID` | QUAKE_CHANNEL_ID → CHANNEL_ID | 地震サマリーの投稿先チャンネル |

### EWS（緊急警報放送）設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `EWS_ENABLE` | false | 津波警報・大津波警報の発表・更新時に AFSK 緊急警報信号音を再生するか（詳細は [機能の詳細仕様](features.md) の「EWS（緊急警報放送）信号音」参照） |
| `EWS_REGION` | 全国共通 | 告示別表第1号の地域符号キー（`core/ews_signal.py` の `REGION_CODES` 参照。未定義キーは「全国共通」にフォールバック） |
| `EWS_BLOCKS` | 6 | 信号送信ブロック数（1ブロック=58bit、約0.9秒） |
| `EWS_PRETONE_SEC` | 0.2 | 前置固定音（1024Hz）の長さ（秒） |
| `EWS_POSTTONE_SEC` | 0.2 | 後置固定音（1024Hz）の長さ（秒） |

### 強震モニタ設定（`.env`）
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `ENABLE_KYOSHIN` | true | 強震モニタ機能（受信・通知・画像解析検知）の有効化 |
| `KYOSHIN_STATIONS_SOURCE_URL` | ingen084氏のリポジトリURL | 実観測点データ（`intensity-points.json`）の取得元。通常変更不要 |
| `KYOSHIN_STATIONS_CACHE_PATH` | kyoshin_stations_cache.json | 観測点データのキャッシュファイルパス（`.gitignore`対象） |
| `KYOSHIN_MAINTENANCE_STATE_PATH` | kyoshin_maintenance_state.json | メンテナンスモード（`/qtl_maintenance`）の状態ファイル。Bot を再起動しても期限を含めて引き継ぐ（`.gitignore`対象の `*.json`）。通常変更不要 |
| `KYOSHIN_STATIONS_REFRESH_SEC` | 3600 | 観測点データの再取得間隔（秒）。起動時はキャッシュ優先、以後この間隔で追従する |
| `KYOSHIN_NEIGHBOR_K` | 6 | 近隣観測点として扱う件数（地理的K近傍）。`.env.kyoshin`の`KYOSHIN_NEIGHBOR_TRIGGER_COUNT`より大きい値にすること |
| `KYOSHIN_IMAGE_DELAY_SEC` | 6 | `latest.json` 取得失敗時のフォールバック探索で遡る基準秒数 |
| `KYOSHIN_IMAGE_STEP_SEC` | 3 | フォールバック探索で画像が見つからない場合に遡るステップ幅（秒） |
| `KYOSHIN_IMAGE_MAX_RETRY` | 4 | フォールバック探索の最大リトライ回数 |
| `KYOSHIN_LATEST_LAG_SEC` | 5 | `latest.json` の最新時刻から何秒前の画像を取得するか（0〜30）。配信元は最新の画像を書き込み途中のまま返すことがあり（0バイト・4096バイトで途切れた GIF）、最新から0〜4秒前の画像は約3割が不正、5秒前は60回中0回だった（実測 2026-12-19）。揺れの検知・通知がその分だけ遅れる。0 で従来どおり最新を取得 |
| `KYOSHIN_RECV_JMA_S_ENABLE` | true | 強震モニタ（`jma_s`）を受信するか。無効にすると画像解析による揺れ検知もできない |
| `KYOSHIN_RECV_LMONI_ENABLE` | true | 長周期地震動モニタ（LMoni, `abrspmx_s`）の画像を受信するか（通知の表示用） |
| `KYOSHIN_RECV_VIBRATION_ENABLE` | true | 振動レベル（kwatch-24h.net）を受信するか。有効だと常時受信し、`KYOSHIN_VIBRATION_DETECT_LEVEL`以上で揺れを検知とみなす |
| `KYOSHIN_RECV_IMAGE_INTERVAL_SEC` | 1.0 | モニタ系（`jma_s`・LMoni）の受信間隔（秒）。**最小1.0**（未満は1.0に切り上げ） |
| `KYOSHIN_RECV_VIBRATION_INTERVAL_SEC` | 2.0 | 振動レベルの受信間隔（秒）。**最小2.0**（未満は2.0に切り上げ） |
| `KYOSHIN_VIBRATION_DETECT_LEVEL` | 100 | 振動レベルがこの値以上のとき、揺れを検知したと判定する（最小1） |
| `KYOSHIN_NOTIFY_ENABLE` | true | 強震モニタの通知機能の有効化。通知間隔＝有効な受信のうち最短の受信間隔 |
| `KYOSHIN_NOTIFY_ON_EEW` | true | EEW発表時（第一報〜最終報・キャンセル報、最長300秒）に通知するか。通知中は検知による通知を中断する（検知は継続） |
| `KYOSHIN_NOTIFY_ON_DETECT` | true | 揺れ検知時（画像解析・振動レベル）に通知するか。検知が終わるまで通知を続ける |
| `KYOSHIN_EVENT_TIMEOUT_SEC` | 25.0 | 最後の上昇トリガーからこの秒数経過でイベント終了。上げるほど余韻の通知が長く続く |
| `KYOSHIN_MIN_NOTIFY_PHASE` | Weak | 通知を送信する最小フェーズ（Weak＝弱い揺れ < Medium＝揺れ < Strong＝強い揺れ < Stronger＝非常に強い揺れ。旧設定の `Weaker` は `Weak` と同じ扱い） |
| `KYOSHIN_MIN_STATIONS_SHINDO0` | 4 | 揺れの強さが「弱い揺れ」（Weak）の場合に通知に必要な最小検出観測点数 |
| `KYOSHIN_MIN_STATIONS_SHINDO1` | 2 | 揺れの強さが「揺れ」（Medium）以上の場合に通知に必要な最小検出観測点数 |
| `KYOSHIN_DEBUG_SAVE_IMAGE` | false | イベント確定時の元画像をローカル保存するか（事後検証用） |
| `KYOSHIN_DEBUG_IMAGE_DIR` | ./kyoshin_debug_images | デバッグ画像の保存先ディレクトリ |
| `KYOSHIN_SLOW_FETCH_THRESHOLD_SEC` | 0.5 | 画像のデコード＋観測点サンプリングの所要時間がこの秒数を超えたらWARNINGログを出す（Raspberry Pi等でのCPU負荷の把握用） |
| `KYOSHIN_DECODE_FAILURE_LOG_INTERVAL_SEC` | 300 | 不正な画像（配信元が返す0バイト・途中で切れたGIF。`KYOSHIN_LATEST_LAG_SEC` 秒前の画像を取得すれば約1%以下）の集計ウィンドウ（秒）。このウィンドウ内の「不正件数/取得件数」が下の2つの閾値を満たしたときだけWARNINGを出す（それ未満はDEBUGの集計1行のみ。1件ごとの詳細は常にDEBUG） |
| `KYOSHIN_DECODE_FAILURE_WARN_RATIO` | 0.2 | WARNINGを出す不正画像の割合（0.0〜1.0）。通常の散発では出ず、配信停止・仕様変更など連続的な異常のときだけ出る |
| `KYOSHIN_DECODE_FAILURE_WARN_MIN_COUNT` | 5 | WARNINGを出す最小の不正件数（取得件数が少ないウィンドウでの誤警告防止） |
| `KYOSHIN_DETECT_VIBRATION_SOUND` | true | 強震モニタの揺れ検知の通知時に、EEW発表時の通知と同じ振動レベル音（`lv100`/`lv1000`/`lv2000`）を鳴らすか（EEW発表時の通知では常に鳴らす）。判定基準は`core.kyoshin_shared.vibration_tier`で共通化している。既に音声再生待ちがある間は積み増さない。音は振動レベルの受信1回につき1回（`KYOSHIN_RECV_VIBRATION_INTERVAL_SEC` の間隔）で、通知ループの間隔には従わない |

### 強震モニタ 誤検知対策の調整値（`.env.kyoshin`）
通常は変更不要。調整したい場合のみ `cp .env.kyoshin.example .env.kyoshin` して編集する。
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `KYOSHIN_ACTIVE_SHINDO_FLOOR` | 0.5 | 揺れ候補とみなす実震度の下限 |
| `KYOSHIN_RISE_THRESHOLD` | 1.0 | 「上昇トリガー」とみなす基準値との差分幅（震度の絶対値ではなく変化量で判定する） |
| `KYOSHIN_PATCH_RADIUS` | 0 | パッチサンプリング（恒久対策）の半径。パッチが大きいほど計算量が`(2r+1)^2`倍に増えるため、`KYOSHIN_SLOW_FETCH_THRESHOLD_SEC`のログを見ながら段階的に有効化すること |
| `KYOSHIN_PATCH_AGGREGATION` | median | パッチ内の集約方式。`median`（外れ値に強い）または`mean` |
| `KYOSHIN_BASELINE_WINDOW_START_SEC` | 10.0 | 基準値計算に使う過去サンプルの開始位置（秒前） |
| `KYOSHIN_BASELINE_WINDOW_END_SEC` | 25.0 | 基準値計算に使う過去サンプルの終了位置（秒前） |
| `KYOSHIN_HISTORY_WINDOW_SEC` | 25.0 | 観測点ごとに保持する震度履歴の長さ（秒）。BASELINE_WINDOW_END_SEC以上を推奨 |
| `KYOSHIN_STARTUP_WARMUP_SEC` | `KYOSHIN_BASELINE_WINDOW_END_SEC`と同じ（既定25.0） | 起動から検知（イベント新規生成・確定）を有効化するまでのウォームアップ秒数。0以下で無効化 |
| `KYOSHIN_NEIGHBOR_TRIGGER_COUNT` | 3 | 上昇トリガー確定に必要な、K近傍のうち同時に上昇トリガーが立っている観測点数 |
| `KYOSHIN_NEIGHBOR_SCORING` | true | 距離重み付けスコアによる空間検証。従来の判定（K近傍のN点が同時に上昇）に追加して、半径60km以内（最大50点）の観測点を距離で重み付けした「上昇した近隣の加点 − 上昇していない近隣の減点」が閾値以上のときだけ確定する。近接した観測点の相関ノイズによる誤検知を抑える（KyoshinEewViewer の考え方を参考。[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) の 3.5）。検知は減る方向にだけ働く。false で従来の判定のみ |
| `KYOSHIN_SCORE_THRESHOLD_RATIO` | 0.333333 | スコアの閾値の係数（有効な近隣の重み合計に掛ける）。大きいほど厳しい |
| `KYOSHIN_DETECT_ALGORITHM` | kevi | 揺れ検知のアルゴリズム。`kevi`＝KyoshinEewViewer（ingen084氏）の記事・ソース（2022年12月時点）に沿った方式（直近約10秒の上昇幅・半径50km以内の近い順に最大12点の近隣・観測点ごとの期限・250km以内のイベントの統合）、`legacy`＝従来の判定。`kevi` のとき、`KYOSHIN_RISE_THRESHOLD`・`KYOSHIN_NEIGHBOR_K`・`KYOSHIN_NEIGHBOR_TRIGGER_COUNT`・`KYOSHIN_NEIGHBOR_SCORING`・`KYOSHIN_SCORE_THRESHOLD_RATIO`・`KYOSHIN_BASELINE_WINDOW_*`・`KYOSHIN_EVENT_TIMEOUT_SEC` は使わない。通知の条件（`KYOSHIN_MIN_NOTIFY_PHASE`・`KYOSHIN_MIN_STATIONS_*`）は共通。[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) の 3.5 |
| `KYOSHIN_KEVI_TRIGGER_DIFF` | 1.1 | `kevi` で、自観測点が揺れの候補になる上昇幅（直近約10秒の最新値 − 最古値）。大きいほど厳しい |
| `KYOSHIN_KEVI_NEIGHBOR_DIFF` | 0.5 | `kevi` で、近隣が「上昇した」とみなす上昇幅。大きいほど厳しい |
| `KYOSHIN_KEVI_NEIGHBOR_MIN_COUNT` | 4 | `kevi` で、上昇した近隣として最低限必要な点数（有効な近隣の 1/3 がこれより多ければそちらを使う。東京都・神奈川県は 1/1.5）。大きいほど厳しい |

### 音声設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `TTS_ENGINE` | aquestalk | 読み上げエンジン（`aquestalk` / `scratchtts`） |
| `AQUESTALK_PATH` | （空） | AquesTalkPi の実行ファイルパス（未設定で音声無効。`TTS_ENGINE=aquestalk` 時のみ使用） |
| `AQUESTALK_SPEED` | 150 | AquesTalkPi の読み上げ速度 |
| `SCRATCHTTS_URL` | `https://synthesis-service.scratch.mit.edu/synth` | ScratchTTS のエンドポイント（`TTS_ENGINE=scratchtts` 時のみ使用） |
| `SCRATCHTTS_LOCALE` | ja-JP | ScratchTTS の言語ロケール |
| `SCRATCHTTS_GENDER` | female | ScratchTTS の声の性別（`female` / `male`） |
| `SCRATCHTTS_TIMEOUT_SEC` | 10 | ScratchTTS APIリクエストのタイムアウト秒数 |
| `SCRATCHTTS_VOLUME` | 2.5 | ScratchTTS の読み上げ音量の倍率（0.1〜10。1 で取得した音声のまま） |
| `SCRATCHTTS_SPEED` | 1.15 | ScratchTTS の話す速さの倍率（0.8〜2.0。大きいほど速い。声の高さは変わらない） |
| `FFMPEG_PATH` | ffmpeg | ScratchTTS のピッチシフトに使う ffmpeg のコマンド／パス（PATH が通っていない場合は絶対パス） |
| `AUDIO_PLAYER` | aplay | 読み上げ音声の再生コマンド（標準入力の WAV を再生できるもの。`aplay` 等） |
| `SPEECH_QUEUE_MAXSIZE` | 200 | 音声読み上げキューの最大サイズ（優先度の小さい順に読み上げ、同じ優先度は到着順） |
| `MP3_QUEUE_MAXSIZE` | 50 | MP3 再生キューの最大サイズ（共通 AudioCog は優先度順: 警報 → キャンセル → 予報 → 最終報・更新 → その他、同じ優先度は到着順。更新音は再生待ちに残っている間は積み増さない） |

`TTS_ENGINE=scratchtts` では、取得した音声（MP3）を ffmpeg で約3セミトーンピッチアップした WAV に変換して再生する（`ffmpeg` が必要。変換できない場合は雑音を避けるため再生しない）。`--starter` で選ばなかった方のエンジンの設定行は `.env` 内でコメントアウトされる。

音声の合成・再生に使う外部プロセス（AquesTalkPi・ffmpeg・`AUDIO_PLAYER`）には待ち時間の上限がある（設定項目はない）。合成（AquesTalkPi・ffmpeg）は20秒、再生は「音声の長さ＋15秒」（最低30秒。WAV 以外で長さを判定できない場合は120秒）。超えたプロセスは強制終了してエラーを記録し、次の読み上げへ進む（以前は1回固まると、以後の読み上げがすべて止まった）。

### 読み上げテンプレート（`.env.yomiage`）
通常は変更不要。読み上げる文章を変えたい場合のみ `cp .env.yomiage.example .env.yomiage` して編集し、Bot を再起動する。未設定・空の項目は従来と同じ文言を使う。対応しているのは EEW・地震情報・津波・長周期地震動・その他の情報・USGS・火山。項目ごとに使えるタグが異なるため、詳細は `.env.yomiage.example` のコメントを参照。

書式は Zero Quake の読み上げテンプレートと同じ考え方で、`{タグ}` を値に置き換え、`[ ... ]` は中のタグが1つでも空なら丸ごと省略する（入れ子不可。`{ } [ ]` は書式用の記号のため文章には使えない）。

例: `緊急地震速報。[{警報地域}では]強い揺れに警戒してください。` → 警報地域がある時だけ「○○では」が付く。

| 変数名 | 使われる場面 |
| :--- | :--- |
| `YOMI_EEW_FIRST_WARN` | 第1報（警報） |
| `YOMI_EEW_FIRST_FORECAST` | 第1報（予報。PLUM法を含む） |
| `YOMI_EEW_UPDATE_WARN` | 続報: 警報の対象地域が増えた時 |
| `YOMI_EEW_UPDATE_INTENSITY` | 続報: 予想最大震度が変わった時 |
| `YOMI_EEW_UPDATE_HYPO` | 続報: 震源（震央地名）が変わった時 |
| `YOMI_EEW_CANCEL` | キャンセル報（既定: 「先程の緊急地震速報はキャンセルされました。」） |
| `YOMI_QUAKE_SCALE_PROMPT` | 地震情報: 震度速報 |
| `YOMI_QUAKE_DESTINATION` | 地震情報: 震源に関する情報 |
| `YOMI_QUAKE_SCALE_DEST_STRONG` | 地震情報: 震度・震源に関する情報／各地の震度に関する情報（最大震度3以上） |
| `YOMI_QUAKE_SCALE_DEST` | 同上（最大震度2以下） |
| `YOMI_QUAKE_FOREIGN` | 地震情報: 遠地地震に関する情報 |
| `YOMI_QUAKE_OTHER` | 地震情報: その他の情報 |
| `YOMI_TSUNAMI_P2P_ISSUED` / `_ISSUED_PLAIN` / `_CANCEL` | 津波（P2P地震情報）: 発表（地域・区分あり／なし）・解除 |
| `YOMI_TSUNAMI_JMA_ISSUED` / `_CANCEL` / `_VALIDITY_END` | 津波（気象庁の警報・注意報・予報）: 発表・解除・津波予報の有効期間の終了 |
| `YOMI_TSUNAMI_COASTAL` | 津波: 津波観測に関する情報（沿岸） |
| `YOMI_TSUNAMI_OFFSHORE` | 津波: 沖合の津波観測に関する情報 |
| `YOMI_TSUNAMI_TIDE_TIME` | 津波: 満潮時刻・津波到達予想時刻に関する情報 |
| `YOMI_OTHER_LONG_PERIOD` | 長周期地震動に関する観測情報 |
| `YOMI_OTHER_ADVISORY` / `_HYPO_UPDATE` / `_NANKAI` | 後発地震注意情報等／震源要素更新のお知らせ／南海トラフ地震臨時情報 |
| `YOMI_OTHER_KANCHI` | 地震感知情報 |
| `YOMI_USGS_QUAKE` | USGS 地震情報 |
| `YOMI_VOLCANO_INFO` / `_ERUPTION_FLASH` / `_ERUPTION_WARNING` | 火山情報（警戒レベル1〜3）／噴火速報／噴火警報 |

使えるタグ（EEW）: `{震源}` `{最大震度}` `{マグニチュード}` `{深さ}`（kmの数値のみ） `{警報地域}`（「、」連結） `{報数}` `{種別}`（警報／予報） `{最終報}` `{訓練}` `{PLUM法}`。マグニチュード・深さは PLUM法・不明の時は空になる。

使えるタグ（地震情報）: `{情報名}` `{発生時刻}`（「8時20分頃」。不明なら空） `{震源}` `{最大震度}` `{深さ}`（「約10km」など単位込み） `{マグニチュード}`（「M6.1」など M込み） `{津波}`（津波の案内文。無ければ空。通常は `[ {津波}]` の形で使う） `{観測都道府県}`（震度速報） `{最大震度観測地点}` `{遠地地震文}`。震源・深さ・マグニチュードが不明な時は「調査中」になる。

読み上げの文言だけが変わり、Discord の通知本文（Embed）は変わらない。タグ名は日本語で、項目ごとに使えるものが異なる（その場面で意味を持たないタグは空になる）。マグニチュードの扱いは項目で異なる（地震情報は「M6.1」と M込み、長周期・その他・USGS は数値のみ）。

起動前に `python3 bot.py --doctor` で書式ミス（行番号つき）と、サンプル値で展開した文のイメージを確認できる。

未知のタグや `{ }` `[ ]` の対応ミスがある項目は、警告ログ（「読み上げテンプレート」）を出してその項目だけ従来の文言に戻る（Bot は止まらない）。展開処理は `core/yomiage.py`（純関数）。

### ログ設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `LOG_LEVEL` | INFO | ログレベル（後方互換。FILE/CONSOLE 未設定時の既定値として使用） |
| `LOG_LEVEL_FILE` | LOG_LEVEL | ファイルへの出力ログレベル |
| `LOG_LEVEL_CONSOLE` | LOG_LEVEL | コンソールへの出力ログレベル |
| `LOG_FILE_PATH` | （空＝プロジェクトルート/qtlbot.log） | ログファイルの出力先パス。未設定時は `bot.py` と同じディレクトリの `qtlbot.log`（実行時のカレントディレクトリに依存しない） |
| `LOG_MAX_BYTES` | 10485760 | ログファイルの最大サイズ（バイト、デフォルト 10MB） |
| `LOG_BACKUP_COUNT` | 7 | 圧縮済みログ（`.gz`）を残す世代数。再起動1回・ローテーション1回でそれぞれ1世代増える。`0` なら世代数では削除しない |
| `LOG_KEEP_DAYS` | 0 | 圧縮済みログを残す日数。1以上なら日数で削除し、`LOG_BACKUP_COUNT` は見ない。履歴（地震情報・EEW・通知）はログから復元するため、長く残したいときはこちらを設定する（例: 30） |
| `LOG_DUPLICATE_THRESHOLD` | 60 | 同一メッセージの重複抑制時間（秒）。ERROR 以上と読み上げの経過ログは常に出力 |
| `LOG_SUPPRESS_HTTP_SUCCESS` | true | aiohttp.access の 2xx 成功ログを抑制 |
| `KYOSHIN_LOG_LEVEL` | INFO | 強震モニタ・揺れ検知のログだけの最低レベル。`WARNING` で INFO（イベントのマージ・初回通知など）を出さない。他のログには影響しない |

### Web Dashboard 設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `WEB_DASHBOARD_ENABLED` | false | Web Dashboard の有効化 |
| `WEB_DASHBOARD_PORT` | 8080 | Web Dashboard のポート番号 |
| `WEB_DASHBOARD_HOST` | 127.0.0.1 | Web Dashboard がバインドするアドレス。このマシン以外からアクセスさせたい場合のみ `0.0.0.0` 等を指定する |
| `WEB_DASHBOARD_ALLOWED_IPS` | （空） | アクセスを許可するクライアントIPのカンマ区切りリスト（CIDR表記可）。空の場合はIP制限なし |
| `WEB_DASHBOARD_TOKEN` | （空） | アクセストークン。設定すると `/health` 以外の全ページ・APIで認証が必要になる。空の場合は認証なし |
| `STATUS_HISTORY_INTERVAL` | 300 | `GET /dashboard`・`GET /status/history` 用のスナップショット記録間隔（秒） |
| `STATUS_HISTORY_MAXLEN` | 288 | 保持するスナップショットの最大件数（古いものから自動破棄。デフォルトは300秒間隔で24時間分） |
| `WATCHDOG_ENABLE` | true | ウォッチドッグ（systemd 連携・P2P の沈黙検知・イベントループ遅延の警告）を動かす。詳細は [運用リファレンス](operations.md) の「監視」 |
| `WATCHDOG_SILENCE_SEC` | 900 | 接続中の P2P から、この秒数のあいだ何も届かなければ管理者へ通知する。0 で無効 |
| `WATCHDOG_LOOP_LAG_WARN_SEC` | 5.0 | イベントループの遅れがこの秒数を超えたら警告ログを出す。0 で無効 |

`WEB_DASHBOARD_HOST=0.0.0.0` にしても、`WEB_DASHBOARD_TOKEN`・`WEB_DASHBOARD_ALLOWED_IPS` がどちらも未設定なら、`/health` 以外は他の端末から開けない。他の端末から使う場合はどちらかを設定する。

#### トークン認証（`WEB_DASHBOARD_TOKEN`）
- ブラウザ: 未ログインで `/dashboard` などを開くと `/login` に移動する。トークンを入力するとセッションクッキーが発行され、7 日間ログイン状態が続く。`/logout` でログアウトできる。
- `curl` など: `Authorization: Bearer <トークン>` ヘッダーを付ける。
  ```bash
  curl -H "Authorization: Bearer $WEB_DASHBOARD_TOKEN" http://localhost:8080/status | jq
  ```
- 認証不要なのは `/health`（`{"status": "online"}` のみ。外部の死活監視用）と `/login`・`/logout` だけ。`/health/full` を含む他はすべて認証が必要。
- クッキーにトークン自体は入らない（トークンから導出した値）。トークンを変更すると既存のセッションはすべて無効になる。
- 同一 IP からログインに 5 回失敗すると、5 分間そのIPからのログインを受け付けない。
- 16 文字以上のランダムな文字列を推奨する（例: `python3 -c "import secrets; print(secrets.token_urlsafe(24))"`）。
- クッキーは HttpOnly・SameSite=Lax。HTTPS 経由（リバースプロキシ等）のときだけ Secure も付く。素の HTTP で LAN 外へ公開する場合、トークンは平文で流れるため、`WEB_DASHBOARD_ALLOWED_IPS` や VPN との併用を推奨する。
- `WEB_DASHBOARD_ALLOWED_IPS` と併用できる（IP 制限が先に適用される）。

### Discord 送信の再送
通知（EEW・地震情報・津波・火山・USGS・長周期地震動など気象庁その他・地震感知情報）の送信が一時的に失敗したとき、自動で再送する（`core/discord_send.py`）。

- **再送する**: HTTP 503 などの Discord 側サーバーエラー、DNS 失敗・接続失敗・タイムアウトなどのネットワークエラー。待機は 2 秒 → 4 秒 → … の指数バックオフ（上限 10 秒）。
- **再送しない**: 権限不足（403）・チャンネル削除（404）・その他の 4xx、実装上の誤り。再送しても直らないため、従来どおり即座にエラーとして扱う。
- discord.py 自身も、レート制限（429）と HTTP 500・502・504・524 は内部で最大 5 回再試行している。ここでの再送は、それでカバーされない範囲を補うもの。
- 再送時も同じ `nonce` を使う。タイムアウトで失敗扱いになったが実際には届いていた場合でも、同じ通知が二重に投稿されない（Discord 側で重複排除される）。
- 最終的に失敗した場合は、従来どおりの例外・失敗記録（配信成功率に反映）になる。
- 対象外: `!status`・スラッシュコマンドの応答、管理者チャンネルへのエラー通知・ダイジェスト、強震モニタ画像（周期的に送り続けるため、古い画像の再送に意味がない）。
- 通知に添付する画像は `BytesIO` で渡すこと（パス指定の `discord.File` は送信後に閉じられ、再送できない）。
- **音声との関係**（EEW・地震情報・津波）: 送信は背景で先に開始し、読み上げ・効果音・EWS 信号音は送信の成否や再送の待ち時間を待たずに進める。Discord に障害があっても、情報を受信できていればローカルの音声は鳴る。送信が最終的に失敗した場合は、音声のあとで従来どおりエラーとして記録する。地震情報は失敗した内容を「通知済み」に記録しないため、代替取得元から同じ内容が届くと通知をやり直し、そのとき読み上げも再度行われる。火山・USGS・気象庁その他・地震感知情報は、従来どおり送信のあとに音声を鳴らす。

### Webhook 通知（Discord / Slack）
通知を、Discord チャンネルに加えて Webhook にも送れる（複数宛先に同時送信可）。別サーバー・別ワークスペースへの転送や、Discord が不調のときの別経路として使える。

```bash
# .env
WEBHOOK_URLS=https://discord.com/api/webhooks/xxx/yyy,https://hooks.slack.com/services/T/B/zzz
WEBHOOK_EVENTS=all            # または eew,tsunami のように種別を絞る（WEBHOOK_URLS の宛先にだけ効く）

# 種別ごとに宛先を分ける（書いた URL には、その種別「だけ」が届く。WEBHOOK_EVENTS の影響を受けない）
WEBHOOK_URLS_EEW=https://hooks.slack.com/services/T/B/zzz          # EEW だけを緊急用の Slack へ
WEBHOOK_URLS_TSUNAMI=https://hooks.slack.com/services/T/B/zzz      # 津波だけ（同じ URL が複数の欄にあっても1回しか送らない）
```
どの欄も区切りは `,` `;` 空白のどれでも可。Discord と Slack を混在でき、同じ URL が全種別用と種別専用の両方にあっても、1つの通知につき1回しか送らない。

| 種別名 | 対象 |
|:---|:---|
| `eew` | 緊急地震速報 |
| `quake` | 地震情報 |
| `tsunami` | 津波 |
| `volcano` | 火山（噴火速報・噴火警報・火山情報） |
| `usgs` | USGS（海外の地震） |
| `kanchi` | 地震感知情報 |
| `other` | 長周期地震動・後発地震注意情報など気象庁のその他の情報 |

- **送る内容**: Discord の Embed に近い形。宛先のホストで自動判別する。Discord には `{"embeds": [...]}` のまま、Slack（`hooks.slack.com`）には Slack が受け付ける attachment 形式に変換して送る（太字・リンクも Slack 形式へ変換）。
- **Discord への通知とは独立**: 別タスクで送るため、Webhook の失敗・遅延が Discord への通知や EEW の音声に影響しない。逆に、Discord が不調で送信に失敗しても Webhook には届く。
- **送らないもの**: 地図などの添付画像（Webhook 側から参照できないため）。画像を除くと中身が無い通知は送らない。
- **テスト通知**: `--test_*` などのテスト通知も、通常の通知と同じく Webhook に送られる（タイトルに「【テスト】」が付く）。設定の動作確認に使える。
- **再送**: 429（`Retry-After` を尊重）・5xx・ネットワークエラーは最大 3 回（2 秒 → 4 秒、上限 10 秒）。それ以外の 4xx は再送しない。最終的に失敗しても WARNING ログのみで、Bot の動作は継続する。複数の通知が続くと、再送の都合で受信側に届く順序が前後することがある（EEW は「第N報」の表記で判別できる）。
- **宛先の指定は https の Discord / Slack の Webhook URL のみ**。他のホスト・http・認証情報付き・ポート指定付きの URL は、起動時に警告を出して無視する。
- **URL は秘密情報**（知っていれば誰でもその宛先へ投稿できる）。ログには一切出さず、宛先は「discord#1」「slack#2」のように番号で表示する。`.env` を公開しないこと。URL が漏れた場合は、Discord / Slack 側で Webhook を削除して作り直す。
- 起動時のログで、有効な宛先の数と種別を確認できる（例: `Webhook 通知: 有効（全種別向け2件: discord#1, slack#2 / 種別: all ／ eew専用1件: slack#2）`）。
- Slack 向けの送信は、テスト用の HTTP サーバーでの動作確認のみで、実際の Slack ワークスペースでの確認は行っていない。初回は `--test_*` などで実際に届くことを確認すること。

### 設定の変更（`/qtl_config`・再起動不要）
運用中に調整したい設定を、Discord から変更できる（管理者のみ）。変更は即座に反映され、`.env` にも書き戻されるため、再起動後も保持される。

```
/qtl_config list                              # 変更できる設定と現在値の一覧
/qtl_config set key:地震情報: 震度の下限 value:4   # 震度4未満の地震情報を通知しない
/qtl_config set key:津波情報 value:off          # 津波情報（P2P）の通知を止める
```

| 設定（`.env` のキー） | 値の指定 |
|:---|:---|
| `QUAKE_MIN_SCALE`（震度の下限） | `全て` / `1`〜`4` / `5弱` / `5強` / `6弱` / `6強` / `7`（`震度4`・`40` のような書き方も可） |
| `QUAKE_MIN_MAG`（Mの下限） | 0〜10 の数値（例: `3.5`） |
| `QUAKE_MIN_DEPTH` / `QUAKE_MAX_DEPTH`（深さの下限/上限・km） | 0〜9999 の整数（下限 ≤ 上限） |
| `QUAKE_ENABLE_SCALE_PROMPT` / `_DESTINATION` / `_SCALE_AND_DEST` / `_DETAIL_SCALE` / `_FOREIGN` / `_OTHER`（地震情報の種別ごと） | `on` / `off` |
| `EEW_ENABLE`（EEW）・`QUAKE_ENABLE`（地震情報全体）・`VOLCANO_ENABLE`（火山情報） | `on` / `off` |
| `TSUNAMI_ENABLE`（津波情報） | `on` / `off` |
| `ENABLE_LONG_PERIOD`（長周期地震動） | `on` / `off` |
| `ENABLE_ESTIMATED_INTENSITY`（推計震度分布図） | `on` / `off` |
| `ENABLE_ADVISORY`（後発地震注意情報等） | `on` / `off` |
| `GIS_MAP_THEME`（地図の配色。次に描画する地図から反映） | `light` / `dark` / `highlight` |

- **対象は、通知のたびに値を読む設定だけ。** 起動時にタスクやチャンネルを組み立てる設定（`ENABLE_KYOSHIN`・各チャンネルID・WebSocket 設定など）は、反映に再起動が必要なため対象外。
- **`.env` への保存に失敗した場合（権限不足・ディスク満杯など）は、設定を変更しない。** 「画面上の値」と「再起動後の値」がずれないようにするため。
- `.env` への書き込みは、変更したキーの行だけを置き換える（他の行・コメント・順序、行末のコメントは保持）。書き込みはアトミックに行い、元のパーミッション（600 など）を引き継ぐ。書き込み前に `.env.bak`（1世代・上書き）へバックアップする（`.gitignore` 済み）。
- `systemd` の `EnvironmentFile` や環境変数で同じキーを直接渡している場合、再起動後はそちらが優先され、`.env` への書き戻しは反映されない。
- `!status` / `/qtl_status` の「フィルター」欄は、変更後の値を表示する。

### ステータス表示設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `STATUS_SHOW_CPU` | true | !status / /qtl_status で CPU 使用率を表示 |
| `STATUS_SHOW_MEM` | true | !status / /qtl_status でメモリ使用量を表示 |
| `STATUS_SHOW_DISK` | true | !status / /qtl_status でディスク使用率を表示 |
| `STATUS_SHOW_UPTIME` | true | !status / /qtl_status で稼働時間を表示 |

#### ログの圧縮保存（`core/log_archive.py`）
- **起動のたび**に、起動前に残っていたログ（`qtlbot.log` と旧方式の `qtlbot.log.1` 〜）をすべて `qtlbot.log.<YYYYmmdd-HHMMSS>.gz` に圧縮し、元のファイルは消す。起動後は新しい `qtlbot.log` から書き始める。`<日時>` はそのログの最終更新時刻。
- 実行中に `LOG_MAX_BYTES` に達したときも、同じように `.gz` にする。
- 圧縮は**別スレッド**で行う。ログの書き込み側は、ファイル名を変えるだけ（一瞬）で先へ進む。圧縮の途中で電源が切れても `qtlbot.log.<日時>.pending` が残り、次の起動で続きから圧縮される。
- `LOG_KEEP_DAYS`（日数）または `LOG_BACKUP_COUNT`（世代数）を超えた古い `.gz` は自動で削除される。
- 地震情報・EEW・通知の履歴、`/quake_map`、日次サマリーは `.gz` もそのまま読む。
- 起動時の圧縮は、**通常起動で、かつ他に稼働中のプロセスがいないとき**だけ行う（`--test_*` や `--backfill_quake_history` などの CLI、二重起動中は、稼働中のプロセスのログを動かさないよう行わない）。
- ログの表示は Web ダッシュボードの `/logs` と Discord の `/qtl_logs`（下記）。表示のときは Webhook URL・トークンらしき文字列を伏せ字にする（`core/log_mask.py`。ログファイル自体は書き換えない）。

### !status / /qtl_status の実行権限
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `QTL_STATUS_ACCESS` | admin | `!status` と `/qtl_status`（稼働状態）を実行できる範囲。`admin`＝サーバー管理者のみ / `all`＝全ユーザー / `role`＝指定ロール（＋管理者） |
| `QTL_STATUS_ROLE_IDS` | （空） | `role` モードで許可するロール ID（カンマ区切り） |
| `QTL_STATUS_HISTORY_ACCESS` | admin | `/qtl_status history:...`（履歴表示）を実行できる範囲。上記とは独立して設定できる |
| `QTL_STATUS_HISTORY_ROLE_IDS` | （空） | 履歴表示で `role` モードのとき許可するロール ID |
| `QTL_LOGS_ACCESS` | admin | `/qtl_logs`（ログの末尾の表示）を実行できる範囲。ログには内部の情報が含まれるため、`all` や `role` にするときは範囲を慎重に決める |
| `QTL_LOGS_ROLE_IDS` | （空） | `/qtl_logs` で `role` モードのとき許可するロール ID |
| `QTL_ESTIMATED_ACCESS` | admin | `/qtl_estimated`（過去の推計震度分布図の閲覧）を実行できる範囲（`admin` / `all` / `role`） |
| `QTL_ESTIMATED_ROLE_IDS` | （空） | `/qtl_estimated` で `role` モードのとき許可するロール ID |

- `role` モードでも管理者は常に実行できる。`role` なのにロール ID が未設定の場合や、不正な値の場合は、警告ログを出して `admin` として扱う。
- 履歴オプションを指定したときは `QTL_STATUS_HISTORY_ACCESS` だけで判定する（`QTL_STATUS_ACCESS` が `admin` でも、履歴だけ全員に許可できる）。
- ダイレクトメッセージ上では管理者とみなさないため、`admin` / `role` モードでは実行できない。
- 権限の設定を変更した場合は、Bot の再起動で反映される（起動時にスラッシュコマンドを再同期する）。

### 購読通知設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `SUBSCRIBE_ENABLE` | true | `false` で機能ごと無効（`SubscribeCog` を登録せず、`/qtl_notify` も登録しない） |
| `SUBSCRIBE_FILE` | （空） | 購読設定の保存先。空なら `<プロジェクト>/data/subscriptions.json`。ユーザー ID と購読内容が入るため 0600 で作成する（`*.json` は Git 管理外） |
| `SUBSCRIBE_MAX_USERS` | 200 | 購読できる人数の上限。超えると新規登録だけ断る（登録済みの人は変更できる） |
| `QTL_SUBSCRIBE_ACCESS` | all | `/qtl_notify` を実行できる範囲（`admin` / `all` / `role`）。本人の設定だけを変えるため、既定は全ユーザー |
| `QTL_SUBSCRIBE_ROLE_IDS` | （空） | `role` モードで許可するロール ID（カンマ区切り。管理者は常に許可） |

- `/qtl_notify` はサーバー内でのみ実行できる（ダイレクトメッセージ上では実行できない）。
- 実行権限の判定は上記「!status / /qtl_status の実行権限」と同じ（`role` なのにロール ID が未設定の場合は、警告ログを出して `admin` として扱う）。変更は Bot の再起動で反映される。

### リソース監視設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `RESOURCE_MONITORING_ENABLED` | true | リソース監視の有効化 |
| `RESOURCE_CHECK_INTERVAL` | 3600 | 監視間隔（秒） |
| `DISK_WARNING_THRESHOLD` | 80 | ディスク WARNING 閾値（%） |
| `DISK_ERROR_THRESHOLD` | 90 | ディスク ERROR 閾値（%） |

### APM (Mackerel 連携) 設定
| 変数名 | 既定値 | 説明 |
| :--- | :--- | :--- |
| `APM_ENABLED` | false | APM（トレーシング）連携の有効化。デフォルト無効 |
| `APM_SERVICE_NAME` | QTL_Bot | Mackerel 上で表示されるサービス名 |
| `APM_MACKEREL_API_KEY` | （空） | Mackerel の API キー。`APM_ENABLED=true` 時は必須 |
| `APM_OTLP_ENDPOINT` | `https://otlp-vaxila.mackerelio.com/v1/traces` | OTLP 送信先エンドポイント。`core/apm.py` はパスを追加結合しないため、変更する場合は末尾を必ず`/v1/traces`にすること |
| `APM_OTLP_API_KEY_HEADER` | `Mackerel-Api-Key` | API キーを送る HTTP ヘッダー名（公式ドキュメントで要確認） |

> `APM_OTLP_ENDPOINT` と `APM_OTLP_API_KEY_HEADER` の既定値は、OTLP の慣例に基づく暫定値。`APM_ENABLED=true` にする前に公式ドキュメントで実際の値を確認し、異なる場合は `.env` で上書きすること。
