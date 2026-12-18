"""Read the raw Parquet files the way collector.load does, without the database: the "upstream log" side.

Same rules as the loader, so a clean database matches exactly:
- files are read in the loader's order (GLOBS order, backfill before daily, sorted names within each glob);
- a row whose key was already seen is dropped (the loader's ON CONFLICT DO NOTHING): reviews by recommendationid,
  player snapshots by (appid, fetched_at), news by gid;
- Unix timestamps are UTC; a row's day is its UTC date;
- is_short is D18's rule: under 20 characters after trimming spaces, tabs, CR and LF (Postgres length() counts
  characters, and so does utf8_length).
Coverage comes from backfill/reviews/_summary.json, not from the review_coverage table.
"""
import json
from pathlib import Path

import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

SHORT_CHARS = 20
TRIM = " \t\r\n"


def _files(files: list[str], *prefixes: str) -> list[str]:
    """The files under any of `prefixes`, keeping the manifest's (the loader's) order."""
    return [f for f in files if f.startswith(prefixes)]


def _utc_day(seconds: pd.Series) -> pd.Series:
    return pd.to_datetime(seconds, unit="s", utc=True).dt.date


def read_reviews(data: Path, files: list[str]) -> pd.DataFrame:
    """appid, recommendationid, day, voted_up, is_short: one row per review, first copy kept."""
    parts = []
    for rel in _files(files, "backfill/reviews/appid=", "reviews/date="):
        t = pq.read_table(data / rel, columns=["appid", "recommendationid", "timestamp_created", "voted_up", "review"])
        short = pc.less(pc.utf8_length(pc.utf8_trim(t["review"], characters=TRIM)), SHORT_CHARS)
        t = t.drop_columns(["review"]).append_column("is_short", short)
        parts.append(t.to_pandas())
    if not parts:
        return pd.DataFrame(columns=["appid", "recommendationid", "day", "voted_up", "is_short"])
    df = pd.concat(parts, ignore_index=True)
    df["recommendationid"] = df["recommendationid"].astype("int64")
    df = df.drop_duplicates("recommendationid", keep="first")
    df["day"] = _utc_day(df.pop("timestamp_created"))
    return df[["appid", "recommendationid", "day", "voted_up", "is_short"]].reset_index(drop=True)


def read_coverage(data: Path) -> pd.DataFrame:
    """appid, complete_from: games with a complete review history from that date (L5). Error entries are left out,
    as the loader does."""
    path = data / "backfill" / "reviews" / "_summary.json"
    if not path.exists():
        return pd.DataFrame(columns=["appid", "complete_from"])
    summary = json.loads(path.read_text(encoding="utf-8"))
    rows = [(int(a), s["complete_from"]) for a, s in summary.items()
            if "error" not in s and s.get("complete_from")]
    df = pd.DataFrame(rows, columns=["appid", "complete_from"])
    df["complete_from"] = pd.to_datetime(df["complete_from"]).dt.date
    return df


def read_players(data: Path, files: list[str]) -> pd.DataFrame:
    """appid, fetched_at, day: one row per snapshot."""
    parts = [pd.read_parquet(data / rel, columns=["appid", "fetched_at"]) for rel in _files(files, "players/hour=")]
    if not parts:
        return pd.DataFrame(columns=["appid", "fetched_at", "day"])
    df = pd.concat(parts, ignore_index=True).drop_duplicates(["appid", "fetched_at"], keep="first")
    df["day"] = _utc_day(df["fetched_at"])
    return df.reset_index(drop=True)


def read_news(data: Path, files: list[str]) -> pd.DataFrame:
    """appid, gid, day: one row per news post, first copy kept."""
    parts = [pd.read_parquet(data / rel, columns=["gid", "appid", "date"])
             for rel in _files(files, "backfill/news/appid=", "news/fetched=")]
    if not parts:
        return pd.DataFrame(columns=["appid", "gid", "day"])
    df = pd.concat(parts, ignore_index=True).drop_duplicates("gid", keep="first")
    df["day"] = _utc_day(df.pop("date"))
    return df[["appid", "gid", "day"]].reset_index(drop=True)
