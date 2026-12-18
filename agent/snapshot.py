"""Build a frozen audit copy of the database: the schema the agent reads instead of the live tables.

    python -m agent.snapshot                     # builds audit_clean
    python -m agent.snapshot --schema audit_x

Run as the admin user (DATABASE_URL). Copies only the columns the audited metrics use, only rows before CUTOFF
(the Winter Sale start date, D25), and writes agent/snapshots/<schema>.json: the raw files the copy was built from.
The recount reads exactly those files, so files collected after the snapshot can't show up as false mismatches.

The copies have no primary keys on purpose: Step 3 plants duplicate rows in a copy, which a key would refuse.
Refuses to run while any raw file on disk is not loaded yet (run python -m collector.load first).
"""
import argparse
import json
import os
from datetime import datetime, timezone

import psycopg
from dotenv import load_dotenv
from psycopg import sql

from agent.config import AUDIT_PREFIX, CUTOFF, DATA, ROLE, SNAPSHOTS
from collector.load import find_files

# table -> SELECT from public. {cutoff} is the UTC midnight of CUTOFF. Review text stays out: is_short is copied
# as a plain column (no longer generated), so a planted error can flip it.
COPIES = {
    "games": "SELECT appid, name, size_group FROM public.games",
    "review_coverage": "SELECT appid, complete_from, capped FROM public.review_coverage",
    "reviews": "SELECT recommendationid, appid, created_at, voted_up, is_short, source FROM public.reviews"
               " WHERE created_at < {cutoff}",
    "player_snapshots": "SELECT appid, fetched_at, player_count FROM public.player_snapshots"
                        " WHERE fetched_at < {cutoff}",
    "news": "SELECT gid, appid, posted_at, title, feedname FROM public.news WHERE posted_at < {cutoff}",
}
INDEXES = {"reviews": "(appid, created_at)", "player_snapshots": "(appid, fetched_at)", "news": "(appid, posted_at)"}


def cutoff_literal() -> sql.Literal:
    return sql.Literal(datetime(CUTOFF.year, CUTOFF.month, CUTOFF.day, tzinfo=timezone.utc))


def copy_schema(conn: psycopg.Connection, schema: str, source: str = "public") -> dict[str, int]:
    """(Re)create `schema` with a copy of each table from `source`; returns row counts. Grants agent_ro read access."""
    s = sql.Identifier(schema)
    with conn.transaction():
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(s))
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(s))
        counts = {}
        for table, select in COPIES.items():
            if source == "public":
                q = sql.SQL(select).format(cutoff=cutoff_literal())
            else:   # copying an audit copy (Step 3): take every row and column as is
                q = sql.SQL("SELECT * FROM {}.{}").format(sql.Identifier(source), sql.Identifier(table))
            conn.execute(sql.SQL("CREATE TABLE {}.{} AS ").format(s, sql.Identifier(table)) + q)
            if table in INDEXES:
                conn.execute(sql.SQL("CREATE INDEX ON {}.{} " + INDEXES[table]).format(s, sql.Identifier(table)))
            counts[table] = conn.execute(
                sql.SQL("SELECT count(*) FROM {}.{}").format(s, sql.Identifier(table))).fetchone()[0]
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(s, sql.Identifier(ROLE)))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(s, sql.Identifier(ROLE)))
    return counts


def write_manifest(schema: str, files: list[str], counts: dict[str, int], source: str = "public") -> None:
    SNAPSHOTS.mkdir(exist_ok=True)
    manifest = {"schema": schema, "source": source, "cutoff": CUTOFF.isoformat(),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "rows": counts, "files": files}
    (SNAPSHOTS / f"{schema}.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--schema", default="audit_clean")
    args = ap.parse_args()
    if not args.schema.startswith(AUDIT_PREFIX):
        raise SystemExit(f"schema must start with {AUDIT_PREFIX}")
    load_dotenv()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10) as conn:
        files = find_files(DATA)
        loaded = {r[0] for r in conn.execute("SELECT path FROM loaded_files")}
        missing = [f for f in files if f not in loaded]
        if missing:
            raise SystemExit(f"{len(missing)} raw files are not loaded yet (first: {missing[0]}). "
                             "Run python -m collector.load, then rerun this.")
        counts = copy_schema(conn, args.schema)
    write_manifest(args.schema, files, counts)
    print(f"{args.schema}: built from {len(files)} raw files, rows before {CUTOFF}:")
    for table, n in counts.items():
        print(f"  {table}: {n:,}")
    print(f"manifest: agent/snapshots/{args.schema}.json")


if __name__ == "__main__":
    main()
