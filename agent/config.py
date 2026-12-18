"""Settings shared by the metric agent's scripts."""
from datetime import date
from pathlib import Path

from collector.reviews import DATA  # noqa: F401  (re-exported: the raw files the recount reads)

ROLE = "agent_ro"

# The audit never looks at the Winter Sale: D25 allows no outcome queries during the sale, and reviews per game-day
# in the sale are a D25 outcome. Dates are UTC, half-open [start, end); end may not be later than CUTOFF.
# A fixed cutoff also keeps evaluation runs comparable while the collectors keep adding data.
CUTOFF = date(2026, 12, 17)          # the sale starts 2026-12-17 18:00 UTC
WINDOW_START = date(2026, 10, 8)     # the first daily collection run (R1)

AGENT_DIR = Path(__file__).resolve().parent
SNAPSHOTS = AGENT_DIR / "snapshots"  # one manifest per audit schema: which raw files it was built from
CACHE = AGENT_DIR / "cache"          # parsed raw files, keyed by manifest (gitignored)
LOGS = AGENT_DIR / "logs"
REPORTS = AGENT_DIR / "reports"

AUDIT_PREFIX = "audit_"              # the agent only reads schemas named audit_*
