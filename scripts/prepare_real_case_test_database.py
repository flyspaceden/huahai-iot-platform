"""Initialize an EMPTY, disposable local database for real-chain integration tests.

Never accepts a production database name, remote host, or a database with iot data.
"""

import os
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

ROOT = Path(__file__).resolve().parents[1]


def prepare():
    dsn = os.environ["REAL_CASE_TEST_DSN"]
    config = conninfo_to_dict(dsn)
    if config.get("host") not in {"127.0.0.1", "localhost"} or not config.get("dbname", "").startswith(
        "huahai_real_cases_test_"
    ):
        raise RuntimeError("DISPOSABLE_LOCAL_TEST_DATABASE_REQUIRED")
    if config.get("hostaddr") not in (None, "", "127.0.0.1", "::1"):
        raise RuntimeError("DISPOSABLE_LOCAL_TEST_DATABASE_REQUIRED")
    config.pop("service", None)
    config["hostaddr"] = (
        "127.0.0.1"  # Pin the actual TCP destination, including localhost DNS/service overrides.
    )
    with psycopg.connect(**config, autocommit=True) as db:
        if db.execute("""SELECT EXISTS(SELECT 1 FROM pg_namespace WHERE nspname IN ('iot','iam'))
            OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema'
            AND c.relkind IN ('r','p','v','m','S','f'))""").fetchone()[0]:
            raise RuntimeError("EMPTY_DATABASE_REQUIRED")
        for role in ("huahai_runtime", "huahai_mqtt"):
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                db.execute(psycopg.sql.SQL("CREATE ROLE {} NOLOGIN").format(psycopg.sql.Identifier(role)))
        files = [ROOT / "sql/postgresql/001_schema.sql", ROOT / "sql/postgresql/002_demo_seed.sql"]
        files += [
            p
            for p in sorted((ROOT / "sql/postgresql/migrations").glob("*.sql"))
            if not p.name.endswith("_rollback.sql") and 4 <= int(p.name[:3]) <= 15
        ]
        files += [
            ROOT / "sql/postgresql/sensor_config" / p
            for p in (
                "001_configuration_journal.sql",
                "004_channel_telemetry.sql",
                "005_measurement_points.sql",
            )
        ]
        files += [
            ROOT / "sql/postgresql/migrations" / p
            for p in ("026_real_pond_case_chain.sql", "027_multi_active_aquaculture_batches.sql")
        ]
        for p in files:
            db.execute("\n".join(line for line in p.read_text().splitlines() if not line.startswith("\\")))
            print("APPLIED", p.name)
        for p in files[-2:]:
            db.execute("\n".join(line for line in p.read_text().splitlines() if not line.startswith("\\")))
        assert db.execute("SELECT admin_rpc.real_case_contract_ready()").fetchone()[0]
        assert db.execute("SELECT count(*) FROM iot.pond_disease_cases").fetchone()[0] == 0
        print("READY: empty real cases, repeated migrations verified")


if __name__ == "__main__":
    prepare()
