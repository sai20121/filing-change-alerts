import logging
import sys

from apscheduler.schedulers.blocking import BlockingScheduler

from app import ingest as I
from app.judge import judge_filing
from app.cfg import cfg
from app.db import conn, migrate

log = logging.getLogger("worker")
LOCK = 7_314_001  # pg advisory lock id; only one worker runs jobs at a time


def locked(fn):
    def w():
        c = conn()
        try:
            if not c.execute("select pg_try_advisory_lock(%s) ok", (LOCK,)).fetchone()["ok"]:
                log.info("another worker holds the lock, skipping %s", fn.__name__)
                return
            try:
                fn()
            finally:
                c.execute("select pg_advisory_unlock(%s)", (LOCK,))
        finally:
            c.close()
    w.__name__ = fn.__name__
    return w


@locked
def job_poll():
    if not I.market_hours():
        return
    new = I.poll()
    log.info("poll: %d new", len(new))
    drain()


@locked
def job_reconcile():
    new = I.reconcile()
    log.info("reconcile: %d missed", len(new))
    drain()


def drain():
    """Advance every pending filing to compared, then judge whatever is ready.
    Without the judging step the worker would ingest for ever and never produce an alert."""
    with conn() as c:
        ids = I.pending(c)
    for fid in ids:
        try:
            I.process(fid)
        except Exception:
            log.exception("filing %s failed", fid)
    with conn() as c:
        ready = [r["id"] for r in c.execute(
            "select id from filings where status='compared' order by period_end").fetchall()]
    for fid in ready:
        try:
            n = judge_filing(fid)
            log.info("filing %s judged -> %d change(s) worth sending", fid, n)
        except Exception:
            log.exception("judging filing %s failed", fid)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", stream=sys.stdout)
    migrate()
    s = BlockingScheduler(timezone="UTC")
    s.add_job(job_poll, "interval", minutes=cfg.poll_minutes, id="poll", coalesce=True, max_instances=1)
    s.add_job(job_reconcile, "cron", hour=7, minute=30, id="reconcile", coalesce=True, max_instances=1)  # ~2:30am ET
    log.info("worker up: poll every %d min", cfg.poll_minutes)
    s.start()


if __name__ == "__main__":
    main()
