# Metric audit: `audit_clean`

- Run: 2026-12-18 06:12 UTC, model `gemini-3.6-flash`, prompt v3
- Status: **done**; 1 model calls, 12 tool calls, 280 s, 5,670 tokens
- Log: `run_20261218T061250Z_audit_clean.jsonl`

## Metrics

Status comes from the full-window compare call in the log, not from the model.

| Metric | Status | Games compared | Games different | Game-days different | Evidence |
|---|---|---|---|---|---|
| reviews_per_day | match | 300 | 0 | 0 | t2, t3 |
| share_positive | match | 300 | 0 | 0 | t4, t5 |
| share_short | match | 300 | 0 | 0 | t6, t7 |
| player_snapshots | match | 300 | 0 | 0 | t8, t9 |
| news_posts | match | 215 | 0 | 0 | t10, t11 |
| duplicate_review_ids | match | 300 | 0 |  | t12 |

## Summary (model)

All metrics across all games and days matched perfectly between the database and the raw files over the full audit window (2026-10-08 to 2026-12-17). No discrepancies were found for review counts, thumbs-up share, short-review share, player count snapshots, news posts, or duplicate review IDs.

## Findings (0)

