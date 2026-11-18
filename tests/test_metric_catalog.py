"""Synthetic catalog definitions are not scientific standards or device acceptance."""

import asyncio
import json
from dataclasses import FrozenInstanceError
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from huahai_iot.metric_catalog import (
    MetricCatalogError,
    active_snapshot,
    build_snapshot,
    catalog_scope,
    current_snapshot,
    legacy_snapshot,
    load_snapshot,
)
from huahai_iot.metrics import METRIC_REGISTRY
from huahai_iot.protocol import ProtocolValidationError, parse_jsonl_line
from huahai_iot.sensor_configuration import Output

CODE = 41255
VERSION = "00000000-0000-0000-0000-000000000055"


def row(**changes):
    return {
        "code": CODE,
        "name": "专库合成数值",
        "unit": "synthetic-unit",
        "value_type": "NUMBER",
        "registry_status": "ACTIVE",
        "version_id": VERSION,
        "version_no": 1,
        "valid_min": 0,
        "valid_max": 100,
        "metadata": {
            "execution_contract": {
                "measurement_object": "SYNTHETIC_TEST_ONLY",
                "measurement_basis": "SYNTHETIC_BASIS",
                "source_family": "WATER",
                "wire_schema": "HH-MQTT-v2",
                "decoder": "MODBUS_RTU_NUMERIC_V1",
            }
        },
        **changes,
    }


def output(**changes):
    return {
        "channel_key": "synthetic",
        "metric_code": CODE,
        "unit": "synthetic-unit",
        "block_id": "read",
        "register_offset": 0,
        "data_type": "u16",
        "byte_order": "AB",
        **changes,
    }


def test_legacy_snapshot_preserves_all_static_definitions_without_mutating_global_registry():
    before = dict(METRIC_REGISTRY)
    snapshot = legacy_snapshot()
    assert {m.code: m for m in snapshot.iter_metrics()} == before
    assert dict(METRIC_REGISTRY) == before and CODE not in METRIC_REGISTRY
    assert snapshot.get(41204).legacy is True


def test_snapshot_hash_is_order_independent_and_bindings_are_immutable_safe_projections():
    first = row()
    second = row(code=41256, version_id="00000000-0000-0000-0000-000000000056")
    snapshot = build_snapshot([first, second])
    assert snapshot.catalog_hash == build_snapshot([second, first]).catalog_hash
    first["metadata"]["private_material"] = "must-not-leave-catalog"
    assert "private_material" not in json.dumps(snapshot.get(CODE).freeze())
    assert "must-not-leave-catalog" not in json.dumps(snapshot.metric_options())
    with pytest.raises(TypeError):
        snapshot.bindings[CODE] = None
    with pytest.raises(FrozenInstanceError):
        snapshot.get(CODE).version_no = 4
    assert snapshot.get(CODE).freeze()["metric_version_id"] == VERSION
    assert snapshot.get(CODE).freeze()["catalog_hash"] == snapshot.catalog_hash


@pytest.mark.parametrize("status", ["PENDING_CONFIRMATION", "DEPRECATED"])
def test_unenabled_dynamic_metric_cannot_validate_a_template(status):
    snapshot = build_snapshot([row(registry_status=status)])
    assert snapshot.get_metric(CODE) is None and snapshot.metric_options() == []
    assert (
        next(option for option in snapshot.metric_options(executable_only=False) if option["code"] == CODE)[
            "execution_state"
        ]
        == "DISABLED"
    )
    with catalog_scope(snapshot), pytest.raises(ValidationError):
        Output.model_validate(output())


@pytest.mark.parametrize(
    "patch",
    [
        {"decoder": "UNKNOWN"},
        {"wire_schema": "NEW_WIRE"},
        {"source_family": "WEATHER_OBSERVED"},
        {"measurement_basis": ""},
    ],
)
def test_no_supported_adapter_or_unreviewed_semantics_never_becomes_executable(patch):
    value = row()
    value["metadata"]["execution_contract"].update(patch)
    snapshot = build_snapshot([value])
    assert snapshot.get_metric(CODE) is None
    assert snapshot.get(CODE).execution_state == "UNSUPPORTED"


def test_new_weather_requires_explicit_reader_capability_and_does_not_gain_forecast():
    value = row()
    value["metadata"]["execution_contract"]["source_family"] = "WEATHER_OBSERVED"
    snapshot = build_snapshot([value], supported_source_families=("WATER", "WEATHER_OBSERVED"))
    assert snapshot.get(CODE).rule_sources == ("WEATHER_OBSERVED",)
    assert "WEATHER_FORECAST" not in snapshot.get(CODE).freeze()["rule_sources"]


def test_unknown_missing_and_client_injected_catalog_stay_rejected_at_model_boundary():
    with pytest.raises(ValidationError):
        Output.model_validate(output())
    snapshot = build_snapshot([row()])
    assert Output.model_validate(output(), context={"metric_catalog": snapshot}).metric_code == CODE
    with pytest.raises(ValidationError):
        Output.model_validate(output(metric_catalog={"trusted": True}))
    with pytest.raises(ValidationError):
        Output.model_validate(output(unit="wrong"), context={"metric_catalog": snapshot})


def test_explicit_model_context_overrides_ambient_snapshot_and_exception_restores_scope():
    enabled = build_snapshot([row()])
    disabled = build_snapshot([row(registry_status="DEPRECATED")])
    initial = current_snapshot()
    with pytest.raises(RuntimeError), catalog_scope(enabled):
        with pytest.raises(ValidationError):
            Output.model_validate(output(), context={"metric_catalog": disabled})
        raise RuntimeError("fake application failure")
    assert current_snapshot() is initial


def test_async_request_contexts_do_not_share_catalog_snapshots():
    enabled = build_snapshot([row()])
    disabled = build_snapshot([row(registry_status="DEPRECATED")])

    async def use(snapshot):
        with catalog_scope(snapshot):
            await asyncio.sleep(0)
            return current_snapshot().catalog_hash

    async def run():
        return await asyncio.gather(use(enabled), use(disabled))

    assert asyncio.run(run()) == [enabled.catalog_hash, disabled.catalog_hash]
    assert current_snapshot() is legacy_snapshot()
    assert active_snapshot() is None


def test_request_middleware_provides_catalog_before_fastapi_body_validation():
    app = FastAPI()
    snapshot = build_snapshot([row()])

    @app.middleware("http")
    async def pin_catalog(request, call_next):
        with catalog_scope(snapshot):
            return await call_next(request)

    @app.post("/template-output")
    def accept(body: Output):
        return {"metric_code": body.metric_code}

    client = TestClient(app)
    assert client.post("/template-output", json=output()).status_code == 200
    assert client.post("/template-output", json=output(metric_code=41256)).status_code == 422


def test_new_v2_metric_is_not_silently_admitted_into_legacy_jsonl_protocol():
    snapshot = build_snapshot([row()])
    raw = (
        json.dumps(
            {
                "code": CODE,
                "type": "json",
                "data": {
                    "node_id": "synthetic",
                    "timestamp": 1800000000,
                    "value": 4.0,
                },
            }
        )
        + "\n"
    )
    with pytest.raises(ProtocolValidationError) as error:
        parse_jsonl_line(raw, received_at=1800000001, metric_catalog=snapshot)
    assert error.value.reason_code == "METRIC_WIRE_SCHEMA_UNSUPPORTED"


def test_loader_failure_is_explicit_without_static_fallback_or_secret_error_text():
    def unavailable():
        raise RuntimeError("database-password-must-not-escape")

    with pytest.raises(MetricCatalogError) as error:
        load_snapshot(unavailable)
    assert str(error.value) == "METRIC_CATALOG_UNAVAILABLE"


def test_versions_are_required_and_duplicate_catalog_codes_fail_closed():
    with pytest.raises(MetricCatalogError):
        build_snapshot([row(version_id=None)])
    with pytest.raises(MetricCatalogError):
        build_snapshot([row(), row(version_id=str(UUID(int=56)))])


def test_test_only_metric_requires_test_source_and_has_no_formal_rule_option():
    snapshot = build_snapshot([row(code=41295, registry_status="TEST_ONLY")])
    assert snapshot.get_metric(41295) is not None and snapshot.metric_options() == []
    assert snapshot.require_binding(41295, source_type="TEST_GENERATOR").registry_status == "TEST_ONLY"
    with pytest.raises(MetricCatalogError, match="METRIC_TEST_SOURCE_REQUIRED"):
        snapshot.require_binding(41295, source_type="DEVICE")


def test_renaming_versions_keeps_semantics_and_does_not_rewrite_a_frozen_binding():
    first = build_snapshot([row()])
    frozen = first.get(CODE).freeze()
    second = build_snapshot([row(name="合成目录新展示名称", version_no=2, version_id=str(UUID(int=56)))])
    assert second.get(CODE).semantic_hash == first.get(CODE).semantic_hash
    assert second.catalog_hash != first.catalog_hash
    assert frozen["metric_name"] == "专库合成数值" and frozen["metric_version"] == 1


def test_missing_database_registration_is_only_unavailable_legacy_label_metadata():
    snapshot = build_snapshot([row()])
    assert snapshot.get(41103).definition.name == METRIC_REGISTRY[41103].name
    assert snapshot.get(41103).version_id is None and snapshot.get(41103).version_no is None
    assert snapshot.get_metric(41103) is None
    assert snapshot.get(41103).reason_code == "METRIC_NOT_REGISTERED"


def test_postgres_decimal_sanity_values_are_finite_canonical_json():
    snapshot = build_snapshot([row(valid_min=Decimal("0.5"), valid_max=Decimal("10.25"))])
    assert snapshot.physical_sanity_range(CODE) == (0.5, 10.25)
    with pytest.raises(MetricCatalogError, match="METRIC_CATALOG_RANGE_INVALID"):
        build_snapshot([row(valid_min=Decimal("NaN"))])


@pytest.mark.parametrize(
    "unsupported",
    [
        {"value_type": "JSON"},
        {"value_type": "STRING"},
        {"unit": None},
        {"unit": ""},
        {"metadata": {}},
    ],
)
def test_unsupported_global_registration_does_not_disable_supported_database_entries(unsupported):
    missing = {41103, 41104, 41111, 41112, 41115, 41116, 41117, 41118, 41119, 41120}
    existing = [
        {
            "code": code,
            "name": binding.definition.name,
            "unit": binding.definition.unit,
            "value_type": binding.definition.value_type.value.upper(),
            "registry_status": "ACTIVE",
            "version_id": binding.version_id,
            "version_no": 1,
            "metadata": {},
        }
        for code, binding in legacy_snapshot().bindings.items()
        if code not in missing
    ]
    snapshot = build_snapshot([*existing, row(**unsupported)])
    assert {metric.code for metric in snapshot.iter_metrics()} == {row["code"] for row in existing}
    assert snapshot.get_metric(CODE) is None
    assert snapshot.get(CODE).execution_state == "UNSUPPORTED"
    assert snapshot.get(CODE).version_id == VERSION
    assert snapshot.get(CODE).definition.unit == unsupported.get("unit", "synthetic-unit")
    assert all(snapshot.get_metric(code) is None for code in missing)
