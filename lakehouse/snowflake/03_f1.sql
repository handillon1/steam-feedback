USE ROLE SYSADMIN; USE WAREHOUSE steam_wh; USE DATABASE steam;
ALTER SESSION SET TIMEZONE = 'UTC';      -- review dates are UTC dates

-- Silver
CREATE OR REPLACE TABLE silver.fact_reviews AS
SELECT r.recommendationid, r.appid, r.created_at::DATE AS review_date, r.voted_up,
       CASE WHEN r.playtime_at_review_min <= 120 THEN '2h or less'
            WHEN r.playtime_at_review_min >= 3000 THEN '50h or more'
            WHEN r.playtime_at_review_min IS NOT NULL THEN '2-50h' END AS playtime_group,
       r.source
FROM bronze.reviews r
JOIN bronze.review_coverage c ON c.appid = r.appid
WHERE r.created_at >= c.complete_from::TIMESTAMP_NTZ;      -- midnight UTC; NULL coverage drops out

-- Gold: F1 per game (window and 30+ rule as in notebooks/02_eda.ipynb)
CREATE OR REPLACE TABLE gold.f1_per_game AS
SELECT *, share_long - share_short AS diff
FROM (SELECT appid,
             COUNT_IF(playtime_group = '2h or less') AS n_short,
             AVG(IFF(playtime_group = '2h or less', IFF(voted_up, 1, 0), NULL)::FLOAT) AS share_short,
             COUNT_IF(playtime_group = '50h or more') AS n_long,
             AVG(IFF(playtime_group = '50h or more', IFF(voted_up, 1, 0), NULL)::FLOAT) AS share_long
      FROM silver.fact_reviews
      WHERE review_date < '2026-10-14'
      GROUP BY appid)
WHERE n_short >= 30 AND n_long >= 30;

-- Check 1: the published F1 (231 games, 36.5 points, 230 positive)
SELECT COUNT(*) AS games, ROUND(AVG(diff) * 100, 2) AS points, COUNT_IF(diff > 0) AS positive
FROM gold.f1_per_game;

-- Check 2: game by game against Postgres
SELECT COUNT_IF(g.appid IS NULL OR p.appid IS NULL) AS games_in_only_one,
       MAX(ABS(g.diff - (p.share_long - p.share_short))) AS largest_difference
FROM gold.f1_per_game g
FULL OUTER JOIN bronze.f1_postgres p ON p.appid = g.appid;