-- One-time setup (D27). Cost guards first.
USE ROLE ACCOUNTADMIN;
ALTER ACCOUNT SET TIMEZONE = 'UTC';      -- the project's dates are all UTC
CREATE RESOURCE MONITOR IF NOT EXISTS steam_monitor WITH CREDIT_QUOTA = 20
    TRIGGERS ON 75 PERCENT DO NOTIFY ON 100 PERCENT DO SUSPEND;

CREATE WAREHOUSE IF NOT EXISTS steam_wh
    WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE;
ALTER WAREHOUSE steam_wh SET RESOURCE_MONITOR = steam_monitor;
GRANT USAGE, OPERATE ON WAREHOUSE steam_wh TO ROLE SYSADMIN;

-- Python sign-in (D28): a key-pair-only service user with a read-only role.
--   python lakehouse/make_snowflake_key.py   (private key stays in ~/.snowflake/, never in the repo)
-- A personal user created with a lowercase quoted name fails key-pair sign-in ("JWT token is invalid"):
-- the connector capitalizes the username in the token. The uppercase service user avoids that.
-- (Run after the database and gold views exist: 02-06 below create them.)
CREATE ROLE IF NOT EXISTS STEAM_READER;
GRANT USAGE ON WAREHOUSE STEAM_WH TO ROLE STEAM_READER;
GRANT USAGE ON DATABASE STEAM TO ROLE STEAM_READER;
GRANT USAGE ON SCHEMA STEAM.GOLD TO ROLE STEAM_READER;
GRANT SELECT ON ALL VIEWS IN SCHEMA STEAM.GOLD TO ROLE STEAM_READER;
CREATE USER IF NOT EXISTS STEAM_SVC TYPE = SERVICE DEFAULT_ROLE = STEAM_READER DEFAULT_WAREHOUSE = STEAM_WH
    RSA_PUBLIC_KEY = '<public key printed by make_snowflake_key.py>';
GRANT ROLE STEAM_READER TO USER STEAM_SVC;
-- .env: SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER=STEAM_SVC, SNOWFLAKE_PRIVATE_KEY_PATH

USE ROLE SYSADMIN;                      -- build objects as SYSADMIN, not ACCOUNTADMIN
CREATE DATABASE IF NOT EXISTS steam;
CREATE SCHEMA IF NOT EXISTS steam.bronze;
CREATE SCHEMA IF NOT EXISTS steam.silver;
CREATE SCHEMA IF NOT EXISTS steam.gold;
CREATE FILE FORMAT IF NOT EXISTS steam.bronze.parquet_ff TYPE = PARQUET USE_LOGICAL_TYPE = TRUE;
CREATE STAGE IF NOT EXISTS steam.bronze.snapshot FILE_FORMAT = steam.bronze.parquet_ff;