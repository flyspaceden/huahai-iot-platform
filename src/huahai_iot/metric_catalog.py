"""Trusted, immutable runtime projections of approved metric versions.

No SQL, publication or device access lives here. Callers load current approved
rows with a restricted server-side reader, then pin one snapshot per operation.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache
from types import MappingProxyType
from uuid import NAMESPACE_URL, UUID, uuid5

from .metrics import (
    METRIC_REGISTRY,
    MetricDefinition,
    MetricStatus,
    StorageTarget,
    ValueType,
    physical_sanity_range,
)

V2_SCHEMA = "HH-MQTT-v2"
NUMERIC_DECODER = "MODBUS_RTU_NUMERIC_V1"
_CONTRACT_KEYS = frozenset(
    {"measurement_object", "measurement_basis", "source_family", "wire_schema", "decoder"}
)
_WEATHER_CODES = frozenset({41101, 41102, 41103, 41104, 41105, 41115, 41116, 41117, 41120})
_CURRENT: ContextVar[MetricCatalogSnapshot | None] = ContextVar("huahai_metric_catalog", default=None)


class MetricCatalogError(ValueError):
    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class UnavailableMetricDefinition:
    code: int
    name: str
    unit: str | None
    value_type: str

    @property
    def is_numeric(self) -> bool:
        return self.value_type in {"NUMBER", "INTEGER"}


@dataclass(frozen=True, slots=True)
class MetricBinding:
    definition: MetricDefinition | UnavailableMetricDefinition
    version_id: str | None
    version_no: int | None
    registry_status: str
    semantic_hash: str
    source_family: str
    rule_sources: tuple[str, ...]
    wire_schemas: tuple[str, ...]
    sanity: tuple[float | None, float | None] | None
    execution_state: str
    reason_code: str | None
    legacy: bool
    catalog_hash: str = ""

    def freeze(self) -> dict[str, object]:
        parser = None
        if isinstance(self.definition, MetricDefinition):
            parser = {
                "code": self.definition.code,
                "name": self.definition.name,
                "unit": self.definition.unit,
                "value_type": self.definition.value_type.value,
                "status": self.definition.status.value,
                "storage": [item.value for item in self.definition.storage],
                "display_schedule": self.definition.display_schedule,
                "recommended_schedule": self.definition.recommended_schedule,
                "display_interval_seconds": self.definition.display_interval_seconds,
                "recommended_interval_seconds": self.definition.recommended_interval_seconds,
            }
        frozen = {
            "metric_code": self.definition.code,
            "metric_version_id": self.version_id,
            "metric_version": self.version_no,
            "catalog_hash": self.catalog_hash,
            "metric_semantic_hash": self.semantic_hash,
            "metric_name": self.definition.name,
            "metric_unit": self.definition.unit,
            "metric_source_family": self.source_family,
            "rule_sources": list(self.rule_sources),
            "parser_definition": parser,
            "physical_sanity": list(self.sanity) if self.sanity is not None else None,
            "wire_schemas": list(self.wire_schemas),
            "registry_status": self.registry_status,
        }
        return {**frozen, "binding_hash": _hash(frozen)}


@dataclass(frozen=True, slots=True)
class MetricCatalogSnapshot:
    catalog_hash: str
    bindings: Mapping[int, MetricBinding]

    def get(self, code: int) -> MetricBinding | None:
        return self.bindings.get(code) if type(code) is int else None

    def get_metric(self, code: int) -> MetricDefinition | None:
        binding = self.get(code)
        return (
            binding.definition
            if binding
            and isinstance(binding.definition, MetricDefinition)
            and binding.execution_state in {"READY", "TEST_ONLY"}
            else None
        )

    def iter_metrics(self) -> Iterator[MetricDefinition]:
        for code in sorted(self.bindings):
            metric = self.get_metric(code)
            if metric is not None:
                yield metric

    def physical_sanity_range(self, code: int) -> tuple[float | None, float | None] | None:
        binding = self.get(code)
        return binding.sanity if binding else None

    def require_binding(
        self, code: int, *, wire_schema: str = V2_SCHEMA, source_type: str | None = None
    ) -> MetricBinding:
        binding = self.get(code)
        if not binding or self.get_metric(code) is None:
            raise MetricCatalogError(binding.reason_code if binding else "METRIC_NOT_REGISTERED")
        if wire_schema not in binding.wire_schemas:
            raise MetricCatalogError("METRIC_WIRE_SCHEMA_UNSUPPORTED")
        if not binding.legacy and source_type is not None:
            if source_type not in {"DEVICE", "TEST_GENERATOR"}:
                raise MetricCatalogError("METRIC_SOURCE_UNSUPPORTED")
            if binding.registry_status == "TEST_ONLY" and source_type != "TEST_GENERATOR":
                raise MetricCatalogError("METRIC_TEST_SOURCE_REQUIRED")
        return binding

    def metric_options(self, source_family: str | None = None, *, executable_only: bool = True):
        return [
            {
                "code": binding.definition.code,
                "label": binding.definition.name,
                "unit": binding.definition.unit,
                "version_id": binding.version_id,
                "version_no": binding.version_no,
                "catalog_hash": self.catalog_hash,
                "source_family": binding.source_family,
                "rule_sources": list(binding.rule_sources),
                "execution_state": binding.execution_state,
                "reason_code": binding.reason_code,
            }
            for _, binding in sorted(self.bindings.items())
            if binding.definition.is_numeric
            and (source_family is None or binding.source_family == source_family)
            and (not executable_only or binding.execution_state == "READY")
        ]


def _range(row: Mapping) -> tuple[float | None, float | None] | None:
    values = (row.get("valid_min"), row.get("valid_max"))
    if values == (None, None):
        return None
    if any(
        value is not None and (isinstance(value, bool) or not isinstance(value, (int, float, Decimal)))
        for value in values
    ):
        raise MetricCatalogError("METRIC_CATALOG_RANGE_INVALID")
    try:
        values = tuple(None if value is None else float(value) for value in values)
    except (ValueError, OverflowError) as error:
        raise MetricCatalogError("METRIC_CATALOG_RANGE_INVALID") from error
    if any(value is not None and not math.isfinite(value) for value in values):
        raise MetricCatalogError("METRIC_CATALOG_RANGE_INVALID")
    if all(value is not None for value in values) and values[0] > values[1]:
        raise MetricCatalogError("METRIC_CATALOG_RANGE_INVALID")
    return values


def build_snapshot(rows: Iterable[Mapping], *, supported_source_families=("WATER",)) -> MetricCatalogSnapshot:
    families = frozenset(supported_source_families)
    if not families <= {"WATER", "WEATHER_OBSERVED"}:
        raise MetricCatalogError("METRIC_CATALOG_FAMILY_INVALID")
    bindings = {}
    for row in rows:
        if len(bindings) >= 10000 or not isinstance(row, Mapping):
            raise MetricCatalogError("METRIC_CATALOG_ROWS_INVALID")
        code, name, unit = row.get("code"), row.get("name"), row.get("unit")
        if (
            type(code) is not int
            or not 10000 <= code <= 99999
            or code in bindings
            or not isinstance(name, str)
            or not name.strip()
            or unit is not None
            and not isinstance(unit, str)
        ):
            raise MetricCatalogError("METRIC_CATALOG_ROW_INVALID")
        version = row.get("version_no")
        try:
            version_id = str(UUID(str(row.get("version_id"))))
        except (ValueError, TypeError, AttributeError) as error:
            raise MetricCatalogError("METRIC_CATALOG_VERSION_INVALID") from error
        if type(version) is not int or version < 1:
            raise MetricCatalogError("METRIC_CATALOG_VERSION_INVALID")
        status = row.get("registry_status")
        if status not in {"ACTIVE", "TEST_ONLY", "PENDING_CONFIRMATION", "DEPRECATED"}:
            raise MetricCatalogError("METRIC_CATALOG_STATUS_INVALID")
        metadata = row.get("metadata") or {}
        if not isinstance(metadata, Mapping):
            raise MetricCatalogError("METRIC_CATALOG_METADATA_INVALID")
        contract = metadata.get("execution_contract")
        original = METRIC_REGISTRY.get(code)
        legacy = original is not None
        value_type = row.get("value_type")
        if value_type not in {"NUMBER", "INTEGER", "STRING", "BOOLEAN", "JSON"}:
            raise MetricCatalogError("METRIC_CATALOG_TYPE_INVALID")
        if legacy:
            expected_type = original.value_type.value.upper()
            if unit != original.unit or value_type not in (
                {"NUMBER", "INTEGER"} if original.is_numeric else {expected_type}
            ):
                raise MetricCatalogError("METRIC_LEGACY_SEMANTIC_MISMATCH")
            definition = replace(original, name=name)
            family = (
                "WATER"
                if 41200 <= code < 41300
                else "WEATHER_OBSERVED"
                if code in _WEATHER_CODES
                else "OTHER"
            )
            sources = (
                ("WEATHER_OBSERVED", "WEATHER_FORECAST")
                if code == 41101
                else (family,)
                if family != "OTHER"
                else ()
            )
            wires = (V2_SCHEMA, "HH-MQTT-v1", "V2.1_JSONL")
            sanity = _range(row) or physical_sanity_range(code)
            semantic = {"code": code, "unit": unit, "value_type": expected_type, "legacy": True}
            state, reason = ("DISABLED", "METRIC_DEPRECATED") if status == "DEPRECATED" else ("READY", None)
        else:
            numeric = 40000 <= code <= 49999 and value_type == "NUMBER" and bool(unit and unit.strip())
            definition = (
                MetricDefinition(
                    code,
                    name,
                    unit,
                    ValueType.NUMBER,
                    "未指定",
                    "未指定",
                    row.get("display_interval_seconds"),
                    row.get("recommended_interval_seconds"),
                    (StorageTarget.TDENGINE,),
                    MetricStatus.CONSISTENT,
                )
                if numeric
                else UnavailableMetricDefinition(code, name, unit, value_type)
            )
            valid = (
                isinstance(contract, Mapping)
                and set(contract) == _CONTRACT_KEYS
                and all(
                    isinstance(contract[key], str) and 0 < len(contract[key].strip()) <= 200
                    for key in _CONTRACT_KEYS
                )
            )
            family = contract.get("source_family", "OTHER") if valid else "OTHER"
            adapter = (
                numeric
                and valid
                and contract["wire_schema"] == V2_SCHEMA
                and contract["decoder"] == NUMERIC_DECODER
                and family in families
            )
            sources, wires = ((family,), (V2_SCHEMA,)) if adapter else ((), ())
            sanity = _range(row)
            semantic = {
                "code": code,
                "unit": unit,
                "value_type": value_type,
                "measurement_object": contract.get("measurement_object") if valid else None,
                "measurement_basis": contract.get("measurement_basis") if valid else None,
                "source_family": family,
            }
            state, reason = "UNSUPPORTED", "METRIC_EXECUTION_CONTRACT_UNSUPPORTED"
            if adapter:
                if status == "ACTIVE" and code % 100 < 90:
                    state, reason = "READY", None
                elif status == "TEST_ONLY":
                    state, reason = "TEST_ONLY", "METRIC_TEST_SOURCE_REQUIRED"
                else:
                    state, reason = "DISABLED", "METRIC_NOT_ACTIVE"
        bindings[code] = MetricBinding(
            definition,
            version_id,
            version,
            status,
            _hash(semantic),
            family,
            sources,
            wires,
            sanity,
            state,
            reason,
            legacy,
        )
    for code, metric in METRIC_REGISTRY.items():
        if code not in bindings:
            family = (
                "WATER"
                if 41200 <= code < 41300
                else "WEATHER_OBSERVED"
                if code in _WEATHER_CODES
                else "OTHER"
            )
            bindings[code] = MetricBinding(
                metric,
                None,
                None,
                "NOT_REGISTERED",
                _hash(
                    {
                        "code": code,
                        "unit": metric.unit,
                        "value_type": metric.value_type.value.upper(),
                        "legacy": True,
                    }
                ),
                family,
                (),
                (),
                physical_sanity_range(code),
                "DISABLED",
                "METRIC_NOT_REGISTERED",
                True,
            )
    manifest = [
        {
            **binding.freeze(),
            "registry_status": binding.registry_status,
            "sanity": binding.sanity,
            "execution_state": binding.execution_state,
            "reason_code": binding.reason_code,
        }
        for _, binding in sorted(bindings.items())
    ]
    catalog_hash = _hash(manifest)
    return MetricCatalogSnapshot(
        catalog_hash,
        MappingProxyType(
            {code: replace(binding, catalog_hash=catalog_hash) for code, binding in bindings.items()}
        ),
    )


def load_snapshot(fetch_rows: Callable[[], Iterable[Mapping]], **kwargs) -> MetricCatalogSnapshot:
    try:
        return build_snapshot(fetch_rows(), **kwargs)
    except MetricCatalogError:
        raise
    except Exception as error:
        raise MetricCatalogError("METRIC_CATALOG_UNAVAILABLE") from error


def restore_binding_snapshot(frozen: Mapping) -> MetricCatalogSnapshot:
    """Restore only a server-owned durable binding, never device request data."""
    try:
        if not isinstance(frozen, Mapping) or frozen.get("binding_hash") != _hash(
            {key: value for key, value in frozen.items() if key != "binding_hash"}
        ):
            raise ValueError()
        body = frozen["parser_definition"]
        definition = MetricDefinition(
            **{
                key: body[key]
                for key in (
                    "code",
                    "name",
                    "unit",
                    "display_schedule",
                    "recommended_schedule",
                    "display_interval_seconds",
                    "recommended_interval_seconds",
                )
            },
            value_type=ValueType(body["value_type"]),
            status=MetricStatus(body["status"]),
            storage=tuple(StorageTarget(value) for value in body["storage"]),
        )
        version_id = str(UUID(frozen["metric_version_id"]))
        version = frozen["metric_version"]
        if (
            type(version) is not int
            or version < 1
            or definition.code != frozen["metric_code"]
            or definition.name != frozen["metric_name"]
            or definition.unit != frozen["metric_unit"]
            or not isinstance(frozen["catalog_hash"], str)
            or len(frozen["catalog_hash"]) != 64
            or not isinstance(frozen["metric_semantic_hash"], str)
            or len(frozen["metric_semantic_hash"]) != 64
        ):
            raise ValueError()
        limits = frozen["physical_sanity"]
        if limits is not None and (not isinstance(limits, list) or len(limits) != 2):
            raise ValueError()
        sanity = None if limits is None else _range({"valid_min": limits[0], "valid_max": limits[1]})
        wires = tuple(frozen["wire_schemas"])
        if not wires or not set(wires) <= {V2_SCHEMA, "HH-MQTT-v1", "V2.1_JSONL"}:
            raise ValueError()
        binding = MetricBinding(
            definition,
            version_id,
            version,
            frozen["registry_status"],
            frozen["metric_semantic_hash"],
            frozen["metric_source_family"],
            tuple(frozen["rule_sources"]),
            wires,
            sanity,
            "READY",
            None,
            definition.code in METRIC_REGISTRY,
            frozen["catalog_hash"],
        )
        return MetricCatalogSnapshot(frozen["catalog_hash"], MappingProxyType({definition.code: binding}))
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise MetricCatalogError("METRIC_FROZEN_BINDING_INVALID") from error


@lru_cache(maxsize=1)
def legacy_snapshot() -> MetricCatalogSnapshot:
    return build_snapshot(
        [
            {
                "code": metric.code,
                "name": metric.name,
                "unit": metric.unit,
                "value_type": metric.value_type.value.upper(),
                "registry_status": "ACTIVE",
                "version_id": str(uuid5(NAMESPACE_URL, f"huahai:static-metric:{metric.code}:v1")),
                "version_no": 1,
                "metadata": {},
            }
            for metric in METRIC_REGISTRY.values()
        ]
    )


def current_snapshot() -> MetricCatalogSnapshot:
    return _CURRENT.get() or legacy_snapshot()


def active_snapshot() -> MetricCatalogSnapshot | None:
    return _CURRENT.get()


@contextmanager
def catalog_scope(snapshot: MetricCatalogSnapshot):
    if not isinstance(snapshot, MetricCatalogSnapshot):
        raise MetricCatalogError("METRIC_CATALOG_SNAPSHOT_REQUIRED")
    token = _CURRENT.set(snapshot)
    try:
        yield snapshot
    finally:
        _CURRENT.reset(token)
