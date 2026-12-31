-- D28: test games, spam rule, per-game sample, and the train / test views
USE ROLE SYSADMIN; USE WAREHOUSE steam_wh; USE DATABASE steam;
ALTER SESSION SET TIMEZONE = 'UTC';

-- Test games: 20% of each size_group (rounded), picked by hash of appid
CREATE OR REPLACE TABLE silver.sentiment_games AS
SELECT appid, size_group,
       IFF(ROW_NUMBER() OVER (PARTITION BY size_group ORDER BY HASH(appid))
           <= ROUND(0.2 * COUNT(*) OVER (PARTITION BY size_group)), 'test', 'train') AS split
FROM bronze.games;

-- Copy-pasted reviews of 200+ characters that appear in more than one game: dropped
CREATE OR REPLACE TABLE silver.sentiment_spam AS
SELECT TRIM(review) AS text, COUNT(DISTINCT appid) AS games, COUNT(*) AS reviews
FROM bronze.reviews_text
WHERE review_chars >= 200
GROUP BY 1
HAVING COUNT(DISTINCT appid) > 1;

-- Up to 1,000 reviews per game, natural short / non-short mix, chosen by hash of recommendationid
CREATE OR REPLACE TABLE silver.sentiment_sample AS
SELECT r.*, g.split
FROM bronze.reviews_text r
JOIN silver.sentiment_games g ON g.appid = r.appid
LEFT JOIN silver.sentiment_spam s ON s.text = TRIM(r.review)
WHERE s.text IS NULL
QUALIFY ROW_NUMBER() OVER (PARTITION BY r.appid ORDER BY HASH(r.recommendationid)) <= 1000;

-- What Python reads: training = non-short reviews of training games; test = everything from test games
CREATE OR REPLACE VIEW gold.sentiment_train AS
SELECT recommendationid, appid, review, review_chars, voted_up
FROM silver.sentiment_sample WHERE split = 'train' AND NOT is_short;

CREATE OR REPLACE VIEW gold.sentiment_test AS
SELECT recommendationid, appid, review, review_chars, is_short, voted_up
FROM silver.sentiment_sample WHERE split = 'test';

-- Check: sizes only (no label rates, so nothing about the test set's answers is seen)
SELECT
    (SELECT COUNT_IF(split = 'test') FROM silver.sentiment_games)              AS test_games,
    (SELECT COUNT_IF(split = 'train') FROM silver.sentiment_games)             AS train_games,
    (SELECT COUNT(*) FROM silver.sentiment_spam)                               AS spam_texts,
    (SELECT COALESCE(SUM(reviews), 0) FROM silver.sentiment_spam)              AS spam_reviews,
    (SELECT COUNT(*) FROM gold.sentiment_train)                                AS train_reviews,
    (SELECT COUNT(DISTINCT appid) FROM gold.sentiment_train)                   AS train_games_with_reviews,
    (SELECT COUNT_IF(NOT is_short) FROM gold.sentiment_test)                   AS test1_reviews,
    (SELECT COUNT(*) FROM gold.sentiment_test)                                 AS test2_reviews,
    (SELECT COUNT(DISTINCT appid) FROM gold.sentiment_test)                    AS test_games_with_reviews;