# Decision log

Each entry records what was decided, why, and what was rejected. Evidence for the 2026-10-04 entries is in `notebooks/01_explore_apis.ipynb`.

## Setup (2026-10-03)

### D1. Postgres runs in Docker
- **Decision:** `pgvector/pgvector:pg17` container on port 5433, data in the `steam_pgdata` volume.
- **Why:** pgvector (needed in week 5) is painful to compile on Windows; the Docker image ships with it.
- **Rejected:** reusing the existing Windows Postgres install.

### D2. Python 3.14
- **Decision:** the project venv uses Python 3.14.
- **Why:** it's the installed version, and everything used so far installs and runs on it.
- **Fallback:** if a week 3–5 library lacks 3.14 support, recreate `.venv` with Python 3.12.
- sentence-transformers and transformers installed cleanly on 3.14 (2026-10-03)

## Data collection (2026-10-04)

### D3. Candidate pool from charts and top sellers, filtered by English review rate
- **Problem:** GetAppList returns about 190k games. Checking each one at 1 call/sec would take more than 2 days, so don't scan the full list.
- **Decision:**
  1. **Candidates:** `ISteamChartsService/GetMostPlayedGames` (top 100 by players), the app IDs from `ISteamChartsService/GetTopReleasesPages` (monthly "top releases" lists), and the top 1,500 of the US store's top sellers (`store.steampowered.com/search/results/?filter=topsellers&category1=998&cc=us&infinite=1`, 15 pages of 100). The two charts alone gave only 183 apps, too few for 300. Snapshot taken 2026-10-05; pages are cached, so reruns reuse it. Bundle/package rows are skipped and counted.
     - **Why top sellers, US:** the store's "User Reviews" sort ranks by % positive weighted by volume, not by review count, so it would pull in small, well-liked games (checked 2026-10-05). Top sellers covers a broad range of sizes. `cc=us` matches D8, and global top sellers would add games sold mostly outside English-speaking markets that would fail the English review bar anyway.
  2. **Type check:** appdetails for each candidate; keep `type == "game"` and `release_date.coming_soon == false`; drop apps that return `success: false`.
  3. **English review rate:** one reviews call per candidate (`filter=1&languages[0]=english&purchase_type=1&num_per_page=100`). Rate = number of reviews ÷ days from the oldest of those 100 to now.
  4. **Threshold:** keep games with at least ~1 English review/day, then pick ~300 (see D11–D13).
- **Why the review rate:** it measures exactly what the analysis needs. `total_reviews` doesn't, because it's all-time and all-language, so it can't tell an old hit from a game people are reviewing in English today.
- **Rejected:** scanning all 190k games (too slow); filtering on `total_reviews` (wrong measure).
- top-releases chart only returned the Dec 2024–Feb 2025 lists, so it isn't contributing recent releases
- Action is 58% of survivors' main genre. That's fine, because the draw is proportional, and tags for the final 300 handle week 7's matching
- **Final funnel (run of 2026-10-06):**
  - **Candidates:** 1,552 after dedupe: 100 most played, 83 top releases, and 1,369 new from top sellers. Top sellers gave 1,482 app IDs, and 18 bundle/package rows were skipped.
  - **Type check:** 1,518 released games (34 dropped as not a released game).
  - **Rate bar:** 1,383 games at 1+ English review/day (135 dropped).
  - **Drawn:** 300. Sizes: 179 at 1–10/day, 82 at 10–100, 39 at 100+.
  - **Patches:** 188 of 300 (63%) had a patch detected in the last 6 months (unreliable, L4).

### D4. Review request parameters
- **Decision:** `filter=1`, `languages[0]=english`, `purchase_type=1`.
- **Why `filter=1`:** the default sort is "most helpful in the last 30 days", and `filter=recent` is silently ignored. Verified: `timestamp_created` goes down across all reviews and across pages.
- **Why `languages[0]=english`:** GetAppReviews is a protobuf service, so `language=english` and `languages=english` are silently ignored. English only looked filtered because it's the default; `languages[0]=schinese` proves the real filter works. Stray non-English reviews (seen: one Turkish review in HITMAN's English results) are skipped and counted; the parser raises only if they're over 10% of a page of 10+ reviews, which would mean the filter broke.
- **Why `purchase_type=1` (all):** the default `0` counts only reviews from Steam purchases. It hides 42% of CS2's English reviews and 100% of Marvel Rivals', so free-to-play games would be undercounted or missing. `steam_purchase` and `received_for_free` are stored so they can be filtered in the analysis.

### D5. Daily stopping rule: overlapping 72-hour windows
- **Decision:** each run pages every game back over the last 3 complete UTC days from `cursor=*` with the D4 parameters, passing back each response's `cursor`. Stop when any of these is true:
  - no `reviews` key comes back (end of stream; the key is missing, not an empty list)
  - the cursor comes back unchanged
  - a page's oldest review is older than the window start (keep only the in-window reviews from that page)
- **Output:** one file per complete UTC day, named by the date the reviews were created: `data/reviews/date=2026-10-07.parquet`. A day whose file already exists is skipped.
- **Why:** it needs no saved state. Each review lands in exactly one file, a rerun changes nothing, and a failed run is filled in by the next one, as long as successful runs are at most 2 days apart (one missed daily run is recovered; two in a row lose a day). Overlapping windows plus skipping existing files is a standard pattern.
- **Window:** `[today's UTC midnight − 3 days, today's UTC midnight)`, not "now − 72 hours", which would cut the first day in half and leave that half missing for good. Every day in the window gets a file, even an empty one, so a file existing means the day was collected.
- **Writes, all-or-nothing with a last chance:** a clean run writes every day. If any game failed (network error after retries, a broken page, or hitting the page cap), the newer days wait for a clean run, but the oldest day is written anyway without the failed games' rows, because it leaves the window after this run. The missing `(appid, day)` pairs go in the run summary (`data/reviews/_runs/`) and the run exits 1 so the Action emails. Without the last chance, one game that fails every run (a review bomb past the cap, say) would cost every game those days. A removed game (permanent error) is skipped and logged, not failed.
- **Why gaps are acceptable here:** reviews are historical. A missed (game, day) can be fetched later by paging further back, as a backfill would, so a gap is recoverable as long as it's recorded. Player counts are different: Steam only reports the current count, so a missed snapshot is gone forever (see D14).
- **Outages:** after 5 transient failures in a row, the run stops, writes nothing, and exits 1. One failed game mid-run doesn't trip it; a Steam outage does, instead of burning ~2.5 hours on retries. The workflow job also has `timeout-minutes: 90` as a backstop.
- **Safety:** at most 100 pages per game per run (CS2 needs ~42), so one review-bombed game can't stall the job.
- **Dedupe:** on `recommendationid` when saving, because reviews posted during a run can shift the page boundaries.
- **Changed from:** storing the newest `timestamp_created` already collected per game and stopping there (2026-10-04). That needed state the Action could find between runs.

### D6. Retry policy (`collector/steam_http.py`)
- **Decision:** retry only errors that can go away (timeouts, connection errors, 429, 5xx), with exponential backoff and at most 5 attempts.
- **Why:** a 404 / `result: 42` or a 400 is permanent. Retrying it wastes the 1 call/sec budget, so log it and move on.
- a cluster of 403s/429s means throttling; clear those cache files and rerun

### D7. Reviewer privacy
- **Decision:** `author.steamid` is dropped in the parser and never stored.
- **Test fixtures:** 3 reviews each, fake steamids (below the real SteamID64 range), text cut to 300 characters.

### D8. Prices
- **Decision:** `cc=us` everywhere, because prices differ by region. Daily prices use appdetails with many appids plus `filters=price_overview`, so 300 games take a handful of calls.
- **Free games:** in that mode they come back as `data: []`. Recorded as 0 cents with `is_free = true`, so "free" can't be confused with "price missing because the call failed".
- **But `data: []` isn't always free** (2026-10-15): see D19.

### D9. Patch detection
- **Decision:** official posts only (`feeds=steam_community_announcements`). A post is a patch if `"patchnotes" in tags`, OR the title contains patch/update/hotfix/bugfix, OR the title has a version number like 1.4.5.7.
- **Why not the tag alone:** it misses patches. Terraria tags none of its patches, and Valheim's "Patch 0.221.10" was untagged.
- **Known false positives:** the version pattern catches non-patches ("Terraria 1.4.5 - the Launch Date Revealed").
- **Week 2 follow-up:** measure each rule on 20 hand-checked posts; flag any game with zero tagged patches in a year.
- **Backfill:** page backwards with `enddate` until past 12 months. `enddate` is inclusive, so dedupe on `gid`.

### D10. Store page scraping
- **Age gate:** send cookies `birthtime=0; lastagecheckage=1-0-1990; wants_mature_content=1`. Without them, mature games redirect (302) to `/agecheck/app/<id>/`, which returns status 200 and can contain tag-like elements that would be wrong data. Even with the cookies, the run fails for that game unless the final URL's path starts with `/app/<id>/`. (A substring check missed `/agecheck/app/<id>/`; caught by a test on 2026-10-05.)
- **Tags:** taken from the `InitAppTagModal(...)` JSON (with vote counts), not the visible tag links.
- **Fail loudly:** this depends on Steam's page code, so `parse_tags` raises on zero tags and a test parses the saved HTML fixture. A redesign breaks the run instead of silently producing empty tags.

### D11. The game list is frozen
- **Decision:** select ~300 games once, before the first scheduled run; never add games later. Drops (delisted, reviews disabled) are logged with date and reason, and their earlier data is kept.
- **Why:** week 7 compares the same games before and after patches. A monthly refresh would move games in and out mid-study.
- **Rejected:** monthly refresh.
- Frozen 2026-10-06, seed 20261005, 300 games.

### D12. Patch activity is not used in selection
- **Decision:** the draw is grouped by size and main genre only. `patches_6mo` is recorded in games.csv for information.
- **Why:** title/tag patch detection (D9) is unreliable: 553 of 1,370 survivors (40%) showed zero patches in 6 months, including Rust, Overwatch and No Man's Sky, which name their updates ("LIVESTOCK", "COSMO", "Season 4") without patch keywords or tags. Grouping on a measure this noisy would control nothing.
- **Changed from:** targeting ~75–80% patch-active games (2026-10-04).
- **Follow-up:** better patch detection in weeks 2–3 (full post text, Gemini classification, possibly Steam's event categories); the patch-active share of the final 300 is measured then.

### D13. English review rate is a threshold, not a ranking
- **Decision:** keep candidates with ≥1 English review/day; group by size and main genre; draw randomly within groups with a fixed, logged seed. Cap the 100+/day group at ~40 games.
- **Why:** the 100-review rate can span hours for big games, so ranking on it would select for current spikes (review bombs, patch surges). As a low bar, that noise doesn't change who passes.
- **Rejected:** taking the top 300 by rate.
- **Validated (2026-10-08):** the rates measured at selection matched what was collected in the first 3 days: medians 3.2 vs 3.0 (1–10/day), 17.2 vs 15.0 (10–100), 131 vs 125 (100+). See R1.

### D14. Player counts every 4 hours keep partial snapshots
- **Decision:** each run, one `GetNumberOfCurrentPlayers` call per game, written to `data/players/hour=YYYY-MM-DDTHH.parquet` (`appid`, `player_count`, `fetched_at`). Whatever succeeded is written; failed and skipped games go in the run summary (`data/players/_runs/`). The run exits 1 only if most games failed, or after 5 transient failures in a row (the same outage breaker as D5). An hour whose file exists is skipped, so a rerun changes nothing. A removed or unknown game is skipped and logged.
- **Why not all-or-nothing like D5:** Steam only reports the current count. A missed snapshot can't be fetched later, so holding back 299 good counts because one game failed would lose them for good.
- **Schedule:** every 4 hours at minute 7 (`7 */4 * * *`). Each run costs ~6 Actions minutes (setup plus 300 calls), so this is ~1,200 minutes a month; with reviews (~500), ~1,700 of the 2,000 included in GitHub Free for private repos. The file names allow hourly runs, but hourly would be ~4,300 minutes a month. Confirm real usage in Settings → Billing after a few days.
- **Rejected:** all-or-nothing writes (loses data that can't be recovered); hourly runs (over the free minutes).

### D15. GitHub Actions setup
- **Decision:** two workflows (`reviews.yml` daily at 10:17 UTC, `players.yml` every 4 hours at minute 7), each: install pinned requirements, run pytest, collect, check, commit the data. Both share one `concurrency` group so they never push at the same time.
- **Commit even after a failure:** the check and commit steps run unless the job was cancelled (`!cancelled()`). A failed reviews run still writes its last-chance day and run summary, and a partial player snapshot can't be fetched again, so the data is saved first and the job is still marked failed, which sends an email.
- **No secrets needed:** reviews and player counts don't use the Steam API key.
- **Requirements:** `requirements.txt` pins only what the collectors and tests import. A full `pip freeze` on Windows includes Windows-only packages (e.g. `pywin32`) that fail to install on the Linux runner; notebook packages are in `requirements-dev.txt`.
- **Setup gotcha (2026-10-08):** the first push failed with exit code 128 because the repo let workflows only read. Fix: Settings → Actions → General → Workflow permissions → Read and write.

### D16. One-off review backfill (2026-10-10)
- **Decision:** `python -m collector.backfill`, run locally once. For each game, `fetch_window` over `[2025-10-05 00:00 UTC, 2026-10-05 00:00 UTC)`, both ends fixed so every game and every resumed run covers the same year, with at most 50 pages (5,000 reviews). It ends exactly where the Action's first file (`date=2026-10-05`) begins, so the two sets never overlap. Same D4 parameters and schema as the daily files.
- **Output:** one file per game, `data/backfill/reviews/appid=<id>.parquet` (gitignored), written with `storage.write_parquet`. A game whose file exists is skipped, so the run is resumable: after a crash, rerunning continues with the next game. A game with no reviews in the year still gets an empty file.
- **Cap counted from Oct 5, not from today:** `fetch_window` normally pages from the newest review, so the pages needed to get back to Oct 5 would come out of the 50. CS2 (~1,000/day) would spend ~60 pages on that and backfill nothing. So `cursor_at` first pages forward to the page that crosses Oct 5 (at most 100 pages, otherwise the game fails), and `fetch_window` starts from that cursor. This costs one extra call per game. The pages newer than Oct 5 grow by ~10 a day for CS2 (~60 on Oct 10), so rerun before ~Oct 14, or raise `SKIP_PAGES`.
- **Hitting the cap is fine:** unlike D5, a capped game is written, not failed. For busy games, 5,000 reviews reaches back only weeks or months (Half-Life 2, ~34/day: back to 2026-04-20).
- **How far back each game goes:** `data/backfill/reviews/_summary.json`, one entry per appid: `pages`, `rows`, `skipped`, `capped`, `earliest` (date of the oldest review fetched) and `complete_from` (the first day with every review). For an uncapped game, `complete_from` is the start of the year. A capped game stopped partway through its earliest day, so its `complete_from` is the day after `earliest`. Analyses that count reviews per day must start each game at its `complete_from`. Removed games and failures get an `error` entry and no file.
- **Failures:** the same rules as `reviews.collect`. A transient failure or broken page means no file for that game and the run exits 1, so a rerun retries it. A permanent error is logged and skipped. After 5 transient failures in a row, the run stops. Each game's summary entry is saved before its parquet file, so a crash can leave an entry without a file (refetched and overwritten by the rerun), never a file without an entry.
- **Results (2026-10-10):** 300 of 300 games, 847,438 reviews, 8,750 pages in ~3 hours, zero errors. 99 games hit the 5,000-review cap (see L5); coverage is in the `review_coverage` table.

### D17. News collection with full post text
- **Decision:** official announcements only (`feeds=steam_community_announcements`), with full post bodies (no `maxlength`). Backfill: every post from 2025-10-05, one file per game (`data/backfill/news/appid=<id>.parquet`), resumable. Daily: each run fetches the last 7 days and writes `data/news/fetched=YYYY-MM-DD.parquet`; the overlap means a late or missed run never loses a post, and the loader dedupes on `gid`.
- **No `is_patch` column:** the patch rule (D9) is still being measured, so it's applied in SQL or a notebook, where changing it doesn't mean refetching.
- **`gid` is stored as text:** Steam's post IDs are unsigned 64-bit numbers and can exceed Postgres `bigint`.
- **Failure handling like players (D14), not reviews (D5):** write whatever succeeded; exit 1 only if most games failed or the breaker trips. Posts stay fetchable for days, so partial files are safe.
- **Results (2026-10-13):** 7,381 posts from 265 games (~28 per game per year among games that post).

### D19. Daily price snapshots (2026-10-15)
- **Call:** `store.steampowered.com/api/appdetails?appids=1,2,3,...&cc=us&filters=price_overview`, 100 appids per call, so 3 calls for 300 games. Batching only works with `filters=price_overview`. Checked 2026-10-15: all 100 appids came back in each of the 3 batches. An appid missing from a response means the batch is too big; it counts as failed.
- **Four outcomes,** stored in `status`:

  | Response | `status` | Prices | `is_free` |
  | --- | --- | --- | --- |
  | `price_overview` | `priced` | `initial`, `final`, `discount_percent` (already cents) | false |
  | `data: []`, and `is_free` | `free` | 0 (D8) | true |
  | `data: []`, not `is_free` | `no_price` | NULL | false |
  | `success: false` | `not_found` | NULL, not 0 | NULL |

- **Why `no_price` exists:** cross-checking the 23 `data: []` games against appdetails, 22 are free-to-play. Call of Duty (1938090) is not free: it's the series hub, sold only as 10 edition packages, so it has no single price. Calling it free would be wrong, so each `data: []` game gets one full appdetails call (no filter) per run to read `is_free`, ~23 extra calls. A static list would go stale if a game changes.
- **Currency:** every price must be USD. Anything else means `cc=us` silently failed, so the run raises and writes nothing rather than mix currencies.
- **Storage:** like the other collectors. One file per UTC day, `data/prices/date=YYYY-MM-DD.parquet`, skipped if it exists, written atomically, with `fetched_at` per row. Run summary in `data/prices/_runs/` with counts per status and the `not_found`, `no_price` and failed appids. Loaded into `price_snapshots` (primary key `appid, snapshot_date`); `fact_prices` gives dollars and `is_discounted`.
- **Failures:** like players (D14). Today's price can't be fetched later, so whatever succeeded is written. Unlike players, any failed game makes the run exit 1: with only 3 calls, one failure is a whole batch. The step runs even if reviews or news failed.
- **A partial day stays partial:** if a batch fails, that day's file is written without those games, and a rerun the same day sees the file and skips. Those games have no price that day. Same tradeoff as players (D14): refilling would mean merging into an existing file, which breaks skip-if-exists; the gap is in the run summary's `failed`.
- **Timing:** the snapshot is usually taken before the 10 a.m. Pacific sale start, but not always. Compare `fetched_at` with the sale's start time, never `snapshot_date`.
  - The job is scheduled for 10:17 UTC (3:17 a.m. Pacific), and runs start up to 5–7 hours late (R2). Sales start at 10 a.m. Pacific: 17:00 UTC in summer time, 18:00 UTC in winter.
  - An on-time run misses a sale's first day; it shows up in the next day's snapshot. A run 7 hours late (17:17 UTC) in summer time lands just after the start and catches it. In winter, even that run is before 18:00 UTC.
  - So whether a snapshot on a sale's first day is discounted depends on how late the run was, and `snapshot_date` can't tell. The start as a timestamp: `(start_date + time '10:00') AT TIME ZONE 'America/Los_Angeles'` (`steam_sales` stores dates only). The same applies to the last day, which ends at 10 a.m. Pacific.
  - Fine for week 7, which works in days around a patch, as long as sale-day flags from prices use `fetched_at`.
- **Data check** (`checks/prices.py`, after the reviews check): fails on final above initial, a discount outside 0–100 or more than 1 point off `round(100 × (1 − final/initial))`, a priced row missing a price or at 0 cents, a free row with a nonzero price, a price on a no_price/not_found row, duplicate appids, more than 5 games without a row (~295 of 300), or more than 5 not_found. Today's real snapshot passes; the discount rule matched all 277 priced rows exactly.
- **First run:** 277 priced (53 discounted), 22 free, 1 no_price, 0 not_found (test run 2026-10-15, not kept; the first kept file comes from the Action).

### D20. Review embeddings (2026-10-15)
- **Model:** `sentence-transformers/all-MiniLM-L6-v2`, the standard baseline: fast on a CPU, 384 dimensions, good enough for clustering and retrieval. `normalize_embeddings=True`, so every vector has length 1, cosine similarity is a plain dot product, and pgvector's cosine distance works later.
- **Which reviews:** every review with `NOT is_short` (D18), from `reviews`: 701,330 on 2026-10-15. Coverage, dates and the rest are filtered at analysis time, not here, so one set of vectors serves every analysis.
- **BBCode is stripped before embedding:** `clean_for_embedding` removes Steam's tags (`[h1]`, `[b]`, `[spoiler]`, `[url=...]`, `[list]`/`[*]`, ...) and keeps the text inside them. Tags cost tokens and add noise. The tags are matched by name, so bracketed text that isn't a tag (`[10/10]`, `[x]`) stays. 9,483 non-short reviews (1.4%) contain tags. The database keeps the original text; only the model sees the cleaned version.
- **Truncation:** the model reads at most 256 tokens and silently ignores the rest, so the longest reviews are embedded from their opening only.
  - **Prediction (written before querying):** about 8% of non-short reviews are over 1,000 characters. Not blind: the week 2 length-by-playtime table showed the 1,000+ bucket at 4.6–6.7% of all reviews, and ~73% of reviews are non-short.
  - **Result:** **7.8%** (54,468 of 701,330). Counting real tokens on a random sample of 20,000 (cleaned text, with special tokens): **6.6% exceed 256 tokens**, and almost all of them are over 1,000 characters too. At ~4.2 characters per token, the real cutoff is closer to 1,080 characters. The median over-limit review has 406 tokens, so the model sees about its first 60%.
  - **It hits the most negative slice (F3):** reviews over 1,000 characters are 66% positive, vs 82% for the other non-short reviews.
  - **Accepted for clustering:** a review's opening usually states its main complaint. Week 5's RAG splits long reviews into chunks, which is the proper fix.
- **Never mix two models' vectors:** vectors from different models or settings live in different spaces, and comparing them gives meaningless results with no error. `data/embeddings/_meta.json` records model, `max_seq_length` and `normalize`. A run whose settings differ raises before writing anything.
- **Resuming by ID, not chunk number:** new reviews arrive daily, so a list position would stop meaning anything. Each run:
  1. reads only `recommendationid` from the existing part files;
  2. streams non-short reviews with a server-side cursor, 10,000 at a time, so it never holds all the texts;
  3. skips the IDs already done and embeds the rest, 10,000 per `part-<first id>.parquet`, written atomically.

  An interrupted run continues, a rerun after new reviews embeds only those, and a rerun with nothing new does nothing. A part file's first ID can't collide with an existing part, because every existing part's first ID is already done.
- **Storage:** `recommendationid` int64 and `embedding` as 384 float32 values (`fixed_size_list`). float32 rather than float64 halves the size, to about 1.1 GB. `data/embeddings/` is gitignored: too big for the repo, and rebuildable from the database.
- **Kept out of CI:** `sentence_transformers` (torch, gigabytes) is imported inside `main()` only and listed in `requirements-dev.txt`. Tests pass `embed_new` a fake `encode` that returns random unit vectors, so they run in seconds without the 90 MB model.
- **Cost:** 37 reviews a second on the laptop CPU (smoke run of 3,000), so the first full run takes **about 5 hours**. Daily top-ups are ~2,000 reviews, about a minute.
Don’t run the loader during an embedding run.
- **Checked (2026-10-22):** after loading through 2026-10-21, 741,200 of 741,200 non-short reviews are embedded (75 part
  files), all unit length. Nearest neighbours of a crash review, within one 10,000-review part file: the top 5 are all
  about crashes (similarity 0.60–0.70), vs 0.20 on average for random reviews.

- **Neighbour check (2026-10-23):** 50,000 reviews from 5 random part files, top 10 per query. Queries picked by keyword weren't always about that topic (the "refund" query was about co-op kicks; the first "matchmaking" query mixed crashes and matchmaking), and neighbours followed each review's main complaint. With single-topic queries:
crash 8/10 on topic (0 same game), matchmaking 10/10 (2 same game); top-10 similarity A–B vs ~0.20 for random reviews. Refund stays mixed for any pick: it's an outcome that follows many complaints, not a complaint, so it isn't a week 3 topic (possible separate flag). One vector per review means clustering gives one topic per review;
topics are labeled separately, several per review allowed (D23).

### D21. Measuring the patch rule (2026-10-16)
- **The rule lives in views, not a table:** `news_patch_flags` (one row per post, one column per rule: `rule_tag`, `rule_keyword`, `rule_version`) and `patch_events` (posts any rule flags), in `sql/patch_events.sql`. The rule will change in week 3; a view always reflects the current one, with no rebuild.
- **SQL and Python must agree:** the rule exists twice, as `is_patch` (`collector/parse.py`) and as the views. `notebooks/04_patch_events.ipynb` checks them against each other: they agree on all 7,482 posts. Postgres regexes use `\y` for a word boundary (`\b` is backspace there), and `rule_version` uses `~*` because Python compiles the whole pattern with `re.I`.
- **Official posts only:** all 7,482 posts are `steam_community_announcements`, so the title rule (D9) isn't seeing press articles.
- **Flagged:** 3,026 of 7,482 posts (40%). By rule, overlapping: tag 1,757, keyword 2,550, version 1,251.
- **Hand-check sample:** four groups, each defined by the first rule that fires, so every post is in exactly one and dropping a rule shows exactly what is lost:
Patch = the post announces changes that are now live in the game players are playing.
Beta or test-branch patches and DLC releases are both labeled a 0.

  | Group | Posts | Measures |
  | --- | --- | --- |
  | `tag` | 1,757 | the tag rule's precision |
  | `keyword_no_tag` | 1,163 | the precision of what the keyword rule adds |
  | `version_only` | 106 | the precision of what the version rule adds |
  | `none` | 4,456 | the misses |

  10 posts per group, at most one per game (so one prolific developer can't fill a group), ordered by `md5(gid)`, so the sample is the same on every run. Labeled blind: `data/labels/patch_posts_to_label.csv` is shuffled and has no group; the key is `data/labels/patch_sample_key.csv`. Overall precision weights each group by its size, not a plain average of four equal samples.
- **`version_only` barely matters:** 106 posts (1.4%). Even at poor precision it adds few wrong events, so keeping or dropping it hardly changes week 7. About 21 of the 106 contain dotted dates ("Extension of server maintenance [23.09.2026]"), the known false positive.
- **Recall is rough:** `none` is 60% of posts and only 10 of them are checked. If 1 of the 10 is a real patch, the Wilson interval puts the misses at about 80 to 1,800 posts. The recall range uses only `none`'s interval and ignores uncertainty in the flagged groups' precision, so it's a rough figure, reported as a wide range rather than fixed with more hand samples now.
- **Plan (week 3):** Gemini labels all 4,456 unflagged posts, which measures the misses directly; these 40 hand labels become the check on Gemini.
- **Known gap, not fixed before measuring:** the keyword rule matches whole words only, so "Patches", "Updates & Fixes", "Hotfixes" and "Updated" don't match (in Python too, so parity still holds). If the `none` group turns up such titles, widen it (e.g. `patch(es)?|updat(e|es|ed)|hotfix(es)?`), re-measure, and record both versions here.
- **What counts as a patch (2026-10-22):** a post announcing at least one change that is now live in the game players
  are playing, whether or not players notice it, and whatever it's called (patch, update, hotfix, season). Judged from
  the post body, not the title.
  - **1:** bug fixes, balance, content updates and seasons, in-game events the developers switched on, server-side
    changes, security/engine fixes, Early Access builds, leaving Early Access (noted "1.0"). A status roundup counts if
    it reports one deployed fix.
  - **0:** roadmaps and "coming soon", a new game's launch, demos and pre-release posts, test servers and beta branches,
    maintenance notices, sales, streams, community events and showcases, recaps of an update that has its own post.
- **Results:**

  | Group | Patches | Rate (95% Wilson) | Posts |
  | --- | --- | --- | --- |
  | `tag` | 9/10 | 90% (60–98%) | 1,757 |
  | `keyword_no_tag` | 7/10 | 70% (40–89%) | 1,163 |
  | `version_only` | 6/10 | 60% (31–83%) | 106 |
  | `none` | 2/10 | 20% (6–51%) | 4,456 |

  - **Sizes are live counts:** the notebook weights by current post counts, so estimates drift as posts arrive. After
    the 2026-10-22 reload (7,620 posts): 909 estimated misses of 4,545 unflagged; precision and recall unchanged.

  - **Overall precision 81%**, weighted by group size.
  - **About 890 missed patches** among the 4,456 unflagged posts, so **recall about 73%** (rough range 52–91%).
  - **Recall is a first estimate only:** each `none` label stands for ~446 posts. Reviewing 6 labels against the
    definition moved recall from 67% to 73%; one `none` label accounted for most of that.
- **Where the rule goes wrong:**
  - `tag` is reliable. Its one 0 is a real patch for a separate demo app.
  - `keyword_no_tag` adds real patches, but "update" also matches demos, closed betas and "Community Update" newsletters.
  - `version_only` is a coin flip on 106 posts (~50 false events), small enough to keep or drop.
  - The 2 misses in `none` name no patch: an in-game event going live after maintenance, and an anniversary event.
- **Follow-ups:**
  - **Week 3:** Gemini labels all 4,456 unflagged posts, checked against these 40. The prompt includes hard negatives
    (FC 27 closed-beta notes, demo updates, a mod.io map showcase). Test excluding titles with demo / beta / test
    server / community update against these labels. Add a patch type (bugfix, balance, content, technical, server-side).
  - **Week 7:** merge a game's patch posts within a few days into one patch episode. Beta-branch posts give an early
    date for some patches. The Oct 2025 Unity security patches are a negative control (patches that shouldn't change
    reviews).
  - **Added 2026-10-23 (test-set labeling):** open beta = 1 if the whole game is the open beta (the live game), 0 if
    it's an opt-in branch. Same-day or next-day scheduled updates that list their changes = 1 (many games post only
    once per update; the date error is under a day); further-out schedules and maintenance-only notices = 0. Free
    DLC released to every owner = 1 (content); paid DLC and free DLC previews = 0 unless the base game also changes.
  - **Updated 2026-10-23:** Ashenfall (`version_only`) relabeled 1 under the same-day rule. With the test set's 30
    unflagged posts (5 patches, D22), the unflagged patch rate is 7 of 40 (17%, 95% interval 9–32%). With current
    group sizes (7,620 posts): precision 81%, about 795 missed patches of 4,545 unflagged, **recall about 76% (range
    63–86%)**, up from the week-2 estimate of 73% (52–91%).

### D22. Patch labels from Gemini (2026-10-23)
- **Setup:** `gemini-3.8-flash`, temperature 0, prompt `prompts/patch_v1.txt` (the D21 rules plus 6 examples from the
  development set), structured JSON output (reason, is_patch, patch_type). Free tier: 5 requests/minute and 20/day,
  so 20 posts per call (`BATCH = 20`, used for development, test and full runs alike). Answers cached per prompt
  and model in `data/gemini/`.
- **Development set (34 of the 40 week-2 posts, excluding the 6 used as examples):** 32/34. One disagreement was a
  week-2 label made before the same-day rule existed (Ashenfall, relabeled 1); the other (Sky's anniversary) is
  genuinely ambiguous and was left alone rather than tuning the prompt to one post: 33/34. v1 frozen.
- **Test set (50 posts, labeled and committed before the prompt was written):** Gemini agreed with 45/50 as labeled;
  the D9 rule with 35/50. All 5 disagreements were hand-label errors under the written rules (3 rules were added
  during labeling and earlier labels weren't rechecked); corrected, Gemini 50/50 and the rule 34/50 (precision 15/20,
  recall 15/20). Only disagreements were re-reviewed, so 50/50 is an upper bound and 45/50 a lower bound.
- **Next:** label the 1,187 posts from L4's 99 untagged games first, then all unflagged posts (~228 calls, ~12 days).
  A consistency pass over every note mentioning beta, scheduling, DLC, events, demos or tests (9 posts) found no
  further labels breaking a rule.   Routine weekly event rotations (e.g. Forza's Festival Playlist) count as patches under D21 but are minor; patch types don't separate them yet. Week 7 may need an "event" type in a future prompt version.

- **Frozen 2026-11-03 for test labeling:** 22 topics. Changes after this date go in a new version, after the test.

- **Model switch (2026-11-04):** gemini-3.8-flash returned 503 (overloaded) on every run from 11-02 to 11-04, including
  a one-line test request; 972 of 1,162 priority posts were labeled. Switching to gemini-3.6-flash (5/minute, 20/day),
  same prompt v1 and batch size 20. **Rule, set before running:** adopt it if it agrees with at least 32 of the 34
  development posts; then run the 50 test posts once and report the score whatever it is. Every full-run label
  comes from the new model; the 3.8 Flash answers stay in their own file as a record.

- **Result (2026-11-05):** 3.6 Flash passed the adoption rule (33/34 development posts) and
  agreed with **49/50 test posts**: precision 20/21 (95% Wilson 77–99%), recall 20/20 (84–100%).
  The rule on the same labels: 40/50, precision 15/20, recall 15/20. The one disagreement is
  STALZONE "Another wave of rumors" (2026-10-19), a short lore teaser labeled 0. Gemini read
  "head to the Path of Fools and uncover the truth" as an in-game stash going live (1). It's
  borderline, like Sky's anniversary, so the label and prompt are unchanged. All full-run
  labels from here use 3.6 Flash.
- **Correction (2026-11-05):** the rule's corrected test score above should read 40/50, not
  34/50. Precision 15/20 and recall 15/20 mean 5 false positives and 5 misses. The rule's SQL
  hasn't changed since 2026-10-18, so 34 was an arithmetic slip.
- **Model switch 2 (2026-11-12):** gemini-3.6-flash returned 503 on every run since 11-10 afternoon
  (552 of 1,162 priority posts labeled), matching forum reports of widespread 503s on 3.6/3.8 Flash.
  Switching to gemini-3.5-flash-lite (RPM __, RPD __), same prompt v1, batch 20. **Rule, set before
  running:** adopt if it agrees with at least 32 of 34 development posts; then run the 50 test posts once
  and report the score whatever it is. If adopted, all 1,162 priority posts are relabeled with it; the
  3.6 Flash answers stay as a record and are compared with it on the posts both labeled.
- **3.5 Flash-Lite (2026-11-12): 31/34 development posts, not adopted.** Misses: Eye on Ashenfall
     (next-day rule), CODE VEIN II demo update (demo rule; it labeled a demo as a patch), Sky's 7th
     Anniversary (known borderline). Test set not run.
- **Back to 3.6 Flash (2026-11-13):** Lite was not adopted (31/34), so 3.6 Flash stays the adopted model;
  its 552 priority labels stand and the run resumes from there. The AI Studio rate-limit page shows peak
  usage over the last 90 days, not today's count, so the daily limit was never the problem; the blocker is
  503 overload on Google's side.
- **Priority run complete (2026-11-15):** 1,162 of 1,162 posts from the 95 games with no patchnotes tag.
  Gemini: 355 patches; the keyword rule: 185 (Gemini adds 216, drops 46). Games with a detected patch:
  40 -> 51 of 95. 13 games the rule gave no patches have 96 (GTA V Enhanced 29, Overwatch 26, Aimlabs 15).
  44 games still have none: candidates for the week-7 low-patch group after hand checks.
  Types: content 282, bugfix 120, balance 108, technical 64, server-side 5. 
- **Spot check (2026-11-25, blind, 10 posts per group):** labels made before seeing Gemini's answers,
  then reviewed against D21 (3 of 20 corrected: Heartopia maintenance with fixes, Void War opt-in beta,
  Siege season reveal). Gemini right on 9/10 posts it added and 8/10 it removed. All 3 disagreements
  are about timing: whether changes were live on the post date (Siege Y11S2 addendum, CoD anti-cheat
  update, Siege Solid Snake reveal). Each needed information from other posts. No content-rule errors.
  Sample in data/labels/patch_spotcheck.csv.
- **Consequence for week 7:** patch dates from single posts can be off by days to weeks. Merge each
  game's nearby patch posts into one episode, dated by the post saying the update is live.

### D23. Complaint topics and labeling rules (2026-11-01)
- **A review gets a set of topics:** zero, one or several. "Combat is repetitive and the story forgettable" is two.
- **Count a topic only if the review names the problem** clearly enough that a developer would know what to fix.
  "Worst game ever" names nothing, so no topic.
- **Mentions aren't complaints:** "I played 8 hours" is no topic; "after 8 hours there's nothing left to do" is
  topic 17.
- **Complaints in positive reviews count** and are labeled the same way; the analysis separates them by thumbs-up/down.
- **Outcomes aren't topics:** refunding, uninstalling or quitting. Label the problem that caused it (D20).
- **Jokes and hyperbole** ("this game ruined my life", from fans) get no topic.
- **Not in English:** flagged `not_english`, no topics (L8).
- **A deliberate design choice the player dislikes is not a bug.** It belongs in the design topic it's about.
- **Source:** topics found by clustering and keyword checks in `notebooks/06_topics.ipynb` (2026-10-30).
- **Second pass (2026-11-07), before any topic prompt:** Claude reread all 160 test reviews
  against D23 and suggested changes to 56: 34 decided by a written rule or by consistency
  with other labels, 22 judgment calls. All 56 accepted. 104/160 reviews (65%) unchanged
  from the first pass (126/160, 79%, counting rule-based changes only). Main shifts:
  updates_support 6→14, controls_ui 16→25, price_value 19→14 (refunds are outcomes),
  wont_launch 5→3 (controller support is topic 8). First-pass labels are in commit 72d9e7c;
  the topic prompt is scored against both versions.
- **Gaps for v2:** feature requests in positive reviews (rows 11, 15, 93, 123) aren't covered.
- **Clarifications (2026-11-08), from the second pass, before any topic prompt run:**
  - `accounts_drm` includes always-online requirements and anti-cheat software that block play.
  - `gen_ai` includes calling content "AI slop" or "AI-generated": it claims AI was used. Add the
    writing/art/audio topic too if the review also criticizes it. Test row 91 and 158 relabeled story;gen_ai.
  - Outcomes include "don't buy" and "waste of money", not only refunds.
  - `difficulty_combat` balance includes a game's economy.
  - `multiplayer` includes server browsers, server policies and bots filling matches.
  - `worse_than_predecessor` excludes simply recommending another game or comparing with the genre.
  These came from reviewing test-set reviews, so the prompt's test score may be slightly optimistic.

#### Technical

**1. Crashes** (`crash`). The game closes, freezes or hard-locks during play.
- *Not this topic:* fails before reaching gameplay → 2; low frame rate → 3.
- *Evidence:* c3 (10/10), c33.

**2. Won't launch / compatibility** (`wont_launch`). The game can't be started or played on the player's system.
- *Includes:* launch errors, error codes, black screens at startup, Steam Deck/Linux/OS-version problems.
- *Not this topic:* runs, but slowly → 3; starts, then crashes → 1.
- *Evidence:* c0 (8/10), c18.

**3. Performance & optimization** (`performance`). It runs, but badly: low or unstable frame rate, stutter, long
  loading, high hardware demands.
- *Evidence:* c7 (10/10), c33.

**4. Bugs & glitches** (`bugs`). The game runs but doesn't work as intended: broken quests, softlocks, physics or AI
  glitches, progression-blocking bugs, broken audio.
- *Not this topic:* crashes → 1; can't run → 2; lost saves → 5; a deliberate design the player dislikes → its design
  topic (general rule).
- *Evidence:* c22 (10/10), c18.

**5. Lost saves & progress** (`lost_saves`). The game has an issue saving progress, whether that be through crashing or failing to save or autosave
- *Not this topic:* a deliberate progress reset by design (e.g. prestige systems) → 17 or 18
- *Evidence:* c35 (10/10).

**6. Servers & connectivity** (`servers`). Online play fails technically: can't connect or join, disconnects, lag,
  server outages, online-only games unplayable while servers are down.
- *Not this topic:* how multiplayer is designed or how few people play → 13.
- *Evidence:* c23 (6/10 connection; the others are multiplayer design).

**7. Accounts, launchers, DRM & privacy** (`accounts_drm`). Game requires 3rd party, account, or verification that makes the game frustrating. Coult be associated with running in the background or tracking.
- *Evidence:* c8 (8/10).

**8. Controls, camera & UI** (`controls_ui`). Game has poor controls, frustrating camera or confusing UI.
- *Hint:* "the controls are unresponsive" → 8; "the dodge timing is unfair" → 18.
- *Evidence:* c27 (10/10), c39 (5/10).
- *Includes:* input devices (controllers, wheels, Steam Deck controls), missing quality-of-life conveniences, unclear item or menu information.

#### Business

**9. Price & value** (`price_value`). The purchase price vs. what you get: "not worth $X", "wait for a sale", too
  short for the price.
- *Evidence:* c12 (5/10), c11.

**10. Monetization & pay-to-win** (`monetization`). Spending *inside* the game: microtransactions, gacha, loot boxes,
  battle passes, pay-to-win, features behind a paywall.
- *Evidence:* c16 (5/10), c11.
- *Includes:* subscription terms and gacha odds.

**11. DLC practices** (`dlc`). Paid add-ons and how content is split: too many DLCs, content cut from the base game,
  paid DLC during Early Access, editions.
- *Evidence:* c29 (8/10).

#### Players & developers

**12. Cheaters, toxicity & moderation** (`cheaters_toxicity`).Cheaters, toxic players, report systems, wrongful bans, scams
- *Evidence:* c30 (5/10).

**13. Multiplayer & co-op design** (`multiplayer`). How multiplayer is designed or populated.
- *Includes:* matchmaking, PvP balance, missing or limited co-op, host-only progress (by design), too few players.
- *Not this topic:* can't connect, disconnects, lag → 6; a multiplayer bug → 4 or 5; cheaters, toxicity → 12.
- *Evidence:* c24 (5/10), c23; "dead game" keyword check (est. 0.2%, merged here).

**14. Updates & developer support** (`updates_support`). Updates or team behind updates made poor changes that either broke the game or made it worse or the game stopped getting updates / was abandoned.
- *Not this topic:* too little content with no mention of updates → 17; both → 14 and 17.
- *Evidence:* c32 (6/10).
- *Includes:* fear the game will be abandoned, e.g. a sequel announced before the game is finished.

**15. Generative AI** (`gen_ai`). The game or company uses generative AI to make content (art, voices, writing,
  music), or the company is moving toward AI.
- *Not this topic:* bad enemy, companion or bot AI → 18; an upscaling setting → 3 or 8.
- *Evidence:* c21 (3/10; the rest of the cluster is game-AI complaints).

**16. Politics & social themes** (`politics`). Objections to the political or social content of the game, or to the company’s political conduct, in any direction: e.g. ‘woke’/DEI, religious references, sexualized designs, developers’ politics. 
- objecting to the politics or message → 16; criticizing the writing's quality → 19; can be both.
- *Evidence:* keyword check, est. 0.8%.

#### Design

**17. Boring, repetitive, grind or too little content** (`boring_grind`). The game runs out of things worth doing.
- *Includes:* repetitive loops, grind and slow progression, nothing to do after X hours, too short, shallow systems.
- *Not this topic:* too hard or too easy → 18; dull story → 19; only mentions playtime → no topic.
- *Also:* "only fun with friends" is 17 unless it names a multiplayer problem.
- *Example (both 17 and 18):* "you can max everything out very quickly, then it becomes boring. The game is way too
  easy to optimize."
- *Evidence:* c10 (10/10), c13, c37, c19, c5.

**18. Difficulty, balance & combat** (`difficulty_combat`). Too hard or easy, difficulty spikes, unbalanced parts of the game (builds, combat feel, boss design, bad enemy AI)
- *Evidence:* c2 (7/10), c1, c36, c26.

**19. Story, writing & characters (story). Poor story, writing, dialogue or characters.
- *Evidence:* c25 (7/10), c28 (6/10).
- Not this topic: how it’s voiced → 22

**20. Tutorial & onboarding** (`tutorial`). Bad or missing tutorial, too complex to learn, "had to watch videos"
- *Evidence:* c15 (9/10).
- *Not this topic:* can't get through the tutorial because of the controls → 8.

**21. Worse than predecessor or a copy** (`worse_than_predecessor`). The complaint is that the game is worse than an
  earlier game in its series, or an inferior copy of another game.

**22. Graphics & audio** (`graphics_audio`). How the game looks or sounds: ugly or dated graphics, bad art style or
  animations, scenes too dark to see, poor sound effects or music, bad voice acting.
- *Not this topic:* low frame rate or stutter → 3; visual bugs such as broken textures or holes in the terrain → 4;
  camera, screen shake → 8; what characters say → 19.
- *Also:* "the art is worse than the old games" is 22 *and* 21.
- *Evidence:* keyword check: broad search 12.1% of negative reviews but 0/20 complaints (mostly praise);
  narrow search 0.9%, 12/20 relevant, est. 0.55% (a floor).

### D24. Plan: do patches change reviews?
- **Question:** after a patch, do a game's reviews get more positive, and does it depend on the kind of patch?
  Every rule below is set before looking at any review, player or price number around a patch. A change made after the first outcome query goes in a new dated bullet marked "changed after seeing results".
- **Patch posts:** Gemini `is_patch` (prompt v1, 3.6 Flash, D22) for every official post before 2026-10-23. Still to label first: keyword-only and version-only posts (1,085, ~55 calls). Tag-flagged posts (1,770, ~89 calls):
  **decide** whether to label them too (gives patch types for every episode; the tag rule is ~90% precise but has no type) or trust the tag and run the type analysis on Gemini-labeled episodes only.
- **Episodes:** a game's patch posts whose dates are at most 3 days apart are one episode. Day 0 is the UTC date of its first patch post; the episode ends on its last post. Merging absorbs hotfixes after a big update and the timing errors found in the spot check (D22). Episode types: the union of its posts' `patch_type`.
- **Windows:** before = days −14 to −1, after = the 14 days following the episode's last post. Day 0 to the last post are left out (partial and mixed days). An episode is used only if no other episode starts within 14 days before day 0 or after its end. **Sensitivity:** the same with 7-day windows.
- **Exclusions:**
  - any window day before the game's `review_coverage.complete_from` (L5), or in its first 30 days after release (F2);
  - any window touching a Steam seasonal sale (`steam_sales`, F2: sales change who reviews and how many). For episodes after 2026-10-15, also any window with the game discounted (`price_snapshots`); earlier single-game discounts are unknown (limitation);
  - the 9 games that left Early Access in the period (L6): case studies, not the main estimate;
  - fewer than 30 reviews in either window (metrics.md).
- **Feasibility (2026-11-28, from patch dates and selection-time review rates only, no outcomes):** 3,820 patch
  posts in 221 games form 2,294 episodes (median 7 per game). With 14-day windows, 319 are isolated, in range and
  away from Steam sales (147 games); about 253 (117 games) come from games fast enough for 30 reviews per window.
  With 7-day windows, about 441 (106 games). Isolated episodes come from games that patch less often; weekly
  patchers mostly drop out at 14 days, which is the reason for the 7-day version.
- **Outcomes:**
  - **Primary:** change in share positive, after minus before, in points.
  - **Secondary:** reviews per day (after/before ratio); the share of reviews written at 2 hours or less (new
    players); share positive within playtime groups, because a patch that brings back or brings in players changes
    who reviews (F1), and that alone moves share positive.
  - **Exploratory:** daily mean player counts. Snapshots start 2026-10-08 (L7), so this needs posts after the
    2026-10-23 cutoff labeled (480 so far, then ~1 call a day); reported only if 30+ episodes qualify.
  - **Part 2, after topic labels exist (D23):** among negative reviews, the share naming bugs or crashes before vs
    after bugfix episodes. That is the direct test of "do patches fix what players complain about?"
- **Estimate:** one change per episode; average within each game, then across games (each game counts once, as in
  F1–F3); 95% interval by resampling games (2,000 draws). Reported overall and by type: contains bugfix, contains
  content, balance, technical only.
- **Placebo:** for each game, random days with no episode within 14 days (same exclusions, seed logged), as many as
  its real episodes; 200 rounds. Reviews drift over a game's life, so the reported effect is the patch change minus
  the average placebo change. A "patch effect" no larger than the placebo is no effect.
- **Pre-trend check:** for episodes with 28 clean days before, compare days −28 to −15 with −14 to −1. Developers
  often patch *because* reviews are falling; if share positive was already dropping, part of any rise after the
  patch is rebound, not the patch.
- **Negative control:** technical-only episodes, including the Oct 2025 Unity security patches (D21), should show
  no change. If they do, the method is picking up something other than the patch.
- **Predictions (EDIT before freezing; write yours, these are suggestions):**
  1. Fix_tune episodes containing a bugfix raise share positive by 1–3 points more than placebo.
  2. Content episodes raise reviews per day (at least 1.2×) and the share of reviews at 2 hours or less, with little change in share positive.
  3. Technical-only episodes change share positive by less than ±1 point, does not significantly increase reviews per day either.
  4. Balance episodes: overall raises positive share, but less than 1 point.
- **Language:** this compares each game with itself around patches; patches aren't random, so results are associations, stated with the placebo and pre-trend checks next to them.
- **Decided (2026-11-28):** Gemini labels every official post before 2026-10-23, including tag-flagged posts:
  with the rule's posts unlabeled, 1,761 of 2,513 episodes (70%) had no type, leaving 18 technical and 97
  fix_tune episodes before filters. Type groups don't overlap (`patch_episodes.type_group`: any content, then
  fix_tune, then technical); prediction 1 refers to fix_tune episodes.
- **Patch type definitions (2026-11-29), written before checking Gemini's types:** bugfix = fixes something not
  working as intended (crashes, glitches, exploits); balance = deliberate changes to numbers or rules of existing
  gameplay (damage, costs, drop rates, difficulty), not temporary boosts; content = something new to play, see or
  get, including time-limited events, bonus weekends, new features and quality-of-life options; technical =
  under-the-hood changes not about gameplay (engine, security, performance, compatibility, anti-cheat); server-side
  = deployed on the servers without a download, usually alongside another type. A post can have several types.
- **Type check (2026-11-29, blind, 30 Gemini patch posts):** same types on 16/30, same type_group on 28/30.
  content: Gemini 25, me 27, both 25. Gemini marks bugfix/balance/technical more often (7/8/6 vs 3/1/2); in 5
  posts the changes sit past the first 1,500 characters I read (Gemini reads 4,000), so those are gaps in my
  labels. Real Gemini errors: temporary event boosts labeled balance or server-side instead of content (2), UI
  options labeled technical (1). Consequence: type_group is used as is; every technical-only episode is checked
  by hand before the negative control.
- **Added 2026-12-11, before any outcome query:** episodes must end by 2026-10-08, so their after window and the
  14 days checked for isolation fall before 2026-10-23, where every post has a Gemini label; after that,
  post_patch falls back to the rule, which misses ~25% of patches (D21).
- **Added 2026-12-13, before any outcome query:**
  - Negative control: 31 technical-only episodes end by 2026-10-08 (25 games), before the selection filters. If fewer
    than 10 qualify, it is reported episode by episode, with no estimate or interval, as too small to test the method.
  - Launch exclusion: applies only to games that launched in the window (not capped, first review after 2025-10-06);
    launch = first review day; both windows must start 30+ days after it. F2 instead dropped every game's first 30
    days in the data, which for older games would remove 2025-10-05 to 11-03 for no reason.
  - Isolation: no other episode of the same game *overlaps* days −14 to end+14 (not just starts there), so a long
    earlier episode with posts in the before window also disqualifies.
  - Sales and discounts are checked on the two windows themselves, not the days between them.
- **Placebo details (2026-12-13, decided after seeing raw changes, before running the placebo):** a placebo day is a
  single day used as day 0, with before = days −14 to −1 and after = +1 to +14. It must be 14+ days from any real
  episode of the game (any episode, selected or not) and pass the same filters: coverage, launch month, no sale or
  discount in either window, day 0 by 2026-10-08, 30+ reviews in each window. Each round draws as many placebo days
  per game as it has selected episodes, without replacement unless it has fewer eligible days. Games with no
  eligible placebo day are left out of the adjusted estimate; their count is reported. Seed 20261213.
- **Secondary outcome details (2026-12-13, after seeing the primary and pre-trend results, before computing any
  secondary outcome):** reviews per day = log(after/before) review count, averaged like the primary, reported as a
  ratio. New-player share = reviews at 2h or less among reviews with playtime. Positivity within playtime groups
  (2h or less, 2–50h, 50h+) uses a group only when it has 10+ reviews in both windows. All placebo-adjusted the
  same way as the primary outcome.
- **Commit note:** the three 2026-12-13 bullets above were each written before the step they describe, but committed
  together with the results (this commit). The plan in force before any outcome query is commit f4ea88d.
- **7-day sensitivity details (2026-12-15, before running it):** the same notebook with W = 7. Episodes may end by
  2026-10-15 (2026-10-22 minus 7 days, the same logic as the 14-day cutoff), and placebo days likewise. The pre-trend
  check isn't repeated, since it's defined for 14-day windows. Tables are saved to `data/results/` with the window
  in the file name.
- **Technical-only hand check (2026-12-15, 14-day sample, 5 episodes):** read with the outcomes hidden (they had been
  seen once on 2026-12-13).
  - EVE Online 2026-08-25: Transition to Python 3. Confirmed technical.
  - CarX Drift Racing Online 2026-01-26: Announcement that technical work done to improve stability is complete, for a certain game mode runs smoothly for certain players. Confirmed technical.
  - Car Mechanic Simulator 2021 2025-10-23: Announces a security vulnerability was fixed. Confirmed technical. (the Oct 2025 Unity security patch, D21)
  - Gotham Knights 2026-02-26: Update gets Steam Deck verified; no UI or control changes listed. Confirmed technical.
  - Prince of Persia: The Lost Crown 2026-09-10: First live version of a Steam tool that keeps Ubisoft features
    without the Ubisoft Connect launcher having to be installed or launched. Confirmed technical.
  - Result: 5 of 5 confirmed; the negative control is reported for those 5, episode by episode (fewer than 10, per the 2026-12-13 rule). Two could plausibly affect reviews despite being technical: Steam Deck verification may bring new Deck players, and Prince of Persia's changev removes the launcher requirement, a common complaint (D23 `accounts_drm`).

### D25. Plan: does a Winter Sale discount raise play? (pre-registered 2026-12-16)
- **Question:** during the Steam Winter Sale, do games that are discounted gain more players and reviews than paid
  games that aren't, and does the gain last after the sale? A pre-registered natural experiment: every rule below is
  set before the sale starts. A change made after the first outcome query goes in a new dated bullet marked
  "changed after seeing results". Source: `Steam Winter Sale natural experiment` project plan (2026-12-16), slimmed
  down to the methods below; deferred methods are listed at the end.
- **Dates (Valve Steamworks):** the sale runs 2026-12-17 18:00 UTC to 2027-01-04 18:00 UTC (10 a.m. Pacific). Days
  run 18:00 to 18:00 UTC, so sale day 1 is a full day. Pre-period: 2026-10-16 (first price run, D19) to the sale
  start. Post-period: the sale end to 2027-01-25 18:00 UTC. Desktop Companion Fest (Jan 14–18) and Shop Keeper Fest
  (from Jan 25) touch the post-period; game-days with a discount in the post-period are left out.
- **Games:** the 277 paid games (Dec 16 price run). The 22 free-to-play games can't be discounted: left out of the
  main estimate, used for the spillover check. The one game with no price (appid 1938090) is left out.
- **Discount status per game-day:** from the daily price run (D19, lands ~02:00–08:00 UTC). A run's status applies
  to the 18:00-UTC day containing its `fetched_at`. A day without a run takes the previous run's status, for one day
  at most; otherwise it is unknown and the game-day is left out.
- **Treated:** a paid game with `discount_percent > 0` in the first price run fetched after 2026-12-17 18:00 UTC
  (expected 2026-12-18 morning UTC); if that run is missing, the next run within 48 hours. Its discount depth is
  the dose.
- **Comparison:** a paid game with `discount_percent = 0` in every price run during the sale. Games first discounted
  later in the sale are left out of the main estimate.
- **Discounts before the sale:** many games are discounted in the weeks before (149 of 277 at some point Dec 3–16;
  77 on Dec 16). Rather than drop them, their discounted pre-sale days are left out of the baseline, and a game
  needs 14+ undiscounted price runs among the 28 days before the sale (194 of 277 on Dec 16 data). **Sensitivity:**
  the original plan's rule, dropping every game discounted in the 14 days before the sale.
- **Count on sale day 2 (2026-12-18):** record treated, comparison and left-out counts here, from price data only.
  If fewer than 30 comparison games remain, the dose-response comparison (deep vs. shallow discounts) leads instead
  of the binary one; both are run either way.
- **Outcomes:**
  - **Primary:** log(1 + mean concurrent players) per game-day: the mean of that day's snapshots, however many
    there are (D14 schedules six; since December GitHub runs 1–3 a day, L7). A day with none is missing. All games
    are measured in the same run, so day effects absorb the run's hour. **Sensitivity:** days with 2+ snapshots.
  - **Secondary:** log(1 + reviews per day), all reviews in `fact_reviews` (coverage applied, short reviews
    included). Peak daily players is dropped: with 1–2 snapshots a day it carries no extra information.
  - **Sentiment:** share positive per game in the 28 days before the sale vs. the sale period, games with 30+
    reviews in both (metrics.md); difference in differences, treated minus comparison.
- **Main model:** log y(g,t) = a(g) + b(t) + β·Treated(g)·Sale(t), game and day fixed effects, standard errors
  clustered by game. Sample: treated and comparison games, pre-period undiscounted days plus sale days. Headline:
  exp(β) − 1 as a percent lift, with its 95% interval.
- **Event study:** the same model with one coefficient per day from day −28 to the last post-period day (day −1 is
  the reference; earlier pre-period days pooled into one bin). Pre-sale coefficients near zero support parallel
  trends; reported with a joint test of days −28 to −2. Post-period coefficients answer persistence.
- **Persistence:** add Treated × Post (Jan 4–25, undiscounted game-days only). Negative means the sale pulled play
  forward.
- **Placebo date:** the same model with a fake 14-day sale starting 2026-11-05 18:00 UTC (pre-period Oct 16 – Nov 5,
  ending before Black Friday week), the same games and labels. Expected near zero.
- **Randomization inference:** shuffle the Treated label among eligible paid games 1,000 times (seed logged);
  p = share of shuffles with |β| at least the real |β|.
- **Dose-response:** replace Treated with discount bins 1–33%, 34–66%, 67%+ (vs. comparison). Rough elasticity per
  bin: percent change in players divided by percent change in price.
- **Subgroup (the only one):** `size_group` (1–10, 10–100, 100+ reviews a day at selection). Anything else is
  exploratory.
- **Updates during the sale:** a day indicator for any official news post by the game (posts after 2026-10-22 have
  no Gemini label, so any post counts). **Robustness:** drop games with any post during the sale.
- **Spillover check:** free-to-play games' players during the sale vs. their own pre-sale level (descriptive). A
  drop would suggest discounted games pull players from others, which would inflate the lift.
- **During the sale:** daily data checks only (price run present, snapshot counts), never outcomes. Code is built and
  tested on pre-sale data.
- **Language:** sale discounts aren't random (publishers choose), so results are "discount plus sale visibility,
  compared with paid games that weren't discounted", stated next to the pre-trend and placebo checks.
- **Deferred (exploratory if done):** propensity-weighted DiD, synthetic control, genre and game-age subgroups,
  genre × day robustness.
- **Predictions:**
  1. Lift in mean players during the sale: +5% to +25%. Most concurrent players already own the game, so only new buyers add to the count. A lift above 40% would surprise me.
  2. Persistence after Jan 4: -5% to +10%. New buyers keep playing for a while, so a small positive is plausible. A real dip (pull-forward) matters more for purchases than for play, since owners don't stop playing because a sale ended.
  3. Dose-response (67%+ vs. 1–33%): 	67%+ discounts lift players about 2–3× as much as 1–33%; elasticity roughly 0.1–0.5. Deeper discounts bring proportionally more new buyers. An elasticity below 1 means players rise much less than price falls
  4. Reviews per day during the sale: 1.2× to 1.6× vs comparison.New buyers review soon after buying, so reviews react more than players.
  5. Share positive, treated vs. comparison: −3 to +1 points vs comparison. A slight drop is plausible if more first-time players review early (F1), but it could easily be about zero.
- **Sale day-2 count (2026-12-18, price data only):** first sale run 2026-12-18 16:33 UTC (22.5 h after the start);
  last pre-sale run 2026-12-17 16:52 UTC. Paid games 277 (free 22, other 1); 274 of 277 discounted on day 1.
  Main rule (14+ undiscounted days): treated 219, comparison 3 (provisional: games discounted later drop out).
  Strict rule: treated 145, comparison 3. Treated by dose (main rule): 1–33% 79, 34–66% 77, 67%+ 63.
  **Comparison < 30, so by the rule above the dose-response comparison leads:** 34–66% and 67%+ vs. 1–33%, same
  fixed effects, windows and checks; pre-trends by dose group are the key check. The binary comparison is run as
  committed but reported as uninformative (3 games). Price runs now land ~16:30–17:00 UTC, near the 18:00 boundary;
  the carry-forward rule covers a run that slips.
- **Panel data check (2026-12-19, structure only, no outcomes):** `sql/game_day_panel.sql`, one row per game per
  completed 18:00 UTC day. The 18:00 mapping reproduces the day-2 count (day 2026-12-15: 77 discounted; day
  2026-12-17: 274). Median player snapshots per game-day: pre-sale 3, sale 6.5 (backup schedule from 2026-12-16),
  so the sale period is measured more densely than the baseline; the primary outcome is a daily mean, which this
  doesn't bias, but the 2+ snapshot sensitivity check matters more in the pre-period. Prices: 9.7% of pre-sale
  game-days use the one-day carry-forward (missed or shifted runs); sale days so far 100% from 
  runs.
  - **Pre-sale checks (2026-12-21), before any sale outcome:** Nov 5 placebo (219 treated games, game + day FE,
  SE clustered by game) **failed**: 34–66% vs 1–33% +14.7% (5.1 to 25.2), 67%+ vs 1–33% +18.2% (8.5 to 28.8).
  Pre-trends days −28 to −2: 2 of 48 day coefficients exclude zero (67%+ at −5 and −3); joint test p = [fill in];
  34–66% drifts up relative to 1–33% by ~0.1 log points over the 4 weeks. Days 2026-12-01, -02 and -09 have no
  player snapshots (all scheduled runs skipped by GitHub), so they drop out. The model is not used as specified;
  fix to be chosen from diagnostics and recorded here before any sale outcome is looked at.
- **Amendment after the placebo, before any sale outcome (2026-12-21):** diagnosis: discount depth tracks game age
  (day-1 discounts: median age 194 days at 1–33%, 795 at 34–66%, 2,464 at 67%+; no 67%+ game released within a
  year), and young games lose players after launch (median weekly log change before Nov 5: −0.17 at 1–33% vs
  −0.10 for the deeper groups). The placebo gap is a steady drift, not a jump at Nov 5. **Change:** main and
  placebo models keep only games released ≥ 365 days before 2026-12-17 (release date from the selection-time
  store-page cache, `data/selection_raw/`): an overlap rule, since the 67%+ group has no younger games. Group
  sizes: Group sizes: 27 at 1–33%, 61 at 34–66%, 63 at 67%+ (151 of 219 treated games).. **Pass rule, set before the rerun:** both placebo 95% intervals include 0 and the
  pre-trend joint test p > 0.05. If either fails, the dose-response is reported as descriptive only, with no
  causal claim, and no further model changes. **Sensitivity (reported either way):** all games, with
  log(days since release) as a control.
- **Placebo rerun after the amendment (2026-12-21), before any sale outcome:** 151 games (27 / 61 / 63).
  34–66% vs 1–33% +1.5% (−10.3 to 15.0), p = 0.81; 67%+ vs 1–33% +3.4% (−8.2 to 16.4), p = 0.58. Pre-trends
  days −28 to −2: 1 of 48 coefficients excludes zero (67%+ at −7); joint test p = 0.005. **Pass rule not met.** Caveat: with 27 reference games the placebo intervals are about ±12%, so a bias of that size can't be ruled out; the real estimate's intervals will be similarly wide.
  **Consequence (per the amendment):** the dose-response is reported as descriptive only: differences in how play
  changed between discount groups among games 1+ year old, with no causal claim. No further model changes. The
  sensitivity (all games, log age control) is still run and reported. Note: a cluster-robust F test of 48
  restrictions with 151 clusters is known to over-reject; that should have been considered when the pass rule was
  set. A permutation version of the joint test is run below as an **exploratory** check (added after seeing p);
  it can't change the verdict above.
- **Exploratory, added after seeing the joint test (2026-12-21):** permutation version of the pre-trend joint
  test: dose labels shuffled among the 151 games 500 times (seed 20261221), same cluster-robust F each time. Real
  F 1.771; median shuffled F 1.77 (F table expects ~1.0, so the test is inflated ~1.8× on this panel);
  permutation p = 0.506. The pre-trends are consistent with parallel trends; the F test over-rejects with 48
  restrictions and 151 clusters (27 in the reference group). The pre-registered verdict (descriptive only) stands.
- **Lesson for future plans:** pre-register joint tests in permutation form (or over a few pooled bins), not as a
  cluster-robust F with many restrictions. D25's main estimate already uses randomization inference (1,000
  shuffles), which this result shows matters.
- **Sensitivity, as pre-registered (2026-12-21):** all 219 treated games, log(days since release) as a control,
  Nov 5 placebo: 34–66% vs 1–33% +0.7% (−7.6 to 9.7), 67%+ vs 1–33% +0.4% (−8.1 to 9.7). log_age −0.84
  (−1.05 to −0.64): doubling a game's age goes with ~44% fewer players. Both age fixes (overlap rule and age
  control) remove the placebo bias, which supports launch decay as the confounder. After Jan 25 both are run on
  the sale; the overlap rule stays the main analysis, reported descriptively per the pass rule.
- **Release dates (2026-12-30):** from the selection-time store pages (`data/selection_raw/`, gitignored), now saved
  to `data/game_release_dates.csv` (300 games, `collector/release_dates.py`) so the age rule reruns from the repo;
  results unchanged (27 / 61 / 63). Per L6, games that left Early Access show their 1.0 date and games still in
  Early Access their Early Access start. For the age rule the 1.0 date is the right one, since a 1.0 launch brings
  its own spike and decay. All 9 Early Access exits are treated games (5 at 1–33%, 4 at 34–66%), released as 1.0
  85–280 days before the sale, so all 9 are dropped by the rule, as they were from D24. They remain in the log-age
  sensitivity, dated by their 1.0 release.

### D26. Metric reconciliation agent (built 2026-12-17, evaluated 2026-12-18)
- **What:** an AI agent that checks metrics in PostgreSQL against the raw Parquet files they were loaded from,
  locates each mismatch (game, UTC day) and names its cause. It mirrors a common analytics job: checking downstream
  dashboard metrics against upstream logs. Code in `agent/`, results in `agent/eval/results.md`.
- **Framework: Gemini function calling** (`google-genai`, `gemini-3.6-flash`, the model adopted in D22). No new
  account or library; a hand-written loop keeps every step visible in the log. LangGraph was not needed.
- **The model never computes a number.** Tools return every number: `compare` (database side in SQL, raw side in
  pandas, one shared formula, joined key by key), `recompute_from_raw`, `run_sql`, `get_schema`, `list_metrics`.
  `compare` fetches both sides itself rather than taking numbers from the model, which could copy them wrong. The
  model ends by calling `submit_report` with structured findings (game, day, cause, the call ids it relied on); code
  writes the report from the log, takes each metric's status from the logged compares, and flags any number in the
  model's text that no tool returned.
- **Read-only, in layers.** Role `agent_ro` (`agent/setup_db.py`): `SELECT` on the tables, sessions read-only, 10 s
  statement timeout; checked by trying four kinds of write, including one after switching read-only off, which the
  grants alone refused. `run_sql` also accepts a single `SELECT` only, runs it in a `READ ONLY` transaction, returns
  at most 200 rows, and refuses every schema but the one being audited.
- **A frozen audit copy.** `agent/snapshot.py` copies the audited columns into schema `audit_clean`, rows before
  2026-12-17 only: the Winter Sale starts that day, and reviews per game-day during the sale are a D25 outcome. It
  also writes a manifest of the raw files the copy came from, and the recount reads exactly those, so files collected
  later can't look like mismatches. Built from 988 files: 1,531,354 reviews, 54,900 player snapshots, 8,965 news
  posts.
- **Metrics checked (6):** reviews per covered day, share positive and share of short reviews (30+ reviews), player
  snapshots, news posts, duplicate review IDs. Player snapshots are compared database vs. files, not against the
  six-a-day schedule, because GitHub drops runs (L7). Duplicate IDs can only occur in audit copies, which have no
  primary key. The recount copies the loader's rules: file order, first copy of a key wins, UTC days, D18's trim.
  On the clean copy the tools find zero differences on every metric, so any false alarm would come from the model.
- **Prompt history (all before the first planted run):**
  - v1: the model ran every compare itself. In the first real run (clean copy, 0 findings) it spent 2 of 3 turns on
    those routine compares.
  - v2: code runs the six game-level compares before the first turn. One of three clean runs re-ran them day by day,
    which exposed a gap: rows moved from one day to the next leave every game total unchanged, so v2 couldn't show a
    date shift. Its clean runs were superseded.
  - v3 (evaluated): the code overview runs every metric at game and game-day level (11 compares) plus `list_metrics`.
    On a scratch copy with 4 reviews moved one day: 0 games different, 2 game-days different.
  - Retry handling was changed once without changing the agent: Gemini's 504 `DEADLINE_EXCEEDED` was added after a
    clean run failed before any model reply.
- **Planted errors (`agent/plant_errors.py`, seed 20261218):** `audit_test` = `audit_clean` plus 14 errors in the
  database only: 7 kinds (duplicated reviews, a deleted game-day, reviews shifted one day, flipped `voted_up`,
  flipped `is_short`, deleted player snapshots, duplicated news posts) × {large, single row}, each in a different
  game on a covered day from 2026-10-08 to 2026-12-14. The script checks with the agent's own tools that each error
  is visible, and writes `agent/eval/answer_key.json`, which the agent can't read.
- **Scoring rules (`agent/evaluate.py`, committed before the first planted run):** caught = a finding with the
  error's game and day (a date shift may be reported on either day); cause accuracy; false alarms on both copies;
  repeats; unverified numbers. A run ending in a Gemini or network error is listed and not scored; a run that uses up
  its budget without a report would score as finding nothing.
- **Results (prompt v3, 3 planted and 3 clean runs, free tier):**
  - Caught 14 of 14 with the right cause in each planted run. 0 false alarms in all 6 runs. 0 unverified numbers.
  - The code overview surfaced all 14 errors in every run: detection is the tools'; the model's measured part is
    locating and explaining. It investigated rather than guessed, e.g. listing the duplicated `recommendationid`
    values and repeated news `gid`s with SQL before naming causes.
  - Cost: clean runs 1 model call; planted runs 2–5 model calls, 19–43 tool calls, 34K–96K tokens, 1.6–14.2
    minutes. Turns went to schema lookups: run 1 spent one on `get_schema` after a query named a column that
    doesn't exist (`start_date`); run 2 spent its first two turns on `get_schema`.
  - One clean attempt failed with a Gemini 504 before any model reply; listed in the results, not scored.
- **Limitations:** the planted errors are easy cases (one per game, one day, distinct patterns); overlapping errors,
  errors spread over many days, and problems these six metrics can't see were not tested; the raw files are treated
  as the truth; one seed and three runs each is a small test. A harder planted set would measure the model more
  than the tools.

### D27. Azure + Snowflake add-on (2026-12-23, changed 2026-12-25)
- **Why:** resume tooling. Azure + Snowflake for this project; AWS and Databricks are for the next one. No new
  findings are claimed from it; collection stays GitHub Actions + local PostgreSQL. Fabric was chosen on
  2026-12-23 and replaced by Snowflake on 2026-12-25, before any work: one warehouse per project, and Snowflake is
  more common in target postings.
- **Piece 1, Snowflake (on Azure, West US 2):** a frozen snapshot (`lakehouse/export_snapshot.py`: reviews without
  text, coverage, games, Postgres's F1 per-game table; reviews before 2026-12-01 UTC, so no D25 sale outcome
  leaves the database) → internal stage → `bronze` (loaded as is), `silver` (`fact_reviews` with the rules in
  `sql/views.sql`), `gold` (F1 per game). SQL in `lakehouse/snowflake/`. **Check before anything new:** gold
  matches Postgres on every game (same games, largest difference under 1e-9) and the published F1 (231 games,
  36.5 points, 230 positive).
- **Piece 2, Azure ML:** a small sentiment baseline trained locally, tracked in an Azure ML workspace with MLflow;
  its own plan bullet first.
- **Piece 3, after 2027-01-25:** raw-file archive to Azure Blob Storage from a separate workflow (OIDC sign-in,
  write access to one container only), then a Snowflake external stage on it. Never added to the collection
  workflows.
- **Cost rules:** X-Small warehouse, auto-suspend 60 s, resource monitor of 20 credits; Azure budget alert of $5
  when that account is created. The Snowflake trial ends 30 days after sign-up. 
- **Piece 1 result (2026-12-30):** snapshot loaded to Snowflake: reviews 1,445,153, coverage 300, games 300,
  f1_postgres 231 rows, all matching `lakehouse/snapshot_manifest.json`; reviews 2025-10-05 00:00:32 to
  2026-11-30 23:59:59 UTC. F1 reproduced: 231 games, 36.46 points, 230 positive (published: 36.5, 230 of 231).
  Game by game vs Postgres: 0 games in only one, largest difference 0 (identical). **Issue found and fixed:**
  parquet timestamps (UTC) loaded into TIMESTAMP_NTZ were shifted to the session time zone (America/Los_Angeles,
  −8 h): newest review read 2026-11-30 15:59:59. Account and scripts set to UTC; reloaded and rechecked.

### D28. Sentiment baseline: Snowpark → Azure ML / MLflow (cloud add-on, piece 2) (plan 2026-12-30, changed the same day before any data was pulled)
- **Question:** how well does review text predict thumbs up/down on games the model never saw in training, and
  does a model trained on written reviews transfer to short ones?
- **Data:** English reviews in F1's window (2025-10-05 to 2026-10-13), so no D25 sale outcome is used. Per game,
  up to 1,000 reviews from all its reviews (natural short/non-short mix), chosen by hash of recommendationid
  (reproducible, no seed needed), so busy games don't dominate. Copy-pasted reviews of 200+ characters that
  appear in more than one game are dropped (spam, and identical text could leak between training and test
  games); short duplicates such as "good game" are real separate reviews and stay.
- **Split:** by game. 60 of the 300 games (20%, stratified by size_group) are test games, set aside and scored
  **once**, at the end. **Training: non-short reviews only** (20+ characters, as in D20/D23) from the other 240
  games; tuning by 5-fold cross-validation by game within them.
- **Test sets:** **Test 1 (primary):** non-short reviews of the test games. **Test 2:** all sampled reviews of
  the test games, short and non-short in their natural mix.
- **Models:** (0) always predict the majority class; (1) TF-IDF of words and word pairs + logistic regression;
  (2) MiniLM embeddings + logistic regression: the D20 vectors for non-short reviews, and the same model and text
  cleaning (`collector.embed.clean_for_embedding`) for the test games' short reviews. Only the regularization
  strength is tuned.
- **Metrics:** primary ROC AUC on Test 1. Secondary: average precision for negative reviews (finding complaints is
  what the project cares about), log loss, per-game AUC across test games (median and range); on Test 2, the
  same plus AUC within each F3 length bucket (under 20, 20–199, 200–999, 1,000+).
- **Prediction (mine, written before any data was pulled):** on Test 1, MiniLM beats TF-IDF; MiniLM AUC 0.85–0.92.
- **Tracking:** every run logged to MLflow in an Azure ML workspace: parameters, metrics, the data
- **Details added 2026-12-31, before any text or label was pulled:** both models see the same text
  (`clean_for_embedding`, as the D20 vectors did). Test games are 20% of each size_group, rounded, picked by
  `HASH(appid)` in Snowflake, so the count may differ from 60 by one; the actual number is recorded. Per-game AUC
  uses test games with 10+ positive and 10+ negative reviews in that test set. Coverage check: 934,679 reviews in
  the window, 255,245 short (27.3%); all 679,434 non-short reviews have a D20 vector.
- **Data (2026-12-31, sizes only, no labels looked at):** text snapshot 934,679 reviews (manifest
  `lakehouse/snapshot_manifest_text.json`), loaded to Snowflake and checked. Test games 60, training games 240.
  Spam rule dropped 69 texts (194 reviews). Training: 164,617 non-short reviews from 240 games. Test 1: 41,877
  non-short reviews; Test 2: 54,439 (12,562 short, 23%: the per-game cap counts games more equally, so the
  overall short share differs from the window's 27.3%). All 60 test games have reviews. SQL in
  `lakehouse/snowflake/05_text_load.sql` and `06_sentiment_split.sql`.
- **Azure setup (2027-01-01):** Azure Student free account; budget $5/month,
  alerts at 50% and 100% actual and 100% forecast. Workspace `mlw-steam-feedback` in East US 2: new
  subscriptions are limited to 5 regions and West US 2 isn't one. Region doesn't matter here: training runs
  locally, and only run records go to Azure.
- **Fixed settings (2027-01-02, before cross-validation):** TF-IDF of words and word pairs, lowercase, words in
  5+ reviews, sublinear term frequency; logistic regression (liblinear, max 2,000 iterations). MiniLM: the
  384-number unit vectors as they are; logistic regression (lbfgs). Regularization C tried: TF-IDF 0.1, 0.3, 1,
  3, 10; MiniLM 0.01, 0.1, 1, 10, 100. Folds: GroupKFold(5) by game on the 240 training games, the same folds for
  every model. Choice: highest mean fold AUC; a tie goes to the smaller C. Runs logged to the MLflow experiment
  `d28-sentiment`. The chosen C per model is committed before the test view is read.

## Metrics (2026-10-13)

### D18. Very short reviews are flagged, not dropped
- **Decision:** a review is short when it has fewer than 20 characters after trimming spaces, tabs and newlines: `reviews.is_short`, a generated column (`length(btrim(review, E' \t\r\n')) < 20`). Short reviews count in every rating metric (volume, share positive, playtime groups). Week 3's text work skips them with `WHERE NOT is_short`.
- **Why keep them for ratings:** the thumbs-up or thumbs-down is a full rating whatever the text length. They're also a large and different slice: 27.2% of all reviews are short, and 93.5% of them are positive vs 80.7% of longer ones. Dropping them would pull share positive down by about 3–4 points and change which games look well liked.
- **Why skip them for text:** under 20 characters there's no topic to extract. Typical examples: "great game 10/10", "best aim trainer", "Highly recommend!", "movement is so bad". The last one shows the cutoff also drops a few real complaints. That's accepted, since text work needs enough text to classify.
- **Why 20:** under 10 characters keeps only one-word reviews (15.9% of all reviews), which leaves "great game 10/10" in the text set. Under 50 characters (45.1%) would drop short but complete sentences that name a specific problem.
- **Generated, not computed in the loader:** it can't drift from `review`, and changing the rule needs no reload.
- **Changing it on a database that already holds data:** `CREATE TABLE IF NOT EXISTS` does nothing to an existing table, so the column is added by a separate `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in `schema.sql`, which fills all existing rows. A later rule change needs `ALTER COLUMN is_short SET EXPRESSION` (Postgres 17+), since `ADD COLUMN IF NOT EXISTS` skips a column that's already there. That's how the trim was fixed on 2026-10-13: plain `btrim(review)` trims only spaces, and many reviews end in newlines. The fix flagged 1,123 more reviews as short (251,231 → 252,354).
- **Other metric decisions** (UTC half-open periods, `complete_from` coverage for every metric, a 30-review minimum for any share, per-day over covered days) are in `metrics.md`.

## Estimates (2026-10-04)

### E1. English reviews per day for a typical game
- **Estimate:** about 30–40 per day, so 1 page per game on most days.
- **Evidence:** across the top 100 most-played games, using the page-1 rate (newest 100 English reviews, all purchase types): median 77/day; ranks 51–100 median ~39/day; max ~1,170/day. A 300-game list goes deeper than the top 100, so the typical game will be at or below the ranks 51–100 figure. Stardew Valley gets ~96/day; CS2 ~1,050/day (about 11 pages).
- **Daily run cost:** ~300 games × 1–2 pages plus a few heavy hitters ≈ 500–700 calls ≈ 10–12 minutes at 1 call/sec.

- **Actual (first run, 2026-10-08):** median **3/day** in the 1–10 group, 15/day in 10–100, 125/day in 100+. The estimate was ~10× too high for a typical game because it came from the top 100 most-played games, and the frozen sample goes much deeper (179 of the 300 games get under 10/day).
- **Actual run cost:** 625 calls (~11 minutes) for the full 3-day window; the busiest game used 59 pages.

## Results

### R1. First collection run (2026-10-08, manual)
| Check | Result |
| --- | --- |
| Reviews collected | 33,956 for Oct 5–7 (11,820 / 11,663 / 10,473 per day) |
| Games with reviews | 296 of 300 (the 4 without are in the 1–10/day group; zero reviews in 3 days is expected by chance for games near 1/day) |
| Duplicate review IDs / non-English reviews | 0 / 0 |
| Failed or missing games | none; all 3 day files written |
| Most pages for one game | 59 of the 100-page cap (~40% headroom) |
| Player counts | 300 of 300 games, no zeros |
| Developer replies | 0.4% of reviews have a `developer_response` |
| Share positive | 78.5% of reviews are thumbs-up |

### R2. Week 1 complete (2026-10-11)
- **Scheduled runs:** reviews ran on 2026-10-09 and 2026-10-10 with no failed or missing games (started 5–7 hours late; see D15). Player counts: 12 runs since 2026-10-08, every one with all 300 games.
- **Database:** 914,844 reviews (847,438 backfill + 67,406 daily) for all 300 games, from 2025-10-05 to 2026-10-10, with no gap or overlap between backfill and daily; 3,600 player snapshots; 318 Parquet files loaded.
- **Rerun check:** a second `python -m collector.load` loaded 0 files, so reloading is safe.
- **Refresh routine:** `git pull`, then `python -m collector.load`.

### R3. Week 2 complete (2026-10-22)
- Metrics defined (`metrics.md`), including the negative-trend alert; three findings (F1–F3) with follow-ups; Steam
  count check (C1), which found the Early Access issue (L6).
- New collection: daily prices (D19) and news (D17), running cleanly in Actions since 2026-10-15.
- All 741,200 non-short reviews embedded and checked by nearest neighbours (D20).
- Patch rule measured on 40 hand labels (D21): precision 81%, recall ~73% (wide range). 92 of 300 games have no
  detected patch (L4).
- Carried to week 3: Gemini labels for unflagged posts, patch types, testing a demo/beta title filter.

## Findings (2026-10-14)

All three use the full year, 2025-10-05 through 2026-10-13, and compare each game with itself (within-game), keeping only games with 30+ reviews on each side. Intervals are 95%, from resampling games. Code and charts are in `notebooks/02_eda.ipynb`; charts are also saved in `figures/`.

### F1. Long-playtime reviewers are far more positive
- **Prediction:** players who review after about 2 hours are significantly less positive than those after 50+ hours. **Holds.**
- **Result:** reviews after 50+ hours are **36.5 points more positive** than reviews after 2 hours or less (CI 34.2 to 38.7), in **230 of 231 games**. Counter-Strike 2 is the only exception.
- **Pooled is smaller:** 53.6% vs 83.8% positive, a 30.1-point gap. The gap shrinks as games get busier (39.3 points in the 1–10/day group, 35.1 in 10–100, 28.8 in 100+), and busy games supply most 50+ hour reviews.
- **Caveat:** 231 of 300 games qualify, which leaves out most 1–10/day games (see `metrics.md`, prediction 1).
- **Refunds (2026-10-15):** 6.6% of reviews at 2 hours or less (7.8% within game, 95% interval 7.1–8.5). Refunders are 27% positive. Without them the gap is 34.9 points (32.5–37.3), so refunds explain little of it. What's left is selection (players who dislike a game stop and review early) or a worse early experience; the data can't separate them, so this stays an association. The 3,605 refunded reviews are a ready-made sample if anyone asks what refunders complain about. Chart: `figures/finding4_refunds.png`.

![Share positive after 50+ hours vs after 2 hours or less, one dot per game](figures/finding1_playtime.png)

### F2. Sales don't change positivity, but bring more reviews
- **Prediction:** reviews during sale weeks are no more or less positive (test: mean and CI within ±2 points). **Holds.**
- **Main version** (each game's first 30 days dropped, Autumn Sale 2026 left out, 212 games):
  - Share positive: **+0.2 points** on sale days (CI −0.5 to +0.9). All four versions agree.
  - Reviews at 2 hours or less: +1.1 points of sale-day reviews (CI 0.7 to 1.5), so sales bring in somewhat newer players.
  - Volume: **1.28×** as many reviews per day (CI 1.23 to 1.32).
- **By sale:** only Spring 2026 shows a positivity change, and it's small (+1.2 points, CI 0.3 to 2.1). Winter 2025 has the biggest volume jump (1.40×) but overlaps the holidays. 4 sales tested separately, so about a 1-in-5 chance one shows a change by luck. Treat Spring 2026 as noise unless it repeats.
- **Caveats:**
  - Reviews lag purchases, so the volume ratio is a lower bound.
  - Sale days are whole UTC days, but sales start at 10 a.m. Pacific.
  - Single-game discounts count as "other" days.
  - Autumn 2026 volume is unreliable because the games were selected mid-sale (L3).

![Sale minus other days: share positive and reviews per day, overall and per sale](figures/finding2_sales.png)

### F3. Longer reviews are more negative
- **Prediction:** none recorded before the results were seen.
- **Result:** share positive falls with length: **94% (under 20 characters), 86% (20–199), 75% (200–999), 69% (1,000+)**, within-game, 272 games. Pooled numbers nearly match, so busy games don't drive it.
  - 200–999 vs 20–199: −10.9 points (CI −11.8 to −10.0), lower in 271 of 272 games.
  - 1,000+ vs 20–199: −17.0 points (CI −18.3 to −15.8), lower in 265 of 272 games.
- **Length measure:** `fact_reviews.review_chars`, trimmed the same way as `is_short`, so the under-20 bucket is exactly the short reviews (D18).
- **Consequence for week 3:** the text work skips the most positive slice (27% of reviews, 94% positive), and the reviews with the most text lean most negative. Text-based topic shares over-represent complaints; report them as "among reviews with text", not "among players".
Record the length mix of the week 3 labeling sample.
- **Within playtime groups (2026-10-15):** holds within each playtime group (1,000+ vs 20–199: 2–50h −20.1, 50h+ −18.0; 2h or less −10.0 from only 16 games), so playtime doesn't explain it. The 2h-or-less row is also a different set of games: 7 of its 16 are 100+/day games, vs 39 of 300 overall. Chart: `figures/finding5_length_by_playtime.png`.

### F4. Patches bring more reviews, not more positive ones (D24, run 2026-12-13 to 2026-12-15)
Plan in D24, committed before any outcome query (f4ea88d). Each isolated patch episode's change (14 days after
minus 14 days before) minus the same change on random non-patch days of the same game (placebo, 200 rounds),
averaged within game, then across games; 95% intervals from resampling games. Code in
`notebooks/08_patch_impact.ipynb`, tables in `data/results/patch_*_w14.csv` and `patch_*_w7.csv`.
- **Sample:** 1,812 episodes ending by 2026-10-08 → **138 episodes in 71 games** after the isolation, coverage,
  launch, sale, Early Access and 30-review filters (102 content, 31 fix_tune, 5 technical). 63 games have
  eligible placebo days, so adjusted estimates use 63. 7-day version: 194 episodes, 76 games (73 adjusted).
- **Share positive: no change.** **−0.6 points** (CI −3.1 to 1.5); content −0.2 (−3.3 to 2.5). 7-day: −1.3
  (−3.8 to 0.9).
- **Fix_tune: not robust.** −2.0 (−4.0 to −0.1) at 14 days, −0.9 (−4.2 to 2.1) at 7 days. Pre-trend (49 episodes
  in 37 games with 28 clean days before, raw changes): overall flat before (−0.1, CI −1.6 to 1.5) and after
  (−1.1, −3.0 to 1.1); fix_tune +0.4 (−2.6 to 4.9) before vs −4.0 (−6.6 to −1.8) after, from only 8 games. No
  sign that reviews were already falling before patches, but the fix_tune result rests on few games. A hint, not a
  finding.
- **Reviews per day: up.** **1.17×** (1.02 to 1.34). Content 1.19× (1.03 to 1.39), and **1.36×** (1.21 to 1.54)
  at 7 days, so the bump is concentrated in the first week. Fix_tune 1.09× (0.88 to 1.38); 7-day 0.97×.
- **Not from new players.** Share of reviews at 2 hours or less: +0.5 points (−1.0 to 1.9); content −0.2
  (−1.8 to 1.2); 7-day −0.3 (−1.3 to 0.7).
- **Veterans turn more negative.** Share positive among 50h+ reviewers: **−4.3 points** (−7.8 to −1.3, 42
  games); 7-day −3.2 (−6.1 to −0.7, 56 games). Content −3.9 (−7.7 to −0.7). 2–50h: +1.3 (−1.6 to 4.5); 7-day
  −0.6 (−3.1 to 1.9). 2h or less: too few games (11) to report.
- **Negative control:** 5 technical-only episodes, all confirmed technical by hand (D24). Fewer than 10, so per the
  2026-12-13 rule they're reported one by one, with no estimate (raw change in share positive, reviews before →
  after): EVE Online −0.3 (85 → 56), CarX Drift Racing Online +0.4 (101 → 107), Car Mechanic Simulator 2021 −4.0
  (78 → 122), Gotham Knights −5.2 (36 → 42), Prince of Persia: The Lost Crown +1.5 (31 → 48). Three are within ±2
  points. With 30–120 reviews per window, one review moves share positive by 1–3 points, so the two larger drops
  are within noise; too few episodes to test the method either way.
- **Predictions:**
  1. Bugfix (fix_tune) episodes raise share positive 1–3 points: **doesn't hold**; the estimate is negative.
  2. Content raises reviews per day (1.2×+) and the new-player share: **partly**. Volume yes (1.19×, 1.36× at
     7 days); new-player share no.
  3. Technical-only changes share positive by under ±1 point: **not testable** (5 episodes).
  4. Balance raises share positive by under 1 point: **not testable**; balance has no group of its own (it falls
     in fix_tune).
- **Reading:** patches bring a game's existing players back to review rather than new ones, and the most invested
  return less happy, possibly with changes to a game they know well. Overall share positive stays flat because
  2–50h reviewers don't move. Patches aren't random, so these are associations, shown with the placebo and
  pre-trend checks.
- **Caveats:** 71 of 300 games qualify; isolated patches with 30+ reviews per window favor busier games that
  patch less often (weekly patchers drop out). About 30 intervals were computed across outcomes and groups, so a
  few will exclude zero by chance; the veteran result holds at both window lengths, while fix_tune doesn't. Patch
  dates and types come from Gemini labels (D22).

![Share positive by review length, pooled and within-game](figures/finding3_length.png)

## Known limitations

### L1. Games whose reviews the API doesn't return
With `purchase_type=1`, only Deadlock (1422450) in the top 100 returned nothing; it's unreleased/invite-only, and its store page says "No user reviews". Before fixing `purchase_type`, big free-to-play live-service games (Marvel Rivals, Limbus Company) looked empty. Any game that still returns nothing is excluded, so the sample under-represents the biggest live-service games.

### L2. English only
Findings describe English-speaking reviewers. CS2 has 1.5M English reviews out of 5.3M total.

### L3. Candidate pool comes from charts
The pool is built from most-played, top releases and US top sellers. All three lean toward games that are popular right now, so steady mid-size games that aren't trending, and free games with little revenue, are underrepresented. Top sellers ranks by current revenue, so the pool also favors paid games. The snapshot (2026-10-05) was taken in the middle of the Steam Autumn Sale 2026 (Oct 1–8, `steam_sales`), so the pool leans toward games discounted that week, more strongly than an ordinary day's discounts would.

### L4. Title/tag patch detection misses named content updates
Large live-service games often name updates without the word "patch" or a `patchnotes` tag. Until detection improves, patch counts undercount exactly the biggest updates.
**99 of the 265 games that post had no `patchnotes`-tagged post** in 2025-10-05 to 2026-10-12. For 42, every patch
event comes from the title rules alone (181 events, 6% of the 2,977 flagged), and the keyword rule is ~70% precise
(D21). **The other 57 get no patch events at all** despite posting (327 posts, median 3), including Overwatch (51
posts), Grand Theft Auto V Enhanced (46), Aimlabs (26) and Borderlands 3 (20). With the 35 games that post nothing,
**92 of 300 games have no detected patch**. Overwatch certainly patches, so "no detected patch" doesn't mean "no
patches", and week 7's low-patch group can't be picked from rule counts until the Gemini pass. Computed from the news
files (7,380 posts in the window, matching D17).

**35 of 300 games (11.7%) posted no official Steam announcements between 2025-10-05 and 2026-10-13.** Some are finished games that no longer update; others may announce updates elsewhere (Discord, X, their own sites). They're candidates for week 7's low-patch comparison group, but only after checking a few by hand to tell "no updates" apart from "updates announced elsewhere."

### L5. Capped games have shorter history
99 of 300 games hit the 5,000-review backfill cap, so their complete history starts after 2025-10-05; for 37 it starts only in Aug–Sep 2026. Trend and patch analyses must restrict each game to dates on or after `review_coverage.complete_from`, or a chart will show a false rise where a game's data begins.

“Coverage filter verified 2026-10-13: removes 10,792 reviews (~1%), all from the 99 capped games’ partial first day.”

### L6. Store release date is the 1.0 release, not first availability
**43 of 300 games were in Early Access during the window** (any covered review with `written_during_early_access`, through 2026-10-14):
- **9 left Early Access in the window:** Timberborn, Space Haven, Go-Go Town!, Scrap Mechanic, Quasimorph, Big Ambitions, TCG Card Shop Simulator, RuneScape: Dragonwilds and Stick It to the Stickman. For each, the last Early Access review falls on the appdetails release date, so that date is the 1.0 release. A handful of reviews written before then are flagged non-EA, and each was edited after 1.0, so the flag reflects the review's latest version.
- **34 are still in Early Access.** For them the release date is the Early Access start, and appdetails lists "Early Access" among their genres. The 9 that left have lost that genre, so the store can't identify them; only the review flag can.

Why it matters:
- **Week 7:** leaving Early Access is probably the biggest single update a game ships, and Early Access reviewers may judge a game differently. The 9 are natural before/after cases; the switch has to be modeled, not mistaken for an ordinary patch.
- **Selection rules:** "released after X" doesn't mean "no reviews before X" (C1).
- **Trend metric:** 3 of the first 21 negative-trend flags (Stick It to the Stickman, RuneScape: Dragonwilds, TCG Card Shop Simulator) left Early Access between Sep 14 and Sep 23, at the boundary of the recent window.

### L7. Player-count snapshots are irregular
Scheduled every 4 hours (6 a day), but GitHub delays and drops scheduled runs: 53 snapshots from 2026-10-08 18:00 to
2026-10-23 04:00 UTC, 3.7 a day. The median gap is 6 hours, the longest 12, and 13 gaps are over 8 hours. Missed
snapshots can't be recovered (D14). Week 7 uses daily averages of whatever snapshots exist, never "the count at hour X",
and compares days with similar numbers of snapshots.

## Checks (2026-10-15)

### C1. Collected counts vs Steam's own counts
- **Games:** the 59 "full-history" games: not capped (D16) and released on or after 2025-10-05 (appdetails `release_date`), so every review Steam has for them should be in the database.
- **Prediction (written before fetching):** 5 of 59 (~8%) are more than 2% off. Expected causes: Early Access reviews from before the release date (ours far too low), and reviews deleted after collection (ours slightly too high).
- **Result:** **6 of 59** are more than 2% off, all far below Steam (−45% to −92%): Scrap Mechanic, Space Haven, Big Ambitions, Go-Go Town!, Quasimorph, Stick It to the Stickman. Each has reviews on the window's first day, so each had Early Access reviews before 2025-10-05 that the store's (full) release date hides. They aren't full-history games; the selection rule was wrong for them, not the collection.
- **The other 53:** 29 match exactly, the largest gap is 1.1% (1 review on a 92-review game), and the total is 105,849 ours vs 105,808 Steam (+0.04%). Deleted reviews don't matter at this scale.
- **Diagnosis confirmed** with `written_during_early_access`: each of the 6 has Early Access reviews from its first day in the data (2025-10-05, or 10-06 for Go-Go Town!) until its release date, 127 to 2,552 per game. See L6.
- **Prediction:** the count was close (5 vs 6) and the main cause was right. Deleted reviews were expected to push a few games over 2%; none did.
- **Consequence:** a release date on or after the window start doesn't mean full history. Use "first review after 2025-10-06" as well. Data: `data/checks/steam_counts_2026-10-15.csv` (`python -m checks.steam_counts`); chart: `figures/check1_steam_counts.png`.
