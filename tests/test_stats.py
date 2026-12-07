"""隠れもやもやマップの集計 API（GET /api/v1/stats/hidden-map）と Tips の記録のテスト。"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.routers import stats
from app.routers.stats import load_hidden_map, summarize_hidden_map
from conftest import answers, pre_body

URL = "/api/v1/stats/hidden-map"
NOW = datetime(2026, 12, 7, 3, 0, 0, tzinfo=timezone.utc)


def row(pre=(), shown=(), main=None):
    """集計に使う列だけを持つ 1 人分。pre = 事前に選んだ分類、shown = 結果に表示した分類"""
    r = {f"pre_cause_{c:02d}": int(c in pre) for c in range(1, 11)}
    padded = list(shown) + [None] * (3 - len(shown))
    r.update({"shown_1": padded[0], "shown_2": padded[1], "shown_3": padded[2], "main_category_id": main})
    return r


def insert(db, n=1, *, pre=(), shown=(), main=None, is_test=0, status="answered"):
    for _ in range(n):
        r = row(pre, shown, main)
        cols = {"diagnosis_id": f"id-{insert.seq}", "status": status, "is_test": is_test,
                "consent_version": "v", "client_version": "v", "created_at": "2026-12-01T00:00:00Z", **r}
        insert.seq += 1
        db.conn.execute(
            f"INSERT INTO diagnoses ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", list(cols.values())
        )
    db.conn.commit()


insert.seq = 0


def cat(body, c):
    return next(x for x in body["categories"] if x["category_id"] == c)


# ---------------------------------------------------------------- 集計（純粋関数）
def test_not_available_below_min_people():
    body = summarize_hidden_map([row()] * 29, now=NOW)
    assert body["available"] is False
    assert body["people"] == 29
    assert body["categories"] == []  # 少人数の数字は返さない


def test_rates_and_counts():
    rows = (
        [row(pre=[1], shown=[1], main=1)] * 20      # 分類1：選んで、結果にも出た
        + [row(pre=[], shown=[10, 1], main=10)] * 6  # 分類10：選んでいないのに出た（分類1も出たが選んでいない）
        + [row(pre=[10], shown=[10], main=10)] * 4   # 分類10：選んで出た
    )
    body = summarize_hidden_map(rows, now=NOW)
    assert body["available"] is True
    assert body["people"] == 30
    assert body["generated_at"] == "2026-12-07T03:00:00Z"

    c10 = cat(body, 10)
    assert c10["pre_count"] == 4 and c10["pre_rate"] == 13.3
    assert c10["shown_count"] == 10 and c10["hidden_count"] == 6 and c10["hidden_rate"] == 60.0
    assert c10["main_count"] == 10

    c1 = cat(body, 1)
    assert c1["pre_rate"] == 66.7
    assert c1["shown_count"] == 26 and c1["hidden_rate"] == 23.1

    # 一度も結果に出ていない分類は隠れ率なし・区分なし
    c5 = cat(body, 5)
    assert c5["hidden_rate"] is None and c5["zone"] is None


def test_zones_split_by_mean():
    rows = (
        [row(pre=[1], shown=[1], main=1)] * 20
        + [row(pre=[], shown=[10, 1], main=10)] * 6
        + [row(pre=[10], shown=[10], main=10)] * 4
    )
    body = summarize_hidden_map(rows, now=NOW)
    # 平均は結果に出た分類（1 と 10）だけで取る
    assert body["mean_pre_rate"] == 40.0       # (66.7 + 13.3) / 2
    assert body["mean_hidden_rate"] == pytest.approx(41.55, abs=0.06)  # (23.1 + 60.0) / 2、小数1桁に丸める
    assert cat(body, 10)["zone"] == "hidden"   # 選ばれにくく、隠れ率が高い
    assert cat(body, 1)["zone"] == "aware"     # 選ばれやすく、隠れ率が低い


# ---------------------------------------------------------------- API
def test_api_uses_only_real_finished_diagnoses(client, db):
    insert(db, 30, pre=[1], shown=[1], main=1)
    insert(db, 5, pre=[2], shown=[2], main=2, is_test=1)          # テストデータ
    insert(db, 5, pre=[3], shown=[], main=None, status="pre_done")  # 診断まで終えていない
    body = client.get(URL).json()
    assert body["available"] is True
    assert body["people"] == 30
    assert cat(body, 2)["main_count"] == 0


def test_api_test_mode_includes_test_data(client, db):
    insert(db, 30, pre=[1], shown=[1], main=1, is_test=1)
    assert client.get(URL).json()["available"] is False
    body = client.get(URL, headers={"X-Test-Mode": "1"}).json()
    assert body["available"] is True and body["people"] == 30


def test_api_reuses_snapshot_within_an_hour(db):
    insert(db, 30, pre=[1], shown=[1], main=1)
    first = asyncio.run(load_hidden_map(db, "prod", NOW))
    insert(db, 10, pre=[2], shown=[2], main=2)

    # 1 時間以内は保存した集計を返す（新しい回答はまだ入らない）
    cached = asyncio.run(load_hidden_map(db, "prod", NOW + timedelta(minutes=59)))
    assert cached == first and cached["people"] == 30

    # 1 時間たったら集計し直し、前の集計も残す
    fresh = asyncio.run(load_hidden_map(db, "prod", NOW + timedelta(hours=1)))
    assert fresh["people"] == 40
    saved = db.conn.execute("SELECT generated_at FROM hidden_map_snapshots ORDER BY generated_at").fetchall()
    assert [r[0] for r in saved] == ["2026-12-07T03:00:00Z", "2026-12-07T04:00:00Z"]


def test_snapshot_body_is_the_response(db):
    insert(db, 30, pre=[1], shown=[1], main=1)
    body = asyncio.run(load_hidden_map(db, "prod", NOW))
    saved = db.conn.execute("SELECT body FROM hidden_map_snapshots").fetchone()[0]
    assert json.loads(saved) == body


def test_d1_reads_all_rows_only_when_cache_is_old():
    """D1 は読んだ行数で課金される。1 時間以内の呼び出しでは保存した集計 1 行しか読まない。"""
    from app.db import D1Database
    from test_db import FakeD1

    fake = FakeD1()
    insert(fake.sqlite, 30, pre=[1], shown=[1], main=1)
    d1 = D1Database(fake)
    asyncio.run(load_hidden_map(d1, "prod", NOW))
    assert [k for k, _ in fake.calls] == ["first", "all", "run"]  # 集計して保存

    fake.calls.clear()
    asyncio.run(load_hidden_map(d1, "prod", NOW + timedelta(minutes=30)))
    assert [k for k, _ in fake.calls] == ["first"]  # 保存した集計を読むだけ


def test_min_people_constant():
    assert stats.MIN_PEOPLE == 30
    assert stats.CACHE_SECONDS == 3600


# ---------------------------------------------------------------- Tips の記録（API-02）
def start(client):
    return client.post("/api/v1/surveys/pre", json=pre_body()).json()["diagnosis_id"]


def test_factor_analysis_saves_tips(client, db):
    did = start(client)
    res = client.post("/api/v1/factor-analyses", json={
        "diagnosis_id": did, "answers": answers(),
        "tips_variant": "aware", "tips_snapshot_at": "2026-12-07T03:00:00Z",
    })
    assert res.status_code == 200, res.text
    saved = db.conn.execute(
        "SELECT tips_variant, tips_snapshot_at FROM diagnoses WHERE diagnosis_id = ?", [did]
    ).fetchone()
    assert tuple(saved) == ("aware", "2026-12-07T03:00:00Z")


def test_factor_analysis_without_tips_saves_null(client, db):
    did = start(client)
    assert client.post("/api/v1/factor-analyses", json={"diagnosis_id": did, "answers": answers()}).status_code == 200
    saved = db.conn.execute("SELECT tips_variant, tips_snapshot_at FROM diagnoses").fetchone()
    assert tuple(saved) == (None, None)


@pytest.mark.parametrize("over", [{"tips_variant": "unknown"}, {"tips_snapshot_at": "2026/12/07"}])
def test_factor_analysis_rejects_bad_tips(client, over):
    did = start(client)
    res = client.post("/api/v1/factor-analyses", json={"diagnosis_id": did, "answers": answers(), **over})
    assert res.status_code == 400
