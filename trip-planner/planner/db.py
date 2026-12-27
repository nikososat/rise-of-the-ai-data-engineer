"""Lakebase connection. Uses the same secret as the earlier bootcamp apps.

The driver is pg8000, which is pure Python and uses Python's own TLS. psycopg2-binary
brings its own OpenSSL, which aborts the process on Databricks serverless notebooks
("FATAL FIPS SELFTEST FAILURE").
"""

import base64
import os
import re
import ssl
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlsplit

import pg8000.dbapi

ROWS_PER_INSERT = 200
_NAMED = re.compile(r"%\((\w+)\)s")


def _url():
    if os.environ.get("LAKEBASE_URL"):      # local development and tests
        return os.environ["LAKEBASE_URL"]
    from databricks.sdk import WorkspaceClient
    secret = WorkspaceClient().secrets.get_secret(
        scope=os.environ.get("LAKEBASE_SECRET_SCOPE", "database"),
        key=os.environ.get("LAKEBASE_SECRET_KEY", "lakebase-url"))
    return base64.b64decode(secret.value).decode("utf-8")


def _ssl_context(sslmode):
    """Same meaning as in other Postgres tools: 'require' encrypts, 'verify-*' also checks
    the server's certificate."""
    if sslmode == "disable":
        return None
    context = ssl.create_default_context()
    if sslmode != "verify-full":
        context.check_hostname = False
    if sslmode not in ("verify-ca", "verify-full"):
        context.verify_mode = ssl.CERT_NONE
    return context


def connection_settings(url):
    """Turn postgresql://user:password@host:port/database?sslmode=... into pg8000 arguments.

    Without an sslmode, remote servers get an encrypted connection and local ones do not.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname or not parts.username:
        raise ValueError("The Lakebase URL must look like postgresql://user:password@host/database")
    query = {key: values[-1] for key, values in parse_qs(parts.query).items()}
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    settings = {
        "user": unquote(parts.username),
        "password": unquote(parts.password) if parts.password else None,
        "host": parts.hostname,
        "port": parts.port or 5432,
        "database": unquote(parts.path.lstrip("/")) or unquote(parts.username),
        "ssl_context": _ssl_context(query.get("sslmode", "disable" if local else "require")),
    }
    if query.get("options"):
        settings["startup_params"] = {"options": query["options"]}
    return settings


class Cursor:
    """A small cursor that returns rows as dicts and takes %s or %(name)s parameters."""

    def __init__(self, connection):
        self.connection = connection
        self._cursor = connection.cursor()

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def execute(self, sql, params=()):
        if isinstance(params, dict):
            names = _NAMED.findall(sql)
            sql, params = _NAMED.sub("%s", sql), [params[name] for name in names]
        self._cursor.execute(sql, tuple(params))

    def insert_rows(self, sql, rows, template=None):
        """Insert many rows with few statements. sql holds one VALUES %s for all of them."""
        rows = list(rows)
        for start in range(0, len(rows), ROWS_PER_INSERT):
            batch = rows[start:start + ROWS_PER_INSERT]
            row = template or "(" + ", ".join(["%s"] * len(batch[0])) + ")"
            self.execute(sql.replace("%s", ", ".join([row] * len(batch)), 1),
                         [value for values in batch for value in values])

    def fetchone(self):
        row = self._cursor.fetchone()
        return None if row is None else self._as_dict(row)

    def fetchall(self):
        return [self._as_dict(row) for row in self._cursor.fetchall()]

    def _as_dict(self, row):
        return dict(zip((column[0] for column in self._cursor.description), row))


@contextmanager
def transaction():
    """Yield a cursor. Commits on success, rolls back on any error."""
    connection = pg8000.dbapi.connect(**connection_settings(_url()))
    try:
        cur = Cursor(connection)
        cur.execute("SET search_path TO trip_planner, public")
        yield cur
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()
