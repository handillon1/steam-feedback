"""Snowpark session for the steam database (D28): key-pair sign-in, settings from .env."""
import os
from dotenv import find_dotenv, load_dotenv
from snowflake.snowpark import Session

def get_session() -> Session:
    load_dotenv(find_dotenv(usecwd=True), override=True)          # finds the repo's .env from notebooks/ too
    return Session.builder.configs({
        "account": os.environ["SNOWFLAKE_ACCOUNT"],
        "user": os.environ["SNOWFLAKE_USER"],
        "authenticator": "SNOWFLAKE_JWT",           # key pair: no password, no MFA prompt
        "private_key_file": os.environ["SNOWFLAKE_PRIVATE_KEY_PATH"],
        "role": "STEAM_READER", "warehouse": "STEAM_WH", "database": "STEAM", "schema": "GOLD",
        "session_parameters": {"TIMEZONE": "UTC"},
    }).create()