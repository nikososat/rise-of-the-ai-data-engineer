import ssl

import pytest

from planner import db


def test_lakebase_style_url():
    s = db.connection_settings("postgresql://me%40example.com:p%40ss%2Fw%25rd@ep-x.database.eu-west-1.cloud.databricks.com"
                               "/databricks_postgres?sslmode=require&channel_binding=require")
    assert (s["user"], s["password"], s["database"], s["port"]) == ("me@example.com", "p@ss/w%rd", "databricks_postgres", 5432)
    assert s["ssl_context"].verify_mode == ssl.CERT_NONE


@pytest.mark.parametrize("host, query, encrypted, verified", [
    ("db.example.com", "", True, False), ("localhost", "", False, False),
    ("db.example.com", "?sslmode=verify-full", True, True), ("db.example.com", "?sslmode=disable", False, False)])
def test_encryption_choice(host, query, encrypted, verified):
    context = db.connection_settings(f"postgres://u:p@{host}/d{query}")["ssl_context"]
    assert (context is not None) == encrypted
    assert not encrypted or (context.verify_mode == ssl.CERT_REQUIRED) == verified


def test_bad_url_does_not_leak_the_password():
    with pytest.raises(ValueError) as err:
        db.connection_settings("mysql://u:secret@host/d")
    assert "secret" not in str(err.value)


def test_error_rolls_back():
    with pytest.raises(RuntimeError):
        with db.transaction() as cur:
            cur.execute("INSERT INTO users (email) VALUES (%s)", ("a@example.com",))
            raise RuntimeError
    with db.transaction() as cur:
        cur.execute("SELECT count(*) AS n FROM users")
        assert cur.fetchone() == {"n": 0}


def test_many_rows_with_awkward_text():
    emails = [f"{i}%s'\"\\ü@example.com" for i in range(450)]
    with db.transaction() as cur:
        cur.insert_rows("INSERT INTO users (email) VALUES %s", [(e,) for e in emails])
        cur.execute("SELECT email FROM users ORDER BY id")
        assert [r["email"] for r in cur.fetchall()] == emails
