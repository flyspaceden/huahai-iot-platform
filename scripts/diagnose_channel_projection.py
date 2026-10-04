"""Read-only RPC diagnosis using a normal authenticated session supplied on stdin.

Print SQLSTATE and public schema diagnostics only, never session hashes, DSNs,
passwords, raw frames, control keys or whole database error context.
"""

import json
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psycopg

from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.tdengine_repository import PostgresTdengineAdminRepository

profile = json.load(sys.stdin)
environment = {}
for line in Path("/etc/huahai-iot-admin/admin.env").read_text().splitlines():
    key, separator, value = line.partition("=")
    if separator and key in ("HUAI_ADMIN_POSTGRES_DSN_FILE", "HUAI_ADMIN_POSTGRES_PASSWORD_FILE"):
        environment[key] = shlex.split(value)[0]
dsn = Path(environment["HUAI_ADMIN_POSTGRES_DSN_FILE"]).read_text().strip()
password = Path(environment["HUAI_ADMIN_POSTGRES_PASSWORD_FILE"]).read_text().strip()
repository = PostgresAdminRepository(dsn=dsn, password=password)
repository._current_token_hash.set(profile["token_hash"])


def diagnostic_error(error):
    print("CATALOG_SQLSTATE", error.sqlstate, type(error).__name__)
    message = error.diag.message_primary or ""
    if any(
        fragment in message
        for fragment in (
            "column reference",
            "permission denied",
            "does not exist",
            "cannot move backwards",
            "statement timeout",
        )
    ):
        print("PUBLIC_CATALOG_DIAGNOSTIC", message)
    raise RuntimeError("CATALOG_DIAGNOSTIC_STOPPED") from None


repository._raise_database_error = diagnostic_error
for name, operation in [
    ("station", lambda: repository.get_station("8a8f96a4-ca51-409a-8ac2-418db39b3785")),
    ("gateways", repository.list_gateways),
    ("sensors", repository.list_sensors),
    ("metrics", repository.list_metrics),
]:
    try:
        result = operation()
        print("CATALOG_READ", name, len(result) if isinstance(result, list) else bool(result))
    except Exception:
        print("CATALOG_READ_FAILED", name)
empty_td = SimpleNamespace(admin_latest=lambda *_args: [])
combined = PostgresTdengineAdminRepository(dsn=dsn, password=password, tdengine_query=empty_td)
combined._current_token_hash.set(profile["token_hash"])
combined._raise_database_error = diagnostic_error
try:
    rows = combined.query_latest_telemetry(
        station_ids=frozenset({"8a8f96a4-ca51-409a-8ac2-418db39b3785"}), metric_code=None, observed_since=None
    )
    print("COMBINED_V2_ROWS", len(rows))
except Exception:
    print("COMBINED_V2_FAILED")
for option in ("jit-off", "generic-plan"):

    def connect():
        c = psycopg.connect(dsn, password=password)
        c.execute("SET jit=off" if option == "jit-off" else "SET plan_cache_mode=force_generic_plan")
        return c

    test = PostgresAdminRepository(connect_factory=connect)
    test._current_token_hash.set(profile["token_hash"])
    test._raise_database_error = diagnostic_error
    started = time.monotonic()
    try:
        rows = test._protected_rpc(
            "telemetry.read",
            "SELECT admin_rpc.telemetry_channel_query(%s::uuid,%s,%s,%s,%s,%s::uuid,%s)",
            ("8a8f96a4-ca51-409a-8ac2-418db39b3785", None, None, None, True, None, None),
            organization_id="00000000-0000-0000-0000-000000000001",
            station_id="8a8f96a4-ca51-409a-8ac2-418db39b3785",
            statement_timeout_ms=5000,
        )
        print("SCOPED_PLAN_TEST", option, len(rows), round(time.monotonic() - started, 3))
    except Exception:
        print("SCOPED_PLAN_TEST_FAILED", option, round(time.monotonic() - started, 3))
try:
    with psycopg.connect(dsn, password=password) as c:
        c.execute(
            "SELECT iam.authorize_request(%s,'telemetry.read',%s,%s)",
            (
                profile["token_hash"],
                "00000000-0000-0000-0000-000000000001",
                "8a8f96a4-ca51-409a-8ac2-418db39b3785",
            ),
        )
        row = c.execute(
            "SELECT admin_rpc.telemetry_channel_query(%s,NULL,NULL,NULL,true,NULL,NULL)",
            ("8a8f96a4-ca51-409a-8ac2-418db39b3785",),
        ).fetchone()
        print("AUTHORIZED_RPC_ROWS", len(row[0]))
except psycopg.Error as error:
    print("SQLSTATE", error.sqlstate)
    message = error.diag.message_primary or ""
    if any(
        fragment in message
        for fragment in (
            "column reference",
            "permission denied",
            "does not exist",
            "cannot move backwards",
            "statement timeout",
        )
    ):
        print("PUBLIC_SCHEMA_DIAGNOSTIC", message)
    else:
        print("DATABASE_ERROR_CLASS", type(error).__name__)
