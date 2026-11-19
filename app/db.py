import os
from contextlib import contextmanager
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from app.cfg import cfg

MIG = Path(__file__).parent.parent / "migrations"


def conn():
    c = psycopg.connect(cfg.db_url, row_factory=dict_row)
    try:
        register_vector(c)
    except psycopg.ProgrammingError:
        c.execute("create extension if not exists vector")
        c.commit()
        register_vector(c)
    return c


@contextmanager
def tx():
    c = conn()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def migrate():
    with tx() as c:
        c.execute("create table if not exists _mig(name text primary key, at timestamptz default now())")
        done = {r["name"] for r in c.execute("select name from _mig")}
        for f in sorted(MIG.glob("*.sql")):
            if f.name in done:
                continue
            c.execute(f.read_text())
            c.execute("insert into _mig(name) values (%s)", (f.name,))
            print("applied", f.name)


def q(c, sql, *a):
    return c.execute(sql, a).fetchall()


def one(c, sql, *a):
    return c.execute(sql, a).fetchone()


if __name__ == "__main__":
    migrate()
