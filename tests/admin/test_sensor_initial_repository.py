"""窄仓储真实编译器+假事务：不授权原gateway.update或暴露旧归档。"""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_sensor_initialization import plan_scene

from huahai_iot.sensor_configuration import ConfigurationError
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.pond_request_context import parse_pond_request
from huahai_iot_admin.runtime_metric_catalog import catalog_surface
from huahai_iot_admin.sensor_initial_repository import SensorInitializationRepository


@pytest.mark.parametrize("active", [False, True])
def test_options_only_reserve_enabled_addresses_and_never_return_duplicate_retired_address(active):
    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration

    repo, _, bundle, _ = repository_scene()
    body = json.loads(bundle["snapshot"]["payload"])
    old = body["devices"][0]
    old["enabled"] = active
    retired = deepcopy(old)
    retired.update(asset_id="retired-probe", enabled=False)
    for channel in retired["channels"]:
        channel["channel_id"] = "retired-" + channel["channel_id"]
    body["devices"].append(retired)
    revision = body.pop("revision")
    body.pop("schema")
    compiled = compile_configuration(GatewayConfiguration.model_validate(body), revision, CapabilityProfile())
    bundle["snapshot"].update(payload=compiled.payload.decode(), payload_hash=compiled.sha256)
    unit, gateway, organization, station = map(str, (uuid4(), uuid4(), uuid4(), uuid4()))
    bundle["options"] = dict(
        mode="SENSOR_INITIALIZATION",
        organization_id=organization,
        station_id=station,
        unit_id=unit,
        gateway_id=gateway,
        control_eligible=False,
        can_create=True,
        readiness=dict(state="READY", reason_code=None),
        configuration=dict(revision=revision, reported_revision=revision, sync_status="APPLIED"),
        buses=[
            dict(
                bus_id="rs485-1",
                baudrate=9600,
                data_bits=8,
                parity="N",
                stop_bits=1,
                read_only=True,
                occupied_addresses=[old["modbus_address"], old["modbus_address"]],
            )
        ],
        points=[],
        models=[],
    )
    result = repo.options(unit, gateway)
    expected = sorted({device["modbus_address"] for device in body["devices"] if device["enabled"]})
    assert result["buses"][0]["occupied_addresses"] == expected
    assert result["buses"][0]["occupied_addresses"].count(old["modbus_address"]) == int(active)
    assert "payload" not in result and "devices" not in result
    assert bundle["options"]["buses"][0]["occupied_addresses"] == [old["modbus_address"]] * 2


def repository_scene():
    _, previous, job, body = plan_scene()
    bundle = dict(
        node_id=previous.spec.node_id,
        source_type="TEST_GENERATOR",
        job=job,
        snapshot=dict(
            binding_current=True,
            desired_revision=previous.revision,
            payload=previous.payload.decode(),
            payload_hash=previous.sha256,
            bus_ids=["rs485-1"],
        ),
        initial_bus_allowed=False,
    )

    class Transport:
        def __init__(self):
            self.calls = []
            self.cached = None
            self.result = {"job": {"phase": "CONFIGURED"}, "submission": {}, "replayed": False}

        def _protected_rpc(self, action, statement, params, **kwargs):
            self.calls.append((action, statement, params, kwargs))
            if "sensor_initial_bundle(" in statement:
                return deepcopy(bundle)
            if "sensor_initial_replay(" in statement:
                return self.cached
            if "sensor_initial_save(" in statement:
                return self.result
            return True

    transport = Transport()
    return SensorInitializationRepository(transport), transport, bundle, body


def test_pending_compile_only_uses_sensor_create_and_original_cas_payload_bytes():
    repo, transport, bundle, body = repository_scene()
    result = repo.save(str(uuid4()), body, "one-immutable-command", str(uuid4()))
    assert result["replayed"] is False
    assert all(call[0] == "sensor.create" for call in transport.calls)
    assert [call[1].split("(")[0] for call in transport.calls] == [
        "SELECT admin_rpc.sensor_initial_replay",
        "SELECT admin_rpc.sensor_initial_bundle",
        "SELECT admin_rpc.sensor_initial_save",
    ]
    _, _, values, kwargs = transport.calls[-1]
    assert kwargs == {"write": True}
    assert values[1].obj == body.model_dump(mode="json") and '"revision":4' in values[2]
    assert values[4] != "one-immutable-command" and len(values[4]) == len(values[5]) == 64
    assert bundle["snapshot"]["desired_revision"] == 3


def test_bus_list_comes_from_server_for_first_and_existing_configuration():
    repo, transport, bundle, body = repository_scene()
    # 已有配置的路数和盒子对不上（换了型号）：不编译、不保存
    bundle["snapshot"]["bus_ids"] = ["rs485-1", "rs485-2"]
    with pytest.raises(ConfigurationError, match="CONFIG_BUS_LIST_INVALID"):
        repo.save(str(uuid4()), body, "mismatch", str(uuid4()))
    assert not any("sensor_initial_save(" in call[1] for call in transport.calls)
    # 还没有配置：按服务器给的两路建，探头放第二路
    bundle["snapshot"].update(desired_revision=0, payload=None, payload_hash=None)
    bundle["initial_bus_allowed"] = True
    first = body.model_copy(update={"expected_revision": 0, "bus_id": "rs485-2"})
    repo.save(str(uuid4()), first, "first", str(uuid4()))
    saved = json.loads(transport.calls[-1][2][2])
    assert [bus["bus_id"] for bus in saved["buses"]] == ["rs485-1", "rs485-2"]
    assert [device["bus_id"] for device in saved["devices"]] == ["rs485-2"]


def test_replay_returns_fresh_completed_job_without_reading_compiling_old_payload_or_changing_key():
    repo, transport, _, body = repository_scene()
    transport.cached = {
        "job": {"phase": "COMPLETE", "can_edit": False, "version": 9},
        "submission": {"configuration_revision": 4},
        "replayed": True,
    }
    first = repo.save(str(uuid4()), body, "same-key", str(uuid4()))
    assert first is transport.cached and first["job"]["can_edit"] is False
    assert len(transport.calls) == 1 and "sensor_initial_replay(" in transport.calls[0][1]
    assert transport.calls[0][3] == {"write": False}


def test_completion_during_cas_commits_then_reports_closed_without_followup_write():
    repo, transport, _, body = repository_scene()
    transport.result = {"closed": True}
    with pytest.raises(ConfigurationError, match="SENSOR_INITIAL_CLOSED"):
        repo.save(str(uuid4()), body, "once-key", str(uuid4()))
    assert len([c for c in transport.calls if c[3]["write"]]) == 1


@pytest.mark.parametrize(
    "patch",
    [
        None,
        {},
        dict(node_id="other", technical_station_id="b", organization_id="o", max_devices=1, max_channels=1),
    ],
)
def test_device_profile_never_inferred_from_test_or_client_defaults(patch):
    repo, _, bundle, _ = repository_scene()
    bundle.update(
        source_type="DEVICE", baseline=patch, node_id="one", technical_station_id="a", organization_id="o"
    )
    with pytest.raises(ConfigurationError, match="DEVICE_PROFILE_NOT_VERIFIED"):
        repo._profile(bundle)


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/sensor-initialization-options"),
        ("GET", "/sensor-initializations"),
        ("POST", "/sensor-initializations"),
        ("GET", "/sensor-initializations/task"),
        ("POST", "/sensor-initializations/task/preview"),
        ("POST", "/sensor-initializations/task/save"),
    ],
)
def test_new_routes_use_explicit_create_not_read_update_gateway_or_protocol_rights(method, path):
    full = "/api/iot/admin/v1" + path
    assert route_permission(full, method).code == "sensor:create"
    assert catalog_surface(full) == "admin"
    unit = str(uuid4())
    request = SimpleNamespace(
        url=SimpleNamespace(path=full),
        method=method,
        path_params={},
        query_params={"unit_id": unit},
        _json={"unit_id": unit},
    )
    pond = parse_pond_request(request, str(uuid4()))
    assert pond.unit_id == unit and pond.resource_kind == "UNIT" and pond.resource_id == unit
    assert pond.created_operation_kind is None


def test_probe_trial_read_and_address_change_need_create_permission_and_reads_stay_gateway_read():
    base = "/api/iot/admin/v1/gateways/{gateway_id}/"
    for kind in ("diagnostic-reads", "address-changes"):
        for path in (base + kind, base + kind + "/{request_id}/reconcile"):
            assert route_permission(path, "POST").code == "sensor:create"
        for path in (base + kind, base + kind + "/{request_id}"):
            assert route_permission(path, "GET").code == "gateway:read"
    assert route_permission(base + "configuration", "PUT").code == "gateway:update"
