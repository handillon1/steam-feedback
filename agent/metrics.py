"""The audited metrics, computed two independent ways: from the database copy (SQL) and from the raw files (pandas).

Each side produces the same small set of per-game-day counts ("families"); `values()` turns counts into a metric
with one shared formula. So a mismatch always means the counts differ (the data), never that two formulas do.
Coverage (L5) is applied separately on each side: review_coverage in the database, _summary.json in the files.
"""
from datetime import date
from pathlib import Path

import pandas as pd
import psycopg

from agent import raw

MIN_REVIEWS_FOR_SHARE = 30   # metrics.md: any share needs 30+ reviews

# name -> what it is. family: which counts it needs. levels: game (whole window) and/or game_day.
METRICS = {
    "reviews_per_day": {
        "definition": "English reviews per covered day: a game's reviews in its covered period / covered days "
                      "(metrics.md, 'English reviews per day'). At game_day level: the day's review count.",
        "family": "reviews", "levels": ["game", "game_day"], "tolerance": 1e-9},
    "share_positive": {
        "definition": "Share of a game's reviews in its covered period that are thumbs-up; games with 30+ reviews "
                      "only (metrics.md, 'Share positive'). At game_day level: the day's thumbs-up count.",
        "family": "reviews", "levels": ["game", "game_day"], "tolerance": 1e-9},
    "share_short": {
        "definition": "Share of a game's reviews in its covered period under 20 characters after trimming (D18); "
                      "games with 30+ reviews only. At game_day level: the day's short-review count.",
        "family": "reviews", "levels": ["game", "game_day"], "tolerance": 1e-9},
    "player_snapshots": {
        "definition": "Player-count snapshots stored per game. Not compared with the 6-a-day schedule: GitHub drops "
                      "runs (L7), so the check is database vs. raw files. Game level: snapshots in the window; "
                      "game_day level: snapshots that UTC day.",
        "family": "players", "levels": ["game", "game_day"], "tolerance": 0},
    "news_posts": {
        "definition": "News posts per game by posted date (UTC). Game level: posts in the window; game_day level: "
                      "posts that day.",
        "family": "news", "levels": ["game", "game_day"], "tolerance": 0},
    "duplicate_review_ids": {
        "definition": "Rows per game whose recommendationid appears more than once, minus one per ID (reviews created "
                      "in the window). Expected 0: the loader keeps one row per ID. Only meaningful in audit copies, "
                      "which have no primary key. Game level only.",
        "family": "duplicates", "levels": ["game"], "tolerance": 0},
}


def _ts(d: date) -> str:
    return d.isoformat()


class DBSide:
    """Counts from an audit schema. The connection's search_path is already that schema."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def _df(self, query: str, params: dict) -> pd.DataFrame:
        with self.conn.cursor() as cur:
            cur.execute(query, params)
            cols = [c.name for c in cur.description]
            return pd.DataFrame(cur.fetchall(), columns=cols)

    def coverage(self, start, end, appid=None) -> pd.DataFrame:
        return self._df("""
            SELECT appid, greatest(%(start)s::date, complete_from) AS from_date FROM review_coverage
            WHERE complete_from < %(end)s::date AND (%(appid)s::int IS NULL OR appid = %(appid)s::int)""",
                        {"start": _ts(start), "end": _ts(end), "appid": appid})

    def reviews(self, start, end, appid=None) -> pd.DataFrame:
        return self._df("""
            WITH cov AS (
                SELECT appid, greatest(%(start)s::date, complete_from) AS from_date FROM review_coverage
                WHERE complete_from < %(end)s::date)
            SELECT r.appid, (r.created_at AT TIME ZONE 'UTC')::date AS day, count(*) AS n,
                   count(*) FILTER (WHERE r.voted_up) AS pos, count(*) FILTER (WHERE r.is_short) AS short
            FROM reviews r JOIN cov USING (appid)
            WHERE r.created_at >= cov.from_date::timestamp AT TIME ZONE 'UTC'
              AND r.created_at <  %(end)s::date::timestamp AT TIME ZONE 'UTC'
              AND (%(appid)s::int IS NULL OR r.appid = %(appid)s::int)
            GROUP BY 1, 2""", {"start": _ts(start), "end": _ts(end), "appid": appid})

    def players(self, start, end, appid=None) -> pd.DataFrame:
        return self._df("""
            SELECT appid, (fetched_at AT TIME ZONE 'UTC')::date AS day, count(*) AS n FROM player_snapshots
            WHERE fetched_at >= %(start)s::date::timestamp AT TIME ZONE 'UTC'
              AND fetched_at <  %(end)s::date::timestamp AT TIME ZONE 'UTC'
              AND (%(appid)s::int IS NULL OR appid = %(appid)s::int)
            GROUP BY 1, 2""", {"start": _ts(start), "end": _ts(end), "appid": appid})

    def news(self, start, end, appid=None) -> pd.DataFrame:
        return self._df("""
            SELECT appid, (posted_at AT TIME ZONE 'UTC')::date AS day, count(*) AS n FROM news
            WHERE posted_at >= %(start)s::date::timestamp AT TIME ZONE 'UTC'
              AND posted_at <  %(end)s::date::timestamp AT TIME ZONE 'UTC'
              AND (%(appid)s::int IS NULL OR appid = %(appid)s::int)
            GROUP BY 1, 2""", {"start": _ts(start), "end": _ts(end), "appid": appid})

    def duplicates(self, start, end, appid=None) -> pd.DataFrame:
        return self._df("""
            SELECT appid, count(*) - count(DISTINCT recommendationid) AS n FROM reviews
            WHERE created_at >= %(start)s::date::timestamp AT TIME ZONE 'UTC'
              AND created_at <  %(end)s::date::timestamp AT TIME ZONE 'UTC'
              AND (%(appid)s::int IS NULL OR appid = %(appid)s::int)
            GROUP BY 1""", {"start": _ts(start), "end": _ts(end), "appid": appid})


class RawSide:
    """The same counts from the raw files listed in a snapshot manifest. Files are parsed once and kept in memory."""

    def __init__(self, data: Path, files: list[str], cache_dir: Path | None = None, cache_key: str | None = None):
        self.data, self.files = data, files
        self.cache_dir, self.cache_key = cache_dir, cache_key
        self._frames: dict[str, pd.DataFrame] = {}

    def _frame(self, name: str) -> pd.DataFrame:
        if name not in self._frames:
            path = self.cache_dir / f"{self.cache_key}_{name}.parquet" if self.cache_dir and self.cache_key else None
            if path is not None and path.exists():
                df = pd.read_parquet(path)
                if "day" in df:
                    df["day"] = pd.to_datetime(df["day"]).dt.date
            else:
                readers = {"reviews": lambda: raw.read_reviews(self.data, self.files),
                           "players": lambda: raw.read_players(self.data, self.files),
                           "news": lambda: raw.read_news(self.data, self.files),
                           "coverage": lambda: raw.read_coverage(self.data)}
                df = readers[name]()
                if path is not None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    df.to_parquet(path, index=False)
            self._frames[name] = df
        return self._frames[name]

    @staticmethod
    def _window(df, start, end, appid):
        m = (df["day"] >= start) & (df["day"] < end)
        if appid is not None:
            m &= df["appid"] == appid
        return df[m]

    def coverage(self, start, end, appid=None) -> pd.DataFrame:
        cov = self._frame("coverage")
        cov = cov[cov["complete_from"] < end]
        if appid is not None:
            cov = cov[cov["appid"] == appid]
        return pd.DataFrame({"appid": cov["appid"].values,
                             "from_date": [max(start, c) for c in cov["complete_from"]]})

    def reviews(self, start, end, appid=None) -> pd.DataFrame:
        cov = self.coverage(start, end, appid)
        df = self._window(self._frame("reviews"), start, end, appid).merge(cov, on="appid")
        df = df[df["day"] >= df["from_date"]]
        return (df.groupby(["appid", "day"])
                  .agg(n=("recommendationid", "size"), pos=("voted_up", "sum"), short=("is_short", "sum"))
                  .reset_index())

    def players(self, start, end, appid=None) -> pd.DataFrame:
        df = self._window(self._frame("players"), start, end, appid)
        return df.groupby(["appid", "day"]).size().rename("n").reset_index()

    def news(self, start, end, appid=None) -> pd.DataFrame:
        df = self._window(self._frame("news"), start, end, appid)
        return df.groupby(["appid", "day"]).size().rename("n").reset_index()

    def duplicates(self, start, end, appid=None) -> pd.DataFrame:
        # The raw side is deduplicated by definition (that is the loader's rule), so every game with reviews in the
        # window has 0 duplicates.
        df = self._window(self._frame("reviews"), start, end, appid)
        return pd.DataFrame({"appid": sorted(df["appid"].unique()), "n": 0})


def values(side, metric: str, start: date, end: date, appid: int | None = None, by_day: bool = False) -> pd.DataFrame:
    """The metric as a table keyed by appid (or appid, day) with one `value` column. Same formula for both sides."""
    spec = METRICS[metric]
    level = "game_day" if by_day else "game"
    if level not in spec["levels"]:
        raise ValueError(f"{metric} has no {level} level (levels: {', '.join(spec['levels'])})")
    keys = ["appid", "day"] if by_day else ["appid"]
    fam = spec["family"]

    if fam == "duplicates":
        out = side.duplicates(start, end, appid).rename(columns={"n": "value"})
    elif fam in ("players", "news"):
        counts = getattr(side, fam)(start, end, appid)
        out = counts.rename(columns={"n": "value"}) if by_day else (
            counts.groupby("appid")["n"].sum().rename("value").reset_index())
    else:   # reviews
        counts = side.reviews(start, end, appid)
        col = {"reviews_per_day": "n", "share_positive": "pos", "share_short": "short"}[metric]
        if by_day:
            out = counts[["appid", "day", col]].rename(columns={col: "value"})
        else:
            g = counts.groupby("appid")[["n", "pos", "short"]].sum().reset_index()
            if metric == "reviews_per_day":
                cov = side.coverage(start, end, appid)
                cov["covered_days"] = [(end - f).days for f in cov["from_date"]]
                g = cov[["appid", "covered_days"]].merge(g, on="appid", how="left").fillna({"n": 0})
                g["value"] = g["n"] / g["covered_days"]
            else:
                g = g[g["n"] >= MIN_REVIEWS_FOR_SHARE].copy()
                g["value"] = g[col] / g["n"]
            out = g[["appid", "value"]]
    out = out[keys + ["value"]].copy()
    out["appid"] = out["appid"].astype("int64")
    out["value"] = out["value"].astype("float64")
    return out.sort_values(keys).reset_index(drop=True)


def compare_values(db: pd.DataFrame, rw: pd.DataFrame, tolerance: float, by_day: bool) -> pd.DataFrame:
    """Outer join on the keys; status is match, mismatch, only_in_db or only_in_raw; diff = db - raw."""
    keys = ["appid", "day"] if by_day else ["appid"]
    m = db.merge(rw, on=keys, how="outer", suffixes=("_db", "_raw"))
    m["diff"] = m["value_db"] - m["value_raw"]
    m["status"] = "match"
    m.loc[m["diff"].abs() > tolerance, "status"] = "mismatch"
    m.loc[m["value_raw"].isna(), "status"] = "only_in_db"
    m.loc[m["value_db"].isna(), "status"] = "only_in_raw"
    return m.rename(columns={"value_db": "db", "value_raw": "raw"})
