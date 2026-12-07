# factor-map-api

FastAPI で作る API サーバーです。Cloudflare Workers（Python Workers）にデプロイします。

## 必要なもの

- [uv](https://docs.astral.sh/uv/) 0.12.3 以上（`uv self update` で更新）
- Node.js（wrangler が内部で使用）

## セットアップ

```powershell
uv sync
```

## ローカルで起動

通常の FastAPI として起動（開発はこちらが速い）:

```powershell
uv run fastapi dev src/app/main.py
```

- API: http://127.0.0.1:8000
- ドキュメント (Swagger UI): http://127.0.0.1:8000/docs

Workers と同じ環境で起動（D1 はローカル版を使う。手順は「ローカルでのテスト」の 3）:

```powershell
uv run pywrangler dev
```

- API: http://localhost:8787

## デプロイ

初回だけ、D1 のデータベースを作ってテーブルを用意する:

```powershell
npx wrangler login
npx wrangler d1 create factor-map-db                                   # 表示された database_id を wrangler.jsonc に書く
npx wrangler d1 execute factor-map-db --remote --file=db/schema.sql    # 本番の D1 にテーブルを作る
```

デプロイ:

```powershell
uv run pywrangler deploy
```

> `wrangler.jsonc` は英語（ASCII）だけで書く。日本語を入れると pywrangler が Windows で読み込めずに止まる。

## 構成

| パス | 内容 |
|---|---|
| `src/app/` | FastAPI アプリ本体 |
| `src/worker.py` | Workers の入口（FastAPI を ASGI で公開） |
| `wrangler.jsonc` | Workers の設定 |
| `pyproject.toml` | 依存パッケージ |

## エンドポイント

| メソッド | パス | 内容 |
|---|---|---|
| GET | `/` | ヘルスチェック |
| GET | `/api/items` | 一覧 |
| GET | `/api/items/{item_id}` | 1件取得 |
| POST | `/api/items` | 追加（`{"name": "..."}`） |
| POST | `/api/v1/surveys/pre` | 利用同意＋事前アンケート（診断IDを発行） |
| POST | `/api/v1/factor-analyses` | 診断（20問の採点・保存・結果を返す） |
| POST | `/api/v1/surveys/post` | 事後アンケート |
| GET | `/api/v1/stats/hidden-map` | 診断途中の Tips「隠れもやもやマップ」の集計（認証なし。1 時間ごとに集計し直す。下記） |
| GET | `/api/v1/admin/summary?include_test=false` | 管理画面用の集計（要 `Authorization: Bearer <ADMIN_TOKEN>`）。factor-map-web の `/admin` から呼ぶ |

### 管理画面（集計 API）

- 合言葉 `ADMIN_TOKEN` を設定するまでは 503 を返し、使えない。本番は **Secret** として設定する（`wrangler.jsonc` や Git には書かない）:

```powershell
npx wrangler secret put ADMIN_TOKEN     # 長いランダムな文字列を入れる
```

- 画面は factor-map-web の `https://<web のドメイン>/admin`。合言葉を入れると表示され、3 時間ごとに自動で取り直す（タブが裏にある間は止まる）。
- 事前 ⇔ 事後の比較（`pre_post_detail`）は、事前・事後の両方に答えた同じ人どうしで集計する（全体／A群／B群、年代別）。平均の変化の 95% 信頼区間は t 分布、効果量は dz（平均の変化 ÷ 変化の標準偏差）。
- 1 回の呼び出しで D1 は `SELECT` 1 回（全行を 1 回読むだけ）。集計は Python で行う。D1 は読んだ行数で課金されるので、項目ごとに集計 SQL を流す形にはしない。
- 返すのは集計値と感想の本文だけ（`diagnosis_id` は返さない）。

### 隠れもやもやマップ（Tips 用の集計 API）

- 分類ごとに「事前アンケートで選んだ割合」「隠れ率（結果に出た人のうち事前に選んでいなかった割合）」「いちばん強く出た人数」と、隠れ型／自覚型の区分（全分類の平均で区切る）を返す。中身は `src/app/routers/stats.py` の先頭のコメント。
- 集計対象は本番データ（`is_test = 0`）で診断まで終えた人、全期間。`X-Test-Mode: 1` を付けるとテストデータも含める（本番前の画面確認用）。
- 1 時間に 1 回だけ全件を読んで集計し、`hidden_map_snapshots` に保存して使い回す。保存した集計は消さない（`diagnoses.tips_snapshot_at` から、その人が見た数字をたどれる）。
- 集計対象が 30 人未満の間は `available: false` で、分類ごとの数字は返さない。
- 画面が Tips で何を見せたかは、API-02 の `tips_variant`・`tips_snapshot_at` で受け取り、`diagnoses` に保存する。
- **既にある D1 には、デプロイの前に 1 回だけ項目を足す**（新しく作る DB は `db/schema.sql` だけでよい）:

```powershell
npx wrangler d1 execute factor-map-db --remote --file=db/migrations/20261207_hidden_map.sql
```

仕様は Box の `10_アプリ開発/API仕様書.xlsx`（API-01〜03）。テーブル定義は `db/schema.sql`。

- DB は `src/app/db.py` の `Database`（`fetch_one` / `execute`）経由で使う。どの DB を使うかは自動で決まる。

| 動かし方 | 使う DB |
|---|---|
| Workers（`pywrangler dev` / デプロイ後） | **D1**（`wrangler.jsonc` の `"binding": "DB"`） |
| `fastapi dev` | SQLite（`local.db`） |
| `pytest` | SQLite（メモリ上。テストごとに空） |
- 採点の重み（`src/app/scoring.py`）は factor-map-web の `public/questions.json`（version 2）と同じ値。**重みを直すときは両方を直し、`SCORING_VERSION` を上げる**。

> items は今はメモリ上に保持しています。Workers ではリクエスト間でデータが残らないので、今後 D1 に移行予定です。

## ローカルでのテスト

テストのやり方は3つある。**コードを直したらまず 1 を流し**、実際の値を確かめたいときに 2、本番と同じ Workers + D1 で確かめたいときに 3 を使う。

### 1. 自動テスト（pytest）

```powershell
uv run pytest                                  # 全部（約4秒）
uv run pytest -v                               # テスト名を1件ずつ表示
uv run pytest tests/test_scoring.py            # 採点ロジックだけ
uv run pytest -k post                          # 名前に post を含むテストだけ
```

- テストごとに**メモリ上の空の SQLite** を作り、`db/schema.sql` でテーブルを作ってから API を呼ぶ。ファイルは作らないので、何度流してもよい。
- テストファイル

| ファイル | 内容 |
|---|---|
| `tests/test_api.py` | 3本の API（入力チェック、DBへの保存内容、送信の順番、再送信、A群／B群） |
| `tests/test_scoring.py` | 採点（四捨五入、表示ルール、つながり） |
| `tests/test_admin.py` | 管理画面用の集計 API（合言葉、件数・分布・事前事後の集計、テストデータの除外、日本時間の日付） |
| `tests/test_db.py` | DB の選び方（D1 があれば D1）と、D1 用クラスの動き（D1 と同じ呼び方をする偽物で確認） |
| `tests/conftest.py` | テスト用の DB と、リクエストの見本（`pre_body` / `answers` / `post_body`） |

### 2. サーバーを起動して手で呼ぶ

```powershell
uv run fastapi dev src/app/main.py
```

- 起動したフォルダに `local.db`（SQLite）ができ、そこに保存される。テーブルは起動時に自動で作る。
- **Swagger UI（http://127.0.0.1:8000/docs）** を開くと、ブラウザから API を試せる（各 API の「Try it out」）。

PowerShell から呼ぶ場合（サーバーとは別のウィンドウで）:

```powershell
$base = "http://127.0.0.1:8000/api/v1"

# API-01 事前アンケート（診断IDが返る）
$pre = Invoke-RestMethod -Method Post "$base/surveys/pre" -ContentType "application/json" -Body '{"consent":true,"consent_version":"2026-11-v1","client_version":"web-0.3.0","pre_frequency":2,"pre_explain":2,"pre_relation":1,"pre_causes":[3,9],"age_group":"30s"}'
$pre

# API-02 診断（20問すべて3、Q5とQ6だけ5）
$answers = @{}; 1..20 | ForEach-Object { $answers["q{0:D2}" -f $_] = 3 }
$answers["q05"] = 5; $answers["q06"] = 5
$fa = Invoke-RestMethod -Method Post "$base/factor-analyses" -ContentType "application/json" -Body (@{ diagnosis_id = $pre.diagnosis_id; answers = $answers } | ConvertTo-Json)
$fa.shown

# API-03 事後アンケート（日本語を送るときは UTF-8 のバイト列にする。Windows PowerShell 5.1 の仕様）
$body = @{ diagnosis_id = $pre.diagnosis_id; post_explain = 4; post_relation = 4; post_fit = 5; post_discovery = 3; post_comment = "テスト" } | ConvertTo-Json
Invoke-RestMethod -Method Post "$base/surveys/post" -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
```

- エラーの中身を見るとき: `try { <上のコマンド> } catch { $_.ErrorDetails.Message }`
- テストデータとして保存したいとき: `-Headers @{ "X-Test-Mode" = "1" }` を付ける（`is_test=1` になる）

保存された中身を見る:

```powershell
uv run python -c "import sqlite3; c=sqlite3.connect('local.db'); [print(r) for r in c.execute('SELECT diagnosis_id, status, grp, is_test, shown_1, main_category_id, post_explain FROM diagnoses')]"
```

（VS Code なら拡張機能「SQLite Viewer」で `local.db` を開いても見られる）

### 3. Workers + D1（ローカル版）で動かす

本番と同じ Workers の環境で、D1 はパソコンの中のローカル版を使う。Cloudflare 上には何も作らない。

```powershell
# 初回と、db/schema.sql を変えたとき：ローカルの D1 にテーブルを作る
npx wrangler d1 execute factor-map-db --local --file=db/schema.sql

# 起動（初回はパッケージの準備で数分かかる。「Ready on http://127.0.0.1:8787」が出たら使える）
uv run pywrangler dev
```

- 呼び方は 2 と同じ。`$base` を `http://127.0.0.1:8787/api/v1` にする。
- 保存された中身を見る:

```powershell
npx wrangler d1 execute factor-map-db --local --command "SELECT diagnosis_id, status, shown_1, post_explain FROM diagnoses"
```

- データを消す: `npx wrangler d1 execute factor-map-db --local --command "DELETE FROM diagnoses"`
- ローカルの D1 のデータは `.wrangler/state/` に保存される（Git には入らない）。

### 環境変数

| 名前 | 既定値 | 内容 |
|---|---|---|
| `FORCE_TEST_MODE` | `true` | `true` の間は**全件 `is_test=1`**（テストデータ）で保存する。**検証を始めるときに `false` にする**。`false` でも、ヘッダー `X-Test-Mode: 1`（画面 URL の `?test=1`）付きの回答はテストデータになる |
| `ENABLE_GROUP_B` | `false` | `true` にすると事前アンケートで A／B をランダムに振る |
| `ADMIN_TOKEN` | （空） | 管理画面の合言葉。空の間は管理 API（`/api/v1/admin/*`）を使えない。本番は `wrangler secret put` で設定 |
| `FACTOR_MAP_SQLITE` | `local.db` | ローカルで使う SQLite ファイルのパス。D1 を使うかどうかは環境変数ではなく、Workers で動いているか（D1 のバインディングがあるか）で決まる |

**本番（Workers）では**、`FORCE_TEST_MODE`・`ENABLE_GROUP_B` を Cloudflare のダッシュボードで設定する（factor-map-api → Settings → Variables and Secrets、種類は Text）。

- 設定していなければ既定値（`FORCE_TEST_MODE=true`）になる。**検証を始める日に `FORCE_TEST_MODE` を `false` で追加する**。
- `wrangler.jsonc` の `keep_vars: true` で、デプロイしてもダッシュボードの値は消えない。
- 切り替わったかは、`?test=1` を付けずに画面を開いて事前アンケートを送り、画面上部に「テストモード」の帯が出ないことで確かめる。

ローカル（`fastapi dev`）では OS の環境変数で設定する:

```powershell
$env:FORCE_TEST_MODE = "false"        # 本番と同じ扱い（ヘッダーが無ければ is_test=0）
$env:ENABLE_GROUP_B = "true"          # B群を混ぜる
$env:FACTOR_MAP_SQLITE = "test2.db"   # 別のファイルで試す
uv run fastapi dev src/app/main.py
```

- 環境変数はそのウィンドウだけで有効。元に戻すときは `Remove-Item Env:FORCE_TEST_MODE` などで消す。

### データを消してやり直す

サーバーを止めて（Ctrl+C）、`local.db` を消す。次に起動したとき空のテーブルが作られる。

```powershell
Remove-Item local.db
```

> `db/schema.sql` を変えたときも、`local.db` を消してから起動する（`CREATE TABLE IF NOT EXISTS` なので、古いテーブルは作り直されない）。
