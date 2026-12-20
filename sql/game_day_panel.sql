-- sql/game_day_panel.sql: the D25 panel, one row per game per day. Safe to rerun.
-- A day runs 18:00 to 18:00 UTC and is labelled by the UTC date it starts on: day 2026-12-17 is
-- 2026-12-17 18:00 to 12-18 18:00 UTC, sale day 1 (k = 0). Every timestamp is mapped with (ts - 18 h)::date.
-- Outcomes are NULL where they can't be trusted: players with no snapshot that day; reviews on days not
-- fully inside review coverage (L5) or not yet fully loaded.
CREATE OR REPLACE VIEW game_day_panel AS
WITH days AS (
    SELECT d::date AS day
        FROM generate_series(date '2026-10-16',
                         least(date '2027-01-24', ((now() AT TIME ZONE 'UTC') - interval '42 hours')::date),
                         interval '1 day') AS d
),
players AS (
    SELECT appid, ((fetched_at AT TIME ZONE 'UTC') - interval '18 hours')::date AS day,
           avg(player_count) AS players_mean, count(*) AS snapshots
    FROM player_snapshots
    GROUP BY 1, 2
),
loaded AS (      -- daily review files hold whole UTC days; trust reviews up to the start of the newest one
    SELECT date_trunc('day', max(created_at AT TIME ZONE 'UTC')) AS through FROM reviews
),
revs AS (
    SELECT appid, ((created_at AT TIME ZONE 'UTC') - interval '18 hours')::date AS day,
           count(*) AS reviews, sum(voted_up::int) AS positive
    FROM reviews
    GROUP BY 1, 2
),
runs AS (        -- the latest price run within each game-day (D25)
    SELECT DISTINCT ON (appid, day) appid, day, status, discount_percent
    FROM (SELECT appid, status, discount_percent, fetched_at,
                 ((fetched_at AT TIME ZONE 'UTC') - interval '18 hours')::date AS day
          FROM price_snapshots) p
    ORDER BY appid, day, fetched_at DESC
),
posts AS (
    SELECT appid, ((posted_at AT TIME ZONE 'UTC') - interval '18 hours')::date AS day, count(*) AS news_posts
    FROM news
    GROUP BY 1, 2
)
SELECT g.appid, g.size_group, d.day,
       d.day - date '2026-12-17'                                       AS k,
       CASE WHEN d.day < date '2026-12-17' THEN 'pre'
            WHEN d.day < date '2027-01-04' THEN 'sale'
            ELSE 'post' END                                            AS period,
       coalesce(pl.snapshots, 0)::int                                  AS snapshots,
       pl.players_mean,
       CASE WHEN d.day + interval '18 hours' >= c.complete_from
             AND d.day + interval '42 hours' <= l.through
            THEN coalesce(rv.reviews, 0) END::int                      AS reviews,
       CASE WHEN d.day + interval '18 hours' >= c.complete_from
             AND d.day + interval '42 hours' <= l.through
            THEN coalesce(rv.positive, 0) END::int                     AS positive,
       coalesce(pr.status, pc.status)                                  AS price_status,
       coalesce(pr.discount_percent, pc.discount_percent)              AS discount_percent,
       CASE WHEN pr.appid IS NOT NULL THEN 'run'
            WHEN pc.appid IS NOT NULL THEN 'carried' END               AS price_source,   -- D25: one day at most
       coalesce(ps.news_posts, 0)::int                                 AS news_posts
FROM games g
CROSS JOIN days d
CROSS JOIN loaded l
LEFT JOIN review_coverage c ON c.appid = g.appid
LEFT JOIN players pl ON pl.appid = g.appid AND pl.day = d.day
LEFT JOIN revs    rv ON rv.appid = g.appid AND rv.day = d.day
LEFT JOIN runs    pr ON pr.appid = g.appid AND pr.day = d.day
LEFT JOIN runs    pc ON pc.appid = g.appid AND pc.day = d.day - 1
LEFT JOIN posts   ps ON ps.appid = g.appid AND ps.day = d.day;