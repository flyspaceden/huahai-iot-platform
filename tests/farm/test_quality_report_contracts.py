from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import quality_report_models as models
from huahai_iot_farm import quality_reports as reports
from huahai_iot_farm.quality_report_facts import batch_arrivals
from huahai_iot_farm.repository import FarmError


def test_period_requires_own_dates_and_batch_rejects_pond_date_fields():
    command, unit, batch = uuid4(), uuid4(), uuid4()
    with pytest.raises(ValidationError):
        models.ReportCreate(
            client_command_id=command, unit_id=unit, date_from=date(2026, 2, 2), date_to=date(2026, 2, 1)
        )
    with pytest.raises(ValidationError):
        models.ReportCreate(
            client_command_id=command, report_type="BATCH", batch_id=batch, date_from=date(2026, 2, 1)
        )
    assert models.ReportCreate(client_command_id=command, report_type="BATCH", batch_id=batch).unit_id is None


@pytest.mark.parametrize("value", ["NaN", "Infinity", "1e5", "-Infinity"])
def test_lab_and_standard_reject_noncanonical_numbers(value):
    with pytest.raises(ValidationError):
        models.LabResult(name="检测项", qualifier="VALUE", value=value)


def test_unknown_date_and_nondetect_are_not_zero_or_midnight():
    sample = models.LabSample(sample_date=date(2026, 10, 1))
    assert sample.sampled_at is None
    with pytest.raises(ValidationError):
        models.LabSample(sample_date=date(2026, 10, 1), sampled_at=datetime(2026, 10, 1, tzinfo=UTC))
    with pytest.raises(ValidationError):
        models.LabSample(sampled_at=datetime(2026, 10, 1))
    with pytest.raises(ValidationError):
        models.LabResult(name="检测项", qualifier="NOT_DETECTED", value="0")
    assert models.LabResult(name="检测项", qualifier="NOT_DETECTED").value is None


def test_standard_verified_bounds_and_urls_do_not_invent_evidence():
    with pytest.raises(ValidationError):
        models.StandardClause(name="指标", unit="mg/L", verified=True)
    with pytest.raises(ValidationError):
        models.StandardClause(name="指标", unit="mg/L", lower="8", upper="2")
    value = models.StandardSave(
        client_command_id=uuid4(),
        title="依据",
        number="自定义编号",
        version_label="1",
        category="WATER",
        official_url="https://example.invalid/source",
        reason="本地测试",
    )
    assert value.status == "DRAFT" and value.effective_from is None


def test_filter_validation_refuses_cast_errors_and_inverse_dates():
    for params in [
        {"unit_id": "not-a-uuid"},
        {"date_from": "2026-99-99"},
        {"report_type": "anything"},
        {"date_from": "2026-10-02", "date_to": "2026-10-01"},
    ]:
        with pytest.raises(FarmError) as error:
            reports.validate_filters(params)
        assert error.value.status == 422


def test_batch_arrival_is_source_introduction_not_existing_pond_cycle_start():
    batch = uuid4()
    first = datetime(2026, 10, 1, tzinfo=UTC)
    rows = [
        {
            "record_id": "r1",
            "revision_id": "v1",
            "event_type": "STOCK",
            "occurred_at": first,
            "intakes": [{"batch_id": str(batch), "cycle_id": "A", "unit_id": "unit-A"}],
            "edges": [],
        },
        {
            "record_id": "r2",
            "revision_id": "v2",
            "event_type": "TRANSFER",
            "occurred_at": first + timedelta(days=5),
            "intakes": [],
            "edges": [{"from_cycle_id": "A", "to_cycle_id": "C-old-cycle", "unit_id": "unit-C"}],
        },
    ]
    arrivals, evidence = batch_arrivals(rows, batch)
    assert arrivals["unit-C"] == first + timedelta(days=5)
    assert evidence[-1]["cycle_id"] == "C-old-cycle"


def test_shared_read_predicate_never_changes_write_resource_predicate():
    class Tx:
        org = "org"

        def membership(self):
            return {"scope_mode": "SCOPED"}

        def scope_sql(self, kind, alias):
            return f"{alias}.{kind}_id=%s", ["A" if kind == "unit" else "base"]

    sql, args = reports.read_scope_sql(Tx())
    assert "shared_s.station_id=u.station_id" in sql and "shared_u.station_id=shared_s.station_id" in sql
    assert args == ["org", "base", "A"]
    calls = []

    class WriteTx(Tx):
        def resource(self, kind, identity):
            calls.append((kind, identity))
            raise FarmError("RESOURCE_NOT_FOUND", "不可访问", 404)

    with pytest.raises(FarmError):
        reports.unit_scope(WriteTx(), ["B"])
    assert calls == [("unit", "B")]


def test_report_standard_date_end_is_inclusive_and_same_day_allowed():
    value = models.StandardSave(
        client_command_id=uuid4(),
        title="依据",
        number="自定义",
        version_label="1",
        category="PRODUCT",
        reason="本地测试",
        effective_from=date(2026, 10, 29),
        effective_until=date(2026, 10, 29),
    )
    assert value.effective_from == value.effective_until


def test_report_read_codes_are_derived_not_editable_role_grants():
    from huahai_iot_farm.permissions import NEW_REPORT_PERMISSIONS, PERMISSION_CODES, baseline

    assert not {"reports.read", "lab.read"} & PERMISSION_CODES
    assert {"reports.generate", "reports.download", "lab.edit"} <= PERMISSION_CODES
    assert not NEW_REPORT_PERMISSIONS & baseline("COMPANY_ADMIN")
    assert not NEW_REPORT_PERMISSIONS & baseline("MANAGER")
