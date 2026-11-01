from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from huahai_iot_farm import models as m
from huahai_iot_farm.api import install_farm_routes

NOW = datetime(2026, 10, 25, 12, 30, 0, 123456, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(m, "datetime", Clock)


def body(kind, at):
    base = {"client_command_id": str(uuid4()), "occurred_at": at}
    if kind == "production":
        return {**base, "event_type": "OBSERVATION", "unit_id": str(uuid4())}
    if kind == "inventory":
        return {**base, "document_type": "PURCHASE", "lines": [
            {"lot_id": str(uuid4()), "quantity_kg": "5", "to_warehouse_id": str(uuid4())}
        ]}
    return {**base, "issue_line_id": str(uuid4()), "source_binding_revision_id": str(uuid4()),
            "allocations": [{"unit_id": str(uuid4()), "quantity_kg": "5"}]}


MODELS = {"production": m.ProductionEvent, "inventory": m.InventoryDocument,
          "allocation": m.MaterialAllocation}


@pytest.mark.parametrize("kind", MODELS)
@pytest.mark.parametrize("offset", [0, 8, -10])
def test_actual_time_accepts_now_and_past_in_any_offset(kind, offset):
    zone = timezone(timedelta(hours=offset))
    for at in (NOW, NOW - timedelta(microseconds=1)):
        value = MODELS[kind].model_validate(body(kind, at.astimezone(zone).isoformat()))
        assert value.occurred_at == at


@pytest.mark.parametrize("kind", MODELS)
def test_future_actual_and_nested_correction_are_rejected(kind):
    value = body(kind, (NOW + timedelta(microseconds=1)).isoformat())
    with pytest.raises(ValidationError, match="实际发生时间不能晚于当前时间"):
        MODELS[kind].model_validate(value)
    with pytest.raises(ValidationError, match="实际发生时间不能晚于当前时间"):
        m.Correction(client_command_id=uuid4(), expected_version=1, reason="核对真实作业", **{kind: value})


@pytest.mark.parametrize("kind,path", [
    ("production", "/production/events"), ("inventory", "/inventory/documents"),
    ("allocation", "/material-allocations"),
])
@pytest.mark.parametrize("correction", [False, True])
def test_future_api_error_is_chinese_and_never_runs_business(kind, path, correction):
    calls = []
    service = SimpleNamespace(context=lambda *a, **k: {}, run=lambda *a, **k: calls.append(a) or {})
    with TestClient(install_farm_routes(FastAPI(), service=service)) as client:
        url = f"/api/iot/farm/v1/organizations/{uuid4()}"
        payload = body(kind, (NOW + timedelta(days=1)).isoformat())
        if correction:
            path = f"/records/{uuid4()}/corrections"
            payload = {"client_command_id": str(uuid4()), "expected_version": 1,
                       "reason": "核对实际发生时刻", kind: payload}
        response = client.post(url + path, json=payload)
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["message"] == "实际发生时间不能晚于当前时间，请核对后再提交"
        assert error["fields"][0]["message"] == error["message"]
        assert not calls


def test_unzoned_time_stays_invalid_and_other_time_purposes_are_not_changed():
    with pytest.raises(ValidationError, match="必须含时区"):
        m.ProductionEvent.model_validate(body("production", NOW.replace(tzinfo=None).isoformat()))
    # 照片拍摄时间及配置不是这三类实际账本的 occurred_at。
    from huahai_iot_farm import quality_report_models as q
    assert q.LabSample(sampled_at=NOW + timedelta(days=1)).sampled_at > NOW
    assert m.FormulaCalculate(version=1, event_type="OBSERVATION", unit_id=uuid4(),
                              occurred_at=NOW + timedelta(days=1)).occurred_at > NOW
