"""診断の途中に出す Tips「みんなの隠れもやもやマップ」の集計 API。

GET /api/v1/stats/hidden-map
- 分類ごとに「事前アンケートで選んだ割合」「隠れ率」「いちばん強く出た人数」を返す
  - 事前に選んだ割合 = pre_cause_XX = 1 の人数 ÷ 集計対象の人数
  - 隠れ率           = shown_1〜3 にその分類がある人のうち、pre_cause_XX = 0 の人の割合
  - いちばん強く出た = main_category_id がその分類の人数
- 隠れ型／自覚型は、全分類の平均で区切る（固定の線にしない）
  - 隠れ型：事前に選んだ割合が平均より低く、隠れ率が平均以上
  - 自覚型：事前に選んだ割合が平均以上で、隠れ率が平均より低い
- 集計対象：本番データ（is_test = 0）で、診断まで終えた人（answered / completed）。期間は全期間
  - ヘッダー X-Test-Mode: 1 のときはテストデータも含める（本番前の画面確認用。保存先を分ける）
- 集計は 1 時間に 1 回だけ行い、結果を hidden_map_snapshots に保存して使い回す
  （D1 は読んだ行数で課金される。診断のたびに全件を読まないようにするため）
  保存した集計は消さずに残し、diagnoses.tips_snapshot_at から「その人が見た数字」をたどれるようにする
- 集計対象が MIN_PEOPLE 人未満のときは available = false にし、分類ごとの数字は返さない
- 個人を特定する情報は返さない
"""

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header

from app.db import Database, get_db
from app.scoring import CATEGORY_IDS

router = APIRouter(prefix="/api/v1/stats", tags=["stats"])

CACHE_SECONDS = 60 * 60  # 集計を使い回す時間（1 時間）
MIN_PEOPLE = 30          # これより少ない間は図を出さない
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

PRE_COLUMNS = [f"pre_cause_{c:02d}" for c in CATEGORY_IDS]
SHOWN_COLUMNS = ["shown_1", "shown_2", "shown_3"]
COLUMNS = [*PRE_COLUMNS, *SHOWN_COLUMNS, "main_category_id"]


def _scope(x_test_mode: str | None) -> str:
    return "test" if x_test_mode == "1" else "prod"


@router.get("/hidden-map")
async def get_hidden_map(x_test_mode: str | None = Header(default=None), db: Database = Depends(get_db)):
    return await load_hidden_map(db, _scope(x_test_mode), datetime.now(timezone.utc))


async def load_hidden_map(db: Database, scope: str, now: datetime) -> dict:
    latest = await db.fetch_one(
        "SELECT generated_at, body FROM hidden_map_snapshots WHERE scope = ? ORDER BY generated_at DESC LIMIT 1",
        [scope],
    )
    if latest is not None:
        generated = datetime.strptime(latest["generated_at"], TS_FORMAT).replace(tzinfo=timezone.utc)
        if now - generated < timedelta(seconds=CACHE_SECONDS):
            return json.loads(latest["body"])

    where = "status IN ('answered', 'completed')" + ("" if scope == "test" else " AND is_test = 0")
    rows = await db.fetch_all(f"SELECT {', '.join(COLUMNS)} FROM diagnoses WHERE {where}")
    body = summarize_hidden_map(rows, now=now)
    # 同時に集計したときは先に保存した方を残す（中身は同じ）
    await db.execute(
        "INSERT OR IGNORE INTO hidden_map_snapshots (scope, generated_at, body) VALUES (?, ?, ?)",
        [scope, body["generated_at"], json.dumps(body, ensure_ascii=False)],
    )
    return body


def _pct(num: int, den: int) -> float | None:
    return round(num / den * 100, 1) if den else None


def summarize_hidden_map(rows: list[dict], *, now: datetime) -> dict:
    people = len(rows)
    base = {
        "generated_at": now.strftime(TS_FORMAT),
        "people": people,
        "min_people": MIN_PEOPLE,
    }
    if people < MIN_PEOPLE:
        return {**base, "available": False, "mean_pre_rate": None, "mean_hidden_rate": None, "categories": []}

    categories = []
    for c in CATEGORY_IDS:
        pre_col = f"pre_cause_{c:02d}"
        shown = [r for r in rows if c in (r[col] for col in SHOWN_COLUMNS)]
        hidden = sum(1 for r in shown if not r[pre_col])
        pre_count = sum(1 for r in rows if r[pre_col])
        categories.append({
            "category_id": c,
            "pre_count": pre_count,
            "pre_rate": _pct(pre_count, people),
            "shown_count": len(shown),
            "hidden_count": hidden,
            "hidden_rate": _pct(hidden, len(shown)),  # 結果に一度も出ていなければ None
            "main_count": sum(1 for r in rows if r["main_category_id"] == c),
            "zone": None,
        })

    # 平均は、結果に出たことがある（隠れ率がある）分類だけで取る
    plotted = [cat for cat in categories if cat["hidden_rate"] is not None]
    mean_pre = round(sum(cat["pre_rate"] for cat in plotted) / len(plotted), 1) if plotted else None
    mean_hidden = round(sum(cat["hidden_rate"] for cat in plotted) / len(plotted), 1) if plotted else None
    for cat in plotted:
        if cat["pre_rate"] < mean_pre and cat["hidden_rate"] >= mean_hidden:
            cat["zone"] = "hidden"
        elif cat["pre_rate"] >= mean_pre and cat["hidden_rate"] < mean_hidden:
            cat["zone"] = "aware"

    return {**base, "available": True, "mean_pre_rate": mean_pre, "mean_hidden_rate": mean_hidden,
            "categories": categories}
