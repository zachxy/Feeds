import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FIXTURES = os.path.join(ROOT, "tests", "fixtures")

from feedsapp import db  # noqa: E402


def fixture(name, mode="rb"):
    with open(os.path.join(FIXTURES, name), mode) as fh:
        return fh.read()


PG_URL = os.environ.get("TEST_DATABASE_URL")
os.environ["AUTO_SEED"] = "0"     # tests never seed from the network


@pytest.fixture(autouse=True)
def local_test_servers():
    """Tests serve feeds from 127.0.0.1, which the SSRF guard otherwise blocks."""
    from feedsapp import polite
    polite.ALLOW_PRIVATE_FOR_TESTS.update({"127.0.0.1", "localhost"})
    yield
    polite.ALLOW_PRIVATE_FOR_TESTS.clear()


@pytest.fixture
def db_path(tmp_path):
    """A fresh database: SQLite file, or a wiped PostgreSQL schema when
    TEST_DATABASE_URL=postgresql://... is set."""
    if PG_URL:
        import psycopg
        with psycopg.connect(PG_URL, autocommit=True) as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        return PG_URL
    return str(tmp_path / "test.db")


@pytest.fixture
def conn(db_path):
    c = db.connect(db_path)
    db.init(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    """Tests never call the real API."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    from feedsapp import llm
    monkeypatch.setattr(llm, "available", lambda: False)
