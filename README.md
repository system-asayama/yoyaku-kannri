# yoyaku-kannri（予約管理）

お店・教室・サロンなどで使う、スタッフ向けの予約管理アプリです。
Flask + PostgreSQL（Docker Compose）で動きます。

## できること（MVP）

| 分類 | 内容 |
|---|---|
| 予約 | 登録・変更・キャンセル。お客様・担当者・メニュー・日時・料金・メモを記録 |
| カレンダー | 日（担当者ごとの時間割）・週・月の表示。空き枠を押すとその時間で予約を追加 |
| ダブルブッキング防止 | 同じ担当者で時間が重なる予約は登録できない（キャンセル済みは除く） |
| 営業時間・休業日 | 曜日ごとの営業時間と臨時休業日。時間外・休業日には予約できない |
| メニュー | 所要時間と料金を登録。予約時に終了時刻と料金を自動で入れる |
| お客様 | 名前・フリガナ・電話・メール・メモと予約履歴、来店回数・無断キャンセル回数 |
| ステータス | 仮予約 → 確定 → 来店済み ／ キャンセル ／ 無断キャンセル |
| ログイン | スタッフと管理者。管理者だけが、ユーザー管理・予約の削除・時間外や重複の強制登録をできる |

「担当者」にはスタッフのほか、部屋・席・設備なども登録できます。

## 起動

```bash
SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))') docker compose up -d --build
```

http://localhost:8080 を開くと、最初に管理者アカウントの作成画面が出ます。
そのあと「設定」でメニュー・担当者・営業時間を登録してから予約を入れてください。

ポートは `WEB_PORT=8090 docker compose up` のように変えられます。

### 環境変数

| 名前 | 説明 |
|---|---|
| `DATABASE_URL` | データベースの接続先（未設定なら SQLite の `yoyaku.db`） |
| `SECRET_KEY` | ログイン状態を守る秘密鍵。**本番では必ず長いランダムな値にする** |
| `APP_TIMEZONE` | 日付の基準にするタイムゾーン（既定 `Asia/Tokyo`） |

## 開発

```bash
pip install -r requirements-dev.txt
python app.py          # SQLite で http://localhost:8000
python -m pytest       # テスト
```

## 構成

```
app.py                 gunicorn の起動口
yoyaku/__init__.py     アプリの組み立て・ログイン確認・CSRF 対策
yoyaku/models.py       データモデル
yoyaku/services.py     予約ルール（営業時間・休業日・重複）の確認
yoyaku/views.py        画面とルーティング
yoyaku/templates/      画面（Jinja2）
yoyaku/static/         スタイル
tests/                 テスト
```

テーブルは起動時に自動で作ります（`db.create_all()`）。
今後テーブルの形を変えるときは Flask-Migrate（Alembic）の導入をおすすめします。
