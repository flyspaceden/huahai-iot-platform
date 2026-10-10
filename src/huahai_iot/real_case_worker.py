"""Persistent real-case polling; runs independently of dashboards and demo controls."""

import argparse
import logging
import os
import time

from psycopg.errors import DeadlockDetected, SerializationFailure
from psycopg.types.json import Jsonb

from huahai_iot_admin.real_case_engine import assess

from .runtime import postgres_connection_factory

LOG = logging.getLogger(__name__)


def process_once(connect):
    after = None
    count = 0
    while True:
        with connect() as db:
            db.execute("SET LOCAL statement_timeout='5s'")
            ids = db.execute("SELECT service_rpc.pond_case_jobs(%s)", (after,)).fetchone()[0]
        for id in ids:
            try:
                count += process_profile(connect, id)
            except Exception as e:
                LOG.error("real pond evaluation failed type=%s", type(e).__name__)
        if len(ids) < 50:
            return count
        after = ids[-1]


def process_profile(connect, id):
    for attempt in range(3):
        try:
            with connect() as db:
                db.execute("SET LOCAL statement_timeout='5s'")
                job = db.execute("SELECT service_rpc.pond_case_job(%s)", (id,)).fetchone()[0]
            if job is None:
                break
            result = assess(job)
            with connect() as db:
                db.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                db.execute("SET LOCAL statement_timeout='5s'")
                saved = db.execute(
                    "SELECT service_rpc.pond_case_commit(%s,%s,%s,%s)",
                    (id, job["profile"]["version"], job["state_version"], Jsonb(result)),
                ).fetchone()[0]
            if saved:
                return 1
        except (SerializationFailure, DeadlockDetected):
            if attempt == 2:
                raise
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    connect = postgres_connection_factory(
        os.environ.get("HUAI_POSTGRES_DSN", ""), os.environ.get("HUAI_POSTGRES_PASSWORD_FILE")
    )
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            LOG.info("real pond evaluations=%s", process_once(connect))
        except Exception as e:
            LOG.error("real pond worker failure type=%s", type(e).__name__)
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            return
        time.sleep(30)


if __name__ == "__main__":
    main()
