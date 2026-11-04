"""设备普通档案 HTTP 入口使用真实受限数据库会话，仅限显式本地演练库。"""

# ruff: noqa: F811 -- pytest 通过显式导入注册共享夹具。

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_collection_postgres import strict_configuration_scene  # noqa: F401
from test_pond_maps_postgres import isolated_scene, maps_scene  # noqa: F401

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.phase2 import API_PREFIX, install_phase2_routes
from huahai_iot_admin.pond_request_context import current_pond_request, parse_pond_request
from huahai_iot_farm import collection_models as models
from huahai_iot_farm import collection_service as collection


def test_pond_gateway_serial_patch_uses_current_pond_and_keeps_technical_identity(
    strict_configuration_scene,
    monkeypatch,
):
    scene = strict_configuration_scene
    ids = scene.s.ids
    gateway = scene.gateways[0]
    target, alternate = str(uuid4()), str(uuid4())
    target_code = "SERIAL-UUID-" + uuid4().hex
    move = scene.command(
        models.DeploymentMove, [("GATEWAY", gateway)], target_unit_id=ids["ub"], occurred_at=datetime.now(UTC)
    )
    scene.run(lambda tx: collection.deploy(tx, gateway, move))
    with scene.s.owner() as connection:
        before = connection.execute(
            "SELECT gateway_code,station_id,node_id,firmware_version,version "
            "FROM iot.gateways WHERE gateway_id=%s",
            (gateway,),
        ).fetchone()
        connection.execute(
            "UPDATE iam.user_station_scopes SET valid_until=clock_timestamp() "
            "WHERE user_id=%s AND station_id=%s AND valid_until IS NULL",
            (scene.admin_id, ids["a"]),
        )
        connection.execute(
            "UPDATE farm.company_memberships SET scope_mode='SCOPED' WHERE organization_id=%s AND user_id=%s",
            (ids["org"], scene.actor),
        )
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "SELECT organization_id,membership_id,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["ub"], ids["user"], ids["org"], scene.actor),
        )
        # 同技术站的另一盒业务编号恰为目标UUID。先插入另一个盒，暴露旧 OR 匹配。
        connection.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
            "VALUES(%s,%s,%s,%s,'PENDING'),(%s,%s,%s,%s,'PENDING')",
            (
                alternate,
                ids["b"],
                target,
                "alternate-" + alternate,
                target,
                ids["b"],
                target_code,
                "target-" + target,
            ),
        )
        connection.execute(
            "INSERT INTO farm.gateway_pond_targets"
            "(organization_id,station_id,unit_id,gateway_id,recorded_by) "
            "VALUES(%s,%s,%s,%s,%s)",
            (ids["org"], ids["b"], ids["ub"], target, scene.admin_id),
        )
    assert scene.session_status()["state"] == "ACTIVE"
    assert scene.metadata.get_station(ids["a"]) is None

    original_connect = scene.metadata._connect

    def sequential_connection():
        connection = original_connect()
        connection.execute("SET enable_indexscan = off")
        connection.execute("SET enable_indexonlyscan = off")
        connection.execute("SET enable_bitmapscan = off")
        connection.commit()
        return connection

    app = FastAPI()

    async def principal(request: Request):
        # 正常请求解析器与真实受限IAM会话。使用合成主体替代浏览器登录／CSRF。
        pond = parse_pond_request(request, scene.admin_id)
        request.state.pond_request_context = pond
        marker = current_pond_request.set(pond)
        try:
            yield SimpleNamespace(user=SimpleNamespace(user_id=scene.admin_id))
        finally:
            current_pond_request.reset(marker)

    @app.exception_handler(MetadataRepositoryError)
    async def error_response(_request, error):
        return JSONResponse(
            {"code": error.reason_code, "message": error.message},
            status_code=error.status_code,
        )

    def reject_legacy_scope(*_args):
        raise AssertionError("当前塘序列号修改不能走技术基地鉴权")

    install_phase2_routes(
        app,
        repo=scene.metadata,
        clock=lambda: datetime.now(UTC),
        authenticated_dependency=Depends(principal),
        write_dependency=Depends(principal),
        success=lambda _request, data, status_code: JSONResponse({"data": data}, status_code=status_code),
        api_error=MetadataRepositoryError,
        record_event=lambda *args, **kwargs: None,
        can_access_organization=reject_legacy_scope,
        can_access_station=reject_legacy_scope,
        require_pond_context=True,
    )
    code, technical_station, node, firmware, version = before
    path = f"{API_PREFIX}/gateways/{code}"
    serial = "SYNTHETIC-" + uuid4().hex
    body = {"serial_no": serial, "version": version}
    with TestClient(app) as client:
        assert client.patch(path, json=body).status_code == 422
        assert client.patch(path, params={"unit_id": ids["ua"]}, json=body).status_code == 404
        assert (
            client.patch(
                path,
                params={"unit_id": ids["ub"]},
                json={
                    "firmware_version": "forbidden",
                    "version": version,
                },
            ).json()["code"]
            == "POND_GATEWAY_SERIAL_ONLY"
        )
        changed = client.patch(path, params={"unit_id": ids["ub"]}, json=body)
        assert changed.status_code == 200, changed.text
        assert changed.headers["ETag"] == f'"{version + 1}"'
        assert changed.json()["data"]["serial_no"] == serial
        conflict = client.patch(path, params={"unit_id": ids["ub"]}, json=body)
        assert conflict.status_code == 409 and conflict.json()["code"] == "VERSION_CONFLICT"
        legacy = client.patch(
            f"{API_PREFIX}/sensors/legacy-probe",
            params={"unit_id": ids["ub"]},
            json={
                "modbus_address": 5,
                "version": 1,
            },
        )
        assert legacy.status_code == 409 and legacy.json()["code"] == "POND_SENSOR_CONFIGURATION_REQUIRED"
        collision_serial = "UUID-COLLISION-" + uuid4().hex
        collision_path = f"{API_PREFIX}/gateways/{target_code}"
        monkeypatch.setattr(scene.metadata, "_connect", sequential_connection)
        exact = client.patch(
            collision_path,
            params={"unit_id": ids["ub"]},
            json={
                "serial_no": collision_serial,
                "version": 1,
            },
        )
        assert exact.status_code == 200, exact.text
        assert exact.json()["data"]["gateway_id"] == target

    with scene.s.owner() as connection:
        updated = connection.execute(
            "SELECT station_id,node_id,firmware_version,version,serial_no "
            "FROM iot.gateways WHERE gateway_id=%s",
            (gateway,),
        ).fetchone()
        assert updated == (technical_station, node, firmware, version + 1, serial)
        audits = connection.execute(
            "SELECT context->>'organization_id',context->>'station_id' FROM iot.audit_logs "
            "WHERE actor_id=%s AND object_id=%s AND action LIKE 'gateway.update|%%'",
            (scene.admin_id, gateway),
        ).fetchall()
        assert audits == [(ids["org"], ids["b"])]
        assert connection.execute(
            "SELECT serial_no,version FROM iot.gateways WHERE gateway_id=%s",
            (target,),
        ).fetchone() == (collision_serial, 2)
        assert connection.execute(
            "SELECT serial_no,version FROM iot.gateways WHERE gateway_id=%s",
            (alternate,),
        ).fetchone() == (None, 1)
        assert connection.execute(
            "SELECT count(*) FROM iot.audit_logs WHERE object_id=%s AND action LIKE 'gateway.update|%%'",
            (alternate,),
        ).fetchone() == (0,)
        for signature in (
            "admin_rpc.update_gateway(text,bigint,jsonb,jsonb)",
            "admin_rpc.update_sensor(text,bigint,jsonb,jsonb)",
        ):
            assert not connection.execute(
                "SELECT has_function_privilege('huahai_admin_login',%s,'EXECUTE')", (signature,)
            ).fetchone()[0]
