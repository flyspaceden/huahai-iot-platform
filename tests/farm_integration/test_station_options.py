"""Module-read grants expose only scoped station names, never station details."""

from uuid import uuid4

import psycopg
import pytest
from test_function_http_postgres import PRIVATE, P
from test_function_http_postgres import http_environment as http_environment

from huahai_iot_admin.permission_context import FunctionContext, current_function_context
from huahai_iot_admin.security import hash_admin_password, token_hash
from huahai_iot_farm.local_fixture import LOCAL_IDS as I


def set_permissions(platform, uid, company, *, allowed=True, surface="BACKEND_AND_SCREEN", station=False):
    route = P + f"/organizations/{company}/users/{uid}/function-permissions"
    current = platform.get(route)
    assert current.status_code == 200, current.text
    result = platform.put(
        route,
        json={
            "client_command_id": str(uuid4()),
            "expected_version": current.json()["data"]["version"],
            "surface_mode": surface,
            "reason": "独立本地模块基地选项权限测试",
            "grants": [
                {"permission_code": "alert:read", "allowed": allowed},
                {"permission_code": "station:read", "allowed": station},
                {"permission_code": "organization:read", "allowed": False},
                {"permission_code": "telemetry:read", "allowed": True},
            ],
        },
    )
    assert result.status_code == 200, result.text


@pytest.fixture(scope="module")
def options_environment(http_environment):
    clients, uid = http_environment
    ids = [str(uuid4()) for _ in range(5)]
    password = uuid4().hex
    with psycopg.connect((PRIVATE / "owner-dsn").read_text()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015"
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (uid, I["other_organization_id"]),
        )
        for index, station in enumerate(ids):
            company = I["other_organization_id"] if index == 3 else I["organization_id"]
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,%s,'AQUACULTURE')",
                (station, company, "OPTIONS-" + uuid4().hex, f"独立模块名称{index}"),
            )
            if index != 4:
                c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
            if index != 2:
                c.execute(
                    "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (uid, station)
                )
        c.execute("UPDATE iam.admin_users SET station_scope_restricted=true WHERE user_id=%s", (uid,))
        login = c.execute(
            "UPDATE iam.admin_users SET password_hash=%s WHERE user_id=%s RETURNING login_name",
            (hash_admin_password(password), uid),
        ).fetchone()[0]
    set_permissions(clients["platform"], uid, I["organization_id"])
    set_permissions(clients["platform"], uid, I["other_organization_id"], allowed=False)
    # 资源scope变更按原安全规则撤销旧会话；只给本fixture新用户重新认证。
    response = clients["viewer"].post(P + "/auth/login", json={"login_name": login, "password": password})
    assert response.status_code == 200, response.text
    clients["viewer"].headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
    return clients, uid, ids


def test_alert_read_options_are_complete_paged_scoped_and_do_not_grant_details(options_environment):
    clients, _, ids = options_environment
    viewer = clients["viewer"]
    cursor, rows = None, []
    for _ in range(3):
        params = {"for_permission": "alert:read", "limit": 1}
        if cursor:
            params["cursor"] = cursor
        response = viewer.get(P + "/resource-options/stations", params=params)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["limit"] == 1
        rows.extend(data["items"])
        if not data["has_more"]:
            assert data["next_cursor"] is None
            break
        cursor = data["next_cursor"]
        assert cursor and len(data["items"]) == 1
    else:
        pytest.fail("bounded station option pagination did not terminate")
    assert {row["station_id"] for row in rows} == set(ids[:2])
    assert len(rows) == 2
    expected = {
        "station_id",
        "organization_id",
        "name",
        "station_type",
        "source_type",
        "data_truth",
        "status",
    }
    assert all(set(row) == expected for row in rows)
    assert all(row["organization_id"] == I["organization_id"] and row["status"] == "ACTIVE" for row in rows)
    # 同公司未授基地、跨公司显式deny和未启用基地均不出现在名称目录。
    assert not set(ids[2:]) & {row["station_id"] for row in rows}
    assert viewer.get(P + "/stations").status_code == 403
    assert viewer.get(P + "/stations/" + ids[0]).status_code == 403


def test_station_options_accept_only_fixed_read_permissions_and_bounded_cursor(options_environment):
    clients, _, _ = options_environment
    viewer = clients["viewer"]
    for params in (
        {"for_permission": "station:update"},
        {"for_permission": "alert.read"},
        {"for_permission": "alert:read", "limit": 201},
        {"for_permission": "alert:read", "cursor": "not-a-uuid"},
    ):
        assert viewer.get(P + "/resource-options/stations", params=params).status_code == 422
    assert (
        viewer.get(P + "/resource-options/stations", params={"for_permission": "station:read"}).status_code
        == 403
    )
    for permission in (
        "gateway:read",
        "sensor:read",
        "batch:read",
        "inspection:read",
        "advice:read",
        "feeding:read",
        "telemetry:read",
    ):
        response = viewer.get(P + "/resource-options/stations", params={"for_permission": permission})
        assert response.status_code == 200, (permission, response.text)
        assert all(
            set(row)
            == {
                "station_id",
                "organization_id",
                "name",
                "station_type",
                "source_type",
                "data_truth",
                "status",
            }
            for row in response.json()["data"]["items"]
        )


def test_actual_module_reads_use_narrow_scope_context_without_parent_detail_grants(options_environment):
    clients, uid, ids = options_environment
    viewer, platform = clients["viewer"], clients["platform"]
    response = viewer.get(P + "/aquaculture", params={"station_id": ids[0]})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["station_id"] == ids[0]
    assert viewer.get(P + "/aquaculture", params={"station_id": ids[3]}).status_code in (403, 404)
    assert viewer.get(P + "/aquaculture", params={"station_id": ids[2]}).status_code in (403, 404)
    response = viewer.get(P + "/ingest/messages", params={"station_id": ids[0]})
    assert response.status_code == 200, response.text
    assert (
        viewer.get(
            P + "/ingest/messages",
            params={"station_id": ids[0], "organization_id": I["other_organization_id"]},
        ).status_code
        == 422
    )
    assert viewer.get(P + "/stations/" + ids[0]).status_code == 403
    assert viewer.get(P + "/organizations/" + I["organization_id"]).status_code == 403
    # station:read本身仍走原完整基地RPC；其内部公司scope仅取当前模块的窄身份信息。
    set_permissions(platform, uid, I["organization_id"], station=True)
    response = viewer.get(P + "/disease-demo", params={"station_id": ids[0]})
    assert response.status_code == 200, response.text
    assert viewer.get(P + "/disease-demo", params={"station_id": ids[4]}).status_code == 404
    assert viewer.get(P + "/organizations/" + I["organization_id"]).status_code == 403
    set_permissions(platform, uid, I["organization_id"])


def test_internal_scope_context_preserves_inactive_status_for_authorized_history(options_environment):
    clients, uid, ids = options_environment
    viewer = clients["viewer"]
    repository = viewer.app.state.admin_repository
    binding = repository._current_token_hash.set(token_hash(viewer.cookies.get("huahai_admin_session")))
    context = current_function_context.set(FunctionContext(uid, "alert:read", "BACKEND", None))
    try:
        # 使用真实登录会话/运行角色/模块cap；历史scope摘要不替具体caller决定可用状态。
        station = repository.get_station(ids[4])
        assert station is not None and station.station_id == ids[4]
        assert station.status.value == "INACTIVE"
        assert repository.get_station(ids[2]) is None
        assert repository.get_organization(I["organization_id"]).organization_id == I["organization_id"]
    finally:
        current_function_context.reset(context)
        repository._current_token_hash.reset(binding)


def test_station_options_recheck_permission_denies_and_screen_surface(options_environment):
    clients, uid, _ = options_environment
    platform, viewer = clients["platform"], clients["viewer"]
    set_permissions(platform, uid, I["organization_id"], allowed=False)
    assert (
        viewer.get(P + "/resource-options/stations", params={"for_permission": "alert:read"}).status_code
        == 403
    )
    set_permissions(platform, uid, I["organization_id"], surface="SCREEN_ONLY")
    set_permissions(platform, uid, I["other_organization_id"], allowed=False, surface="SCREEN_ONLY")
    response = viewer.get(P + "/resource-options/stations", params={"for_permission": "alert:read"})
    assert response.status_code == 403
    assert response.json()["error"]["reason_code"] == "SCREEN_ONLY"
    assert viewer.get(P + "/stations").status_code == 403
