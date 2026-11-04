from datetime import UTC, datetime, timedelta
from decimal import Decimal

from huahai_iot_farm.quality_report_inventory import extract


def test_unit_flow_is_not_warehouse_stock_or_batch_allocation():
    start = datetime(2026, 10, 1, tzinfo=UTC)

    def row(record, kind, value, unit="A", at=None, warehouse="BASE"):
        return {
            "record_id": record,
            "revision_id": record + "-v1",
            "occurred_at": at or start,
            "document_type": kind,
            "quantity_kg": Decimal(value),
            "unit_id": unit,
            "warehouse_type": warehouse,
        }

    class Tx:
        org = "org"

        def all(self, sql, params):
            if "farm.inventory_line_versions l" in sql:
                return [row("issue", "ISSUE", "100"), row("return", "RETURN", "5")]
            return [
                row("allocation", "ALLOCATION", "40"),
                row("late", "ALLOCATION", "20", at=start - timedelta(hours=1)),
            ]

    value = extract(Tx(), ["A"], start, start + timedelta(days=1))
    assert value["summary"]["base_direct_issue_kg"] == "100"
    assert value["summary"]["allocated_kg"] == "40" and value["summary"]["returned_kg"] == "5"
    assert value["summary"]["current_unused_kg"] is None
    assert len(value["evidence"]) == 3
    assert "期间差额不作为库存余额" in value["summary"]["basis"]
