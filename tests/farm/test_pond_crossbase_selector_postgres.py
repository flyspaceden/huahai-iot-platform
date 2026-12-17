"""整盒跨基地后，新B塘只读人员的窄目录；正常登录，不扩技术配置权限。"""

# ruff: noqa: F401,F811 -- 显式隔离fixture，禁止日常库fallback。
import os
import secrets
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene

from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration
from huahai_iot_admin import AdminSettings, create_admin_app, hash_admin_password
from huahai_iot_admin.function_permissions import FunctionPermissionService, PostgresFunctionPermissionStore
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256


@pytest.mark.parametrize("configuration_manager", [False, True])
def test_b_pond_member_sees_moved_box_and_point_without_original_base_rights(
    collection_scene, configuration_manager
):
    guarded_connections()
    path = os.environ.get("HUAI_FARM_REHEARSAL_ADMIN_DSN_FILE")
    if not path:
        pytest.skip("需要显式本地审计库admin连接文件")
    info = Path(path).lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
    admin_dsn = Path(path).read_text().strip()
    target = conninfo_to_dict(admin_dsn)
    assert target.get("host") == "127.0.0.1" and target.get("port") == "55461"
    assert target.get("dbname", "").startswith("huahai_farm_audit_pond_context_")
    assert target.get("user") == "huahai_admin_login" and not target.get("service")
    scene = collection_scene
    now = datetime.now(UTC)
    gateway = scene.gateways[0]
    point = scene.payloads[gateway]["config"]["devices"][0]["point_id"]
    scene.sql(
        "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
        "SELECT %s,%s,'跨基地原测点',created_by FROM iot.sensor_configuration_versions WHERE gateway_i"
        "d=%s AND revision=1",
        (point, scene.s.ids["a"], gateway),
    )
    scene.deploy(gateway, scene.s.ids["ua"], now - timedelta(days=3))
    scene.register(now - timedelta(days=3))
    scene.allow_cross_base()
    scene.deploy(gateway, scene.s.ids["ub"], now - timedelta(days=1))
    assert (
        str(scene.sql("SELECT station_id FROM iot.gateways WHERE gateway_id=%s", (gateway,))[0]["station_id"])
        == scene.s.ids["a"]
    )
    actor, business, login = map(str, (uuid4(), uuid4(), uuid4()))
    password = secrets.token_urlsafe(32)
    with scene.s.owner() as c:
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
            "VALUES(%s,%s,'本地B塘只读账号',%s,'ACTIVE','NOT_ENROLLED')",
            (actor, login, hash_admin_password(password)),
        )
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE "
            "role_code='VIEWER'",
            (actor,),
        )
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (actor, scene.s.ids["org"]),
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (actor, scene.s.ids["b"])
        )
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,%s,%s)",
            (business, "本地B塘只读账号", actor),
        )
        member = c.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",
            (scene.s.ids["org"], business),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VA"
            "LUES(%s,%s,%s,%s)",
            (scene.s.ids["org"], member, scene.s.ids["ub"], scene.s.ids["user"]),
        )
        grants = [
            {"permission_code": code, "allowed": allowed}
            for code, allowed in [
                ("gateway:read", configuration_manager),
                ("gateway:update", configuration_manager),
                ("station:read", False),
                ("sensor:read", True),
            ]
        ]
        c.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by)"
            " VALUES(%s,%s,%s,%s)",
            (actor, scene.s.ids["org"], Jsonb(grants), actor),
        )

    if configuration_manager:
        # 原collection场景只存归属解析最小归档。新合成v2使用完整可编辑模板，
        # 不重写其v1、技术基地、安装历史或任何真实设备/现场ACK。
        source = scene.payloads[gateway]["config"]["devices"][0]
        template_id = "pond-config-" + str(uuid4())
        desired = GatewayConfiguration.model_validate(
            dict(
                node_id=scene.payloads[gateway]["config"]["node_id"],
                buses=[dict(bus_id="rs485-1")],
                devices=[
                    dict(
                        asset_id=source["asset_id"],
                        point_id=point,
                        bus_id="rs485-1",
                        modbus_address=1,
                        interval_seconds=10,
                        template=dict(
                            template_id=template_id,
                            version=1,
                            source_ref="本地合成配置回归",
                            blocks=[dict(block_id="water", function=3, start=0, count=2)],
                            outputs=[
                                dict(
                                    channel_key=key,
                                    metric_code=code,
                                    unit=unit,
                                    block_id="water",
                                    register_offset=n,
                                    data_type="u16",
                                    byte_order="AB",
                                    scale=0.1,
                                )
                                for n, (key, code, unit) in enumerate(
                                    [("do", 41206, "mg/L"), ("temp", 41201, "℃")]
                                )
                            ],
                        ),
                        channels=[
                            dict(channel_id=c["channel_id"], channel_key=c["channel_key"], binding_revision=2)
                            for c in source["channels"]
                        ],
                    )
                ],
            )
        )
        compiled = compile_configuration(desired, 2, CapabilityProfile())
        with scene.s.owner() as c:
            author = c.execute(
                "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
                (gateway,),
            ).fetchone()[0]
            draft = c.execute(
                "INSERT INTO iot.sensor_template_drafts(organization_id,template_id,manufacturer"
                ",model_name,protocol_type,source_ref,created_by) VALUES(%s,%s,'本地合成','本地合成','MO"
                "DBUS_RTU','本地合成配置回归',%s) RETURNING draft_id",
                (scene.s.ids["org"], template_id, author),
            ).fetchone()[0]
            template = desired.devices[0].template
            c.execute(
                "INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,ma"
                "nufacturer,model_name,protocol_type,canonical_template,template_hash,evidence_s"
                "napshot,sample_frames_snapshot,source_draft_id,published_by) VALUES(%s,%s,1,'本地"
                "合成','本地合成','MODBUS_RTU',%s,%s,'[]','[]',%s,%s)",
                (
                    scene.s.ids["org"],
                    template_id,
                    Jsonb(canonical_template(template)),
                    template_sha256(template),
                    draft,
                    author,
                ),
            )
            c.execute(
                "INSERT INTO iot.sensor_configuration_versions(gateway_id,revision,node_id,stati"
                "on_id,canonical_payload,payload_hash,created_by) VALUES(%s,2,%s,%s,%s,%s,%s)",
                (
                    gateway,
                    desired.node_id,
                    scene.s.ids["a"],
                    compiled.payload.decode(),
                    compiled.sha256,
                    author,
                ),
            )
            c.execute(
                "UPDATE iot.sensor_configuration_state SET desired_revision=2,reported_revision="
                "2,reported_hash=%s WHERE gateway_id=%s",
                (compiled.sha256, gateway),
            )

    repository = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(admin_dsn))
    functions = FunctionPermissionService(repository, PostgresFunctionPermissionStore(repository))
    origin = "https://pond-selector.test"
    app = create_admin_app(
        repository=repository,
        farm_service=scene.s.service,
        function_permission_service=functions,
        settings=AdminSettings(
            allowed_origins=frozenset({origin}), sensor_config_enabled=True, require_login_mfa=False
        ),
    )
    with TestClient(app, base_url=origin) as client:
        response = client.post(
            "/api/iot/admin/v1/auth/login",
            json={"login_name": login, "password": password},
            headers={"Origin": origin},
        )
        assert response.status_code == 200
        csrf = response.json()["data"]["csrf_token"]
        if configuration_manager:
            config_response = client.get(
                "/api/iot/admin/v1/gateways/" + gateway + "/configuration",
                params={"unit_id": scene.s.ids["ub"]},
            )
            assert config_response.status_code == 200, config_response.text
            snapshot = config_response.json()["data"]
            assert snapshot["desired_revision"] == 2 and snapshot["binding_current"] is True
            assert snapshot["unit_id"] == scene.s.ids["ub"] and snapshot["control_eligible"] is False
            full_catalog = client.get(
                "/api/iot/admin/v1/ponds/" + scene.s.ids["ub"] + "/gateways",
                params={"operation": "gateways"},
            )
            assert full_catalog.status_code == 200, full_catalog.text
            assert [row["gateway_id"] for row in full_catalog.json()["data"]["items"]] == [gateway]
            old_archive = scene.sql(
                "SELECT canonical_payload FROM iot.sensor_configuration_versions WHERE gateway_i"
                "d=%s AND revision=1",
                (gateway,),
            )[0]["canonical_payload"]
            body = dict(
                unit_id=scene.s.ids["ub"], expected_revision=2, desired=desired.model_dump(mode="json")
            )
            body["desired"]["devices"][0]["interval_seconds"] = 20
            route = "/api/iot/admin/v1/gateways/" + gateway + "/configuration"
            headers = {"Origin": origin, "X-CSRF-Token": csrf, "Idempotency-Key": str(uuid4())}
            preview = client.post(route + "/preview", json=body, headers=headers)
            assert preview.status_code == 200, preview.text
            assert preview.json()["data"]["device_applied"] is False
            saved = client.post(route, json=body, headers=headers)
            assert saved.status_code == 200, saved.text
            result = saved.json()["data"]
            assert result["revision"] == 3 and result["sync_status"] == "WAITING_DEVICE"
            assert result["reported_revision"] == 2 and result["device_applied"] is False
            replayed = client.post(route, json=body, headers=headers)
            assert replayed.status_code == 200 and replayed.json()["data"]["replayed"] is True
            stale = client.post(route, json=body, headers={**headers, "Idempotency-Key": str(uuid4())})
            assert stale.status_code == 409
            wrong_pond = client.get(route, params={"unit_id": scene.s.ids["ua"]})
            assert wrong_pond.status_code in {403, 404}
            other_box = client.get(
                "/api/iot/admin/v1/gateways/" + scene.gateways[1] + "/configuration",
                params={"unit_id": scene.s.ids["ub"]},
            )
            assert other_box.status_code in {403, 404}
            # API有效模板门禁和原scope均保留；配置不赋予技术A基地权限。
            assert client.get("/api/iot/admin/v1/stations/" + scene.s.ids["a"]).status_code in {403, 404}
            unchanged = scene.sql(
                "SELECT station_id,canonical_payload FROM iot.sensor_configuration_versions WHER"
                "E gateway_id=%s AND revision=1",
                (gateway,),
            )[0]
            assert (
                str(unchanged["station_id"]) == scene.s.ids["a"]
                and unchanged["canonical_payload"] == old_archive
            )
            assert (
                str(
                    scene.sql("SELECT station_id FROM iot.gateways WHERE gateway_id=%s", (gateway,))[0][
                        "station_id"
                    ]
                )
                == scene.s.ids["a"]
            )
            assert (
                scene.sql(
                    "SELECT control_paused FROM farm.collection_resources WHERE kind='GATEWAY' AND id=%s",
                    (gateway,),
                )[0]["control_paused"]
                is True
            )
            assert (
                scene.sql(
                    "SELECT count(*) n FROM iam.user_station_scopes WHERE user_id=%s AND station_id=%s",
                    (actor, scene.s.ids["a"]),
                )[0]["n"]
                == 0
            )
            assert (
                scene.sql(
                    "SELECT count(*) n FROM iot.sensor_configuration_versions WHERE gateway_id=%s", (gateway,)
                )[0]["n"]
                == 3
            )
        response = client.get(
            "/api/iot/admin/v1/ponds", params={"station_id": scene.s.ids["b"], "operation": "sensors"}
        )
        assert response.status_code == 200 and any(
            row["unit_id"] == scene.s.ids["ub"] for row in response.json()["data"]["items"]
        )
        response = client.get(
            "/api/iot/admin/v1/measurement-points",
            params={"station_id": scene.s.ids["b"], "unit_id": scene.s.ids["ub"]},
        )
        assert response.status_code == 200 and any(
            row["point_id"] == point for row in response.json()["data"]
        )
        response = client.get(
            "/api/iot/admin/v1/ponds/" + scene.s.ids["ub"] + "/gateways", params={"operation": "sensors"}
        )
        assert response.status_code == 200
        rows = response.json()["data"]["items"]
        assert [row["gateway_id"] for row in rows] == [gateway]
        assert (
            not {"node_id", "serial_no", "firmware_version", "install_position", "payload", "credentials"}
            & rows[0].keys()
        )
        if not configuration_manager:
            assert (
                client.get(
                    "/api/iot/admin/v1/gateways/" + gateway + "/configuration",
                    params={"unit_id": scene.s.ids["ub"]},
                ).status_code
                == 403
            )
        assert client.get(
            "/api/iot/admin/v1/ponds", params={"station_id": scene.s.ids["a"], "operation": "sensors"}
        ).status_code in {403, 404}
