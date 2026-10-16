"""专用PG的已保存水质预警投影；不调用旧大屏评估器，不修改共享fixture状态。"""

import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from huahai_iot_admin.farm_read import FarmIotReader
from huahai_iot_farm import create_farm_app
from huahai_iot_farm.repository import FarmError

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def saved_monitor():
    owner_file = ROOT / ".local/farm-dev/owner-dsn"
    runtime_file = ROOT / ".local/farm-dev/runtime-dsn"
    if not owner_file.exists() or not runtime_file.exists():
        pytest.skip("专用本地PG未配置")
    owner_dsn, runtime_dsn = owner_file.read_text().strip(), runtime_file.read_text().strip()
    ids = {
        key: str(uuid4())
        for key in (
            "org",
            "station",
            "empty_station",
            "group",
            "a",
            "b",
            "point",
            "gateway",
            "user",
            "member",
            "scoped",
            "scoped_member",
        )
    }
    with psycopg.connect(owner_dsn) as c:
        assert c.info.dbname == "huahai_farm_local_20261015"
        if c.execute("SELECT to_regclass('iot.water_monitor_commissioning')").fetchone()[0] is None:
            pytest.skip("原024水质源尚未安装")
        admin = c.execute("SELECT user_id FROM iam.admin_users ORDER BY user_id LIMIT 1").fetchone()[0]
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'独立水质只读测试公司')",
            (ids["org"],),
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids["org"],))
        for station in ("station", "empty_station"):
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,'本地保存状态测试（非现场）','AQUACULTURE')",
                (ids[station], ids["org"], "WM-" + uuid4().hex[:12]),
            )
            c.execute(
                "UPDATE iot.stations SET status='ACTIVE',source_type='DEVICE',data_truth='FIELD_UNVERIFIED' "
                "WHERE station_id=%s",
                (ids[station],),
            )
        for user, member, mode in (("user", "member", "ALL_COMPANY"), ("scoped", "scoped_member", "SCOPED")):
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'本地水质读取测试')",
                (ids[user],),
            )
            c.execute(
                "INSERT INTO farm.company_memberships(membership_id,organization_id,user_id,role_code,scope_mode) "
                "VALUES(%s,%s,%s,'MANAGER',%s)",
                (ids[member], ids["org"], ids[user], mode),
            )
        c.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'测试组')",
            (ids["group"], ids["org"], ids["station"]),
        )
        for unit in ("a", "b"):
            c.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
                "VALUES(%s,%s,%s,%s,'POND',%s)",
                (ids[unit], ids["org"], ids["station"], ids["group"], "测试塘" + unit),
            )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",
            (ids["org"], ids["scoped_member"], ids["a"], ids["user"]),
        )
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,'测试点',%s)",
            (ids["point"], ids["station"], admin),
        )
        c.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id) VALUES(%s,%s,%s,%s)",
            (ids["gateway"], ids["station"], "WM-" + uuid4().hex, "wm-" + uuid4().hex),
        )
        node = c.execute(
            "SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (ids["gateway"],)
        ).fetchone()[0]
        canonical = {
            "devices": [
                {"point_id": ids["point"], "channels": [{"channel_id": "wm-channel", "binding_revision": 7}]}
            ]
        }
        c.execute(
            "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,station_id,canonical_payload,payload_hash,created_by) "
            "VALUES(%s,1,%s,%s,%s,%s,%s)",
            (ids["gateway"], node, ids["station"], json.dumps(canonical), "a" * 64, admin),
        )
        c.execute(
            "INSERT INTO farm.unit_point_bindings(organization_id,station_id,unit_id,point_id,valid_from,valid_until) "
            "VALUES(%s,%s,%s,%s,'2026-10-10T00:00:00Z','2026-10-15T00:00:00Z'),"
            "(%s,%s,%s,%s,'2026-10-15T00:00:00Z',NULL)",
            (
                ids["org"],
                ids["station"],
                ids["a"],
                ids["point"],
                ids["org"],
                ids["station"],
                ids["b"],
                ids["point"],
            ),
        )
        binding = {
            "gateway_id": ids["gateway"],
            "channel_id": "wm-channel",
            "config_revision": 1,
            "binding_revision": 7,
            "point_id": str(uuid4()),
        }  # 配置声明不作为真实点位证据。
        config = {
            "configured_at": "2026-10-10T00:00:00Z",
            "rules": [{"binding": binding}],
            "note": "SECRET_CONFIG",
        }

        def event(key, when, channel="wm-channel"):
            return {
                "id": key,
                "gateway_id": ids["gateway"],
                "channel_id": channel,
                "kind": "stale",
                "label": "溶解氧",
                "detail": "最后保存的离线预警",
                "status": "OPEN",
                "first_seen_at": when,
                "context": "SECRET_CONFIG",
                "point_id": str(uuid4()),
            }

        state = {
            "channels": {"normal": {"value": "SECRET_TELEMETRY"}},
            "events": [
                event("a-before-move", "2026-10-14T00:00:00Z"),
                event("b-after-move", "2026-10-16T00:00:00Z"),
                event("old-config", "2026-10-01T00:00:00Z"),
                event("unknown-point", "2026-10-16T00:00:00Z", "unknown"),
            ],
        }
        c.execute(
            "INSERT INTO iot.water_monitor_commissioning(station_id,version,state_version,config,state) VALUES(%s,4,9,%s,%s)",
            (ids["station"], Jsonb(config), Jsonb(state)),
        )

    def connect():
        c = psycopg.connect(runtime_dsn)
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.user == "huahai_farm_runtime"
        return c

    return ids, owner_dsn, connect, FarmIotReader(connect)


def read(fixture, *, unit=None, user="user", params=None, iam_stations=None):
    ids, _, _, reader = fixture
    selected = (
        {"unit_id": ids[unit], "station_id": ids["station"], "organization_id": ids["org"]} if unit else None
    )
    return reader(
        {"user_id": ids[user], "iam_stations": iam_stations},
        ids["org"],
        selected,
        "water_monitor" if unit else "station_water_monitor",
        params or {"station_id": ids["station"]},
    )


def test_saved_projection_has_no_normal_telemetry_or_config_and_does_not_write(saved_monitor):
    ids, owner_dsn, _, _ = saved_monitor
    with psycopg.connect(owner_dsn) as c:
        before = c.execute(
            "SELECT version,state_version,updated_at,state FROM iot.water_monitor_commissioning WHERE station_id=%s",
            (ids["station"],),
        ).fetchone()
    result = read(saved_monitor)
    assert result["state"] == "AVAILABLE" and result["config_version"] == 4 and result["state_version"] == 9
    assert len(result["items"]) == 4 and not result["history_complete"] and not result["has_more"]
    assert result["source_type"] == "DEVICE" and result["data_truth"] == "FIELD_UNVERIFIED"
    assert result["evaluation_mode"] == "ON_REFRESH" and result["saved_at"]
    assert "SECRET" not in json.dumps(result)
    assert (
        read(saved_monitor, params={"station_id": ids["empty_station"]})["reason_code"]
        == "MONITOR_NOT_CONFIGURED"
    )
    with psycopg.connect(owner_dsn) as c:
        after = c.execute(
            "SELECT version,state_version,updated_at,state FROM iot.water_monitor_commissioning WHERE station_id=%s",
            (ids["station"],),
        ).fetchone()
    assert before == after


def test_unit_projection_uses_frozen_point_and_event_time_not_untrusted_point(saved_monitor):
    a, b = read(saved_monitor, unit="a"), read(saved_monitor, unit="b")
    assert [x["event_id"] for x in a["items"]] == ["a-before-move"]
    assert [x["event_id"] for x in b["items"]] == ["b-after-move"]
    assert a["items"][0]["evidence"]["point_id"] == saved_monitor[0]["point"]
    assert a["items"][0]["evidence"]["association_basis"] == "FROZEN_CHANNEL_POINT"


def test_scope_and_current_permission_are_rechecked_and_runtime_has_no_source_select(saved_monitor):
    ids, owner_dsn, connect, _ = saved_monitor
    assert read(saved_monitor, unit="a", user="scoped")["items"]
    for arguments in ({"unit": "b", "user": "scoped"}, {"user": "scoped"}, {"unit": "a", "iam_stations": []}):
        with pytest.raises(FarmError):
            read(saved_monitor, **arguments)
    with connect() as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT state FROM iot.water_monitor_commissioning")
    with connect() as c, pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"):
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (ids["user"], str(uuid4())),
        )
        c.execute("SELECT farm.water_monitor_saved(%s,%s)", (ids["a"], ids["station"]))
    with psycopg.connect(owner_dsn) as c:
        c.execute(
            "UPDATE farm.member_scopes SET valid_until=now() WHERE membership_id=%s", (ids["scoped_member"],)
        )
    try:
        with pytest.raises(FarmError):
            read(saved_monitor, unit="a", user="scoped")
    finally:
        with psycopg.connect(owner_dsn) as c:
            c.execute(
                "UPDATE farm.member_scopes SET valid_until=NULL WHERE membership_id=%s",
                (ids["scoped_member"],),
            )


def test_action_deny_and_business_user_disable_apply_to_saved_state(saved_monitor):
    ids, owner_dsn, _, _ = saved_monitor
    with psycopg.connect(owner_dsn) as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) "
            "VALUES(%s,%s,'iot.alerts.read',false,%s)",
            (ids["org"], ids["member"], ids["user"]),
        )
    try:
        with pytest.raises(FarmError) as denied:
            read(saved_monitor, unit="a")
        assert denied.value.status == 403
    finally:
        with psycopg.connect(owner_dsn) as c:
            c.execute("DELETE FROM farm.member_permission_overrides WHERE membership_id=%s", (ids["member"],))
    with psycopg.connect(owner_dsn) as c:
        c.execute("UPDATE farm.business_users SET status='DISABLED' WHERE user_id=%s", (ids["user"],))
    try:
        with pytest.raises(FarmError):
            read(saved_monitor, unit="a")
    finally:
        with psycopg.connect(owner_dsn) as c:
            c.execute("UPDATE farm.business_users SET status='ACTIVE' WHERE user_id=%s", (ids["user"],))


def test_http_read_routes_use_saved_projection_and_path_station_wins(saved_monitor, tmp_path):
    ids, _, connect, reader = saved_monitor
    app = create_farm_app(
        connect,
        private_storage_root=tmp_path,
        local_test_mode=True,
        local_profiles={"farmer": ids["user"]},
        iot_reader=reader,
    )
    prefix = "/api/iot/farm/v1"
    with TestClient(app) as client:
        identity = client.post(prefix + "/auth/local-session", json={"profile": "farmer"}).json()["data"]
        client.headers["Authorization"] = "Bearer " + identity["access_token"]
        session = client.post(prefix + "/auth/company-context", json={"organization_id": ids["org"]}).json()[
            "data"
        ]
        client.headers["Authorization"] = "Bearer " + session["access_token"]
        base = prefix + "/organizations/" + ids["org"]
        response = client.get(base + "/units/" + ids["a"] + "/water-monitor")
        assert response.status_code == 200, response.text
        assert [x["event_id"] for x in response.json()["data"]["items"]] == ["a-before-move"]
        response = client.get(
            base + "/stations/" + ids["station"] + "/water-monitor",
            params={"station_id": ids["empty_station"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["station_id"] == ids["station"]
        assert len(response.json()["data"]["items"]) == 4
        assert client.post(base + "/stations/" + ids["station"] + "/water-monitor").status_code == 405
