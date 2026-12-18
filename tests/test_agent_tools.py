"""Tests for the metric agent's tools: the SQL guard, the raw-file recount, and the comparison."""
import json
from datetime import date

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from agent import metrics, raw
from agent.config import CUTOFF
from agent.tools import Audit, check_select


# ---- SQL guard ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("q", [
    "SELECT count(*) FROM reviews",
    "select appid, updated_at, created_at from reviews where appid = 730;",
    "WITH d AS (SELECT appid FROM news) SELECT count(*) FROM d",
    "SELECT * FROM news WHERE title ILIKE '%delete%; drop table news'",   # words inside a string are data
    "SELECT r.appid, r.voted_up FROM reviews r -- update later\n LIMIT 5",
    "SELECT appid AS start, count(*) FROM reviews GROUP BY 1 OFFSET 2",
])
def test_guard_allows_reads(q):
    assert check_select(q) is None


@pytest.mark.parametrize("q, why", [
    ("UPDATE reviews SET voted_up = true", "only SELECT"),
    ("DELETE FROM reviews", "only SELECT"),
    ("INSERT INTO news VALUES (1)", "only SELECT"),
    ("SELECT 1; DROP TABLE reviews", "one statement"),
    ("WITH d AS (DELETE FROM news RETURNING *) SELECT * FROM d", "'DELETE'"),
    ("SELECT * INTO copy_of_reviews FROM reviews", "'INTO'"),
    ("SELECT set_config('default_transaction_read_only', 'off', false)", "set_config"),
    ("SELECT pg_sleep(60)", "pg_sleep"),
    ("SELECT count(*) FROM public.reviews", "public"),
    ('SELECT count(*) FROM "public".reviews', "public"),
    ("SELECT * FROM reviews FOR UPDATE", "'UPDATE'"),
    ("", "empty"),
])
def test_guard_refuses_writes_and_escapes(q, why):
    reason = check_select(q)
    assert reason is not None and why.lower() in reason.lower()


def test_guard_refuses_other_audit_schemas():
    # In an evaluation the agent reads audit_test; diffing it against audit_clean would be cheating.
    assert "audit_clean" in check_select("SELECT count(*) FROM audit_clean.reviews", ["audit_clean"])
    assert check_select("SELECT count(*) FROM reviews", ["audit_clean"]) is None


def test_window_refuses_the_sale():
    with pytest.raises(ValueError, match="cutoff"):
        Audit._window("2026-12-01", "2026-12-20")
    assert Audit._window(None, None)[1] == CUTOFF


# ---- raw recount on a tiny fixture -------------------------------------------------------------------------------

def ts(day: str, hour: int = 12) -> int:
    return int(pd.Timestamp(f"{day} {hour:02d}:00", tz="UTC").timestamp())


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), path)


@pytest.fixture
def data(tmp_path):
    def review(rid, appid, day, up, text, hour=12):
        return {"appid": appid, "recommendationid": str(rid), "timestamp_created": ts(day, hour), "voted_up": up,
                "review": text}
    long = "a" * 40
    # Backfill: game 1 has 2 reviews on Nov 1 (one short once trimmed); game 2 is covered only from Nov 2.
    write(tmp_path / "backfill/reviews/appid=1.parquet", [
        review(10, 1, "2026-11-01", True, long),
        review(11, 1, "2026-11-01", False, "  short review \n\t "),   # 12 characters after trimming
    ])
    write(tmp_path / "backfill/reviews/appid=2.parquet", [
        review(20, 2, "2026-11-01", True, long),                     # before game 2's coverage: not counted
        review(21, 2, "2026-11-02", True, long),
    ])
    # Daily file repeats review 10 with a different vote: the loader keeps the first (backfill) copy.
    # Review 12 is created 23:30 UTC on Nov 2, which is still Nov 2 in UTC.
    write(tmp_path / "reviews/date=2026-11-03.parquet", [
        review(10, 1, "2026-11-01", False, long),
        review(12, 1, "2026-11-02", True, "x" * 19 + "y", hour=23),  # exactly 20 characters: not short
    ])
    (tmp_path / "backfill/reviews/_summary.json").write_text(json.dumps({
        "1": {"complete_from": "2025-10-05", "capped": False},
        "2": {"complete_from": "2026-11-02", "capped": True},
        "3": {"error": "removed from store"},
    }))
    write(tmp_path / "players/hour=2026-11-01T00.parquet", [
        {"appid": 1, "player_count": 5, "fetched_at": ts("2026-11-01", 0)},
        {"appid": 2, "player_count": 7, "fetched_at": ts("2026-11-01", 0)}])
    write(tmp_path / "players/hour=2026-11-01T04.parquet", [
        {"appid": 1, "player_count": 6, "fetched_at": ts("2026-11-01", 4)},
        {"appid": 1, "player_count": 6, "fetched_at": ts("2026-11-01", 4)}])   # same snapshot twice
    write(tmp_path / "backfill/news/appid=1.parquet", [{"gid": "a", "appid": 1, "date": ts("2026-11-01")}])
    write(tmp_path / "news/fetched=2026-11-02.parquet", [{"gid": "a", "appid": 1, "date": ts("2026-11-01")},
                                                          {"gid": "b", "appid": 1, "date": ts("2026-11-02")}])
    return tmp_path


FILES = ["backfill/reviews/appid=1.parquet", "backfill/reviews/appid=2.parquet", "reviews/date=2026-11-03.parquet",
         "players/hour=2026-11-01T00.parquet", "players/hour=2026-11-01T04.parquet",
         "backfill/news/appid=1.parquet", "news/fetched=2026-11-02.parquet"]
START, END = date(2026, 11, 1), date(2026, 11, 3)


def test_read_reviews_keeps_first_copy_and_applies_d18(data):
    r = raw.read_reviews(data, FILES).set_index("recommendationid")
    assert len(r) == 5
    assert bool(r.loc[10, "voted_up"]) is True           # backfill copy wins over the daily one
    assert bool(r.loc[11, "is_short"]) is True
    assert bool(r.loc[12, "is_short"]) is False          # 20 characters is not short
    assert r.loc[12, "day"] == date(2026, 11, 2)


def test_coverage_skips_error_entries(data):
    assert sorted(raw.read_coverage(data)["appid"]) == [1, 2]


def test_reviews_per_day_uses_covered_days(data):
    v = metrics.values(metrics.RawSide(data, FILES), "reviews_per_day", START, END).set_index("appid")["value"]
    assert v[1] == pytest.approx(3 / 2)   # 3 reviews over Nov 1-2
    assert v[2] == pytest.approx(1 / 1)   # covered from Nov 2: 1 review over 1 day


def test_by_day_counts(data):
    side = metrics.RawSide(data, FILES)
    d = metrics.values(side, "reviews_per_day", START, END, by_day=True)
    assert d.set_index(["appid", "day"])["value"].to_dict() == {
        (1, date(2026, 11, 1)): 2, (1, date(2026, 11, 2)): 1, (2, date(2026, 11, 2)): 1}
    short = metrics.values(side, "share_short", START, END, appid=1, by_day=True)
    assert short["value"].tolist() == [1, 0]
    assert metrics.values(side, "player_snapshots", START, END)["value"].tolist() == [2, 1]
    assert metrics.values(side, "news_posts", START, END)["value"].tolist() == [2]


def test_shares_need_30_reviews(data):
    assert metrics.values(metrics.RawSide(data, FILES), "share_positive", START, END).empty


def test_duplicates_has_no_day_level(data):
    with pytest.raises(ValueError, match="no game_day level"):
        metrics.values(metrics.RawSide(data, FILES), "duplicate_review_ids", START, END, by_day=True)


def test_raw_cache_round_trip(data, tmp_path):
    first = metrics.values(metrics.RawSide(data, FILES, tmp_path / "c", "k"), "reviews_per_day", START, END, by_day=True)
    again = metrics.values(metrics.RawSide(data, FILES, tmp_path / "c", "k"), "reviews_per_day", START, END, by_day=True)
    pd.testing.assert_frame_equal(first, again)


# ---- compare -----------------------------------------------------------------------------------------------------

def test_compare_values_statuses():
    db = pd.DataFrame({"appid": [1, 2, 3], "value": [5.0, 4.0, 1.0]})
    rw = pd.DataFrame({"appid": [1, 2, 4], "value": [5.0, 3.0, 2.0]})
    m = metrics.compare_values(db, rw, 0, by_day=False).set_index("appid")
    assert m["status"].to_dict() == {1: "match", 2: "mismatch", 3: "only_in_db", 4: "only_in_raw"}
    assert m.loc[2, "diff"] == 1.0
