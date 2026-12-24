"""Frozen snapshot for Databricks (D27). Run from the repo root: python lakehouse/export_snapshot.py
Writes data/lakehouse/*.parquet (gitignored) and lakehouse/snapshot_manifest.json (committed)."""
import hashlib, json, os
from pathlib import Path
import pandas as pd, psycopg
from dotenv import load_dotenv

CUTOFF = "2026-12-01"     # UTC; before the D25 sale (2026-12-17), so no sale outcome is exported
F1_END = "2026-10-14"     # F1's window end (exclusive), as in notebooks/02_eda.ipynb
OUT = Path("data/lakehouse")

QUERIES = {
    "reviews": """SELECT recommendationid, appid, created_at, voted_up, playtime_at_review_min, source
                  FROM reviews WHERE created_at < %(cutoff)s::timestamptz ORDER BY recommendationid""",
    "review_coverage": "SELECT appid, complete_from, capped FROM review_coverage ORDER BY appid",
    "games": "SELECT appid, name, main_genre, size_group FROM games ORDER BY appid",
    "f1_postgres": """
        SELECT appid,
               count(*) FILTER (WHERE playtime_group = '2h or less')                      AS n_short,
               avg(voted_up::int) FILTER (WHERE playtime_group = '2h or less')::float8    AS share_short,
               count(*) FILTER (WHERE playtime_group = '50h or more')                     AS n_long,
               avg(voted_up::int) FILTER (WHERE playtime_group = '50h or more')::float8   AS share_long
        FROM fact_reviews WHERE review_date < %(f1_end)s
        GROUP BY appid
        HAVING count(*) FILTER (WHERE playtime_group = '2h or less') >= 30
           AND count(*) FILTER (WHERE playtime_group = '50h or more') >= 30
        ORDER BY appid""",
}

def main():
    load_dotenv(".env")
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {"cutoff_utc": CUTOFF, "f1_end": F1_END, "tables": {}}
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10) as conn:
        for name, sql in QUERIES.items():
            with conn.cursor() as cur:
                cur.execute(sql, {"cutoff": CUTOFF, "f1_end": F1_END} if "%(" in sql else None)
                df = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])
            if "playtime_at_review_min" in df:                       # NULLs would turn the column into floats
                df["playtime_at_review_min"] = df["playtime_at_review_min"].astype("Int64")
            path = OUT / f"{name}.parquet"
            df.to_parquet(path, index=False, coerce_timestamps="us", allow_truncated_timestamps=True)  # Spark reads µs
            manifest["tables"][name] = {"rows": len(df), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            print(f"{name}: {len(df):,} rows -> {path}")
    Path("lakehouse/snapshot_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    d = df.share_long - df.share_short                     # df is f1_postgres, the last query
    print(f"Postgres F1 today: {len(d)} games, {d.mean() * 100:.2f} points, {(d > 0).sum()} positive")

if __name__ == "__main__":
    main()