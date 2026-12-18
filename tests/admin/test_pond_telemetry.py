"""后台塘级读取必须同时保留功能、塘、原始来源和单位边界。"""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.pond_telemetry import read
from huahai_iot_farm.repository import FarmError, fail


def scene(*, linked=True, permission=True, same_base=True, synthetic=False, error=None,
          values=None, point_names=None, names_error=None):
    ids = [str(uuid4()) for _ in range(4)]
    user = SimpleNamespace(user_id=ids[0])
    station = SimpleNamespace(
        station_id=ids[1],
        organization_id=ids[2],
        data_truth="TEST_ONLY" if synthetic else "FIELD_UNVERIFIED",
        source_type="TEST_GENERATOR" if synthetic else "DEVICE",
    )
    calls = []
    default_values = [
        {"original": {"source_type": source, "value_text": value}, "unit": unit}
        for source, value, unit in [("DEVICE", "1.20", "mg/L"), ("TEST_GENERATOR", "2.10", "ppm")]
    ]

    def require(code):
        calls.append(("permission", code))
        if not permission:
            fail("FUNCTION_FORBIDDEN", "无权限", 403)

    def one(sql, params=()):
        if "pond_map_member" in sql:
            return {"member": True}
        calls.append((sql, params))
        if error:
            raise error
        return {"items": default_values if values is None else values}

    def names(sql, params):
        calls.append((sql, params))
        if names_error:
            raise names_error
        return SimpleNamespace(fetchall=lambda: [
            {"point_id": point, "name": name} for point, name in (point_names or {}).items()
        ])

    tx = SimpleNamespace(
        require=require,
        resource=lambda kind, unit: {"station_id": ids[1] if same_base else str(uuid4())},
        one=one,
        all=lambda sql, params: [],  # 探头没换过盒子
        connection=SimpleNamespace(transaction=nullcontext, execute=names),
    )
    service = SimpleNamespace(
        repository=SimpleNamespace(linked_actor=lambda uid: {"user_id": ids[3]} if linked else None),
        run=lambda actor, org, operation: operation(tx),
    )
    return service, user, station, calls


def test_keeps_exact_source_value_and_original_unit_and_filters_test_in_field_base():
    service, user, station, calls = scene()
    rows = read(service, user, station, str(uuid4()), latest=True)
    assert rows == [{"original": {"source_type": "DEVICE", "value_text": "1.20"}, "unit": "mg/L"}]
    assert calls[0] == ("permission", "iot.telemetry.read")
    assert "screen_pond_telemetry" in calls[1][0]


@pytest.mark.parametrize(
    "data_truth,source_type,expected",
    [
        ("TEST_ONLY", "TEST_GENERATOR", 2),
        ("TEST_ONLY", "DEVICE", 1),
        ("FIELD_UNVERIFIED", "TEST_GENERATOR", 1),
    ],
)
def test_synthetic_needs_both_explicit_server_truth_fields(data_truth, source_type, expected):
    service, user, station, _ = scene()
    station.data_truth, station.source_type = data_truth, source_type
    assert len(read(service, user, station, str(uuid4()), latest=True)) == expected


@pytest.mark.parametrize(
    "args,reason",
    [
        ({"linked": False}, "SCOPE_FORBIDDEN"),
        ({"permission": False}, "FUNCTION_FORBIDDEN"),
        ({"same_base": False}, "RESOURCE_NOT_FOUND"),
    ],
)
def test_missing_identity_feature_or_pond_scope_never_queries_telemetry(args, reason):
    service, user, station, calls = scene(**args)
    with pytest.raises(FarmError) as caught:
        read(service, user, station, str(uuid4()), latest=True)
    assert caught.value.code == reason
    assert not any("screen_pond_telemetry" in call[0] for call in calls)


def test_all_source_discriminators_are_passed_before_sql_bucketing():
    service, user, station, calls = scene()
    unit, gateway, point, physical = [str(uuid4()) for _ in range(4)]
    start, end = datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 10, 2, tzinfo=UTC)
    read(
        service,
        user,
        station,
        unit,
        latest=False,
        metric=41206,
        since=start,
        until=end,
        gateway=gateway,
        channel="do-1",
        point=point,
        physical=physical,
        asset="probe-1",
        output_unit="",
    )
    assert calls[-1][1] == (
        unit,
        41206,
        1790812800000,
        1790899200000,
        False,
        gateway,
        "do-1",
        point,
        physical,
        "probe-1",
        "",
        False,
    )


@pytest.mark.parametrize(
    "reason,status",
    [
        ("RESOURCE_NOT_FOUND", 404),
        ("SCREEN_SOURCE_IDENTITY_REQUIRED", 409),
        ("SCREEN_POND_CHANNEL_LIMIT", 422),
        ("VALIDATION_FAILED", 422),
        ("private database detail", 503),
    ],
)
def test_database_errors_are_scoped_and_do_not_expose_private_details(reason, status):
    service, user, station, _ = scene(error=psycopg.errors.RaiseException("HUAI_REASON:" + reason))
    with pytest.raises(FarmError) as caught:
        read(service, user, station, str(uuid4()), latest=False)
    assert caught.value.status == status
    assert "private database detail" not in str(caught.value)

def test_latest_only_fills_missing_name_for_same_point_without_changing_raw_identity():
    point, other, unit = [str(uuid4()) for _ in range(3)]
    original = {"source_type": "DEVICE", "value_text": "1.20", "point_id": point}
    row = {"point_id": point, "point_name": None, "original": original, "config_revision": 4}
    other_rows = [
        {**row, "point_name": "原名称"},
        {**row, "point_id": other},
        {**row, "original": {**original, "source_type": "TEST_GENERATOR"}},
    ]
    service, user, station, calls = scene(
        values=[row, *other_rows], point_names={point: "当前测点", other: "另一个测点"},
    )
    expected = [{**row, "point_name": "当前测点"}, *other_rows[:2]]
    result = read(service, user, station, unit, latest=True)
    assert result == expected
    assert result[0]["original"] == original and "point_name" not in original
    sql, params = calls[-1]
    assert "u.organization_id=%s" in sql and "p.station_id=%s" in sql and "u.unit_id=%s" in sql
    assert params == (station.organization_id, station.station_id, [point], unit)


@pytest.mark.parametrize("latest", [True, False])
def test_history_or_metadata_denial_does_not_change_reading(latest):
    point = str(uuid4())
    row = {"point_id": point, "original": {"source_type": "DEVICE", "value_text": "1.20"}}
    service, user, station, calls = scene(
        values=[row], names_error=psycopg.errors.InsufficientPrivilege("private metadata"),
    )
    assert read(service, user, station, str(uuid4()), latest=latest) == [row]
    assert any("measurement_points" in call[0] for call in calls) is latest
