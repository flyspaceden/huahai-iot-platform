"""Process first-STORED internal-screen jobs through one restricted RPC."""

from __future__ import annotations

import argparse
import logging
import os
import time

from .runtime import postgres_connection_factory

LOG = logging.getLogger(__name__)


def process_once(connect):
    with connect() as connection:
        connection.execute("SET LOCAL statement_timeout='5s'")
        result = connection.execute("SELECT service_rpc.screen_auto_publish_once()").fetchone()[0]
    return result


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
            result = process_once(connect)
            if result:
                LOG.info(
                    "internal screen activation status=%s station=%s",
                    result.get("status"),
                    result.get("station_id"),
                )
        except Exception as error:
            LOG.error("internal screen activation failed type=%s", type(error).__name__)
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
