-- sql/patch_events.sql: the D9 patch rule as views, so a changed rule (week 3) needs no table rebuild. Safe to rerun.
-- Run after sql/schema.sql. Must stay in step with is_patch in collector/parse.py
-- (parity check in notebooks/04_patch_events.ipynb).
-- Postgres regexes use \y for a word boundary; \b is backspace there.

-- One row per official post, with each rule as its own column so each can be measured.
-- rule_version uses ~* like the rest: parse.py compiles the whole pattern with re.I, so "V1.2.3" counts.
CREATE OR REPLACE VIEW news_patch_flags AS
SELECT gid, appid, posted_at, (posted_at AT TIME ZONE 'UTC')::date AS post_date, title,
       'patchnotes' = ANY(tags)                                                  AS rule_tag,
       title ~* '\y(patch|update|hotfix|hot fix|bug ?fix(es)?)\y'                AS rule_keyword,
       title ~* '\yv?\d+\.\d+(\.\d+)+\y'                                         AS rule_version
FROM news;

-- Posts any rule flags. No contents: join news for the text (week 3's Gemini step); Power BI doesn't need it.
CREATE OR REPLACE VIEW patch_events AS
SELECT appid, gid, post_date, posted_at, title, rule_tag, rule_keyword, rule_version
FROM news_patch_flags
WHERE rule_tag OR rule_keyword OR rule_version;

-- One row per official post with the patch flag the analysis uses (D24): Gemini's answer from the adopted model and
-- prompt (D22) where it has one, otherwise the D9 rule. label_source says which, so an analysis can require 'gemini'.
CREATE OR REPLACE VIEW post_patch AS
SELECT f.gid, f.appid, f.posted_at, f.post_date, f.title, f.rule_tag, f.rule_keyword, f.rule_version,
       (f.rule_tag OR f.rule_keyword OR f.rule_version)                     AS rule_patch,
       l.is_patch                                                           AS gemini_patch,
       l.patch_type,
       COALESCE(l.is_patch, f.rule_tag OR f.rule_keyword OR f.rule_version) AS is_patch,
       CASE WHEN l.gid IS NULL THEN 'rule' ELSE 'gemini' END                AS label_source
FROM news_patch_flags f
LEFT JOIN patch_labels l
       ON l.gid = f.gid AND l.model = 'gemini-3.6-flash' AND l.prompt_version = 'v1';   -- the adopted model (D22)

-- Patch episodes (D24): a game's patch posts at most 3 days apart are one episode. "Gaps and islands": a post day
-- more than 3 days after the game's previous one starts a new episode, and a running sum numbers them.
CREATE OR REPLACE VIEW patch_episodes AS
WITH days AS (
    SELECT DISTINCT appid, post_date FROM post_patch WHERE is_patch
),
starts AS (
    SELECT appid, post_date,
           CASE WHEN post_date - lag(post_date) OVER w <= 3 THEN 0 ELSE 1 END AS new_episode   -- first day: lag is NULL -> 1
    FROM days
    WINDOW w AS (PARTITION BY appid ORDER BY post_date)
),
numbered AS (
    SELECT appid, post_date, sum(new_episode) OVER (PARTITION BY appid ORDER BY post_date) AS episode_no
    FROM starts
),
posts AS (
    SELECT n.appid, n.episode_no, p.gid, p.post_date, p.label_source, t.patch_type
    FROM numbered n
    JOIN post_patch p ON p.appid = n.appid AND p.post_date = n.post_date AND p.is_patch
    LEFT JOIN LATERAL unnest(p.patch_type) AS t(patch_type) ON true
)
SELECT appid,
       episode_no::int,
       min(post_date)                                                         AS start_date,   -- day 0
       max(post_date)                                                         AS end_date,
       count(DISTINCT gid)::int                                               AS posts,
       count(DISTINCT gid) FILTER (WHERE label_source = 'gemini')::int        AS gemini_posts,
       COALESCE(array_agg(DISTINCT patch_type ORDER BY patch_type)
                FILTER (WHERE patch_type IS NOT NULL), '{}')                  AS types,
       -- one group per episode, so groups don't overlap (D24): any content wins, then fixes or tuning, then technical
       CASE WHEN bool_or(patch_type = 'content')                          THEN 'content'
            WHEN bool_or(patch_type IN ('bugfix', 'balance'))             THEN 'fix_tune'
            WHEN bool_or(patch_type IN ('technical', 'server-side'))      THEN 'technical'
            ELSE 'untyped' END                                                AS type_group
FROM posts
GROUP BY appid, episode_no;
