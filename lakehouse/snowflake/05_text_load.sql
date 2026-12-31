-- Bronze: review text for D28 (F1's window)
USE ROLE SYSADMIN; USE WAREHOUSE steam_wh; USE SCHEMA steam.bronze;
ALTER SESSION SET TIMEZONE = 'UTC';

CREATE OR REPLACE TABLE reviews_text (recommendationid NUMBER(20,0), appid NUMBER(10,0), review_date DATE,
                                      voted_up BOOLEAN, is_short BOOLEAN, review_chars NUMBER(10,0),
                                      review VARCHAR);
COPY INTO reviews_text FROM @snapshot PATTERN = '.*reviews_text_part[0-9]+[.]parquet'
    MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE;

SELECT COUNT(*) AS reviews, COUNT_IF(is_short) AS short, MIN(review_date) AS first_day,
       MAX(review_date) AS last_day, COUNT(DISTINCT appid) AS games
FROM reviews_text;