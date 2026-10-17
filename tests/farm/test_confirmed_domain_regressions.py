"""复用原已确认规则断言，独立公司替代会 seed canonical 的旧 fixture。"""

from uuid import uuid4

import pytest
import test_farm_postgres as original
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_photo_legacy_regressions import isolated_original_clients  # noqa: F401

CASES = [
    "test_idempotent_stock_and_parallel_retry",
    "test_split_preserves_source_and_closes_only_all_destinations",
    "test_late_ordinary_keeps_closed_but_late_transfer_reopens",
    "test_void_close_reopens_or_marks_conflict_without_merging",
    "test_correction_reverses_once_review_is_versioned",
    "test_reviewer_exemption_only_for_designated_company",
    "test_warehouse_allocation_feed_return_without_double_deduction",
    "test_attachment_only_does_not_duplicate_quantity_and_stock_correction",
    "test_inventory_purchase_transfer_and_wrong_return_reference",
    "test_void_issue_preserves_downstream_usage_and_reports_difference",
    "test_reversed_transfer_checks_old_cycle_and_preserves_unresolved_source",
    "test_close_time_can_be_corrected_later_without_new_round",
    "test_unknown_count_is_not_reported_as_precise_balance",
    "test_void_initial_stock_with_downstream_retains_facts_and_discrepancy",
    "test_multiple_feeds_same_day_are_distinct_and_retry_is_single_fact",
]


@pytest.fixture
def domain_clients(request, monkeypatch):
    clients = request.getfixturevalue("isolated_original_clients")

    def create(path, **body):
        return original.post(clients["admin"], path, original.command(**body))

    company = create("/warehouses", name="规则回归总仓", warehouse_type="COMPANY")["warehouse_id"]
    warehouse = create(
        "/warehouses", name="规则回归基地仓", warehouse_type="BASE", station_id=original.I["station_id"]
    )["warehouse_id"]
    product = create("/feed-products", name="规则回归饲料", brand="本地测试")["product_id"]
    lot = create("/feed-lots", product_id=product, lot_number="规则-" + uuid4().hex)["lot_id"]
    monkeypatch.setattr(
        original,
        "I",
        {
            **original.I,
            "company_warehouse_id": company,
            "base_warehouse_id": warehouse,
            "product_id": product,
            "lot_id": lot,
        },
    )
    return clients


@pytest.mark.parametrize("name", CASES)
def test_confirmed_domain_on_independent_company(domain_clients, name):
    getattr(original, name)(domain_clients)
