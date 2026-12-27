"""Tests run on a throwaway local Postgres. Set TEST_DATABASE_URL to point at one."""
import os
from pathlib import Path

import pytest

from planner import db

URL = os.environ["TEST_DATABASE_URL"]
os.environ["LAKEBASE_URL"] = URL
SCHEMA = (Path(__file__).parent.parent / "sql/01_schema.sql").read_text()


@pytest.fixture(autouse=True)
def clean_database():
    if "localhost" not in URL and "127.0.0.1" not in URL:
        pytest.exit("Refusing to reset a database that is not local.")
    with db.transaction() as cur:
        cur.execute("DROP SCHEMA IF EXISTS trip_planner CASCADE")
        cur.execute(SCHEMA)
        cur.execute(SCHEMA)   # must be safe to run twice


@pytest.fixture
def cur(clean_database):
    with db.transaction() as cursor:
        yield cursor


@pytest.fixture
def athens(cur):
    dest = {"id": 1, "name": "Athens", "country": "Greece", "latitude": 37.98,
            "longitude": 23.73, "timezone": "Europe/Athens"}
    from planner import store
    store.save_destination(cur, dest)
    cur.connection.commit()
    return dest
