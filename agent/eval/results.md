# Metric agent evaluation (prompt v3)

14 planted errors in `audit_test` (seed 20261218); clean copy `audit_clean`. Scoring rules: see the docstring of `agent/evaluate.py` (fixed before the planted runs).

| Measure | Result |
|---|---|
| Planted errors caught (of 14) | 14.0 (range 14-14) |
| ...with the right cause | 14.0 (range 14-14) |
| Shown by the code overview (of 14) | 14.0 (range 14-14) |
| False alarms, planted copy | 0.0 (range 0-0) |
| False alarms, clean copy | 0.0 (range 0-0) |
| Minutes per run | 4.9 (range 1.2-14.2) |
| Model calls per run | 2.5 (range 1-5) |
| Tool calls per run | 21.0 (range 12-43) |
| Numbers in explanations no tool returned | 0 |
| Scored runs | 3 planted, 3 clean |
| Infrastructure failures (not scored) | 1 |

## Runs

| Run | Copy | Status | Model calls | Tool calls | Seconds | Caught | Right cause | False alarms | Repeats |
|---|---|---|---|---|---|---|---|---|---|
| run_20261218T091101Z_audit_test.jsonl | planted | done | 5 | 43 | 849 | 14 | 14 | 0 | 0 |
| run_20261218T092530Z_audit_test.jsonl | planted | done | 5 | 28 | 359 | 14 | 14 | 0 | 0 |
| run_20261218T093148Z_audit_test.jsonl | planted | done | 2 | 19 | 97 | 14 | 14 | 0 | 0 |
| run_20261218T061250Z_audit_clean.jsonl | clean | done | 1 | 12 | 280 |  |  | 0 | 0 |
| run_20261218T061801Z_audit_clean.jsonl | clean | done | 1 | 12 | 114 |  |  | 0 | 0 |
| run_20261218T062148Z_audit_clean.jsonl | clean | done | 1 | 12 | 72 |  |  | 0 | 0 |
| run_20261218T023821Z_audit_clean.jsonl | clean | error (not scored) | 0 | | | | | | |

Infrastructure failures:
- `run_20261218T023821Z_audit_clean.jsonl`: ServerError: 504 DEADLINE_EXCEEDED. {'error': {'code': 504, 'message': 'Deadline expired before operation could complete.', 'status': 'DEADLINE_EXCEEDED'}}

## Planted errors

| Id | Kind | Size | Game | Day | Rows | Expected cause | Visible in | Caught in (of 3 runs) |
|---|---|---|---|---|---|---|---|---|
| E01 | duplicate_reviews | large | 1366540 | 2026-11-24 | 16 | extra_rows | reviews_per_day, share_positive, share_short, duplicate_review_ids | 3 |
| E02 | delete_reviews | large | 4356430 | 2026-11-01 | 27 | missing_rows | reviews_per_day, share_positive, share_short | 3 |
| E03 | shift_reviews | large | 2215200 | 2026-11-29 | 74 | wrong_date | reviews_per_day, share_positive, share_short | 3 |
| E04 | flip_voted_up | large | 1478500 | 2026-10-19 | 10 | wrong_value | share_positive | 3 |
| E05 | flip_is_short | large | 1150690 | 2026-12-03 | 10 | wrong_value | share_short | 3 |
| E06 | delete_snapshots | large | 281990 | 2026-11-14 | 4 | missing_rows | player_snapshots | 3 |
| E07 | duplicate_news | large | 236390 | 2026-10-28 | 1 | extra_rows | news_posts | 3 |
| E08 | duplicate_reviews | small | 252490 | 2026-11-12 | 1 | extra_rows | reviews_per_day, duplicate_review_ids | 3 |
| E09 | delete_reviews | small | 1599340 | 2026-11-16 | 3 | missing_rows | reviews_per_day, share_positive, share_short | 3 |
| E10 | shift_reviews | small | 2807960 | 2026-11-06 | 1 | wrong_date | reviews_per_day | 3 |
| E11 | flip_voted_up | small | 2057760 | 2026-11-28 | 1 | wrong_value | share_positive | 3 |
| E12 | flip_is_short | small | 814380 | 2026-11-28 | 1 | wrong_value | share_short | 3 |
| E13 | delete_snapshots | small | 3240220 | 2026-11-16 | 1 | missing_rows | player_snapshots | 3 |
| E14 | duplicate_news | small | 2483190 | 2026-10-08 | 1 | extra_rows | news_posts | 3 |
