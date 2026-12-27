"""Lakebase connection. Uses the same secret as the earlier bootcamp apps."""

import base64
import os
from contextlib import contextmanager

import psycopg2
from psycopg2.extras import RealDictCursor


def _url():
    if os.environ.get("LAKEBASE_URL"):      # local development and tests
        return os.environ["LAKEBASE_URL"]
    from databricks.sdk import WorkspaceClient
    secret = WorkspaceClient().secrets.get_secret(
        scope=os.environ.get("LAKEBASE_SECRET_SCOPE", "database"),
        key=os.environ.get("LAKEBASE_SECRET_KEY", "lakebase-url"))
    return base64.b64decode(secret.value).decode("utf-8")


@contextmanager
def transaction():
    """Yield a cursor. Commits on success, rolls back on any error."""
    conn = psycopg2.connect(_url(), cursor_factory=RealDictCursor)
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SET search_path TO trip_planner, public")
            yield cur
    finally:
        conn.close()
