"""Step 0 of the metric agent: create the read-only database role and check that everything is ready.

    python -m agent.setup_db

Safe to rerun. What it does:
1. Creates (or updates) the role `agent_ro`: SELECT on every table and view in `public`, nothing else. Every session of
   the role is read-only (`default_transaction_read_only`) and a query is cut off after 10 seconds.
2. If `.env` has no AGENT_DATABASE_URL yet, generates a random password and appends the connection string to `.env`
   (gitignored). The password is never printed. On a rerun it reuses the password already in `.env`.
3. Connects as agent_ro and proves it can read but not write.
4. Prints what the agent will need: review count, newest review, Parquet files not loaded yet, raw file counts.

Connects as the admin user with DATABASE_URL from .env, like collector.load.
"""
import os
import secrets
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import errors, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from collector.load import GLOBS
from collector.reviews import DATA

ROLE = "agent_ro"
ENV_FILE = Path(".env")
STATEMENT_TIMEOUT = "10s"
FIRST_FULL_LOAD = 914_844   # reviews at the first full load (README); the table only grows


def agent_conninfo(admin_url: str, password: str) -> str:
    """The admin connection string with agent_ro's user and password swapped in (same host, port, database)."""
    return make_conninfo(admin_url, user=ROLE, password=password)


def append_env(path: Path, key: str, value: str) -> None:
    """Add KEY=value on its own line at the end of .env, adding a newline first if the file doesn't end in one."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    prefix = "" if text == "" or text.endswith("\n") else "\n"
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(f"{prefix}{key}={value}\n")


def ensure_role(admin: psycopg.Connection, password: str) -> None:
    exists = admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
    verb = "ALTER" if exists else "CREATE"
    admin.execute(sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(ROLE), sql.Literal(password)))
    for stmt in (
        "GRANT USAGE ON SCHEMA public TO {r}",
        "GRANT SELECT ON ALL TABLES IN SCHEMA public TO {r}",              # tables and views that exist now
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {r}",   # ones created later
        "ALTER ROLE {r} SET default_transaction_read_only = on",
        "ALTER ROLE {r} SET statement_timeout = '" + STATEMENT_TIMEOUT + "'",
    ):
        admin.execute(sql.SQL(stmt).format(r=sql.Identifier(ROLE)))
    print(f"role {ROLE}: {'updated' if exists else 'created'}")


def check_agent(url: str) -> bool:
    """True if agent_ro can SELECT and every kind of write is refused."""
    ok = True
    with psycopg.connect(url, autocommit=True, connect_timeout=10) as conn:
        n = conn.execute("SELECT count(*) FROM reviews").fetchone()[0]
        print(f"agent_ro SELECT: ok ({n:,} reviews)")
        writes = {
            "DELETE": "DELETE FROM news WHERE false",
            "UPDATE": "UPDATE reviews SET voted_up = voted_up WHERE false",
            "CREATE TABLE": "CREATE TABLE agent_probe (x int)",
        }
        timeout = conn.execute("SHOW statement_timeout").fetchone()[0]
        print(f"agent_ro statement_timeout: {timeout}")
        # Any role may switch its own session out of read-only mode, so the last test does that first: the DELETE
        # must then be refused by the grants alone (InsufficientPrivilege), the layer a session can't change.
        for name, stmt in [*writes.items(), ("DELETE after read-only is switched off", "DELETE FROM news WHERE false")]:
            if name.startswith("DELETE after"):
                conn.execute("SET default_transaction_read_only = off")
            try:
                conn.execute(stmt)
                print(f"agent_ro {name}: ALLOWED  <-- not safe, stop here")
                ok = False
            except (errors.InsufficientPrivilege, errors.ReadOnlySqlTransaction) as e:
                print(f"agent_ro {name}: refused ({type(e).__name__})")
    return ok


def report(admin: psycopg.Connection) -> None:
    n, newest = admin.execute("SELECT count(*), max(created_at) FROM reviews").fetchone()
    flag = "" if n >= FIRST_FULL_LOAD else f"  <-- fewer than the {FIRST_FULL_LOAD:,} of the first full load"
    print(f"reviews: {n:,}, newest created_at {newest}{flag}")
    loaded = {r[0] for r in admin.execute("SELECT path FROM loaded_files")}
    on_disk = {p.relative_to(DATA).as_posix() for g in GLOBS for p in DATA.glob(g)}
    missing = sorted(on_disk - loaded)
    print(f"Parquet files on disk: {len(on_disk)}, not loaded yet: {len(missing)}"
          + ("  <-- run python -m collector.load" if missing else ""))
    for g in GLOBS:
        print(f"  {g}: {len(list(DATA.glob(g)))} files")
    print(f"backfill coverage summary: {'found' if (DATA / 'backfill/reviews/_summary.json').exists() else 'MISSING'}")
    print(f"GEMINI_API_KEY in .env: {'yes' if os.environ.get('GEMINI_API_KEY') else 'NO'}")


def main():
    load_dotenv(ENV_FILE)
    admin_url = os.environ["DATABASE_URL"]
    existing = os.environ.get("AGENT_DATABASE_URL")
    password = conninfo_to_dict(existing).get("password") if existing else None
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=10) as admin:
        if not password:
            password = secrets.token_urlsafe(24)
            ensure_role(admin, password)
            append_env(ENV_FILE, "AGENT_DATABASE_URL", agent_conninfo(admin_url, password))
            print("AGENT_DATABASE_URL added to .env")
        else:
            ensure_role(admin, password)
            print("AGENT_DATABASE_URL already in .env; kept its password")
        report(admin)
    url = existing or agent_conninfo(admin_url, password)
    safe = check_agent(url)
    print("\nStep 0 database checks: " + ("PASSED" if safe else "FAILED"))


if __name__ == "__main__":
    main()
