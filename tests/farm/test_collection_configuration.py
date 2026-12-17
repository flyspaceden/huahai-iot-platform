"""真实配置模型/计划构造；授权、SQL保存与测点创建由显式边界替身，不冒设备验收。"""

from copy import deepcopy
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot.sensor_configuration import (
    Bus,
    Channel,
    GatewayConfiguration,
    Output,
    PhysicalSensor,
    ReadBlock,
    Template,
)
from huahai_iot_farm import collection_configuration as configuration
from huahai_iot_farm.repository import FarmError


def configuration_values():
    template = Template(
        template_id="tested-soil",
        version=1,
        source_ref="manual:synthetic",
        blocks=(ReadBlock(block_id="read", function=3, start=0, count=2),),
        outputs=(
            Output(
                channel_key="moisture",
                metric_code=41302,
                unit="%VWC",
                block_id="read",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
            ),
            Output(
                channel_key="temperature",
                metric_code=41301,
                unit="℃",
                block_id="read",
                register_offset=1,
                data_type="u16",
                byte_order="AB",
            ),
        ),
    )
    sensor = PhysicalSensor(
        asset_id="source-probe",
        point_id=str(uuid4()),
        bus_id="rs485",
        modbus_address=1,
        template=template,
        channels=(
            Channel(channel_id="source-moisture", channel_key="moisture"),
            Channel(channel_id="source-temperature", channel_key="temperature"),
        ),
    )
    source = GatewayConfiguration(
        node_id="source-box", buses=(Bus(bus_id="rs485"),), devices=(sensor,)
    ).model_dump(mode="json")
    target = GatewayConfiguration(node_id="target-box", buses=(Bus(bus_id="rs485"),), devices=()).model_dump(
        mode="json"
    )
    planned = {
        **deepcopy(sensor.model_dump(mode="json")),
        "asset_id": "target-probe",
        "point_id": str(uuid4()),
        "modbus_address": 7,
        "channels": [
            {
                "channel_id": "target-" + c.channel_key,
                "channel_key": c.channel_key,
                "binding_revision": 1,
                "enabled": True,
            }
            for c in sensor.channels
        ],
    }
    payload = {
        "source_installation": {"technical_asset_id": sensor.asset_id},
        "configuration_plan": {"target_device": planned},
    }
    return source, target, payload


@pytest.fixture
def configured():
    return configuration_values()


def test_source_remove_and_target_add_keep_other_configuration_and_original_plan(configured):
    source, target, payload = configured
    before = deepcopy(configured)
    extra = deepcopy(source["devices"][0])
    extra.update(asset_id="other-probe", modbus_address=2)
    extra["channels"] = [{**c, "channel_id": "other-" + c["channel_key"]} for c in extra["channels"]]
    source["devices"].append(extra)
    removed = configuration.desired_for_side(
        source, payload, "SOURCE", original_source=before[0]["devices"][0], original_config=before[0]
    )
    added = configuration.desired_for_side(target, payload, "TARGET")
    assert [d.asset_id for d in removed.devices] == ["other-probe"]
    assert added.node_id == "target-box" and len(added.devices[0].channels) == 2
    assert {c.channel_id for c in added.devices[0].channels} == {"target-moisture", "target-temperature"}
    assert added.devices[0].modbus_address == 7 and target == before[1] and payload == before[2]
    assert len(source["devices"]) == 2  # builder没有修改传入当前配置。


def test_source_sampling_cadence_change_is_not_a_decoder_change(configured):
    source, _, payload = configured
    original = deepcopy(source)
    source["devices"][0]["interval_seconds"] = 60
    assert (
        configuration.desired_for_side(
            source, payload, "SOURCE", original_source=original["devices"][0], original_config=original
        ).devices
        == ()
    )


@pytest.mark.parametrize("field", ["point", "address", "binding", "decode", "bus", "extra_output"])
def test_source_semantic_changes_do_not_silently_remove_unconfirmed_equipment(configured, field):
    source, _, payload = configured
    original = deepcopy(source)
    device = source["devices"][0]
    if field == "point":
        device["point_id"] = str(uuid4())
    elif field == "address":
        device["modbus_address"] = 9
    elif field == "binding":
        device["channels"][0]["binding_revision"] = 2
    elif field == "decode":
        device["template"]["outputs"][0]["scale"] = 2.0
    elif field == "bus":
        source["buses"][0]["baudrate"] = 19200
    else:
        device["channels"].append({**device["channels"][0], "channel_id": "unconfirmed-output"})
    with pytest.raises(FarmError) as error:
        configuration.desired_for_side(
            source, payload, "SOURCE", original_source=original["devices"][0], original_config=original
        )
    assert error.value.code == "COLLECTION_PLAN_SOURCE_CHANGED"


def test_target_address_conflict_is_not_merged_and_exact_existing_plan_is_noop(configured):
    _, target, payload = configured
    exact = {**target, "devices": [deepcopy(payload["configuration_plan"]["target_device"])]}
    assert len(configuration.desired_for_side(exact, payload, "TARGET").devices) == 1
    other = deepcopy(exact)
    other["devices"][0]["asset_id"] = "somebody-else"
    with pytest.raises(FarmError) as error:
        configuration.desired_for_side(other, payload, "TARGET")
    assert error.value.code == "COLLECTION_ADDRESS_CONFLICT"


@pytest.mark.parametrize(
    "field,value",
    [
        ("desired", {}),
        ("expected_config_revision", True),
        ("expected_config_revision", 10**30),
        ("side", "BOTH"),
        ("reason", " "),
        ("reason", "unsafe\x00reason"),
    ],
)
def test_import_contract_does_not_accept_arbitrary_config_or_ambiguous_side(field, value):
    body = {
        "client_command_id": str(uuid4()),
        "reason": "核对后单侧导入",
        "side": "TARGET",
        "expected_change_id": str(uuid4()),
        "expected_config_revision": 1,
        "plan_hash": "a" * 64,
    }
    with pytest.raises(ValidationError):
        configuration.ConfigurationImport(**{**body, field: value})


def test_missing_adapter_fails_closed_without_configuration_or_point_write():
    with pytest.raises(FarmError) as error:
        configuration._active(object(), uuid4(), None)
    assert error.value.code == "COLLECTION_CONFIGURATION_UNAVAILABLE" and error.value.status == 503


def test_original_device_profile_gate_still_rejects_missing_device_baseline(configured):
    from types import SimpleNamespace

    from huahai_iot.sensor_configuration import CapabilityProfile, ConfigurationError
    from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository

    calls = []
    gateway = SimpleNamespace(gateway_id=str(uuid4()), station_id=str(uuid4()), node_id="source-box")
    station = SimpleNamespace(
        station_id=gateway.station_id, organization_id=str(uuid4()), source_type="DEVICE"
    )

    class MetadataBoundary:
        def get_gateway(self, identifier):
            assert identifier == gateway.gateway_id
            return gateway

        def get_station(self, identifier):
            assert identifier == station.station_id
            return station

        def _protected_rpc(self, action, statement, params, **kwargs):
            calls.append((action, statement, kwargs.get("write", False)))
            if "sensor_configuration_get" in statement:
                return {"node_id": gateway.node_id, "desired_revision": 0, "binding_current": True}
            assert "sensor_app_gateway_baseline_get" in statement
            return None

    repository = SensorConfigurationRepository(
        MetadataBoundary(), CapabilityProfile(), require_device_profile=True, require_metric_admission=True
    )
    with pytest.raises(ConfigurationError) as error:
        repository.preview(gateway.gateway_id, GatewayConfiguration.model_validate(configured[0]), 0)
    assert error.value.reason_code == "DEVICE_PROFILE_NOT_VERIFIED"
    assert calls and all(not write for _, _, write in calls)


def test_bus_list_mismatch_is_422_with_the_agreed_text_from_backend_and_database():
    from huahai_iot.sensor_configuration import ConfigurationError
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError
    from huahai_iot_farm.collection_configuration import _call

    code = "CONFIG_BUS_LIST_INVALID"
    for error in (ConfigurationError(code), MetadataRepositoryError(422, code, "database")):

        def refuse(error=error):
            raise error

        with pytest.raises(FarmError) as caught:
            _call(refuse)
        assert (caught.value.status, caught.value.code, caught.value.message) == (
            422,
            code,
            "这台盒子的 485 路数和配置对不上，请刷新后重试。",
        )


def test_channel_lineage_uses_output_key_when_canonical_channel_order_differs():
    from huahai_iot_farm.collection_service import _channel_links

    previous = [
        {"channel_key": "moisture", "channel_instance_id": "source-water"},
        {"channel_key": "temperature", "channel_instance_id": "source-temp"},
    ]
    device = {"channels": [{"channel_key": "temperature"}, {"channel_key": "moisture"}]}
    assert _channel_links(previous, device, ["new-temp", "new-water"]) == [
        {"source_instance_id": "source-temp", "target_instance_id": "new-temp"},
        {"source_instance_id": "source-water", "target_instance_id": "new-water"},
    ]


def test_historical_receipt_read_does_not_execute_or_require_old_plan_active(monkeypatch):
    from types import SimpleNamespace

    gateway, target, change = str(uuid4()), str(uuid4()), str(uuid4())
    row = {"change_id": change, "payload": {"source_gateway_id": gateway, "target_gateway_id": target}}
    calls = []
    monkeypatch.setattr(
        configuration, "_authorized_change", lambda *a, **kw: calls.append(("fresh", kw)) or row
    )
    monkeypatch.setattr(configuration, "_plan_current", lambda *a: False)
    adapter = SimpleNamespace(authorize_target=lambda value: calls.append(("target", value)))
    result = {"change_id": change, "gateway_id": target, "side": "TARGET", "revision": 2}
    configuration.authorize_import_receipt(
        object(), result, "collection:configuration_import:" + change + ":TARGET", adapter
    )
    assert calls == [("fresh", {"latest": False}), ("target", target)]
    assert result["historical"] is True and result["current_plan_active"] is False
    assert result["revision"] == 2


def test_options_bound_is_explicit_instead_of_silent_authorized_truncation():
    from huahai_iot_farm.collection_service import _bounded_options

    _bounded_options([None] * 1000)
    with pytest.raises(FarmError) as error:
        _bounded_options([None] * 1001)
    assert error.value.code == "COLLECTION_OPTIONS_LIMIT"


def test_transfer_freezes_normal_canonical_target_without_reordering_parameter_lineage(
    monkeypatch, configured
):
    """真实producer/CI构造；权限、事务边界为替身，不冒PG或设备验证。"""
    from types import SimpleNamespace
    from uuid import UUID

    from huahai_iot.sensor_configuration import canonical_spec
    from huahai_iot_farm import collection_models as models
    from huahai_iot_farm import collection_service as service

    source, target, plan = configured
    device = deepcopy(plan["configuration_plan"]["target_device"])
    sensor, gateway_a, gateway_b = [str(uuid4()) for _ in range(3)]
    previous = [
        {"channel_key": channel["channel_key"], "channel_instance_id": str(uuid4())}
        for channel in device["channels"]
    ]
    old_device = deepcopy(device)
    proof = {"gateway_id": gateway_b, "config_revision": 1, "config_hash": "a" * 64, "config": target}
    monkeypatch.setattr(
        service,
        "_transfer_payload",
        lambda *_: (
            {"gateway_id": gateway_a, "technical_asset_id": source["devices"][0]["asset_id"]},
            proof,
            device,
            previous,
        ),
    )
    for name in ["authorize", "sensor_scope", "gateway_scope", "lock_and_compare"]:
        monkeypatch.setattr(service.repo, name, lambda *a, **k: None)
    monkeypatch.setattr(service, "_reject_retired", lambda *a: None)  # 目标盒子是否已拆回 / 报废要查库，这里替身
    monkeypatch.setattr(service, "_command", lambda tx, route, body, callback: callback())
    written = []

    def write(tx, body, kind, payload, resources):
        written.append(kind)
        return {**payload, "change_id": str(uuid4())}

    monkeypatch.setattr(service, "_write", write)
    # 新channel UUID恰好与原参数顺序相反，必经normal canonical排序而非依赖随机运气。
    generated = iter([UUID(int=1), UUID(int=(1 << 128) - 1), UUID(int=2), UUID(int=3)])
    monkeypatch.setattr(service, "uuid4", lambda: next(generated))
    inserted = []
    # 两台盒子各在哪个基地：换盒前的“同基地”核对真的按这两行判断
    stations = {gateway_a: str(uuid4())}

    def rows(query, params):
        if "farm.gateway_deployment_periods" in query:
            return [{
                "gateway_id": params[1], "station_id": stations[str(params[1])], "unit_id": str(uuid4()),
                "valid_from": "2026-10-01T00:00:00Z", "valid_until": None,
            }]
        # 换完以后的收尾：这两台盒子上没有登记过的通道和别的探头，也没有预警要关
        assert any(name in query for name in (
            "farm.sensor_channel_instances", "farm.physical_sensor_assets", "UPDATE farm.alerts",
        )), query
        return []

    tx = SimpleNamespace(
        org=uuid4(), actor=uuid4(), insert=lambda table, row: inserted.append(row) or row,
        all=rows, execute=lambda query, params: None,
    )
    body = models.SensorTransfer(
        client_command_id=uuid4(),
        reason="核对全部输出的规范顺序",
        expected=[{"kind": "SENSOR", "id": sensor, "version": 1}],
        occurred_at="2026-10-19T00:00:00Z",
        target_gateway_id=gateway_b,
        target_bus_id=device["bus_id"],
        target_modbus_address=device["modbus_address"],
        source_config_revision=1,
        target_config_revision=1,
    )
    stations[gateway_b] = str(uuid4())
    with pytest.raises(FarmError) as error:
        service.transfer(tx, sensor, body)
    assert error.value.code == "COLLECTION_OTHER_BASE" and not inserted and not written
    stations[gateway_b] = stations[gateway_a]
    payload = service.transfer(tx, sensor, body)
    frozen = payload["configuration_plan"]["target_device"]
    desired = configuration.desired_for_side(target, payload, "TARGET")
    assert frozen == canonical_spec(desired)["devices"][0]
    assert [row["channel_key"] for row in device["channels"]] == [
        row["channel_key"] for row in old_device["channels"]
    ]
    assert len(inserted) == len(payload["channel_links"]) == 2
    sources = {str(row["channel_instance_id"]): row["channel_key"] for row in previous}
    targets = {str(row["channel_instance_id"]): row["channel_key"] for row in inserted}
    assert all(
        sources[link["source_instance_id"]] == targets[link["target_instance_id"]]
        for link in payload["channel_links"]
    )


def test_published_template_change_requires_explicit_fresh_channel_binding_not_config_cas_bypass(configured):
    from huahai_iot.sensor_configuration import (
        CapabilityProfile,
        ConfigurationError,
        compile_configuration,
        plan_configuration,
    )

    source, _, _ = configured
    profile = CapabilityProfile()
    previous = compile_configuration(GatewayConfiguration.model_validate(source), 2, profile)
    changed = deepcopy(source)
    changed["devices"][0]["template"]["version"] = 2
    changed["devices"][0]["template"]["outputs"][0]["scale"] = 2.0
    with pytest.raises(ConfigurationError) as error:
        plan_configuration(previous, GatewayConfiguration.model_validate(changed), 2, profile)
    assert error.value.reason_code == "BINDING_REVISION_REQUIRED"
    # 同一配置CAS/同一channel身份保留；新模板版本改变两个绑定的技术语义。
    for channel in changed["devices"][0]["channels"]:
        channel["binding_revision"] += 1
    valid = plan_configuration(previous, GatewayConfiguration.model_validate(changed), 2, profile)
    assert valid.configuration.revision == 3
    assert {channel.binding_revision for channel in valid.configuration.spec.devices[0].channels} == {2}
    assert {channel.binding_revision for channel in previous.spec.devices[0].channels} == {1}


def test_platform_model_conflict_on_gateway_swap_says_so():
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError
    from huahai_iot_farm.collection_configuration import TEMPLATE_CONFLICT_MESSAGE, _call

    def refuse():
        raise MetadataRepositoryError(409, "TEMPLATE_PLATFORM_CONFLICT", "database")

    with pytest.raises(FarmError) as caught:
        _call(refuse)
    assert (caught.value.status, caught.value.code, caught.value.message) == (
        409, "TEMPLATE_PLATFORM_CONFLICT", TEMPLATE_CONFLICT_MESSAGE,
    )
