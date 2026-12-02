# セットアップ（詳細）

README の「クイックスタート」の詳細版です。必須・任意パッケージ、`.env` の手動作成、`--merge_env`・`--check_env` の挙動を載せています。

[← README に戻る](../README.md)

---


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
通知先のテキストチャンネルを作り、ID を `.env` に設定する。ID は Discord の設定「詳細設定」で「開発者モード」を ON にし、チャンネルを右クリック（スマホは長押し）→「IDをコピー」で取得する。未設定のチャンネルはすべて `CHANNEL_ID` にフォールバックする（詳細は [環境変数リファレンス](configuration.md) の Discord 設定）。

### 4. 起動
```bash
python3 bot.py
```
