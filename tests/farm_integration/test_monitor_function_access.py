"""真实管理/大屏只读使用面与旧联调缓存的精确权限边界。"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_function_http_postgres import PRIVATE, P
from test_function_http_postgres import http_environment as http_environment

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.permission_context import FunctionContext, current_function_context
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import hash_admin_password, token_hash
from huahai_iot_farm.local_fixture import LOCAL_IDS as I


def owner():
    c = psycopg.connect((PRIVATE / "owner-dsn").read_text())
    assert c.info.dbname == "huahai_farm_local_20261015"
    return c


def grant(platform, uid, grants, mode="BACKEND_AND_SCREEN"):
    path = P + f"/organizations/{I['organization_id']}/users/{uid}/function-permissions"
    current = platform.get(path)
    assert current.status_code == 200, current.text
    result = platform.put(
        path,
        json={
            "client_command_id": str(uuid4()),
            "expected_version": current.json()["data"]["version"],
            "reason": "独立本地联调使用面测试",
            "surface_mode": mode,
            "grants": grants,
        },
    )
    assert result.status_code == 200, result.text


@pytest.fixture(scope="module")
def monitor_environment(http_environment):
    clients, viewer_id = http_environment
    material = json.loads((PRIVATE / "local-admin.json").read_text())
    actor = material["profiles"]["owner"]["user_id"]
    station, gateway, channel, point, screen_id, group, unit = [str(uuid4()) for _ in range(7)]
    login, password = "monitor-screen-" + uuid4().hex, uuid4().hex
    with owner() as c:
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,source_type) "
            "VALUES(%s,%s,%s,'独立本地水质测试（非现场）','AQUACULTURE','DEVICE')",
            (station, I["organization_id"], "WM-" + uuid4().hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'独立水质只读GUI组')",
            (group, I["organization_id"], station),
        )
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','独立水质只读GUI塘')",
            (unit, I["organization_id"], station, group),
        )
        node = "monitor-" + uuid4().hex
        c.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no) VALUES(%s,%s,%s,%s,%s)",
            (gateway, station, "MON-" + uuid4().hex, node, "SER-" + uuid4().hex),
        )
        c.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until,created_by) "
            "VALUES(%s,1,%s,'test-only',now()-interval '1 hour',now()+interval '1 day',%s)",
            (gateway, "1" * 64, actor),
        )
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,'本地测试测点',%s)",
            (point, station, actor),
        )
        payload = json.dumps(
            {
                "devices": [
                    {
                        "asset_id": str(uuid4()),
                        "point_id": point,
                        "bus_id": "rs485-1",
                        "modbus_address": 7,
                        "enabled": True,
                        "template": {
                            "template_id": "monitor-fixture",
                            "version": 1,
                            "outputs": [{"channel_key": "value", "metric_code": 41206, "unit": "mg/L"}],
                        },
                        "channels": [
                            {
                                "channel_id": channel,
                                "channel_key": "value",
                                "binding_revision": 1,
                                "enabled": True,
                            }
                        ],
                    }
                ]
            }
        )
        digest = hashlib.sha256(payload.encode()).hexdigest()
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) "
            "VALUES(%s,1,%s,%s,%s,%s,%s)",
            (gateway, node, station, payload, digest, actor),
        )
        c.execute(
            "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,reported_hash,sync_status) "
            "VALUES(%s,1,1,%s,'APPLIED')",
            (gateway, digest),
        )
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) "
            "VALUES(%s,%s,'独立大屏读取测试',%s,'ACTIVE')",
            (screen_id, login, hash_admin_password(password)),
        )
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code='VIEWER'",
            (screen_id,),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (screen_id, I["organization_id"]),
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (screen_id, station)
        )
    grant(
        clients["platform"],
        viewer_id,
        [
            {"permission_code": "station:update", "allowed": True},
            {"permission_code": "alert:read", "allowed": False},
        ],
    )
    grant(
        clients["platform"],
        screen_id,
        [
            {"permission_code": "screen:read", "allowed": True},
            {"permission_code": "surface.screen.access", "allowed": True},
        ],
        "SCREEN_ONLY",
    )
    screen = TestClient(
        clients["viewer"].app, base_url="http://127.0.0.1:4192", headers={"Origin": "http://127.0.0.1:4192"}
    )
    response = screen.post(P + "/auth/login", json={"login_name": login, "password": password})
    assert response.status_code == 200, response.text
    screen.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
    yield {
        "clients": clients,
        "viewer_id": viewer_id,
        "screen": screen,
        "screen_id": screen_id,
        "station": station,
        "unit": unit,
        "channel": channel,
        "actor": actor,
    }
    screen.close()


def enroll(fixture):
    with owner() as c:
        c.execute(
            "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at,confirmed_at) "
            "SELECT %s,secret_ciphertext,key_version,enrolled_at,confirmed_at FROM iam.admin_mfa_credentials "
            "WHERE user_id=%s AND revoked_at IS NULL ON CONFLICT DO NOTHING",
            (fixture["viewer_id"], fixture["actor"]),
        )
        c.execute(
            "UPDATE iam.admin_users SET mfa_status='ENROLLED' WHERE user_id=%s", (fixture["viewer_id"],)
        )


def reset(client, station):
    return client.post(
        P + f"/disease-demo/{station}/aquaculture/reset",
        json={"scenario_id": "water_baseline", "seed": 42},
        headers={"If-Match": '"0"', "Idempotency-Key": str(uuid4())},
    )


def session_client(fixture, *, assurance=False):
    viewer = fixture["clients"]["viewer"]
    now, cookie, csrf = datetime.now(UTC), uuid4().hex * 2, uuid4().hex * 2
    with owner() as c:
        version = c.execute(
            "SELECT version FROM iam.admin_users WHERE user_id=%s", (fixture["viewer_id"],)
        ).fetchone()[0]
    viewer.app.state.admin_repository.create_session(
        AdminSession(
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=fixture["viewer_id"],
            user_version=version,
            token_hash=token_hash(cookie),
            csrf_hash=token_hash(csrf),
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(minutes=15),
            absolute_expires_at=now + timedelta(hours=1),
            auth_time=now,
            mfa_assurance=assurance,
        )
    )
    client = TestClient(
        viewer.app,
        base_url="http://127.0.0.1:4192",
        headers={"Origin": "http://127.0.0.1:4192", "X-CSRF-Token": csrf},
    )
    client.cookies.set("huahai_admin_session", cookie)
    return client


def test_viewer_explicit_grant_keeps_manager_mfa_and_company_boundaries(monitor_environment):
    env = monitor_environment
    viewer = env["clients"]["viewer"]
    assert reset(viewer, env["station"]).status_code == 403  # 未登记真实MFA不能借精确grant进入旧管理入口。
    enroll(env)
    with session_client(env) as weak:
        assert reset(weak, env["station"]).status_code == 403
    # MFA登记会撤销旧会话；成功路径使用登记后的独立强认证测试会话。
    with session_client(env, assurance=True) as confirmed:
        response = reset(confirmed, env["station"])
        assert response.status_code == 200, response.text
        assert response.json()["data"]["snapshot"]["source_type"] == "TEST_GENERATOR"
        assert confirmed.get(P + "/me").json()["data"]["roles"] == ["VIEWER"]
        assert reset(confirmed, I["other_station_id"]).status_code in {403, 404}
        assert confirmed.get(P + "/water-monitor", params={"station_id": env["station"]}).status_code == 200
        assert confirmed.get(P + "/aquaculture", params={"station_id": env["station"]}).status_code == 403


def test_screen_alias_advances_only_fixed_cache_and_keeps_disease_read_only(monitor_environment):
    env, screen = monitor_environment, monitor_environment["screen"]
    station = env["station"]
    path = P + "/screen-overview/water-monitor"
    response = screen.get(path, params={"station_id": station})
    assert response.status_code == 200, response.text
    initial = response.json()["data"]
    assert initial["version"] == 1 and initial["state_version"] >= 1
    assert initial["source_type"] == "DEVICE" and initial["evaluation_mode"] == "ON_REFRESH"
    with owner() as c:
        # 仅改变本用例规则启用时间，证明真实ON_REFRESH会保存新派生事件。
        c.execute(
            "UPDATE iot.water_monitor_commissioning SET config=jsonb_set(config,'{configured_at}',to_jsonb(now()-interval '10 minutes')) "
            "WHERE station_id=%s",
            (station,),
        )
    response = screen.get(path, params={"station_id": station})
    assert response.status_code == 200, response.text
    current = response.json()["data"]
    assert current["state_version"] > initial["state_version"] and current["events"]
    repo = screen.app.state.admin_repository
    context = current_function_context.set(FunctionContext(env["screen_id"], "screen:read", "SCREEN", None))
    token = repo._current_token_hash.set(token_hash(screen.cookies.get("huahai_admin_session")))
    try:
        assert (
            repo._protected_rpc(
                "station.read",
                "SELECT admin_rpc.water_monitor_state(%s::uuid,%s,%s,%s)",
                (station, current["version"], initial["state_version"], Jsonb(current["state"])),
                organization_id=I["organization_id"],
                station_id=station,
                write=True,
                monitor_refresh=True,
            )
            is False
        )
    finally:
        repo._current_token_hash.reset(token)
        current_function_context.reset(context)
    assert screen.get(P + "/water-monitor", params={"station_id": station}).status_code == 403
    assert screen.post(P + f"/water-monitor/{station}/configure", json={}).status_code == 403
    assert screen.get(path, params={"station_id": I["other_station_id"]}).status_code in {403, 404}
    with owner() as c:
        before = c.execute(
            "SELECT version,updated_at,snapshot FROM iot.disease_demo_runs WHERE station_id=%s", (station,)
        ).fetchall()
    response = screen.get(P + "/screen-overview/disease-demo", params={"station_id": station})
    assert response.status_code == 200, response.text
    with owner() as c:
        assert (
            c.execute(
                "SELECT version,updated_at,snapshot FROM iot.disease_demo_runs WHERE station_id=%s",
                (station,),
            ).fetchall()
            == before
        )


def test_screen_refresh_flag_accepts_only_exact_internal_sql_and_bound_target():
    executed = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=()):
            executed.append(sql)
            return SimpleNamespace(fetchone=lambda: (True,))

    repository = PostgresAdminRepository(connect_factory=Connection)
    repository._current_token_hash.set("f" * 64)
    station, org = str(uuid4()), str(uuid4())
    context = current_function_context.set(FunctionContext(str(uuid4()), "screen:read", "SCREEN", None))
    base = {"organization_id": org, "station_id": station, "write": True, "monitor_refresh": True}
    sql = "SELECT admin_rpc.water_monitor_initialize(%s::uuid)"
    try:
        assert repository._protected_rpc("station.read", sql, (station,), **base) is True
        assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in executed
        for action, statement, parameters, changes in [
            ("station.read", sql + ";SELECT 1", (station,), {}),
            ("station.read", "SELECT admin_rpc.water_monitor_configure(%s)", (station,), {}),
            ("station.update", sql, (station,), {}),
            ("station.read", sql, (str(uuid4()),), {}),
            ("station.read", sql, (station,), {"organization_id": None}),
            ("station.read", sql, (station,), {"monitor_refresh": False}),
        ]:
            before = len(executed)
            with pytest.raises(MetadataRepositoryError, match="大屏请求"):
                repository._protected_rpc(action, statement, parameters, **{**base, **changes})
            assert len(executed) == before
    finally:
        current_function_context.reset(context)
