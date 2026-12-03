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


# ---------------------------------------------------------------- 事前 ⇔ 事後（同じ人の回答どうしで比べる）
PAIRED_ITEMS = {"explain": ("pre_explain", "post_explain"), "relation": ("pre_relation", "post_relation")}
AGE_GROUPS = ["20s", "30s", "40s", "50plus", "no_answer", None]  # None = 年代を選ばなかった（任意項目）
SCALE = range(1, 6)

# t 分布の 97.5% 点（自由度 1〜30）。31 以上は 40/60/120 の値から近い方、それより大きければ 1.96
_T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131,
         2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]


def _t975(df: int) -> float:
    if df <= 30:
        return _T975[df - 1]
    return 2.021 if df <= 40 else 2.000 if df <= 60 else 1.980 if df <= 120 else 1.960


def _round(v: float | None, digits: int = 2) -> float | None:
    return None if v is None else round(v, digits)


def paired_item(rows: list[dict], pre_col: str, post_col: str) -> dict:
    """1 項目分の事前・事後の比較。事前・事後の両方に答えた人だけを使う。"""
    pairs = [(r[pre_col], r[post_col]) for r in rows if r[pre_col] is not None and r[post_col] is not None]
    n = len(pairs)
    diffs = [post - pre for pre, post in pairs]
    mean = sum(diffs) / n if n else None
    sd = (sum((d - mean) ** 2 for d in diffs) / (n - 1)) ** 0.5 if n >= 2 else None
    half = _t975(n - 1) * sd / n ** 0.5 if sd is not None else None
    return {
        "n": n,
        "pre_mean": _round(sum(p for p, _ in pairs) / n) if n else None,
        "post_mean": _round(sum(q for _, q in pairs) / n) if n else None,
        "change_mean": _round(mean),
        "change_sd": _round(sd),
        # 平均の変化の 95% 信頼区間（t 分布）。人数が少ないうちは幅が広くなる
        "ci_low": _round(mean - half) if half is not None else None,
        "ci_high": _round(mean + half) if half is not None else None,
        # 効果量 dz（平均の変化 ÷ 変化の標準偏差）。目安 0.2 小・0.5 中・0.8 大
        "effect_size": _round(mean / sd) if sd else None,
        "improved": sum(d > 0 for d in diffs),
        "same": sum(d == 0 for d in diffs),
        "worsened": sum(d < 0 for d in diffs),
        "change_hist": {str(k): diffs.count(k) for k in range(-4, 5)},
        # matrix[事前-1][事後-1] = 人数
        "matrix": [[sum(1 for p, q in pairs if p == a and q == b) for b in SCALE] for a in SCALE],
        "pre_dist": [sum(1 for p, _ in pairs if p == v) for v in SCALE],
        "post_dist": [sum(1 for _, q in pairs if q == v) for v in SCALE],
    }


def pre_post_detail(completed: list[dict]) -> dict:
    def block(rs: list[dict]) -> dict:
        return {
            "n": len(rs),
            "items": {key: paired_item(rs, *cols) for key, cols in PAIRED_ITEMS.items()},
            "by_age": [
                {
                    "age_group": age,
                    **{key: {k: v for k, v in paired_item([r for r in rs if r["age_group"] == age], *cols).items()
                             if k in ("n", "pre_mean", "post_mean", "change_mean")}
                       for key, cols in PAIRED_ITEMS.items()},
                }
                for age in AGE_GROUPS
            ],
        }

    return {
        "all": block(completed),
        "A": block([r for r in completed if r["grp"] == "A"]),
        "B": block([r for r in completed if r["grp"] == "B"]),
    }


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
        "pre_post_detail": pre_post_detail(completed),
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
