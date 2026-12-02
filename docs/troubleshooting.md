# トラブルシューティング（詳細）

README の「トラブルシューティング」の詳細版です。

[← README に戻る](../README.md)

---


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
