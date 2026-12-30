# Steam Player Feedback

**Which problems do Steam players complain about, and do game patches actually fix them?**

An automated pipeline that collects reviews, player counts, news posts and prices for 300 Steam games every day,
loads them into PostgreSQL, and analyzes them with statistics, embeddings and an LLM classifier.

Python · SQL (PostgreSQL + pgvector) · GitHub Actions · pandas · sentence-transformers · Gemini API (function calling) · Snowflake · BeautifulSoup

## Results so far

- **Players who review early are far less positive.** Reviews written after 50+ hours are **36.5 points more
  positive** than reviews after 2 hours or less (95% CI 34.2–38.7), within the same game, in **230 of 231 games**.
  Refunds explain little of it (F1).
- **Sales bring more reviews, not better ones.** Sale days get **1.28×** as many reviews per day, with no change
  in the share positive (+0.2 points, CI −0.5 to +0.9) (F2).
- **Longer reviews are more negative.** Share positive falls from 94% for reviews under 20 characters to 69% for
  reviews over 1,000, lower in 265 of 272 games. Text analysis therefore over-represents complaints (F3).
- **The data matches Steam's own counts.** For the 53 games where every review should be collected, the total is
  within **0.04%** of Steam's. The check also exposed an Early Access quirk that changed how games are selected (C1).
- **An LLM finds patches a keyword rule misses.** On a 50-post test set labeled by hand before the prompt was
  written, Gemini agreed with the labels on **49/50**; the title/tag keyword rule on **40/50** (D21, D22). On the
  1,162 posts from the 95 games that never tag their patch notes, Gemini found **355 patches to the rule's 185**,
  including 96 in 13 games the rule credited with none, such as Overwatch and GTA V. A blind spot check held up
  (9/10 of its additions and 8/10 of its removals correct); its few errors were about when an update went live,
  not what counts as a patch.
- **An AI agent audits the metrics against the raw data.** A Gemini function-calling agent checks six dashboard
  metrics in PostgreSQL against the raw collected files and explains every mismatch. On a copy with **14 planted
  errors** it located all 14 at the right game and day, with the right cause, in **3 of 3 runs**; on the clean data
  it raised **no false alarms** in 3 runs (D26). See [the agent](#metric-reconciliation-agent) for how, and what
  the test doesn't cover.
- **Patches bring more reviews, not more positive ones.** In a pre-registered study of 138 isolated patch episodes
  in 71 games, each compared with random non-patch days of the same game, share positive didn't change (−0.6
  points, CI −3.1 to 1.5). Reviews per day rose **1.17×** (1.36× in the first week after content updates), not
  from new players, and reviewers with 50+ hours turned **more negative** (−4.3 points, CI −7.8 to −1.3; −3.2 with
  7-day windows). The prediction that bugfixes raise positivity didn't hold (F4, D24).

![Share positive after 50+ hours vs after 2 hours or less, one dot per game](figures/finding1_playtime.png)

Every number above links back to a dated entry in [`decisions.md`](decisions.md): the decision log records
predictions written before results, what was measured, what went wrong, and known limitations.

## How it works

```mermaid
flowchart LR
    A[Steam APIs<br/>reviews · player counts · news · prices] --> C[Python collectors]
    B[Store pages<br/>top sellers · tags] --> C
    C --> D[Parquet files<br/>committed by GitHub Actions]
    D --> E[(PostgreSQL<br/>star-schema views)]
    E --> F[Notebooks<br/>EDA · embeddings · topics · Gemini labels]
```

- **Game sample (D3, D11–D13):** 1,552 candidates from Steam's charts and 1,500 US top sellers (scraped with
  BeautifulSoup), filtered to games with at least one English review a day, then 300 drawn at random by size and
  genre with a logged seed. The list is frozen so the same games are compared before and after patches.
- **Scheduled collection (D5, D14, D15):** GitHub Actions runs pytest, collects, runs data checks and commits the
  data: reviews, news and prices daily; player counts every 4 hours. Reruns change nothing, and data Steam doesn't
  keep (player counts, prices) is saved even when part of a run fails.
- **Backfill (D16, D17):** a one-off year of history: 847,438 reviews and 7,381 news posts.
- **Database (D1, D18):** PostgreSQL 17 with pgvector in Docker. 914,844 reviews at the first full load, growing
  daily. Star-schema views (`fact_reviews`, `fact_prices`, `dim_game`, ...) sit on top of the raw tables.
- **Checks:** 200+ tests, and data checks after every run for duplicates, non-English reviews, bad timestamps and
  inconsistent prices.
**Cloud reproduction (D27):** a frozen snapshot is loaded into Snowflake (on Azure) as bronze/silver/gold tables;
F1 recomputed there matches PostgreSQL exactly on all 231 games. SQL in [`lakehouse/snowflake/`](lakehouse/snowflake/).

## Metric reconciliation agent

Dashboards are only as good as the pipeline behind them. The agent (D26, [`agent/`](agent/)) checks six metrics
computed in PostgreSQL (reviews per day, share positive, share of short reviews, player snapshots, news posts,
duplicate review IDs) against the raw Parquet files they were loaded from, then locates and explains each mismatch.

```mermaid
flowchart LR
    R[Raw Parquet files] --> T
    D[(Frozen audit copy<br/>read-only role)] --> T
    T[Tools: compare · run_sql<br/>recompute_from_raw · get_schema] --> O[Overview by code<br/>every metric, per game<br/>and per game-day]
    O --> G[Gemini 3.6 Flash<br/>function calling]
    G -- tool calls --> T
    G --> S[submit_report<br/>game · day · cause · evidence]
    S --> W[Report written by code<br/>numbers copied from the tool log]
```

- **The model never does arithmetic.** Every number comes from a tool: SQL on the database side, pandas on the raw
  side, with the loader's own rules (file order, first copy wins, UTC days). The model decides what to look at,
  pins down the game and day, and names the cause. The report is written by code from the log, and any number in
  the model's explanation that no tool returned is flagged.
- **It can only read.** The agent connects as a `SELECT`-only role whose sessions are read-only; its SQL tool also
  accepts one `SELECT` at a time, with a 10-second timeout and 200 rows. It reads a frozen copy taken before the
  Winter Sale (so it can't touch D25's outcomes) and can't reach any other schema.
- **Tested on planted errors.** `audit_test` is the clean copy plus 14 errors in the database side only: 7 kinds
  (duplicated, deleted or date-shifted reviews, flipped thumbs-up or short flags, missing player snapshots,
  duplicated news), each once large and once as a single row, each in a different game. The scoring rules were
  committed before the first planted run.

| Measure | Result |
| --- | --- |
| Planted errors located at the right game and day | 14 of 14 in each of 3 runs |
| ...with the right cause | 14 of 14 in each run |
| False alarms | 0 in 3 planted and 3 clean runs |
| Numbers in explanations that no tool returned | 0 |
| Model calls per run | 1 (clean), 2–5 (planted) |
| Time per run (free tier) | 1–14 minutes, almost all of it waiting on Gemini (the tools take seconds) |

**What the test doesn't show.** Detection is done by code: the overview compares every metric per game and per
game-day, and it surfaced all 14 errors before the model's first turn. The model's measured contribution is
locating and explaining them. The planted errors are easy cases: one per game, one day each, each with a distinct
pattern. Overlapping errors, errors spread over many days, and problems these six metrics can't see were not
tested, and the raw files are treated as the truth. Three runs of each kind on one seed is a small test. Prompt
history, the one failed run (a Gemini timeout, not scored) and the full results are in D26 and
[`agent/eval/results.md`](agent/eval/results.md).

## In progress

- **Winter Sale natural experiment (D25):** does a discount raise play? The plan was committed before the
  2026-12-17 sale. 274 of 277 paid games were discounted, so the study compares discount depths (1–33%, 34–66%,
  67%+). The model was tested on pre-sale data first: a placebo "sale" on Nov 5 showed a false +15–18% effect,
  traced to launch decay. Shallow discounts go to new releases, which lose players fast (median age 194 days at
  1–33% vs 2,464 at 67%+). Before any sale outcome was seen, the main analysis was limited to games released 1+
  year before the sale; the placebo then showed +1.5% and +3.4%, both intervals including zero. A pre-registered
  joint pre-trend test still failed (a permutation version later passed), so by the plan's own rule the results
  will be reported descriptively. Results after the post-period ends on 2027-01-25.
- **Complaint topics:** 741K reviews embedded with `all-MiniLM-L6-v2`; k-means clustering of 45K negative reviews
  produced a 22-topic codebook (D20, D23), with 200 hand-labeled reviews for testing an LLM topic labeler. Next:
  score the labeler, then D24 part 2: do bugfix patches reduce bug complaints?

## Repository

| Path | Contents |
| --- | --- |
| `collector/` | Steam API clients, parsers, collectors, backfill, database loader, embeddings |
| `checks/` | Data checks run after each collection |
| `sql/` | Schema, star-schema views, patch flags and episodes, sale calendar |
| `notebooks/` | API exploration, EDA, embeddings, patch and topic labeling |
| `prompts/` | Versioned Gemini prompts |
| `agent/` | Metric reconciliation agent: tools, Gemini loop, planted errors, evaluation and results |
| `data/` | Daily Parquet files and hand labels (backfill and embeddings are gitignored) |
| `figures/` | Charts used in the decision log |
| `tests/` | pytest suite with scrubbed API fixtures |
| `decisions.md`, `metrics.md` | Decision log and metric definitions |

## Running it

```bash
pip install -r requirements.txt          # collectors and tests
pip install -r requirements-dev.txt      # notebooks, embeddings, Gemini
python -m pytest -q

# Postgres with pgvector on port 5433 (D1)
docker run -d --name steam-pg -p 5433:5432 -e POSTGRES_PASSWORD=<password> \
  -v steam_pgdata:/var/lib/postgresql/data pgvector/pgvector:pg17
psql "$DATABASE_URL" -f sql/schema.sql -f sql/steam_sales.sql -f sql/views.sql -f sql/patch_events.sql -f sql/game_day_panel.sql -f sql/game_day_panel.sql
python -m collector.reviews              # or players, news, prices
python -m collector.load                 # load new Parquet files; safe to rerun
```

Metric agent (after loading):

```bash
python -m agent.setup_db                 # read-only role agent_ro; adds AGENT_DATABASE_URL to .env
python -m agent.snapshot                 # frozen copy audit_clean (data before 2026-12-17)
python -m agent.agent                    # audit it; writes a report to agent/reports/
python -m agent.plant_errors             # audit_test with 14 planted errors and an answer key
python -m agent.agent --schema audit_test
python -m agent.evaluate                 # score the runs: agent/eval/results.md
```

`.env` holds `STEAM_API_KEY`, `GEMINI_API_KEY`, `DATABASE_URL` and `AGENT_DATABASE_URL`. The scheduled workflows
need no secrets.

## Limitations

English reviews only (L2); games come from popularity charts, so trending games are over-represented (L3); 99 busy
games have less than a year of history because of the backfill cap (L5); player-count snapshots are irregular
because GitHub delays scheduled runs (L7). Findings are associations within games, not causal effects.

## Data and license

Reviews, news and prices come from Steam's public APIs and store pages, for non-commercial analysis. Reviewer
Steam IDs are dropped before storage (D7). The code is MIT licensed (see `LICENSE`); the license does not cover
Steam's data.
