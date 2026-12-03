"""管理画面用の集計 API（factor-map-web の /admin から呼ぶ）。

- 認証：ヘッダー Authorization: Bearer <ADMIN_TOKEN>。ADMIN_TOKEN が未設定（空）の間は 503 で使えない
- DB は 1 リクエストにつき SELECT 1 回だけ読み、集計は Python で行う
  （D1 は読んだ行数で課金されるため、項目ごとに集計 SQL を流すと画面の自動更新のたびに何倍も読むことになる）
- 個人を特定する情報は返さない（diagnosis_id も返さない）。感想は本文と日時・タイプだけ返す
"""

import hmac
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, Query, Request

from app.db import Database, get_db
from app.errors import ApiError
from app.scoring import CATEGORY_IDS
from app.settings import get_setting

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

JST = timezone(timedelta(hours=9))
# 98 = どれも当てはまらない、99 = わからない
CAUSE_COLUMNS = {**{c: f"pre_cause_{c:02d}" for c in CATEGORY_IDS}, 98: "pre_cause_none", 99: "pre_cause_unknown"}
SCORE_COLUMNS = [f"score_{c:02d}" for c in CATEGORY_IDS]
PRE_ITEMS = ["pre_frequency", "pre_explain", "pre_relation", "age_group"]
POST_ITEMS = ["post_explain", "post_relation", "post_fit", "post_discovery"]
DAILY_DAYS = 30        # 日別の件数は直近 30 日分
TOP_TYPES = 10         # タイプは件数の多い順に 10 件
RECENT_COMMENTS = 50   # 感想は新しい順に 50 件

COLUMNS = [
    "status", "grp", "created_at", "answered_at", "post_at",
    *PRE_ITEMS, *CAUSE_COLUMNS.values(),
    *SCORE_COLUMNS, "main_category_id", "result_type_id", "low_moyamoya",
    *POST_ITEMS, "post_comment",
]


def require_admin(request: Request, authorization: str | None = Header(default=None)) -> None:
    token = get_setting(request, "ADMIN_TOKEN").strip()
    if not token:
        raise ApiError(503, "ADMIN_DISABLED", "管理画面は無効です（ADMIN_TOKEN が設定されていません）")
    given = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(given.encode(), token.encode()):
        raise ApiError(401, "UNAUTHORIZED", "合言葉が違います")


@router.get("/summary", dependencies=[Depends(require_admin)])
async def get_summary(include_test: bool = Query(default=False), db: Database = Depends(get_db)):
    where = "" if include_test else " WHERE is_test = 0"
    rows = await db.fetch_all(f"SELECT {', '.join(COLUMNS)} FROM diagnoses{where}")
    return summarize(rows, include_test=include_test, now=datetime.now(timezone.utc))


# ---------------------------------------------------------------- 集計
def _jst_date(ts: str | None) -> str | None:
    """'2026-11-30T16:00:00Z'（UTC）→ '2026-12-01'（日本時間の日付）"""
    if not ts:
        return None
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(JST).date().isoformat()


def _avg(values: list) -> float | None:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _counts(rows: list[dict], col: str) -> dict[str, int]:
    return dict(Counter(str(r[col]) for r in rows if r[col] is not None))


def summarize(rows: list[dict], *, include_test: bool, now: datetime) -> dict:
    answered = [r for r in rows if r["status"] in ("answered", "completed")]
    completed = [r for r in rows if r["status"] == "completed"]

    def funnel(rs: list[dict]) -> dict:
        return {
            "started": len(rs),
            "answered": sum(r["status"] in ("answered", "completed") for r in rs),
            "completed": sum(r["status"] == "completed" for r in rs),
        }

    # 日別（日本時間）。各段階に進んだ日で数える
    today = now.astimezone(JST).date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(DAILY_DAYS - 1, -1, -1)]
    per_day = {d: {"date": d, "started": 0, "answered": 0, "completed": 0} for d in days}
    for r in rows:
        for key, col in (("started", "created_at"), ("answered", "answered_at"), ("completed", "post_at")):
            d = _jst_date(r[col])
            if d in per_day:
                per_day[d][key] += 1

    # 事前→事後の変化（事後まで答えた人だけ。群ごと）
    pre_post = []
    for grp in ("A", "B"):
        rs = [r for r in completed if r["grp"] == grp]
        if not rs:
            continue
        pre_post.append({
            "group": grp,
            "n": len(rs),
            "pre_explain": _avg([r["pre_explain"] for r in rs]),
            "post_explain": _avg([r["post_explain"] for r in rs]),
            "pre_relation": _avg([r["pre_relation"] for r in rs]),
            "post_relation": _avg([r["post_relation"] for r in rs]),
        })

    comments = sorted(
        (r for r in completed if (r["post_comment"] or "").strip()),
        key=lambda r: r["post_at"] or "",
        reverse=True,
    )[:RECENT_COMMENTS]

    last = max((ts for r in rows for ts in (r["created_at"], r["answered_at"], r["post_at"]) if ts), default=None)

    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "include_test": include_test,
        "last_activity_at": last,
        "totals": funnel(rows),
        "by_group": {g: funnel([r for r in rows if r["grp"] == g]) for g in ("A", "B")},
        "daily": list(per_day.values()),
        "main_categories": [
            {"category_id": c, "count": sum(r["main_category_id"] == c for r in answered)} for c in CATEGORY_IDS
        ],
        "avg_scores": [
            {"category_id": c, "avg": _avg([r[f"score_{c:02d}"] for r in answered])} for c in CATEGORY_IDS
        ],
        "low_moyamoya": sum(bool(r["low_moyamoya"]) for r in answered),
        "result_types": [
            {"result_type_id": t, "count": n}
            for t, n in Counter(r["result_type_id"] for r in answered if r["result_type_id"]).most_common(TOP_TYPES)
        ],
        "pre_causes": [{"cause_id": c, "count": sum(bool(r[col]) for r in rows)} for c, col in CAUSE_COLUMNS.items()],
        "distributions": {
            **{col: _counts(rows, col) for col in PRE_ITEMS},
            **{col: _counts(completed, col) for col in POST_ITEMS},
        },
        "pre_post": pre_post,
        "comments": [
            {
                "post_at": r["post_at"],
                "group": r["grp"],
                "main_category_id": r["main_category_id"],
                "result_type_id": r["result_type_id"],
                "comment": r["post_comment"],
            }
            for r in comments
        ],
    }
