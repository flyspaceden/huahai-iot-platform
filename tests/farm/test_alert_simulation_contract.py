from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import alert_rule_center as center
from huahai_iot_farm.alert_simulations import HistoricalSimulationCreate


def historical(**patch):
    now = datetime.now(UTC)
    return {
        "client_command_id": uuid4(),
        "rule_id": uuid4(),
        "unit_ids": [uuid4()],
        "mode": "AS_WAS",
        "start_at": now - timedelta(hours=2),
        "end_at": now - timedelta(hours=1),
        "reason": "合成历史回放",
        **patch,
    }


def test_historical_contract_accepts_only_server_existing_rule_reference():
    assert HistoricalSimulationCreate(**historical()).mode == "AS_WAS"
    for patch in (
        {"definition": {}},
        {"definition": None},
        {"rule_id": None},
        {"mode": "CURRENT_HYPOTHESIS"},
    ):
        with pytest.raises(ValidationError):
            HistoricalSimulationCreate(**historical(**patch))


def test_historical_interval_requires_timezone_past_and_unique_scope():
    now = datetime.now(UTC)
    for patch in (
        {"end_at": now + timedelta(seconds=1)},
        {"start_at": now.replace(tzinfo=None)},
        {"start_at": now - timedelta(days=8)},
    ):
        with pytest.raises(ValidationError):
            HistoricalSimulationCreate(**historical(**patch))


def test_current_hypothesis_command_keeps_old_serialized_payload_shape():
    value = historical()
    value.pop("rule_id")
    value.update(mode="CURRENT_HYPOTHESIS", definition={})
    before = center.SimulationCreate(**value).model_dump(mode="json")
    assert set(before) == {
        "client_command_id",
        "definition",
        "unit_ids",
        "start_at",
        "end_at",
        "mode",
        "reason",
    }
