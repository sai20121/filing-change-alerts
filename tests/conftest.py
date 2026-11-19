import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ["EMB_BACKEND"] = "hash"
os.environ.setdefault("DB_URL", "postgresql://fca:fca@localhost:5432/fca_test")

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session", autouse=True)
def fixtures():
    if not (FIX / "k_old.htm").exists():
        subprocess.run([sys.executable, str(FIX / "make_fixtures.py")], check=True)


def fx(name):
    return (FIX / f"{name}.htm").read_text()


@pytest.fixture(scope="session")
def db():
    """Fresh fca_test database per test session. Skips DB tests if Postgres isn't reachable."""
    import psycopg

    from app.cfg import cfg

    admin = cfg.db_url.rsplit("/", 1)[0] + "/postgres"
    try:
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute("drop database if exists fca_test")
            c.execute("create database fca_test")
    except Exception as e:
        pytest.skip(f"postgres not reachable: {e}")
    from app.db import migrate

    migrate()
    yield
