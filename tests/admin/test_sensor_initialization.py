"""新增权限不能借首次配置提交原盒子或旧探头参数。"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_admin.sensor_initial_models import (
    SensorInitializationConfiguration,
    SensorInitializationCreate,
)


def creation():
    return dict(
        unit_id=str(uuid4()),
        gateway_id=str(uuid4()),
        point_id=str(uuid4()),
        name="34号塘溶氧探头",
        template_id="water-verified",
        template_version=1,
    )


def settings():
    return dict(
        unit_id=str(uuid4()),
        expected_task_version=1,
        expected_revision=3,
        bus_id="rs485-1",
        modbus_address=2,
        interval_seconds=30,
        enabled_channel_keys=["oxygen"],
    )


def test_create_accepts_only_explicit_target_and_published_model_reference():
    value = creation()
    parsed = SensorInitializationCreate.model_validate(value)
    assert str(parsed.unit_id) == value["unit_id"] and parsed.name == value["name"]
    assert parsed.template_id == "water-verified" and parsed.template_version == 1


@pytest.mark.parametrize(
    "field", ["owner_id", "organization_id", "asset_id", "channel_ids", "template", "payload"]
)
def test_client_cannot_choose_owner_asset_channels_or_inline_template(field):
    with pytest.raises(ValidationError):
        SensorInitializationCreate.model_validate({**creation(), field: "client-supplied"})


@pytest.mark.parametrize(
    "field", ["desired", "devices", "buses", "node_id", "template", "asset_id", "point_id"]
)
def test_initial_configuration_cannot_carry_full_or_existing_configuration(field):
    with pytest.raises(ValidationError):
        SensorInitializationConfiguration.model_validate({**settings(), field: "client-supplied"})


def test_initial_configuration_keeps_dual_cas_and_only_new_read_address_cadence_outputs():
    value = settings()
    parsed = SensorInitializationConfiguration.model_validate(value)
    assert parsed.expected_task_version == 1 and parsed.expected_revision == 3
    assert parsed.modbus_address == 2 and parsed.interval_seconds == 30
    assert parsed.enabled_channel_keys == ["oxygen"]


@pytest.mark.parametrize(
    "change",
    [
        dict(expected_revision=True),
        dict(expected_task_version=0),
        dict(modbus_address=248),
        dict(interval_seconds=0),
        dict(enabled_channel_keys=["oxygen", "oxygen"]),
        dict(enabled_channel_keys=[]),
    ],
)
def test_invalid_cas_address_cadence_and_output_selection_fail_before_repository(change):
    with pytest.raises(ValidationError):
        SensorInitializationConfiguration.model_validate({**settings(), **change})


def plan_scene():
    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration
    from huahai_iot_admin.sensor_initial_plan import build_initial_probe_plan

    body = dict(node_id="local-new-probe", buses=[dict(bus_id="rs485-1")], devices=[])
    template = dict(
        template_id="verified-water",
        version=1,
        source_ref="本地合成已核模板",
        blocks=[dict(block_id="water", function=3, start=0, count=1)],
        outputs=[
            dict(
                channel_key="oxygen",
                metric_code=41206,
                unit="mg/L",
                block_id="water",
                register_offset=0,
                data_type="u16",
                byte_order="AB",
                scale=0.1,
            )
        ],
    )
    for asset in ["a-existing", "z-existing"]:
        body["devices"].append(
            dict(
                asset_id=asset,
                point_id=str(uuid4()),
                bus_id="rs485-1",
                modbus_address=1 if asset.startswith("a") else 3,
                interval_seconds=30,
                template=template,
                channels=[dict(channel_id=asset + "-oxygen", channel_key="oxygen")],
            )
        )
    base = compile_configuration(GatewayConfiguration.model_validate(body), 3, CapabilityProfile())
    values = settings()
    values["modbus_address"] = 2
    job = dict(
        unit_id=values["unit_id"],
        can_edit=True,
        version=1,
        asset_id="m-new-probe",
        point_id=str(uuid4()),
        template=template,
        channel_ids={"oxygen": "new-only-oxygen"},
    )
    return build_initial_probe_plan, base, job, SensorInitializationConfiguration.model_validate(values)


def test_server_append_keeps_every_existing_probe_bus_and_node_when_canonical_sort_inserts_in_middle():
    import json

    from huahai_iot.sensor_configuration import CapabilityProfile

    build, previous, job, body = plan_scene()
    frozen = previous.payload
    plan = build(previous, node_id=previous.spec.node_id, job=job, settings=body, profile=CapabilityProfile())
    before, after = json.loads(frozen), json.loads(plan.configuration.payload)
    assert [row["asset_id"] for row in after["devices"]] == ["a-existing", "m-new-probe", "z-existing"]
    assert [row for row in after["devices"] if row["asset_id"] != job["asset_id"]] == before["devices"]
    assert after["buses"] == before["buses"] and after["node_id"] == before["node_id"]
    assert (
        previous.payload == frozen
        and plan.added == ("m-new-probe",)
        and not plan.changed
        and not plan.removed
    )


@pytest.mark.parametrize("alter", ["old-probe", "remove-old", "second-new", "bus", "node", "old-bool-type"])
def test_second_guard_rejects_old_configuration_tampering_even_after_valid_server_plan(alter):
    import copy
    import json

    from huahai_iot.sensor_configuration import CapabilityProfile, ConfigurationError
    from huahai_iot_admin.sensor_initial_plan import assert_only_initial_probe_changed

    build, previous, job, body = plan_scene()
    plan = build(previous, node_id=previous.spec.node_id, job=job, settings=body, profile=CapabilityProfile())
    before, candidate = json.loads(previous.payload), json.loads(plan.configuration.payload)
    if alter == "old-probe":
        candidate["devices"][0]["interval_seconds"] = 60
    elif alter == "remove-old":
        candidate["devices"].pop(0)
    elif alter == "second-new":
        extra = copy.deepcopy(candidate["devices"][1])
        extra["asset_id"] = "another-new"
        candidate["devices"].append(extra)
    elif alter == "bus":
        candidate["buses"][0]["baudrate"] = 19200
    elif alter == "node":
        candidate["node_id"] = "another-box"
    else:
        candidate["devices"][0]["enabled"] = 1
    with pytest.raises(ConfigurationError, match="SENSOR_INITIAL_APPEND_ONLY"):
        assert_only_initial_probe_changed(before, candidate, job["asset_id"])


def test_common_capacity_admission_and_revision_checks_are_preserved():
    from huahai_iot.sensor_configuration import CapabilityProfile, ConfigurationError

    build, previous, job, body = plan_scene()
    with pytest.raises(ConfigurationError, match="DEVICE_CAPACITY_EXCEEDED"):
        build(
            previous,
            node_id=previous.spec.node_id,
            job=job,
            settings=body,
            profile=CapabilityProfile(max_devices=2),
        )
    with pytest.raises(ConfigurationError, match="CONFIG_VERSION_CONFLICT"):
        build(
            previous,
            node_id=previous.spec.node_id,
            job=job,
            settings=body.model_copy(update={"expected_revision": 2}),
            profile=CapabilityProfile(),
        )
    with pytest.raises(ConfigurationError, match="MODBUS_ADDRESS_CONFLICT"):
        build(
            previous,
            node_id=previous.spec.node_id,
            job=job,
            settings=body.model_copy(update={"modbus_address": 1}),
            profile=CapabilityProfile(),
        )


def pending_scene():
    from huahai_iot.sensor_configuration import CapabilityProfile

    build, previous, job, body = plan_scene()
    saved = build(
        previous, node_id=previous.spec.node_id, job=job, settings=body, profile=CapabilityProfile()
    ).configuration
    return (
        build,
        saved,
        {**job, "version": 2, "target_revision": saved.revision},
        body.model_copy(update={"expected_task_version": 2, "expected_revision": saved.revision}),
    )


def test_pending_own_probe_can_adjust_address_and_cadence_but_existing_probes_stay_byte_identical():
    import json

    from huahai_iot.sensor_configuration import CapabilityProfile

    build, previous, job, body = pending_scene()
    changed = build(
        previous,
        node_id=previous.spec.node_id,
        job=job,
        settings=body.model_copy(update={"modbus_address": 4, "interval_seconds": 60}),
        profile=CapabilityProfile(),
    ).configuration
    before, after = json.loads(previous.payload), json.loads(changed.payload)
    assert [d for d in before["devices"] if d["asset_id"] != job["asset_id"]] == [
        d for d in after["devices"] if d["asset_id"] != job["asset_id"]
    ]
    own = next(d for d in after["devices"] if d["asset_id"] == job["asset_id"])
    assert own["modbus_address"] == 4 and own["interval_seconds"] == 60
    assert own["channels"][0]["binding_revision"] == 2


def test_pending_noop_keeps_revision_and_cadence_only_preserves_binding():
    from huahai_iot.sensor_configuration import CapabilityProfile

    build, previous, job, body = pending_scene()
    plan = build(previous, node_id=previous.spec.node_id, job=job, settings=body, profile=CapabilityProfile())
    assert plan.noop and plan.configuration.payload == previous.payload
    changed = build(
        previous,
        node_id=previous.spec.node_id,
        job=job,
        settings=body.model_copy(update={"interval_seconds": 60}),
        profile=CapabilityProfile(),
    )
    own = next(d for d in changed.configuration.spec.devices if d.asset_id == job["asset_id"])
    assert own.channels[0].binding_revision == 1


@pytest.mark.parametrize("change", ["removed", "point", "template", "channel"])
def test_administrator_removed_or_replaced_probe_identity_cannot_be_restored_by_initial_task(change):
    from huahai_iot.sensor_configuration import (
        CapabilityProfile,
        ConfigurationError,
        GatewayConfiguration,
        compile_configuration,
    )

    build, previous, job, body = pending_scene()
    spec = previous.spec.model_dump(mode="json")
    own = next(d for d in spec["devices"] if d["asset_id"] == job["asset_id"])
    if change == "removed":
        spec["devices"] = [d for d in spec["devices"] if d is not own]
    elif change == "point":
        own["point_id"] = str(uuid4())
    elif change == "template":
        own["template"]["template_id"] = "replacement-model"
    else:
        own["channels"][0]["channel_id"] = "replacement-channel"
    current = compile_configuration(GatewayConfiguration.model_validate(spec), 5, CapabilityProfile())
    with pytest.raises(ConfigurationError, match="SENSOR_INITIAL_CONTEXT_CHANGED"):
        build(
            current,
            node_id=current.spec.node_id,
            job=job,
            settings=body.model_copy(update={"expected_revision": 5}),
            profile=CapabilityProfile(),
        )


def test_later_other_probe_added_by_manager_is_preserved_when_pending_owner_reconfigures_own():
    import copy

    from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration

    build, previous, job, body = pending_scene()
    spec = previous.spec.model_dump(mode="json")
    extra = copy.deepcopy(spec["devices"][0])
    extra.update(asset_id="other-added-later", modbus_address=4)
    extra["channels"][0]["channel_id"] = "other-later-channel"
    spec["devices"].append(extra)
    current = compile_configuration(GatewayConfiguration.model_validate(spec), 5, CapabilityProfile())
    updated = build(
        current,
        node_id=current.spec.node_id,
        job=job,
        settings=body.model_copy(update={"expected_revision": 5, "interval_seconds": 60}),
        profile=CapabilityProfile(),
    )
    assert next(d for d in updated.configuration.spec.devices if d.asset_id == extra["asset_id"]) == next(
        d for d in current.spec.devices if d.asset_id == extra["asset_id"]
    )


def test_first_bus_requires_server_explicit_existing_default_not_client_uart():
    from huahai_iot.sensor_configuration import Bus, CapabilityProfile, ConfigurationError

    build, previous, job, body = plan_scene()
    zero = body.model_copy(update={"expected_revision": 0})
    with pytest.raises(ConfigurationError, match="SENSOR_INITIAL_BASE_NOT_READY"):
        build(None, node_id=previous.spec.node_id, job=job, settings=zero, profile=CapabilityProfile())
    planned = build(
        None,
        node_id=previous.spec.node_id,
        job=job,
        settings=zero,
        profile=CapabilityProfile(),
        initial_buses=(Bus(bus_id="rs485-1"),),
    )
    assert (
        planned.configuration.spec.buses == (Bus(bus_id="rs485-1"),)
        and len(planned.configuration.spec.devices) == 1
    )
