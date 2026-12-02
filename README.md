# QTL_Bot - Discord 地震・津波・火山情報通知 Bot

気象庁（JMA）・P2P地震情報・Wolfx・USGS などの情報源から、緊急地震速報（EEW）・地震情報・津波情報・火山情報などを取得し、Discord へ自動通知する Bot です。Raspberry Pi での常時運用を想定した軽量実装です。

---

## 機能一覧

### 緊急地震速報（EEW）
- **Wolfx WebSocket**（主）と **P2P地震情報の EEW（警報、code=556）** をリアルタイム受信して通知する。予想最大震度・地域ごとの予想震度・推奨行動を表示し、AquesTalkPi 等で読み上げる。
- EventID ごとの最大 Serial をソース別に独立管理し、同一ソース内の重複・逆行メッセージだけを除外する（Wolfx と P2P は Serial の採番が別のため、互いの通知を抑制しない）。ただし読み上げと効果音は EventID ごとの状態を共有しており、両経路から同じ種別（警報/予報）の第1報が届いても、2回目は「初報」として読み上げず、効果音（`low_alert`）も重ねない。地域の拡大・震度や震源の変化があるときだけ、続報として読み上げる（テスト通知は対象外）。
- 警報（`isWarn`）時の注意喚起文は予想最大震度で切り替える（6弱以上「直ちに身の安全を確保してください」、それ未満「強い揺れに警戒してください」）。
- 警報対象の府県予報区が `EEW_REGION_COLLAPSE_THRESHOLD`（既定10）件以上なら、`pref_region_map.json` で地方予報区に集約して通知・読み上げる。
- 複数の地震のEEWが有効（`recent_eews`、TTL300秒で2件以上）なときは、通常通知の直前に「複数の緊急地震速報が発表されています」のサマリーを送る。
- PLUM法（`earthquake.condition` が「仮定震源要素」）では、マグニチュード・深さが「推定なし」になるのが仕様。
- `region_map.json` に無い地域名は、同じ都道府県の既知の区域への末尾一致で解決する（`core/eew_convert.py` の `resolve_chiiki`）。解決できない場合は「その他」とし、警告ログを1回出す。国後島・択捉島・色丹島の区域は `region_map.json` に無く、地図では塗られない（既知の制約）。
- `EEW_WAVE_CIRCLE_ENABLE=true` で、EEWの地図にP波・S波の円（予報円）を重ねる（既定は無効。詳細は「GIS地図描画」）。
- 津波警報・大津波警報の発表時は、`EWS_ENABLE=true` で緊急警報放送（EWS）の信号音を再生できる（後述）。

### 地震情報
- P2P地震情報（WebSocket code=551）から、震度速報・震源に関する情報・震度・震源に関する情報・各地の震度に関する情報・遠地地震に関する情報などを通知する。
- 震度速報は区域名を都道府県名に変換して読み上げ、本文に区域別の震度一覧を付ける。震源に関する情報は震源地に度分秒の緯度経度を併記する。各地の震度では、観測点が `QUAKE_INTENSITY_COLLAPSE_THRESHOLD`（既定10）件以上なら都道府県ごとに代表1地点だけを表示する。
- 津波の有無（`domesticTsunami`）は速報段階の推定値のため、`Watch`／`Warning` は「津波警報・注意報を発表中」とまとめて表現する。
- **P2P 障害時のフォールバック**: 後述。
- 通知は `QUAKE_MIN_SCALE`・`QUAKE_MIN_MAG`・深さ・種別ごとの有効化フラグでフィルタできる。

### P2P地震情報の障害時フォールバック
P2P地震情報 WebSocket が使えないときに、地震情報（震度速報・震源に関する情報・各地の震度に関する情報）を代替の取得元から通知する。

- **接続の一元管理**: `core/p2p_ws_hub.py` の `P2PWebSocketHub` が WebSocket 接続を1本だけ保持し、code ごとに各 Cog へ配信する（551→地震情報、552→津波、556→EEW、9611→地震感知情報）。P2P の接続数上限（IP あたり2本）に対応するため。
- **切り替え条件**（どちらか早い方）: 連続接続失敗が `P2P_FAILOVER_THRESHOLD`（既定5）回に達する、または接続できていない状態が `P2P_FAILOVER_DISCONNECT_SECONDS`（既定0＝切断した瞬間）秒続く。
- **取得元**（`QUAKE_FAILOVER_SOURCES`、既定 `quake_one,jma_json`。先頭から順に試す）: Quake.One（http のみの第三者配信のため入力を検証する。震度速報・震源に関する情報の段階は無く最終形のみ届く）、気象庁HPのJSON。気象庁防災情報XML（`jma_xml`）は既定の対象外で、指定すれば使える（XML は DTD/ENTITY 宣言・UTF-16/32・2MB 超を破棄してからパースする）。取得した電文は P2P の JMAQuake（code=551）互換形式に変換し、通常と同じ通知処理を通す（フッターに「P2P地震情報の障害のため〇〇から取得」と表示）。
- **復旧**: WebSocket が `P2P_FAILOVER_RECOVERY_SECONDS`（既定60）秒以上連続して接続できたら失敗カウントをリセットする。切断・接続失敗のあとに再接続した場合は、さらに `P2P_FAILOVER_HOLD_SECONDS`（既定600＝10分）が経つまで代替取得を続けてから停止する（途中で再び切断したら続行し、次の再接続で数え直す。起動時に一発で接続できた場合は対象外）。WebSocket の再接続はフォールバック中も続ける。
- **重複防止**（`QuakeContentDedupe`）: 震源要素（発生時刻±3分・震央地名・M・深さ）と震度分布の内容指紋で照合し、取得元をまたいでも同じ内容は通知しない（保持は最大200件・6時間）。
- **起動時**: 各取得元の現在の一覧を既知として記録し、通知しない。発表が `P2P_FAILOVER_CATCHUP_MINUTES`（既定30）分より古い情報も通知しない。
- 無効化は `P2P_FAILOVER_ENABLE=false`。取得元を増やすときは `QuakeFallbackSource` を継承して `SOURCE_FACTORIES` に登録する。
- 制約: 気象庁JSON/XMLの実データでの検証は未実施（テストは仕様から作った合成データ）。Quake.One は `list.json` の応答が最大3分キャッシュされる。

### 津波情報
- **P2P地震情報**（WebSocket code=552、`notify_tsunami`）: 警報種別・予想高さ別の区域一覧、ただちに来襲・到達予想時刻、発信元コメントを表示。読み上げは「（地域名）に（警報種別）が発表されました」。
- **気象庁HPのJSON**（`tsunami/data/list.json` を60秒間隔でポーリング）: `Head.Title` で次のとおり振り分ける。最新の1件だけを処理し、詳細の取得や通知に失敗した場合は、より古い項目を先に通知せず、同じ項目を次の周期で再試行する（最大3回。超えたら処理済みとして諦める）。
  - 津波予報・警報・注意報（VTSE41、`notify_tsunami_forecast`）: 区域一覧・原因地震・解除時の文言を出し分ける。津波予報には有効期限（`Head.ValidDateTime`）が付くため、「発表時刻」の下に「有効期限: 2026年12月1日15時00分まで」を表示する（警報・注意報には期限が付かないので表示しない）。
  - **津波予報の有効期間の終了通知**（`notify_tsunami_validity_expired`、`core/tsunami_validity.py`）: 津波予報は解除の電文が出ず、有効期限が過ぎて終わる。期限になったら津波チャンネルへ「津波予報の有効期間が終了しました」と通知し、読み上げる（`YOMI_TSUNAMI_JMA_VALIDITY_END`）。期限は EventID 単位で管理し、同じ津波の続報で期限が更新されたら古い期限を取り消して数え直す。同じ EventID が津波注意報・津波警報へ切り替わった、または解除された場合は通知しない。期限は保存しないため、Bot の再起動で消える（再起動後に新しく届いた津波予報だけが対象）。有効期限がすでに過ぎている電文・`--test_*` のテスト通知は対象にしない。
  - 津波観測に関する情報（VTSE51、`notify_tsunami_observation_coastal`）: 警報区分→地域→観測点の順に、高さの高い順で表示。前報より実際に上昇した観測点にだけ「↑」を付ける。
  - 沖合の津波観測に関する情報（VTSE52、`notify_tsunami_observation_offshore`）: 観測点ごとに押し・引き・状態を表示し、新規追加の観測点を読み上げる。
  - 各地の満潮時刻・津波到達予想時刻に関する情報（`notify_tsunami_observation_tide`）。
  - 上記以外の観測系は汎用の `notify_tsunami_observation`。南海トラフ地震臨時情報・震源要素更新のお知らせは `OtherInfoCog` に委譲する。
- 読み上げの文生成・状態変化の分類・二重読み上げ防止ゲートは `core/tsunami_speech.py`（純関数）。
  - **警報・注意報・予報**（P2P の `notify_tsunami`・気象庁の `notify_tsunami_forecast`）の読み上げと EWS 信号音は、`AlertGate` が情報源をまたいで判定する（予報区名と区分の「状態」を比較するため、P2P の id と気象庁の EventID が違っても同じ津波を二重に読まない）。読み上げるのは、新規発表・最上位区分の変化（切り上げ・切り下げ）・注意報以上の予報区の追加・解除のときだけで、高さの修正などの続報は読まない。EWS は新規発表と警報区分の切り上げ時だけ鳴る。Embed の通知は抑止しない。読み上げの文言は従来どおり `.env.yomiage` のテンプレート（`YOMI_TSUNAMI_*`）を使う。Bot 再起動後に最初に届いた解除は、状態が無くても第一報として読む。`--test_*` のテスト通知は判定を経ずに毎回読み上げ・再生する。
  - `EventGate` は満潮時刻・沖合観測・沿岸観測の読み上げの重複防止に使う。沿岸観測（VTSE51）は、最大階級（5m以上／1m以上／0.1m以上／微弱）の観測点を1つ読み、同じ津波（EventID）では最大階級が上がった時だけ再度読む。
- 津波情報の発表時に MP3 は再生しない（読み上げと EWS 信号音のみ）。
- **EWS（緊急警報放送）信号音**: `EWS_ENABLE=true`（既定 false）のとき、津波警報・大津波警報の発表・更新時（P2P・気象庁HPの両形式、および地震情報の `domesticTsunami` 経由）に、昭和60年郵政省告示第405号準拠の AFSK 信号音（第二種開始信号）を再生する。同一イベントの警報区分が上がったときだけ再度鳴らす。波形は `core/ews_signal.py` がメモリ上で合成し、`pygame.mixer.Sound(buffer=...)` で再生する（ミキサーは 44100Hz・モノラルで初期化）。CLI テストでは `EWS_ENABLE` に関わらず再生する。

### 火山情報・USGS・その他
- **火山情報**（`VolcanoCog`）: 気象庁HPのJSONを1分間隔でポーリング。`info.json` の各エントリの `eventId` と `reportDatetime` の差分で新規・更新を判定し、活動状況・予防措置・次回発表予定を通知する。詳細（`info/{eventId}.json`）の取得に失敗した分は、一覧に記録せず次の周期で再検知して再試行する（最大5回。恒久的な失敗で毎分リトライし続けないための上限）。噴火速報（`eruption.json`）・噴火警報（`warning.json`）は独立にポーリングする。
- **USGS 地震情報**（`UsgsCog`）: USGS の GeoJSON フィードから海外の地震を取得。対象領域・M下限・クールダウンを設定できる（通知済みIDはフィードに載っている間は保持）。
- **気象庁その他特別情報**（`OtherInfoCog`）: 北海道・三陸沖後発地震注意情報・南海トラフ地震臨時情報・顕著な地震の震源要素更新のお知らせ・長周期地震動に関する観測情報。後発地震注意情報と南海トラフ臨時情報には区域図（`hokkaido_bosaitaiou_area.png`／`nankai_bosaitaiou_area.png`、`bot.py` と同じディレクトリ）を添付する。南海トラフ臨時情報と震源要素更新は気象庁が2つの `list.json` に重複掲載するため、2経路から独立に通知される。
- **推計震度分布図**（`OtherInfoCog`、`core/estimated_intensity.py`）: 震度5弱以上の地震のあと気象庁が公開する250mメッシュの推計震度分布図を、独自ベクター地図の上に半透明（不透明度0.6、気象庁HPと同じ）で重ね、震度4〜7の凡例と震源のバツ印を付けて「その他」チャンネルへ通知する。気象庁HPが画面表示に使っている公開ファイル（`bosai/estimated_intensity_map/data/list.json` と1次メッシュごとの透過PNG）を `ESTIMATED_INTENSITY_POLL_SECONDS`（既定60）秒間隔で確認する（ETag の条件付きGETで、変化が無いときは本文を転送しない）。起動前から一覧にあった分は通知しない。メッシュ画像が揃わないときは最大5回まで再試行し、超えたら取れた分だけで通知する（フッターに明記）。出典「気象庁ホームページ」を加工して作成した旨をフッターに表示する。気象庁がAPIとして公開しているものではなくHPの内部ファイルのため、仕様変更で止まる可能性がある（その場合も他の通知には影響しない）。
- **P2P 地震感知情報**（`JishinKanchiCog`、code=9611。既定無効、`JISHIN_KANCHI_ENABLE=true` で有効化）: P2P が独自に推定する速報値。信頼度をレベル1〜4に変換し、地域ごとの信頼度（A〜F）でグルーピングして表示する。音声・効果音は同一イベント（`started_at`）の第一報のみ、テキスト通知は `JISHIN_KANCHI_MIN_UPDATE_INTERVAL_SEC`（既定10）秒未満の更新を間引く。地域コードの変換には `epsp_area.csv`（[p2pquake/epsp-specifications](https://github.com/p2pquake/epsp-specifications) 配布）を使う。地図画像は添付しない。

### 購読通知（`/qtl_notify`、`SubscribeCog`）
ユーザーが自分で「都道府県・最小震度・通知方法」を設定すると、地震情報と緊急地震速報（EEW）のうち、条件に合うものだけを DM またはチャンネルのメンションで受け取れる（既定有効。`SUBSCRIBE_ENABLE=false` で機能ごと無効）。判定・保存・重複防止は `core/subscriptions.py`（Discord 非依存）、コマンドと配信は `cogs/subscribe.py`。
- **コマンド**（サーバー内で実行。応答は本人にだけ見える）: `/qtl_notify add`（都道府県を追加。最大10件。「岩手」「岩手県」のどちらでも可）・`remove`・`set`（最小震度・通知方法・対象の情報）・`show`・`test`（自分に DM のテスト通知）・`off`（購読をやめて設定を削除）。既定は「最小震度＝震度4・通知方法＝DM・対象＝地震情報と EEW の両方」。
- **対象と判定**:
  - 地震情報: 震度速報・震度に関する情報（`ScalePrompt` / `ScaleAndDestination` / `DetailScale`）。各地点の都道府県が購読地域で、震度が最小震度以上のとき。
  - EEW: 警報の予想地域（`WarnArea`）があれば、その予想震度で判定する。`WarnArea` が無い予報は、震央地名から分かる都道府県が購読地域で、予想最大震度が最小震度以上のときだけ対象（沖合など都道府県を特定できない震央の予報は対象外）。訓練報・テスト通知は対象外。
  - 津波情報・火山情報などは対象外。
- **重複防止**: 同じ地震・同じ EEW イベントは、震度（EEW は警報の発表も）が前回の通知より上がったときだけ再通知する。EEW がキャンセルされたときは、通知済みで DM を選んでいる人にだけ DM でキャンセルを伝える。
- **通知方法**: `dm`（本人だけに届く。既定）・`mention`・`both`。メンションは、最後にコマンドを実行したサーバーの通知チャンネルにだけ行い（地震情報は本体の通知が送られたときのみ）、対象ユーザーだけを許可する（`@everyone`・ロールは不可）。1通あたり最大60人まで入れ、超えれば分割する。設定時に「そのチャンネルを見られる他の人にも、その地域・震度の通知を希望していることが分かる」旨を本人へ表示する。
- **配信**: 通知本体を遅らせないよう、別タスクで行う（DM の同時送信は8件まで）。DM を拒否されている人は、本人の `show` にだけ警告を出す。アカウントが削除済みの場合は、設定ごと消す。
- **プライバシー**: 保存先は JSON 1ファイル（`SUBSCRIBE_FILE`。ファイル 0600・新規ディレクトリ 0700、一時ファイル＋`fsync`＋`os.replace` のアトミック更新）。ユーザー ID と購読内容は、ログ・ダッシュボード・エラー通知に出さない（件数のみ）。管理者にも、他人の設定を見る手段はない。ファイルが壊れていた場合は、退避して空から始める（Bot は止めない）。

### 起動時の「既存情報」の扱い
JMA の `list.json` 等をポーリングする処理は、起動直後の最初の取得結果を「起動前から存在した情報」として記録のみ行い、通知しない（再起動のたびに過去の情報を再通知しないため）。

- 平常時に空リストが返る場合も「既存情報なし」として初期化済みにする（空のまま初期化されないと、最初の本物の発表が握りつぶされる）。
- 起動直後の取得失敗で初期化が遅れた場合に備え、発表時刻（`rdt`／`reportDatetime`）が**Botの起動時刻以降**の情報は、初回取得でも新規として通知する（`core/startup_guard.py`。発表時刻が解析できなければ既存扱い）。USGS は発表時刻を持たないため対象外。

### 強震モニタ・長周期地震動モニタ・振動レベル（`KyoshinMonitorCog`）
- **受信**: 強震モニタ `jma_s`・長周期地震動モニタ（LMoni, `abrspmx_s`）の画像を `KYOSHIN_RECV_IMAGE_INTERVAL_SEC`（既定1.0、最小1.0）秒間隔で、振動レベル（kwatch-24h.net）を `KYOSHIN_RECV_VIBRATION_INTERVAL_SEC`（既定2.0、最小2.0）秒間隔で受信する（それぞれ有効/無効を設定可能）。振動レベルが `KYOSHIN_VIBRATION_DETECT_LEVEL`（既定100）以上なら「揺れを検知」と判定する。
- **通知**（`KYOSHIN_NOTIFY_ENABLE`）: 通知間隔は有効な受信のうち最短の間隔。EEW発表時（第一報〜最終報・キャンセル報、最長300秒）と、検知時（画像解析または振動レベル）に通知する。EEW通知中は検知通知を中断し、EEW通知の終了後に検知が続いていれば再開する。通知色は `jma_s` の実震度から決める独自カラーマップ（画像が無ければ振動レベル）。
- **画像解析による揺れ検知**: 実観測点データ（[kyoshin-monitor-observation-points](https://github.com/ingen084/kyoshin-monitor-observation-points) の `intensity-points.json`）で `jma_s` 画像をサンプリングし、基準値（過去10〜25秒平均）との差分による上昇トリガーと、K近傍（既定6）のうち一定数の同時上昇で判定する。起動直後は `KYOSHIN_STARTUP_WARMUP_SEC` の間イベント生成を抑制する。周囲が無反応のまま高震度が続く観測点は機器異常とみなして自動除外する。誤検知対策の調整値は `.env.kyoshin` に分離している。検知までの遅延は、起動判定を意図的に厳しめにしていること（P波の立ち上がりが緩い小地震では10〜25秒程度）が主因で、既定値は変更していない。Pillow が無い環境では画像解析検知だけが無効になる。
- **メンテナンスモード**（`/qtl_maintenance`・管理者のみ）: 配信元（防災科研 `lmoni.bosai.go.jp`）のメンテナンス中は、画像取得が毎秒失敗し、失敗時の探索を含めて最大で毎秒5リクエスト（1日約43万回）を送り続けてしまう。`/qtl_maintenance start` でメンテナンス中であることを Bot に伝えると、強震モニタ（`jma_s`）の画像取得と長周期地震動モニタ（`abrspmx_s`）の画像探索のリクエストをいっさい送らない（2つはまとめて切り替わる）。期間（`duration`）を指定するとその時刻に自動で解除され、省略すると `/qtl_maintenance end` で解除するまで続く。状態は `KYOSHIN_MAINTENANCE_STATE_PATH` のファイルに保存し、Bot を再起動しても期限を含めて引き継ぐ。止めるのは `lmoni.bosai.go.jp` へのリクエストだけで、振動レベル（kwatch-24h.net）・観測点データ（GitHub）・EEW の受信は影響を受けない（メンテナンス中の通知は振動レベルのみで継続し、画像は付かない）。`!status`／`/qtl_status` にも「メンテナンス中」と表示される。
- 振動レベルに応じた音声（`lv100`／`lv1000`／`lv2000`）は、EEW通知では常に、検知通知では `KYOSHIN_DETECT_VIBRATION_SOUND` が有効なときに鳴らす。

### GIS地図描画（既定無効）
気象庁の区域データ（有志によりGeoJSON化、CC-BY-4.0）を使い、震源・震度分布・津波予報区などの地図を Pillow だけで描画して通知に添付する。`EewCog`・`QuakeInfoCog`・`TsunamiCog`・`OtherInfoCog`・`UsgsCog` が利用し、データ取得・キャッシュは `core/gis_data.py`、描画は `core/gis_render.py`、複数画像の Embed 組み立ては `core/gis_discord.py` が担当する。

- **有効化**: `GIS_MAP_ENABLE=true`。各 Cog のロード時に外部データが無ければ自動ダウンロードする（強制再取得は `python3 bot.py --refresh_gis_data`）。無効時・データ未取得時は画像なしで通知する。
- **使用データ**（キャッシュ先は `GIS_MAP_DATA_DIR`、既定 `<プロジェクトルート>/data/gis`）: 府県予報区（EEW警報の地域）・細分区域（震度分布）・津波予報区（沿岸線）の GeoJSON（[Ichihai1415/JMA-GIS-GeoJSON](https://github.com/Ichihai1415/JMA-GIS-GeoJSON)）、震度観測点一覧 `stations.json`（気象庁）、世界の国境 `countries.geojson`（[datasets/geo-countries](https://github.com/datasets/geo-countries)）と、そこから生成する簡略化版 `countries_simplified.geojson`。
- **描画内容**: EEW警報は発表地域の塗りつぶし＋震源のバツ印（警報時は震度分布の地図も2枚目に添付、PLUM法は震源の代わりにドーナツ型）。地震情報・EEW予報は震度の区域塗り（震度速報は区域中央に震度アイコン、観測点情報があれば観測点マーカー）。津波は予報区の沿岸線を警報種別の色で、VTSE51 は観測点を観測値に応じた色の円で、VTSE52 は押し（リング）・引き（円）で描く。長周期地震動は、震源の地図に加えて、細分区域ごとの最大階級で区域を塗りつぶした地図（区域中央に階級ラベル）と、観測点の階級を色分けした地図を添付する。USGS・遠地地震は国外向けの地図を使う。
- **EEWキャンセル報**: Wolfx・P2P地震情報ともに、キャンセル報は直前の報と同じ Serial で届くため、Serial の大小ではなく EventID 単位（取得元ごとに最初の1回だけ）で通知する（`core/eew_convert.should_process_eew`）。通知時は取消音（`eewC`）も再生し、「先程の緊急地震速報はキャンセルされました。」を読み上げる（文言は `YOMI_EEW_CANCEL` で変更可）。P2P地震情報のキャンセル報には発生時刻が含まれないため、その行は省く。GIS地図が有効な場合は、同じ EventID の直近の報（キャンセル報の直前に発表された報）の震源要素で、**震源のバツ印（PLUM法はドーナツ）だけ**の地図を添付する（発表地域・地域ごとの予想震度の塗りつぶしはしない）。直近の報は EventID ごとに最大30分保持し、保持していない場合（起動前の報など）や震源の座標が無い場合は地図なしで通知する。
- **遠地地震向けの地図**: 震源が日本の表示範囲外、または表示範囲に陸地が無い場合は、`render_overseas_map` に自動で切り替える（世界の国境を陸地色で塗り、日本の区域線と震源を重ねる。日付変更線をまたぐ震源も近い側の範囲で描く）。国境データの読み込みは `EewCog` 起動時にワーカースレッドで先に済ませる。震度の区域・観測点がある地震情報（各地の震度に関する情報など）では、観測点マーカーを縮小サイズで重ねて描く。
- **P波・S波の円（予報円。`EEW_WAVE_CIRCLE_ENABLE=true`）**: EEWの全画像（発表地域・地域ごとの予想震度・海外向け地図）に、震源を中心とするP波（青）・S波（橙）の円と、左下に基準時刻・経過秒数（例: `12:00:25 JST  +25s`）を重ねる。円の半径は、震源の深さと経過秒数（基準時刻 − `OriginTime`）を**気象庁の走時表**（既定はJMA2001A。`EEW_WAVE_TABLE_MODEL` でJMA2020A/B/Cも選べる）に当てはめて求める（`core/travel_time.py`・`core/wave_table_model.py`・`core/eew_wave.py`）。
  - **走時表の配置**: [気象庁の走時表のページ](https://ds.data.jma.go.jp/eqev/data/bulletin/catalog/appendix/trtime/trt_j.html)から JMA2001 の標高別ファイルを入手し、標高0mのファイルが `data/tjma/tjma2001h/tjma2001h.+00000`（`EEW_WAVE_TABLE_FILE` で変更可）になるよう置く。`data/tjma/` は `.gitignore` 登録済みでリポジトリに含まれない。読み込めない場合は警告を1回出して円なしで通知する（置いた後は再起動が必要）。形式の確認は `python3 -m core.travel_time` で行える。
  - **走時表のモデル（`EEW_WAVE_TABLE_MODEL`）**: `jma2001a`（既定。従来どおり）／`jma2020a`（東北太平洋沖用）／`jma2020b`（東北アウターライズ用）／`jma2020c`（南海トラフ用）。JMA2020系は気象庁の [走時表のページ](https://ds.data.jma.go.jp/eqev/data/bulletin/catalog/appendix/trtime/trt_j.html) の `tjma2020a.zip` 等を入手し、解凍したフォルダを `data/tjma/tjma2020a/` のように置く（親フォルダは `EEW_WAVE_TABLE_DIR` で変更可）。標高別ファイルは `tjma2020a.-00000`〜`tjma2020a.-08000`（100m刻み。観測点が海底のため負の標高）で、**標高0mの `tjma2020a.-00000`** を使う（無ければ `.+00000`、それも無ければ `*.-00000`／`*.+00000` が1つだけの場合にそれを使う）。JMA2020系はJMA2001Aと同じ形式・同じメッシュ間隔のため同じ読み込み処理を使い、読み込み済みの表はモデルごとに別々に保持する（互いに上書きしない）。JMA2020A/B/Cは気象庁が**観測点ごと**に割り当てる走時表で、震央の位置から選ぶ公式の規則が無いため**自動切り替えはせず**、設定した1モデルだけを使う。JMA2020系のときは注記の末尾にモデル名（例: `12:00:25 JST  +25s  JMA2020A`）が付く。読み込めない場合は警告を1回出して円なしで通知する。形式・範囲の確認は `python3 -m core.travel_time <ファイル>` で行える。
  - **基準時刻**: `EEW_WAVE_CIRCLE_TIME_BASE=render`（既定。地図を描く時刻）または `announce`（気象庁の発表時刻 `AnnouncedTime`。得られなければ `render` で代用）。
  - **描かない場合**: PLUM法（仮定震源要素）、震源・深さ・`OriginTime` が不明、地震発生から現在まで、または経過秒数が `EEW_WAVE_CIRCLE_MAX_ELAPSED_SEC`（既定180秒）超え（`announce` 基準でも発生から現在までで判定するため、過去のEEWの再送・再生では描かない）、波がまだ地表に届いていない（深い地震の発生直後）、走時表の範囲外（震央距離2000km超・深さ700km超）。テスト通知（`--test_eew`）は、発表時刻−発生時刻（無ければ20秒）を経過秒数にして描く。
  - **ズーム**: 表示範囲は円がすべて収まるまで広がる（日本全体の枠を超える場合は枠の外まで広がる）。通常地図と海外向け地図の切り替えは、円で広げる前の範囲で判断する。
- **自動ズーム・見た目**: 描画対象に合わせて表示範囲を自動で決め、2倍で描いてBOXフィルタで縮小するアンチエイリアスをかける（PNGは標準の圧縮レベル。LANCZOS＋最高圧縮に比べ、描画時間は約1/3、ファイルサイズは約1/3）。投影は簡易正距円筒図法で、`shapely` などの追加依存は使わない。`GIS_MAP_THEME`（`light`／`dark`／`highlight`）で配色を切り替えられ、震度アイコンの角丸・縁取り・文字色も設定できる。
- **描画はワーカースレッドで実行する**: 各 `render_*` は CPU を使う同期処理（Raspberry Pi では1枚あたり数百ms〜1秒超）のため、`await asyncio.to_thread(...)` 経由で呼ぶ。描画倍率（`_scale`）はスレッドごとの値（`threading.local`）なので、同時に描画しても混ざらない。

### 運用・監視
- **ログ**: `RotatingFileHandler`（既定 10MB × 7世代）。ファイル／コンソールのログレベルを別々に設定でき、同一メッセージは `LOG_DUPLICATE_THRESHOLD`（既定60）秒以内なら抑制する（ERROR 以上は常に出力）。
- **エラー自動通知**: `ADMIN_CHANNEL_ID` を設定すると、ERROR 以上のログを管理者チャンネルへ自動通知する（同じエラーは1時間に1回）。毎日 00:00 に前日のエラー集計を投稿する。`ADMIN_CHANNEL_ID` 未設定（0）なら無効。回線断・DNS障害などで Discord に接続できず通知を送れなかった場合は、通知を捨てずに保留し（最大50件、同じエラーは件数を加算）、接続の再開時と60秒ごとの再試行で、1通にまとめて送る。切断中のログはトレースバックなしの1行 WARNING になる。権限エラーなど再送しても直らない失敗は保留しない。
- **ヘルスチェック**: Wolfx・JMA・P2P の疎通確認（`/health/full`、結果は30秒キャッシュ）。
- **リソース監視**: 既定で1時間ごとに CPU・メモリ・ディスク使用率を記録し、ディスク使用率が80%以上で WARNING、90%以上で ERROR を出す。
- **配信成功率**: 各 Cog の `channel.send()` の成否を記録し、直近24時間の成功率を `!status`・`GET /status` で確認できる。
- **週間／月間ダイジェスト**: `DIGEST_ENABLED=true` で、先週／先月の通知件数を指定の曜日・時刻（または毎月1日）に投稿する。
- **日次・週次の地震サマリー**: `QUAKE_SUMMARY_DAILY_ENABLE` / `QUAKE_SUMMARY_WEEKLY_ENABLE` で、前日（または直前7日）の地震の中身を要約して投稿する（国内の地震の件数・最大震度・最大M・震度別件数・主な地震・津波注意報以上を伴った地震・遠地地震の件数。週次は日別の推移も）。集計元は `qtlbot.log` の `QUAKE_RECORD_V1`（`core/quake_history_log.py`）で、**QTL_Bot が通知した地震のみ**が対象。ログのローテーションで集計期間のログが残っていない場合は、Embed の末尾にその旨を注記する。上のダイジェスト（通知種別ごとの件数）とは独立して動く。1つの地震の複数回の通知（震度速報→震源→各地の震度）は発生時刻でまとめて1件に数える。Bot が投稿時刻に停止していた回は投稿しない。
- **APM（Mackerel 連携、既定無効）**: `APM_ENABLED=true` で OpenTelemetry（OTLP）経由で aiohttp の全 HTTP リクエストをトレースする。想定内の `TimeoutError`／`CancelledError` はエラー扱いにしない。実際のエンドポイント・ヘッダー名は [Mackerel 公式ドキュメント](https://mackerel.io/ja/docs/entry/tracing/installations/python)で必ず確認すること。
- **通知履歴**: 地震情報・EEW・通知履歴は `qtlbot.log` に機械可読な1行（`QUAKE_RECORD_V1`／`EEW_RECORD_V1`／`NOTIF_RECORD_V1`）として記録し、再起動後も `GET /status/quake_history`・`/status/eew_history`・`/status/notifications`・`/quake_map` から閲覧できる（圧縮済みログを含め、`LOG_KEEP_DAYS` 日分または `LOG_BACKUP_COUNT` 世代分）。記録前の過去分は `python3 bot.py --backfill_quake_history` で P2P API から遡って補完できる。

---

## セットアップ

### 必須環境
- Python 3.11+
- 必須パッケージ（`requirements.txt`）: discord.py 2.0+、aiohttp、websockets、python-dotenv、Pillow（GIS地図描画・強震モニタ画像解析）
- 任意: pygame（MP3・EWS信号音の再生。無い場合は音声再生が無効）、psutil（リソース監視・`!status` のシステム欄）、opentelemetry 系（APM。無効時は不要）、AquesTalkPi または ScratchTTS（読み上げ）

### インストール
```bash
git clone https://github.com/akethimitsuhide/QTL_Bot.git
cd QTL_Bot
pip install -r requirements.lock   # 本番機で動作確認した版を固定（推奨）
# pip install -r requirements.txt  # 下限指定のみ（最新版を入れたい場合・開発用ツールも入る）

# AquesTalkPi（任意：音声読み上げ）
# Raspberry Pi 向け: https://www.a-quest.com/products/aquestalkpi.html
```

### 1. Discord Bot の作成と招待
1. [Discord Developer Portal](https://discord.com/developers/applications) で「New Application」から Bot のアプリケーションを作成する。
2. 左メニュー「Bot」でトークンを取得する（「Reset Token」）。**`.env` の `BOT_TOKEN` そのものなので、パスワード同様に扱い、公開しない。** 漏洩した疑いがあれば同じ画面で再発行する。
3. 同じページの「Privileged Gateway Intents」で **MESSAGE CONTENT INTENT**（`!status` 等の認識に必要）と **SERVER MEMBERS INTENT** を ON にして保存する。
4. 「OAuth2」→「URL Generator」で SCOPES に `bot`、BOT PERMISSIONS に必要な権限（簡単にするなら `Administrator`）を選び、生成された URL を開いて自分のサーバーに追加する（プルダウンにサーバーが出ない場合は、そのサーバーの「サーバー管理」権限が必要）。

### 2. 環境変数の設定
**方法A: 対話式ウィザード（初めての場合に推奨）**
```bash
python3 bot.py --starter
```
トークン・チャンネルIDなど最低限の項目だけを質問し、`.env.example` をベースに `.env` を生成する（既存の `.env` は `.env.bak.<タイムスタンプ>` にバックアップ）。

**方法B: 手動**
```bash
cp .env.example .env
# BOT_TOKEN と CHANNEL_ID を設定する
```

既存の `.env` に新しい項目を足したいとき:
```bash
python3 bot.py --merge_env          # .env.example にあって .env に無い項目を1つずつ確認しながら追加
python3 bot.py --merge_env --yes    # 確認せず、不足項目をすべて既定値で追加
```
追加は末尾への追記のみで、既存の値は変更しない（書き込み前に `<ファイル名>.bak.<タイムスタンプ>` へバックアップ。コメントアウトされた項目は不足に含めない）。`.env.kyoshin.example` → `.env.kyoshin`、`.env.yomiage.example` → `.env.yomiage` も同様に処理する（無ければスキップ）。

`.env` と `.env.example` の整合性（変数名の書き忘れ・消し忘れ）は `python3 bot.py --check_env` で確認できる（既定値の一致までは検証しない）。

### 3. チャンネルの設定
通知先のテキストチャンネルを作り、ID を `.env` に設定する。ID は Discord の設定「詳細設定」で「開発者モード」を ON にし、チャンネルを右クリック（スマホは長押し）→「IDをコピー」で取得する。未設定のチャンネルはすべて `CHANNEL_ID` にフォールバックする（詳細は「環境変数リファレンス」の Discord 設定）。

### 4. 起動
```bash
python3 bot.py
```

---

## 環境変数リファレンス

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
| `QUAKE_FAILOVER_SOURCES` | quake_one,jma_json | 取得元の優先順（カンマ区切り。`quake_one`＝Quake.One、`jma_json`＝気象庁HP JSON、`jma_xml`＝気象庁XML〔既定の対象外〕） |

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
| `JISHIN_KANCHI_MIN_UPDATE_INTERVAL_SEC` | 10 | 同一イベントのテキスト通知（Embed送信）を実際に行う最短間隔（秒）。第一報は必ず送信するが、2回目以降の更新は前回の実際の送信からこの秒数未満しか経っていない場合は送信自体をスキップする（詳細は「P2P 地震感知情報」参照）。0以下を指定すると事実上無効化（毎回送信）される |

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
| `EWS_ENABLE` | false | 津波警報・大津波警報の発表・更新時に AFSK 緊急警報信号音を再生するか（詳細は「EWS（緊急警報放送）信号音」参照） |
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
| `KYOSHIN_DECODE_FAILURE_LOG_INTERVAL_SEC` | 300 | 不正な画像（配信元が返す0バイト・途中で切れたGIF。実測で約1%）の集計ウィンドウ（秒）。このウィンドウ内の「不正件数/取得件数」が下の2つの閾値を満たしたときだけWARNINGを出す（それ未満はDEBUGの集計1行のみ。1件ごとの詳細は常にDEBUG） |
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
| `FFMPEG_PATH` | ffmpeg | ScratchTTS のピッチシフトに使う ffmpeg のコマンド／パス（PATH が通っていない場合は絶対パス） |
| `AUDIO_PLAYER` | aplay | 音声再生コマンド（`aplay` / `mpg123` 等） |
| `SPEECH_QUEUE_MAXSIZE` | 200 | 音声読み上げキューの最大サイズ（優先度の小さい順に読み上げ、同じ優先度は到着順） |
| `MP3_QUEUE_MAXSIZE` | 50 | MP3 再生キューの最大サイズ |

`TTS_ENGINE=scratchtts` では、取得した音声を ffmpeg で約3セミトーンピッチアップして再生する（`ffmpeg` が必要）。`--starter` で選ばなかった方のエンジンの設定行は `.env` 内でコメントアウトされる。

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
| `LOG_DUPLICATE_THRESHOLD` | 60 | 同一メッセージの重複抑制時間（秒）。ERROR 以上は常に出力 |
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

`WEB_DASHBOARD_HOST=0.0.0.0` にする場合は、`WEB_DASHBOARD_ALLOWED_IPS` で許可する IP を絞ることを強く推奨する（絞らないと、ネットワークによっては外部から誰でも `/status` 等にアクセスできる）。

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

### コードの静的セキュリティ解析（bandit）
自作コード（`bot.py`・`cogs/`・`core/`）の危険な書き方を [bandit](https://bandit.readthedocs.io/) で点検できる（開発用。本番機には不要）。

```bash
pip install bandit
bandit -r . --ini .bandit       # 指摘が 0 件なら "No issues identified."
```

- `.bandit` で `tests/` を対象外にしている（pytest の `assert`（B101）などは正しい書き方のため）。`--ini .bandit` を付けずに実行すると `tests/` も検査され、大量の B101 が出る。
- 誤検知で、理由を説明できるものだけ、該当行に `# nosec Bxxx - 理由` を付けて除外している（`core/delivery_stats.py`・`core/notification_log.py` の記録失敗の握りつぶし、`core/dependency_audit.py` の固定引数での `subprocess`、`core/log_mask.py` の変数名の正規表現、`cogs/system.py` の `0.0.0.0` 判定）。新しく付けるときも理由を必ず書く。
- 外部から取得した XML（気象庁防災情報XML）は `core/quake_failover.py` の `parse_xml_safe()` 経由でのみパースする。DTD／ENTITY 宣言（Billion laughs 等の資源枯渇攻撃）と UTF-16/32 の XML は破棄し、サイズは `XML_MAX_BYTES`（2MB）で制限する。追加依存（`defusedxml`）は使わない。

---

## Web Dashboard

`WEB_DASHBOARD_ENABLED=true` で有効化する（既定 `127.0.0.1:8080`）。

| エンドポイント | 内容 |
|:---|:---|
| `GET /status` | 稼働状況の JSON（`system`・`eew`・`api_status`・`recv_count`・`monitoring`・`tasks`・`delivery`・`gateway`・`memory_usage_mb` など）。`ping_ms` は Discord ゲートウェイ切断中は `null`。`gateway` は Discord との接続状態（`connected`）と、起動後の切断履歴（開始・復旧・継続時間。新しい順で最大20件）・累計切断回数・合計時間・最長時間で、`/dashboard` の「Discord接続」と「Discord 切断履歴」に表示される（メモリ上のみ、Bot 再起動でリセット） |
| `GET /health` | 軽量ヘルスチェック（`{"status": "online"}`） |
| `GET /health/full` | Wolfx・JMA・P2P（・USGS）の疎通確認（`overall_status`・各 API の `ok`／`latency_ms`／`error`）。30秒キャッシュ |
| `GET /status/history` | CPU・メモリ・ディスク・受信件数の推移（`STATUS_HISTORY_INTERVAL` 秒ごと、メモリ上のみ）。`?format=csv` で CSV（UTF-8 BOM付き） |
| `GET /status/notifications` | 実際に送信した通知の履歴（`?limit=N`。`qtlbot.log` にも記録され再起動後も残る） |
| `GET /status/quake_history`・`/status/eew_history` | `qtlbot.log` ベースの地震情報・EEW の履歴（座標つき） |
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
| `--test_*` | CLI テスト（次節） |

---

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
| 読み上げ | `test_yomiage.py`・`test_eew_yomiage_integration.py`・`test_quake_yomiage_integration.py`・`test_yomiage_other_cogs.py`・`test_yomiage_test.py`・`test_speech_queue_order.py` | テンプレートの展開・検証・既定の文言が変わらないこと・`--test_yomiage`・読み上げキューの取り出し順 |
| GIS 地図・予報円 | `test_gis_finalize.py`・`test_gis_long_period_area.py`・`test_gis_overseas_switch.py`・`test_gis_station_star.py`・`test_gis_theme_icon.py`・`test_gis_thread_safety.py`・`test_gis_wave_overlay.py`・`test_travel_time.py`・`test_wave_table_model.py`・`test_eew_wave.py`・`test_eew_wave_integration.py`・`test_estimated_intensity.py` | 遠地地震向け地図への自動切り替え・テーマ／震度アイコン・描画倍率のスレッド分離・長周期の区域塗り・P波・S波の円（走時表・描かない条件・ズーム）・推計震度分布図 |
| 強震モニタ | `test_kyoshin_decode_failure.py`・`test_kyoshin_log_filter.py`・`test_kyoshin_maintenance.py`・`test_kyoshin_notify.py`・`test_kyoshin_notify_loop.py`・`test_kyoshin_phase.py`・`test_maintenance.py` | 受信・通知の集約・揺れの強さの段階・画像のデコード失敗・通知ループのエラー処理・ログ抑制・メンテナンスモード（状態管理と `/qtl_maintenance`） |
| Web ダッシュボード | `test_dashboard_auth.py`・`test_dashboard_gis_payload.py`・`test_dashboard_logs.py`・`test_dashboard_security.py`・`test_web_static.py`・`test_estimated_web.py` | トークン認証・静的配信（許可リスト・`.env` を狙うパス探索の拒否）・秘密が返らないこと・セキュリティヘッダー・ログ閲覧 API・推計震度分布図 API・地図データ |
| Discord コマンド・設定 | `test_command_access.py`・`test_qtl_logs_command.py`・`test_status_history_view.py`・`test_runtime_settings.py`・`test_env_writer.py`・`test_channels.py` | `/qtl_status`・`/qtl_logs` の権限と表示・`/qtl_config`（再起動不要の設定変更）・`.env` の安全な書き換え・通知チャンネルの複数指定 |
| 購読通知 | `test_subscriptions.py`・`test_subscribe_cog.py` | 都道府県・震度の判定（地震情報・EEW）・保存（0600・破損時の退避・人数上限）・重複防止・ephemeral 応答と他人の設定を見せないこと・DM／メンション配信・ログに ID を出さないこと |
| 送信・Webhook・ログ・監視 | `test_discord_send.py`・`test_webhook_notify.py`・`test_webhook_event_urls.py`・`test_log_archive.py`・`test_log_mask.py`・`test_error_notify_handler.py`・`test_error_notify_queue.py`・`test_gateway_history.py`・`test_apm_expected_errors.py` | 送信の再送（nonce 固定・指数バックオフ）・Webhook 通知・ログの圧縮保存と伏せ字・ERROR ログの管理者通知・回線断時の保留とまとめ送信・ゲートウェイ切断履歴・APM の想定内エラー |
| CLI・環境・依存 | `test_env_merge.py`・`test_env_bool.py`・`test_doctor.py`・`test_dependency_audit.py`・`test_test_runner_input.py` | `--merge_env`・真偽値の綴りミス警告・`--doctor`・`--audit_deps`・CLI テストの入力 JSON |

---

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

---

## トラブルシューティング

### 火山情報が通知されない
1. `VOLCANO_CHANNEL_ID`（未設定なら `CHANNEL_ID`）と Bot の送信権限を確認する。
2. 状態を確認する（`Volcano: no change` は DEBUG レベルのログのため、`LOG_LEVEL_FILE=DEBUG` が必要）。
   ```bash
   tail -f qtlbot.log | grep -i volcano
   curl http://localhost:8080/status | jq '.monitoring.volcano'
   ```

### EEW が届かない
```bash
curl http://localhost:8080/status | jq '.eew'
# wolfx の ws_status が timeout → Wolfx WebSocket の再接続待ち
# p2p_eew の recv_count が増えていれば P2P EEW は正常
```

### 購読通知（`/qtl_notify`）が届かない
- `/qtl_notify show` で設定を確認する（対象の地域・最小震度・通知方法・対象の情報）。
- DM の場合は `/qtl_notify test` で確認する。届かなければ、サーバーのプライバシー設定で「ダイレクトメッセージを許可」にする（`show` に警告が出ていれば、直近の DM が失敗している）。
- メンションの場合は、最後にコマンドを実行したサーバーの通知チャンネルにだけ届く。
- 同じ地震・EEW イベントは、震度が上がったときだけ再通知する。津波情報・火山情報は対象外。
- 機能自体が無効でないか確認する（`SUBSCRIBE_ENABLE=false` だとコマンドも登録されない）。

### タスクが停止している
```bash
curl http://localhost:8080/status | jq '.tasks'
# "[NG] エラー停止" → Bot を再起動する
```

### USGS 地震情報が届かない
```bash
curl http://localhost:8080/status | jq '.monitoring.usgs'
# enabled が false → USGS_ENABLED=true を設定
```

### 強震モニタ画像解析検知が通知されない
1. `ENABLE_KYOSHIN=true` であること、Pillow が入っていること（`pip list | grep -i pillow`）を確認する。
2. 観測点データの取得を確認する: `grep -i KyoshinStations qtlbot.log`（取得に一度も成功していないとキャッシュ `KYOSHIN_STATIONS_CACHE_PATH` も無く、検知が実質無効になる。ネットワークと `KYOSHIN_STATIONS_SOURCE_URL` の到達性を確認）。
3. 検知の状態を確認する: `grep -i kyoshin qtlbot.log`。イベントが生成されているのに通知が来ない場合は `KYOSHIN_MIN_STATIONS_SHINDO0`／`SHINDO1`・`KYOSHIN_MIN_NOTIFY_PHASE` を確認する。特定の観測点の警告が繰り返し出るときは、機器異常としてブラックリスト化されている可能性がある（「ブラックリスト化しました」で検索）。
4. 通知設定を確認する: `KYOSHIN_NOTIFY_ENABLE`・`KYOSHIN_NOTIFY_ON_DETECT`・`KYOSHIN_NOTIFY_ON_EEW`、`KYOSHIN_RECV_*` が1つ以上有効か。EEW 通知中は検知通知が中断される。
5. 配信元（防災科研）がメンテナンス中で画像が取得できないときは、`/qtl_maintenance status` で状態を確認し、`/qtl_maintenance start`（期間は `duration` で指定）でメンテナンスモードにする。メンテナンス中は画像のリクエストを送らず、解除後に再開する。ログに「メンテナンスモード」とあれば、解除し忘れていないか確認する（`!status` にも表示される）。
6. 誤検知・未検知を後から確認したいときは `KYOSHIN_DEBUG_SAVE_IMAGE=true` にして `KYOSHIN_DEBUG_IMAGE_DIR` の画像を見る。通知が続く時間は `KYOSHIN_EVENT_TIMEOUT_SEC`（既定25）で調整する。

### メモリ・ネットワーク
- メモリ使用量は `/status` の `memory_usage_mb` や `!status` で確認できる（目安は 80〜100MB 程度。大きく超える場合は要調査）。
- API 接続エラーが続く場合は、ネットワークと各 API（気象庁・P2P・Wolfx・USGS）の稼働状況を確認する。

---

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
│   ├── discord_send.py          Discord 送信の再送ヘルパー（一時的な失敗のみ再送）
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
│   ├── ews_signal.py         EWS の AFSK 信号音の合成
│   ├── ws_helpers.py         WebSocket 自動再接続の共通ループ（切断時は接続時間をログに出す。接続できなかった場合のみ「再接続失敗 #N」）
│   ├── p2p_ws_hub.py         P2P WebSocket の一元接続・code 別配信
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

---

## ライセンス
MIT License

## 謝辞
- 気象庁（JMA）API・防災情報・地震波走時表（JMA2001A・JMA2020A/B/C。出典: 気象庁ホームページ「走時表・射出角表・速度構造データファイル」）
- Wolfx EEW 配信サービス
- P2P 地震情報
- 米国地質調査所（USGS）
- Quake.One
- [Ichihai1415/JMA-GIS-GeoJSON](https://github.com/Ichihai1415/JMA-GIS-GeoJSON)・[datasets/geo-countries](https://github.com/datasets/geo-countries)
- [ingen084/kyoshin-monitor-observation-points](https://github.com/ingen084/kyoshin-monitor-observation-points)

---

**最終更新**: 2026-12-02
**対応 Python**: 3.11+
