-- Bronze
USE ROLE SYSADMIN; USE WAREHOUSE steam_wh; USE SCHEMA steam.bronze;
ALTER SESSION SET TIMEZONE = 'UTC';      

CREATE OR REPLACE TABLE reviews (recommendationid NUMBER(20,0), appid NUMBER (10,0), created_at TIMESTAMP_NTZ,
                                voted_up BOOLEAN, playtime_at_review_min NUMBER(10,0), source VARCHAR);
CREATE OR REPLACE TABLE review_coverage (appid NUMBER(10,0), complete_from DATE, capped BOOLEAN);
CREATE OR REPLACE TABLE games (appid NUMBER(10,0), name VARCHAR, main_genre VARCHAR, size_group VARCHAR);
CREATE OR REPLACE TABLE f1_postgres (appid NUMBER(10,0), n_short NUMBER, share_short FLOAT,
                                     n_long NUMBER, share_long FLOAT);

COPY INTO reviews         FROM @snapshot FILES = ('reviews.parquet')         MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE;
COPY INTO review_coverage FROM @snapshot FILES = ('review_coverage.parquet') MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE;
COPY INTO games           FROM @snapshot FILES = ('games.parquet')           MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE;
COPY INTO f1_postgres     FROM @snapshot FILES = ('f1_postgres.parquet')     MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE;

-- Checks
SELECT 'reviews' AS t, COUNT(*) AS n FROM reviews UNION ALL SELECT 'review_coverage', COUNT(*) FROM review_coverage
UNION ALL SELECT 'games', COUNT(*) FROM games UNION ALL SELECT 'f1_postgres', COUNT(*) FROM f1_postgres;
SELECT MIN(created_at), MAX(created_at) FROM reviews;