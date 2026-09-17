"""Opt-in local TDengine community-edition privilege boundary evidence."""

from __future__ import annotations

import base64
import json
import os
import secrets
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import pytest

from huahai_iot.mqtt_v2_storage import ChannelTDWriter

ROOT = Path(__file__).resolve().parents[1]
DDL = (ROOT / "sql/tdengine/002_channel_telemetry.sql").read_text(encoding="utf-8")


def _endpoint() -> str:
    value = os.getenv("HUAI_CHANNEL_TD_TEST_URL", "").rstrip("/")
    if not value:
        pytest.skip("provide the current explicit loopback HUAI_CHANNEL_TD_TEST_URL")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        pytest.fail("HUAI_CHANNEL_TD_TEST_URL must be an explicit loopback HTTP(S) endpoint")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        pytest.fail("HUAI_CHANNEL_TD_TEST_URL must not contain credentials or query data")
    return value


def _sql(
    endpoint: str,
    statement: str,
    *,
    user: str = "root",
    password: str = "taosdata",
    database: str | None = None,
) -> dict:
    path = "/rest/sql" if database is None else "/rest/sql/" + database
    request = urllib.request.Request(
        endpoint + path,
        data=statement.encode("utf-8"),
        headers={
            "Authorization": "Basic "
            + base64.b64encode(f"{user}:{password}".encode("ascii")).decode("ascii"),
            "Content-Type": "text/plain; charset=utf-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            value = json.load(response)
    except Exception as error:
        pytest.fail(f"local TDengine request failed: {type(error).__name__}")
    if not isinstance(value, dict) or type(value.get("code")) is not int:
        pytest.fail("TDengine returned an invalid JSON response")
    return value


def _stable_ddl(database: str) -> str:
    statement = next(line.strip() for line in DDL.splitlines() if line.strip().startswith("CREATE STABLE"))
    return statement.replace(
        "CREATE STABLE IF NOT EXISTS telemetry_channels",
        f"CREATE STABLE IF NOT EXISTS {database}.telemetry_channels",
    )


@pytest.fixture
def td_privilege_context(request):
    if os.getenv("HUAI_CHANNEL_TD_PRIVILEGE_TEST") != "1":
        pytest.skip("set HUAI_CHANNEL_TD_PRIVILEGE_TEST=1 for isolated local TDengine privilege evidence")
    endpoint = _endpoint()
    version = _sql(endpoint, "SELECT server_version()")
    if version.get("code") != 0 or not str(version.get("data", [[""]])[0][0]).startswith("3.4.1.6"):
        pytest.fail("the opt-in endpoint is not the requested TDengine 3.4.1.6 test instance")
    suffix = uuid.uuid4().hex[:12]
    database_a = "hh_priv_a_" + suffix
    database_b = "hh_priv_b_" + suffix
    database_created_by_user = "hh_priv_c_" + suffix
    user = "hh_priv_u_" + suffix
    password = "T" + secrets.token_hex(32) + "a"
    created_databases: list[str] = []
    try:
        for database in (database_a, database_b):
            response = _sql(endpoint, f"CREATE DATABASE {database} PRECISION 'ms' BUFFER 16")
            assert response.get("code") == 0, response
            created_databases.append(database)
            response = _sql(endpoint, _stable_ddl(database))
            assert response.get("code") == 0, response
        response = _sql(endpoint, f"CREATE USER {user} PASS '{password}' SYSINFO 0")
        assert response.get("code") == 0, response
        yield {
            "endpoint": endpoint,
            "database_a": database_a,
            "database_b": database_b,
            "database_created_by_user": database_created_by_user,
            "user": user,
            "password": password,
        }
    finally:
        for database in (database_created_by_user, database_b, database_a):
            _sql(endpoint, f"DROP DATABASE {database}")
        _sql(endpoint, f"DROP USER {user}")


def test_channel_writer_privilege_boundary_is_not_available_in_community(td_privilege_context):
    context = td_privilege_context
    endpoint = context["endpoint"]
    database_a = context["database_a"]
    database_b = context["database_b"]
    user = context["user"]
    password = context["password"]

    table_grant = _sql(endpoint, f"GRANT WRITE ON {database_a}.telemetry_channels TO {user}")
    database_grant = _sql(endpoint, f"GRANT WRITE ON {database_a}.* TO {user}")
    assert table_grant.get("code") == 256
    assert "Enterprise" in str(table_grant.get("desc"))
    assert database_grant.get("code") == 256
    assert "Enterprise" in str(database_grant.get("desc"))

    sample = {
        "channel_id": "temperature-privilege",
        "binding_revision": 1,
        "station_id": str(uuid.uuid4()),
        "gateway_id": str(uuid.uuid4()),
        "asset_id": "privilege-probe",
        "point_id": "privilege-point",
        "observed_at_ms": 1789600000000,
        "value": 28.2,
        "message_id": "privilege-message",
        "node_id": "privilege-node",
        "metric_code": 41301,
        "source_type": "TEST_GENERATOR",
        "quality": "SUSPECT",
        "config_epoch": 1,
        "config_revision": 1,
        "raw_frame_hex": "010304011a0000da08",
        "unit": "C",
    }
    writer = ChannelTDWriter(endpoint, auth=(user, password), database=database_a)
    writer.write_channel({"frozen": sample, "stream_key": "a" * 64, "storage_ts_ms": 1789600000000})

    same_db_read = _sql(
        endpoint, f"SELECT count(*) FROM {database_a}.telemetry_channels", user=user, password=password
    )
    cross_db_read = _sql(
        endpoint, f"SELECT count(*) FROM {database_b}.telemetry_channels", user=user, password=password
    )
    try:
        ChannelTDWriter(endpoint, auth=(user, password), database=database_b).write_channel(
            {
                "frozen": {**sample, "channel_id": "cross-db"},
                "stream_key": "b" * 64,
                "storage_ts_ms": 1789600000001,
            }
        )
        cross_db_write = {"code": 0}
    except Exception:
        cross_db_write = {"code": 1}
    show_users = _sql(endpoint, "SHOW USERS", user=user, password=password)
    show_databases = _sql(endpoint, "SHOW DATABASES", user=user, password=password)
    create_database = _sql(
        endpoint,
        f"CREATE DATABASE {context['database_created_by_user']} PRECISION 'ms' BUFFER 16",
        user=user,
        password=password,
    )
    if create_database.get("code") == 0:
        context["created_by_user"] = True
    drop_stable = _sql(endpoint, f"DROP STABLE {database_b}.telemetry_channels", user=user, password=password)

    leaks = {
        "same_database_read": same_db_read.get("code") == 0,
        "cross_database_read": cross_db_read.get("code") == 0,
        "cross_database_write": cross_db_write.get("code") == 0,
        "show_databases": show_databases.get("code") == 0,
        "create_database": create_database.get("code") == 0,
        "drop_stable": drop_stable.get("code") == 0,
    }
    assert same_db_read.get("code") == 0
    assert show_users.get("code") != 0
    if any(
        leaks[name]
        for name in ("cross_database_read", "cross_database_write", "create_database", "drop_stable")
    ):
        pytest.fail("TDENGINE_COMMUNITY_PRIVILEGE_BOUNDARY_UNAVAILABLE: " + json.dumps(leaks, sort_keys=True))
