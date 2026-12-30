"""Release dates of the 300 games from the selection-time store pages (data/selection_raw/, gitignored),
saved to data/game_release_dates.csv so D25's age rule can be rerun from the repo.
Run once from the repo root: python -m collector.release_dates"""
import csv, json
from pathlib import Path
import pandas as pd

RAW = Path("data/selection_raw")
OUT = Path("data/game_release_dates.csv")

def main():
    appids = [int(r["appid"]) for r in csv.DictReader(open("data/games.csv", encoding="utf-8"))]
    rows = []
    for a in appids:
        page = json.loads((RAW / f"appdetails_{a}.json").read_text(encoding="utf-8"))
        raw = page[str(a)]["data"]["release_date"]["date"]           # as Steam shows it, e.g. "Nov 16, 2004"
        rows.append({"appid": a, "release_date_raw": raw})
    df = pd.DataFrame(rows)
    df["release_date"] = pd.to_datetime(df.release_date_raw, format="mixed").dt.date   # same parsing as 09
    assert len(df) == 300 and df.release_date.notna().all(), "missing or unparsed release dates"
    df.to_csv(OUT, index=False)
    print(f"{len(df)} games -> {OUT}; oldest {df.release_date.min()}, newest {df.release_date.max()}")

if __name__ == "__main__":
    main()