"""公开输入边界；真实模型不接受凭据、独立探头塘、隐式时区或模糊CAS。"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import collection_models as m


def base(**extra):
    return {
        "client_command_id": str(uuid4()),
        "reason": "现场核对",
        "expected": [{"kind": "GATEWAY", "id": str(uuid4()), "version": 0}],
        **extra,
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"occurred_at": "2026-01-01T00:00:00"},
        {"expected": []},
        {"expected": [{"kind": "GATEWAY", "id": str(uuid4()), "version": 10**30}]},
        {"expected": [{"kind": "GATEWAY", "id": str(uuid4()), "version": True}]},
        {"reason": " "},
        {"organization_id": str(uuid4())},
        {"token": "forbidden"},
    ],
)
def test_deploy_rejects_untrusted_or_incomplete_input(extra):
    body = base(occurred_at="2026-01-01T00:00:00.123456+08:00", target_unit_id=str(uuid4()))
    with pytest.raises(ValidationError):
        m.DeploymentMove(**{**body, **extra})


def test_expected_cannot_repeat_and_initial_zero_is_supported():
    body = base(occurred_at="2026-01-01T00:00:00+08:00", target_unit_id=str(uuid4()))
    assert m.DeploymentMove(**body).expected[0].version == 0
    body["expected"] *= 2
    with pytest.raises(ValidationError):
        m.DeploymentMove(**body)


@pytest.mark.parametrize(
    "extra",
    [
        {"target_unit_id": str(uuid4())},
        {"target_modbus_address": 0},
        {"target_modbus_address": 248},
        {"target_bus_id": "rs485/elsewhere"},
        {"source_config_revision": True},
    ],
)
def test_transfer_does_not_accept_independent_pond_or_unknown_address(extra):
    body = base(
        occurred_at="2026-01-01T00:00:00Z",
        target_gateway_id=str(uuid4()),
        target_bus_id="rs485",
        target_modbus_address=1,
        source_config_revision=1,
        target_config_revision=1,
    )
    with pytest.raises(ValidationError):
        m.SensorTransfer(**{**body, **extra})


def test_void_review_control_are_not_fictitious_physical_moves():
    for model, extra in [
        (m.ChangeVoid, {}),
        (m.ChangeReview, {"decision": "VERIFIED"}),
        (m.ControlPause, {}),
    ]:
        command = model(**base(**extra))
        assert "occurred_at" not in type(command).model_fields
        with pytest.raises(ValidationError):
            model(**base(**extra, occurred_at="2026-01-01T00:00:00Z"))
