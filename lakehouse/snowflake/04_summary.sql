-- Summary
USE ROLE SYSADMIN; USE WAREHOUSE steam_wh; USE DATABASE steam;
ALTER SESSION SET TIMEZONE = 'UTC';

SELECT
    (SELECT COUNT(*) FROM bronze.reviews)          AS reviews,
    (SELECT COUNT(*) FROM bronze.review_coverage)  AS coverage,
    (SELECT COUNT(*) FROM bronze.games)            AS games,
    (SELECT COUNT(*) FROM bronze.f1_postgres)      AS f1_postgres,
    (SELECT MIN(created_at) FROM bronze.reviews)   AS oldest_review,
    (SELECT MAX(created_at) FROM bronze.reviews)   AS newest_review,
    (SELECT COUNT(*) FROM gold.f1_per_game)        AS f1_games,
    (SELECT ROUND(AVG(diff) * 100, 2) FROM gold.f1_per_game) AS f1_points,
    (SELECT COUNT_IF(diff > 0) FROM gold.f1_per_game)        AS f1_positive;