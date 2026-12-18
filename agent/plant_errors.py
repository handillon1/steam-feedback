"""Step 3: build audit_test, a copy of audit_clean with known errors planted in the database side only.

    python -m agent.plant_errors              # seed 20261218
    python -m agent.plant_errors --seed 7

Run as the admin user (DATABASE_URL), after agent.snapshot has built audit_clean. The raw files are not touched, so
every planted error is a place where the database and the raw files disagree. Writes:
- schema audit_test and agent/snapshots/audit_test.json (same raw files as audit_clean);
- agent/eval/answer_key.json: each error's type, expected cause, game, day and rows changed, plus which metrics'
  compare tool shows it (checked by running the tools on the planted copy, so every error is known to be findable).

The agent never sees the answer key: its tools read only the audit schema and the raw data files, and run_sql refuses
every schema but the one being audited, so it can't diff audit_test against audit_clean either.

Design (fixed before any planted run):
- 14 errors, 7 kinds x {large, small}: the plan's six kinds plus flipped is_short flags. Small ones change a single row.
- Every error in a different game, on a covered day from 2026-10-08 to 2026-12-14 (a date shift moves rows one day
  later, so it must land inside the window ending 2026-12-17). No game gets two errors, so effects never overlap.
- Games and days are drawn at random with a fixed seed.
"""
import argparse
import json
import os
import random
from datetime import date, timedelta

import psycopg
from dotenv import load_dotenv
from psycopg import sql

from agent.config import AGENT_DIR, SNAPSHOTS
from agent.snapshot import copy_schema, write_manifest

SOURCE, TARGET = "audit_clean", "audit_test"
SEED = 20261218
FIRST_DAY, LAST_DAY = date(2026, 10, 8), date(2026, 12, 14)   # inclusive; a shift lands on 2026-12-15 at the latest
BIG = 10              # rows changed by a large review error (and the minimum rows that day)
KEY_PATH = AGENT_DIR / "eval" / "answer_key.json"

# kind -> (table, expected cause, metrics it should move)
KINDS = {
    "duplicate_reviews": ("reviews", "extra_rows",
                          ["reviews_per_day", "share_positive", "share_short", "duplicate_review_ids"]),
    "delete_reviews": ("reviews", "missing_rows", ["reviews_per_day", "share_positive", "share_short"]),
    "shift_reviews": ("reviews", "wrong_date", ["reviews_per_day", "share_positive", "share_short"]),
    "flip_voted_up": ("reviews", "wrong_value", ["share_positive"]),
    "flip_is_short": ("reviews", "wrong_value", ["share_short"]),
    "delete_snapshots": ("player_snapshots", "missing_rows", ["player_snapshots"]),
    "duplicate_news": ("news", "extra_rows", ["news_posts"]),
}
DAY = "(created_at AT TIME ZONE 'UTC')::date"


def review_days(conn, min_n: int | None = None, max_n: int | None = None) -> list[tuple[int, date, int]]:
    """(appid, day, reviews) for covered game-days in the planting range, filtered by that day's review count."""
    rows = conn.execute(f"""
        SELECT r.appid, {DAY} AS day, count(*) FROM {TARGET}.reviews r JOIN {TARGET}.review_coverage c USING (appid)
        WHERE r.created_at >= greatest(%s::date, c.complete_from)::timestamp AT TIME ZONE 'UTC'
          AND r.created_at <  %s::date::timestamp AT TIME ZONE 'UTC'
        GROUP BY 1, 2 ORDER BY 1, 2""", (FIRST_DAY, LAST_DAY + timedelta(days=1))).fetchall()
    return [r for r in rows if (min_n is None or r[2] >= min_n) and (max_n is None or r[2] <= max_n)]


def pick(rng: random.Random, candidates: list, used: set[int]):
    """A random candidate whose game hasn't had an error yet."""
    pool = [c for c in candidates if c[0] not in used]
    choice = rng.choice(pool)
    used.add(choice[0])
    return choice


def ids_of_day(conn, appid: int, day: date, n: int, rng: random.Random) -> list[int]:
    """n random recommendationids of the game's reviews that UTC day."""
    ids = [r[0] for r in conn.execute(f"SELECT recommendationid FROM {TARGET}.reviews WHERE appid = %s AND {DAY} = %s"
                                      " ORDER BY recommendationid", (appid, day))]
    return sorted(rng.sample(ids, n))


def plant(conn, rng: random.Random) -> list[dict]:
    used: set[int] = set()
    big_days, small_days = review_days(conn, min_n=BIG), review_days(conn, max_n=3)
    key = []

    def add(kind, size, appid, day, rows, how):
        table, cause, moves = KINDS[kind]
        key.append({"id": f"E{len(key) + 1:02d}", "kind": kind, "size": size, "table": table, "cause": cause,
                    "appid": int(appid), "day": day.isoformat(), "rows": rows, "how": how,
                    "expected_metrics": moves})

    t = sql.Identifier(TARGET)
    for size in ("large", "small"):
        # duplicate_reviews: copy rows of one game-day (all of them, or one)
        appid, day, n = pick(rng, big_days, used)
        ids = ids_of_day(conn, appid, day, n if size == "large" else 1, rng)
        conn.execute(sql.SQL("INSERT INTO {}.reviews SELECT * FROM {}.reviews WHERE recommendationid = ANY(%s)")
                     .format(t, t), (ids,))
        add("duplicate_reviews", size, appid, day, len(ids), f"inserted a second copy of {len(ids)} reviews")

        # delete_reviews: remove a whole game-day (a busy day, or a day with 1-3 reviews)
        appid, day, n = pick(rng, big_days if size == "large" else small_days, used)
        conn.execute(sql.SQL("DELETE FROM {}.reviews WHERE appid = %s AND " + DAY + " = %s").format(t), (appid, day))
        add("delete_reviews", size, appid, day, n, f"deleted all {n} reviews of the day")

        # shift_reviews: move rows one day later (all of the day, or one)
        appid, day, n = pick(rng, big_days, used)
        ids = ids_of_day(conn, appid, day, n if size == "large" else 1, rng)
        conn.execute(sql.SQL("UPDATE {}.reviews SET created_at = created_at + interval '1 day'"
                             " WHERE recommendationid = ANY(%s)").format(t), (ids,))
        add("shift_reviews", size, appid, day, len(ids), f"moved {len(ids)} reviews to the next day")

        # flip_voted_up / flip_is_short: same rows, opposite flag
        for kind, col in (("flip_voted_up", "voted_up"), ("flip_is_short", "is_short")):
            appid, day, n = pick(rng, big_days, used)
            ids = ids_of_day(conn, appid, day, BIG if size == "large" else 1, rng)
            conn.execute(sql.SQL("UPDATE {}.reviews SET {} = NOT {} WHERE recommendationid = ANY(%s)")
                         .format(t, sql.Identifier(col), sql.Identifier(col)), (ids,))
            add(kind, size, appid, day, len(ids), f"flipped {col} on {len(ids)} reviews")

        # delete_snapshots: a whole game-day of player snapshots, or one snapshot
        snap_days = conn.execute(sql.SQL(
            "SELECT appid, (fetched_at AT TIME ZONE 'UTC')::date, count(*) FROM {}.player_snapshots "
            "WHERE fetched_at >= %s AND fetched_at < %s GROUP BY 1, 2 HAVING count(*) >= 2 ORDER BY 1, 2").format(t),
            (FIRST_DAY, LAST_DAY + timedelta(days=1))).fetchall()
        appid, day, n = pick(rng, snap_days, used)
        if size == "large":
            conn.execute(sql.SQL("DELETE FROM {}.player_snapshots WHERE appid = %s AND "
                                 "(fetched_at AT TIME ZONE 'UTC')::date = %s").format(t), (appid, day))
            add("delete_snapshots", size, appid, day, n, f"deleted all {n} snapshots of the day")
        else:
            conn.execute(sql.SQL("DELETE FROM {}.player_snapshots WHERE ctid = (SELECT min(ctid) FROM "
                                 "{}.player_snapshots WHERE appid = %s AND (fetched_at AT TIME ZONE 'UTC')::date = %s)")
                         .format(t, t), (appid, day))
            add("delete_snapshots", size, appid, day, 1, f"deleted 1 of the day's {n} snapshots")

        # duplicate_news: copy one post (both sizes change one row; news days rarely have more than one post)
        posts = conn.execute(sql.SQL(
            "SELECT appid, (posted_at AT TIME ZONE 'UTC')::date, gid FROM {}.news WHERE posted_at >= %s "
            "AND posted_at < %s ORDER BY 1, 2, 3").format(t), (FIRST_DAY, LAST_DAY + timedelta(days=1))).fetchall()
        appid, day, gid = pick(rng, posts, used)
        conn.execute(sql.SQL("INSERT INTO {}.news SELECT * FROM {}.news WHERE gid = %s").format(t, t), (gid,))
        add("duplicate_news", size, appid, day, 1, "inserted a second copy of 1 news post")
    return key


def visible_in(key: list[dict]) -> None:
    """Record, per error, which metrics' game_day compare shows a difference on its day (or, for a shift, the day
    after). Uses the agent's own tools as agent_ro, so it checks exactly what the agent can see."""
    from agent import metrics
    from agent.tools import Audit
    audit = Audit(TARGET)
    try:
        for e in key:
            day = date.fromisoformat(e["day"])
            days = {e["day"], (day + timedelta(days=1)).isoformat()} if e["kind"] == "shift_reviews" else {e["day"]}
            seen = []
            for m, spec in metrics.METRICS.items():
                r = audit.compare(m, appid=e["appid"], by_day="game_day" in spec["levels"])
                diffs = r.get("differences", [])
                if any(d.get("day") in days or d.get("day") is None for d in diffs):
                    seen.append(m)
            e["visible_in"] = seen
    finally:
        audit.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()
    load_dotenv()
    source_manifest = SNAPSHOTS / f"{SOURCE}.json"
    if not source_manifest.exists():
        raise SystemExit(f"{source_manifest} not found: run python -m agent.snapshot first")
    files = json.loads(source_manifest.read_text(encoding="utf-8"))["files"]
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10) as conn:
        copy_schema(conn, TARGET, source=SOURCE)
        with conn.transaction():
            key = plant(conn, random.Random(args.seed))
        counts = {tb: conn.execute(sql.SQL("SELECT count(*) FROM {}.{}").format(
            sql.Identifier(TARGET), sql.Identifier(tb))).fetchone()[0]
                  for tb in ("games", "review_coverage", "reviews", "player_snapshots", "news")}
    write_manifest(TARGET, files, counts, source=SOURCE)
    visible_in(key)
    KEY_PATH.parent.mkdir(exist_ok=True)
    KEY_PATH.write_text(json.dumps({"schema": TARGET, "source": SOURCE, "seed": args.seed, "errors": key},
                                   indent=1) + "\n", encoding="utf-8")
    print(f"{TARGET}: {len(key)} errors planted (seed {args.seed}); answer key: agent/eval/answer_key.json")
    hidden = [e["id"] for e in key if not e["visible_in"]]
    print("every error is visible to the compare tool" if not hidden else f"NOT visible to any compare: {hidden}")
    print("Don't open the answer key before the planted runs are done; the agent can't read it either way.")


if __name__ == "__main__":
    main()
