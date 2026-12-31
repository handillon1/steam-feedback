"""Review text snapshot for D28. Run from the repo root: python lakehouse/export_text.py
Writes data/lakehouse/reviews_text_partNN.parquet (gitignored) and lakehouse/snapshot_manifest_text.json."""
import hashlib, json, os
from pathlib import Path
import pandas as pd, psycopg
from dotenv import load_dotenv

START, END = "2025-10-05", "2026-10-13"   # F1's window, inclusive (D28): no D25 sale outcome
PART_ROWS = 200_000                       # several files instead of one large one, for easy upload
OUT = Path("data/lakehouse")
SQL = """SELECT f.recommendationid, f.appid, f.review_date, f.voted_up, f.is_short, f.review_chars, r.review
         FROM fact_reviews f JOIN reviews r USING (recommendationid)
         WHERE f.review_date BETWEEN %(start)s AND %(end)s
         ORDER BY f.recommendationid"""

def main():
    load_dotenv(".env")
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("reviews_text_part*.parquet"):      # a rerun replaces the parts, never mixes them
        old.unlink()
    manifest, total = {"window": [START, END], "parts": {}}, 0
    with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10) as conn:
        with conn.cursor(name="text_export") as cur:         # server-side cursor: streams the text in batches
            cur.execute(SQL, {"start": START, "end": END})
            i = 0
            while rows := cur.fetchmany(PART_ROWS):
                df = pd.DataFrame(rows, columns=[c.name for c in cur.description])
                path = OUT / f"reviews_text_part{i:02d}.parquet"
                df.to_parquet(path, index=False)
                manifest["parts"][path.name] = {"rows": len(df),
                                                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                total += len(df)
                i += 1
                print(f"{path.name}: {len(df):,} rows")
    manifest["rows"] = total
    Path("lakehouse/snapshot_manifest_text.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"total {total:,} rows (expect 934,679)")

if __name__ == "__main__":
    main()