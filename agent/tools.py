"""The agent's tools. Every number the agent reports comes from one of these; the model only chooses what to check.

    audit = Audit("audit_clean")          # connects as agent_ro (AGENT_DATABASE_URL in .env)
    audit.list_metrics()
    audit.compare("reviews_per_day")      # whole window, one row per game
    audit.compare("reviews_per_day", appid=730, by_day=True)

Each tool returns a plain JSON-ready dict. A tool never raises for a bad request: it returns {"error": ...} so the
model can correct itself.

Safety, in layers:
- the database role agent_ro can only SELECT, and its sessions are read-only (agent/setup_db.py);
- run_sql also refuses anything but one SELECT, runs it in a READ ONLY transaction with a 10-second timeout, and
  returns at most 200 rows;
- the agent reads only an audit_* schema (a frozen copy), and run_sql refuses references to any other schema, so
  it can't peek at the live tables, the sale period, or (in an evaluation) the clean copy it could diff against.
"""
import hashlib
import json
import math
import os
import re
from datetime import date
from decimal import Decimal

import pandas as pd
import psycopg
from dotenv import load_dotenv
from psycopg import sql

from agent import metrics
from agent.config import AUDIT_PREFIX, CACHE, CUTOFF, DATA, SNAPSHOTS, WINDOW_START

ROW_LIMIT = 200
SQL_TIMEOUT = "10s"
TOP_N = 25          # mismatches shown per compare call
RAW_ROWS = 50       # rows shown per recompute_from_raw call

FORBIDDEN_WORDS = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|grant|revoke|truncate|copy|call|do|set|reset|vacuum|lock|"
    r"refresh|comment|execute|prepare|deallocate|listen|notify|unlisten|discard|cluster|reindex|checkpoint|into|"
    r"security|begin|commit|rollback|savepoint)\b", re.I)
FORBIDDEN_FUNCS = re.compile(
    r"\b(set_config|pg_sleep\w*|pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_read\w*|pg_ls_\w+|"
    r"pg_stat_file|lo_\w+|dblink\w*|nextval|setval|pg_advisory\w*|query_to_xml\w*|current_setting)\b", re.I)


def _strip(query: str) -> str:
    """The query without comments and string literals, for the keyword checks (a word inside quotes is data)."""
    q = re.sub(r"--[^\n]*", " ", query)
    q = re.sub(r"/\*.*?\*/", " ", q, flags=re.S)
    q = re.sub(r"'(?:[^']|'')*'", "''", q)
    q = re.sub(r"\$(\w*)\$.*?\$\1\$", "''", q, flags=re.S)   # dollar-quoted strings
    return q


def check_select(query: str, other_schemas: list[str] = ()) -> str | None:
    """None if `query` is a single read-only SELECT; otherwise the reason it is refused."""
    q = _strip(query).strip().rstrip(";").strip()
    if not q:
        return "empty query"
    if ";" in q:
        return "only one statement is allowed (found ';')"
    if not re.match(r"(?is)^(select|with)\b", q):
        return "only SELECT (or WITH ... SELECT) queries are allowed"
    if m := FORBIDDEN_WORDS.search(q):
        return f"'{m.group(1)}' is not allowed: this tool only reads"
    if m := FORBIDDEN_FUNCS.search(q):
        return f"function '{m.group(1)}' is not allowed"
    for s in ("public", "pg_catalog", *other_schemas):
        if re.search(rf'(?i)(\b{re.escape(s)}\b|"{re.escape(s)}")\s*\.', q):
            return f"schema '{s}' is off limits: query only the audit schema's tables, unqualified"
    return None


def _json_value(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and math.isnan(v):
        return None
    if hasattr(v, "item"):   # numpy scalars
        return v.item()
    return v


def _records(df: pd.DataFrame) -> list[dict]:
    return [{k: _json_value(v) for k, v in row.items()} for row in df.to_dict("records")]


class Audit:
    """One audit run: a read-only connection to one audit schema plus the raw files that schema was built from."""

    def __init__(self, schema: str, url: str | None = None):
        if not schema.startswith(AUDIT_PREFIX):
            raise ValueError(f"the agent only reads {AUDIT_PREFIX}* schemas, not {schema!r}")
        load_dotenv()
        self.schema = schema
        manifest_path = SNAPSHOTS / f"{schema}.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"{manifest_path} not found: build the copy with python -m agent.snapshot")
        self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        key = hashlib.sha256("\n".join(self.manifest["files"]).encode()).hexdigest()[:12]
        self.raw = metrics.RawSide(DATA, self.manifest["files"], CACHE, key)
        self.conn = psycopg.connect(url or os.environ["AGENT_DATABASE_URL"], autocommit=True, connect_timeout=10)
        self.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        self.conn.execute("SET TIME ZONE 'UTC'")   # timestamps the agent sees are UTC, like every day boundary here
        self.db = metrics.DBSide(self.conn)
        self.other_schemas = [r[0] for r in self.conn.execute(
            "SELECT nspname FROM pg_namespace WHERE nspname <> %s AND nspname NOT LIKE 'pg\\_toast%%'"
            " AND nspname <> 'information_schema'", (schema,))]

    def close(self):
        self.conn.close()

    # ---- argument checks -------------------------------------------------------------------------------------

    @staticmethod
    def _window(start, end) -> tuple[date, date]:
        s = date.fromisoformat(start) if start else WINDOW_START
        e = date.fromisoformat(end) if end else CUTOFF
        if e > CUTOFF:
            raise ValueError(f"end {e} is after the audit cutoff {CUTOFF} (the Winter Sale is off limits, D25)")
        if s >= e:
            raise ValueError(f"start {s} must be before end {e}")
        return s, e

    @staticmethod
    def _metric(metric: str) -> str:
        if metric not in metrics.METRICS:
            raise ValueError(f"unknown metric {metric!r}; choose from {', '.join(metrics.METRICS)}")
        return metric

    # ---- tools -----------------------------------------------------------------------------------------------

    def list_metrics(self) -> dict:
        """The metrics to audit, their definitions and levels, and the audit window."""
        return {"audit_schema": self.schema, "window": {"start": WINDOW_START.isoformat(), "end": CUTOFF.isoformat(),
                                                         "note": "UTC dates, half-open [start, end)"},
                "metrics": [{"name": n, "definition": m["definition"], "levels": m["levels"],
                             "tolerance": m["tolerance"]} for n, m in metrics.METRICS.items()]}

    def get_schema(self, table: str | None = None) -> dict:
        """Columns and types of one table in the audit schema, or the list of tables when `table` is omitted."""
        if table is None:
            rows = self.conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s"
                                     " ORDER BY 1", (self.schema,)).fetchall()
            return {"tables": [r[0] for r in rows]}
        rows = self.conn.execute("SELECT column_name, data_type FROM information_schema.columns"
                                 " WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                                 (self.schema, table)).fetchall()
        if not rows:
            return {"error": f"no table {table!r} in the audit schema"}
        return {"table": table, "columns": [{"name": c, "type": t} for c, t in rows]}

    def run_sql(self, query: str) -> dict:
        """Run one read-only SELECT against the audit schema; at most 200 rows, 10-second timeout."""
        if reason := check_select(query, self.other_schemas):
            return {"error": f"refused: {reason}"}
        q = query.strip().rstrip(";")
        try:
            self.conn.read_only = True
            with self.conn.transaction(), self.conn.cursor() as cur:
                cur.execute(sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(SQL_TIMEOUT)))
                cur.execute(sql.SQL("SELECT * FROM (") + sql.SQL(q) + sql.SQL(") AS q LIMIT {}").format(
                    sql.Literal(ROW_LIMIT + 1)))
                cols = [c.name for c in cur.description]
                rows = cur.fetchall()
        except psycopg.Error as e:
            return {"error": f"{type(e).__name__}: {str(e).strip()}"}
        finally:
            self.conn.read_only = False
        truncated = len(rows) > ROW_LIMIT
        return {"columns": cols, "rows": [[_json_value(v) for v in r] for r in rows[:ROW_LIMIT]],
                "row_count": min(len(rows), ROW_LIMIT), "truncated": truncated}

    def recompute_from_raw(self, metric: str, start: str | None = None, end: str | None = None,
                           appid: int | None = None, by_day: bool = False) -> dict:
        """The metric recounted from the raw Parquet files (the upstream side), without the database."""
        try:
            s, e = self._window(start, end)
            v = metrics.values(self.raw, self._metric(metric), s, e, appid, by_day)
        except ValueError as err:
            return {"error": str(err)}
        return {"metric": metric, "level": "game_day" if by_day else "game", "start": s.isoformat(),
                "end": e.isoformat(), "appid": appid, "keys": len(v), "sum_of_values": _json_value(v["value"].sum()),
                "rows": _records(v.head(RAW_ROWS)), "rows_shown": min(len(v), RAW_ROWS)}

    def compare(self, metric: str, start: str | None = None, end: str | None = None,
                appid: int | None = None, by_day: bool = False) -> dict:
        """The metric from the database copy and from the raw files, joined key by key. Lists the largest
        differences; diff = db - raw. Status per key: match, mismatch, only_in_db (raw has no value), only_in_raw."""
        try:
            s, e = self._window(start, end)
            self._metric(metric)
            db = metrics.values(self.db, metric, s, e, appid, by_day)
            rw = metrics.values(self.raw, metric, s, e, appid, by_day)
        except ValueError as err:
            return {"error": str(err)}
        except psycopg.Error as err:
            return {"error": f"{type(err).__name__}: {str(err).strip()}"}
        tol = metrics.METRICS[metric]["tolerance"]
        m = metrics.compare_values(db, rw, tol, by_day)
        bad = m[m["status"] != "match"].copy()
        bad["abs_diff"] = bad["diff"].abs().fillna(float("inf"))
        bad = bad.sort_values("abs_diff", ascending=False).drop(columns="abs_diff")
        counts = m["status"].value_counts().to_dict()
        return {"metric": metric, "level": "game_day" if by_day else "game", "start": s.isoformat(),
                "end": e.isoformat(), "appid": appid, "tolerance": tol, "keys_compared": len(m),
                "match": counts.get("match", 0), "mismatch": counts.get("mismatch", 0),
                "only_in_db": counts.get("only_in_db", 0), "only_in_raw": counts.get("only_in_raw", 0),
                "sum_db": _json_value(db["value"].sum()), "sum_raw": _json_value(rw["value"].sum()),
                "differences": _records(bad.head(TOP_N)), "differences_shown": min(len(bad), TOP_N)}
