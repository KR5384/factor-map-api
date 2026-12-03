"""管理画面用の集計 API（GET /api/v1/admin/summary）のテスト。"""

from datetime import datetime, timezone

import pytest

from app.routers.admin import paired_item, summarize
from conftest import answers, post_body, pre_body

SUMMARY = "/api/v1/admin/summary"
TOKEN = "secret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def admin_token(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", TOKEN)


def start(client, headers=None, **over):
    return client.post("/api/v1/surveys/pre", json=pre_body(**over), headers=headers or {}).json()["diagnosis_id"]


def diagnose(client, did, **ans):
    assert client.post("/api/v1/factor-analyses", json={"diagnosis_id": did, "answers": answers(**ans)}).status_code == 200


def finish(client, did, **over):
    assert client.post("/api/v1/surveys/post", json=post_body(did, **over)).status_code == 200


# ---------------------------------------------------------------- 認証
def test_rejects_without_token(client):
    res = client.get(SUMMARY)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "UNAUTHORIZED"


def test_rejects_wrong_token(client):
    assert client.get(SUMMARY, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_disabled_when_token_not_set(client, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN")
    res = client.get(SUMMARY, headers=AUTH)
    assert res.status_code == 503
    assert res.json()["error"]["code"] == "ADMIN_DISABLED"


# ---------------------------------------------------------------- 集計
def test_empty_db(client):
    res = client.get(SUMMARY, headers=AUTH)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["totals"] == {"started": 0, "answered": 0, "completed": 0}
    assert len(body["daily"]) == 30
    assert body["last_activity_at"] is None
    assert all(s["avg"] is None for s in body["avg_scores"])
    assert body["comments"] == []


def test_counts_funnel_and_answers(client):
    a = start(client, pre_explain=2, pre_relation=1, pre_causes=[3, 9], age_group="30s")
    diagnose(client, a, q05=5, q06=5)
    finish(client, a, post_explain=4, post_relation=5, post_comment="分かった")

    b = start(client, pre_explain=4, pre_relation=3, pre_causes=[98], age_group="20s")
    diagnose(client, b)

    start(client, pre_causes=[3])  # 事前アンケートだけ

    body = client.get(SUMMARY, headers=AUTH).json()
    assert body["totals"] == {"started": 3, "answered": 2, "completed": 1}
    assert body["by_group"]["A"] == body["totals"]
    assert body["by_group"]["B"] == {"started": 0, "answered": 0, "completed": 0}

    today = body["daily"][-1]
    assert (today["started"], today["answered"], today["completed"]) == (3, 2, 1)

    causes = {c["cause_id"]: c["count"] for c in body["pre_causes"]}
    assert causes[3] == 2 and causes[9] == 1 and causes[98] == 1 and causes[99] == 0

    mains = {m["category_id"]: m["count"] for m in body["main_categories"]}
    assert mains[5] == 1 and sum(mains.values()) == 2

    assert body["distributions"]["age_group"] == {"30s": 2, "20s": 1}
    assert body["distributions"]["post_explain"] == {"4": 1}
    assert body["result_types"][0]["count"] == 1

    assert body["pre_post"] == [
        {"group": "A", "n": 1, "pre_explain": 2.0, "post_explain": 4.0, "pre_relation": 1.0, "post_relation": 5.0}
    ]
    assert [c["comment"] for c in body["comments"]] == ["分かった"]
    assert "diagnosis_id" not in body["comments"][0]


def test_test_data_is_excluded_unless_requested(client):
    start(client)
    start(client, headers={"X-Test-Mode": "1"})
    assert client.get(SUMMARY, headers=AUTH).json()["totals"]["started"] == 1
    assert client.get(SUMMARY, params={"include_test": "true"}, headers=AUTH).json()["totals"]["started"] == 2


def test_paired_item_statistics():
    rows = [{"a": pre, "b": post} for pre, post in [(1, 3), (2, 4), (3, 3), (4, 3), (2, None)]]
    item = paired_item(rows, "a", "b")
    assert item["n"] == 4  # 事後が空の人は除く
    assert (item["pre_mean"], item["post_mean"]) == (2.5, 3.25)
    assert item["change_mean"] == 0.75  # 変化は +2, +2, 0, -1
    assert item["change_sd"] == 1.5
    assert (item["ci_low"], item["ci_high"]) == (-1.64, 3.14)  # 0.75 ± 3.182 × 1.5 / 2
    assert item["effect_size"] == 0.5
    assert (item["improved"], item["same"], item["worsened"]) == (2, 1, 1)
    assert item["change_hist"]["2"] == 2 and item["change_hist"]["-1"] == 1 and item["change_hist"]["4"] == 0
    assert item["matrix"][0][2] == 1 and item["matrix"][3][2] == 1  # 1→3、4→3
    assert item["pre_dist"] == [1, 1, 1, 1, 0] and item["post_dist"] == [0, 0, 3, 1, 0]


def test_paired_item_with_too_few_people():
    assert paired_item([], "a", "b")["change_mean"] is None
    one = paired_item([{"a": 2, "b": 4}], "a", "b")
    assert one["change_mean"] == 2.0 and one["ci_low"] is None and one["effect_size"] is None


def test_pre_post_detail_by_group_and_age(client, monkeypatch):
    monkeypatch.setenv("ENABLE_GROUP_B", "false")
    a = start(client, pre_explain=2, pre_relation=2, age_group="20s")
    diagnose(client, a)
    finish(client, a, post_explain=4, post_relation=3)
    start(client, pre_explain=1)  # 事後まで進んでいない人は比較に入れない
    detail = client.get(SUMMARY, headers=AUTH).json()["pre_post_detail"]
    assert detail["all"]["n"] == detail["A"]["n"] == 1 and detail["B"]["n"] == 0
    assert detail["all"]["items"]["explain"]["change_mean"] == 2.0
    age20 = next(x for x in detail["all"]["by_age"] if x["age_group"] == "20s")
    assert age20["relation"] == {"n": 1, "pre_mean": 2.0, "post_mean": 3.0, "change_mean": 1.0}


def test_daily_uses_japan_time():
    """UTC の 15:00 以降は日本時間では翌日"""
    row = {k: None for k in ("grp", "answered_at", "post_at", "main_category_id", "result_type_id", "low_moyamoya",
                             "post_comment", "pre_frequency", "pre_explain", "pre_relation", "age_group",
                             "post_explain", "post_relation", "post_fit", "post_discovery")}
    row |= {f"score_{c:02d}": None for c in range(1, 11)}
    row |= {f"pre_cause_{c:02d}": 0 for c in range(1, 11)} | {"pre_cause_none": 0, "pre_cause_unknown": 0}
    row |= {"status": "pre_done", "grp": "A", "created_at": "2026-12-01T15:30:00Z"}
    now = datetime(2026, 12, 2, 3, 0, tzinfo=timezone.utc)  # 日本時間 12/2 12:00
    daily = {d["date"]: d["started"] for d in summarize([row], include_test=False, now=now)["daily"]}
    assert daily["2026-12-02"] == 1 and daily["2026-12-01"] == 0
