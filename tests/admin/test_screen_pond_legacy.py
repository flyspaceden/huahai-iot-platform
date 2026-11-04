from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot.advice import AdviceSeverity, AdviceStatus, DecisionAdvice
from huahai_iot_admin import screen_pond_legacy as l
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import InspectionRecord, InspectionStatus, ProductionBatchRecord
from huahai_iot_admin.security import canonical_json_hash

ORG, BASE, UNIT, BATCH, RECORD = [str(uuid4()) for _ in range(5)]
NOW = datetime.now(UTC)
UNIT_ROW = {"unit_id": UNIT, "station_id": BASE}
BATCH_ROW = ProductionBatchRecord(BATCH, BASE, "原批次", "鱼", None)
INSPECTION = InspectionRecord(
    RECORD,
    BATCH,
    1,
    InspectionStatus.PASS,
    {"result": "合格"},
    "hash",
    "原记录者",
    "ADMIN_MANAGED",
    NOW - timedelta(days=2),
    finalized_at=NOW - timedelta(days=1),
)
ADVICE = DecisionAdvice(
    str(uuid4()),
    BASE,
    None,
    "WATER",
    AdviceSeverity.WARNING,
    "注意水质",
    "原建议内容",
    1.0,
    "v1",
    NOW - timedelta(days=1),
    NOW - timedelta(hours=1),
    NOW + timedelta(hours=1),
    (),
    "snapshot",
    review_status=AdviceStatus.APPROVED,
    reviewer="原审核者",
    reviewed_at=NOW - timedelta(hours=1),
)


class Tx:
    org = ORG

    def __init__(self):
        self.allowed = {"iot.advice.read"}
        self.proofs = {}
        self.batches = {}
        self.calls = []

    def permissions(self):
        return self.allowed

    def one(self, sql, params):
        unit, kind, resource = params
        assert unit == UNIT
        self.calls.append((sql, params))
        if "farm.screen_legacy_batch" in sql:
            return {"batch": self.batches.get((kind, resource))}
        assert "farm.legacy_pond_target" in sql
        return {"proof": self.proofs.get((kind, resource))}

    def map(self, kind, row, batch=None):
        key = (kind, row.inspection_id if kind == "INSPECTION" else row.advice_id)
        identity = (
            l.inspection_identity(row, batch) if kind == "INSPECTION" else l.advice_identity(row, batch)
        )
        self.proofs[key] = {
            "basis": "LEGACY_CONFIRMED",
            "organization_id": ORG,
            "station_id": BASE,
            "unit_id": UNIT,
            "kind": kind,
            "resource_id": key[1],
            "control_eligible": False,
            "cutoff_at": NOW.isoformat(),
            "original_identity": identity,
            "original_identity_hash": canonical_json_hash(identity),
            "expected_identity_hash": canonical_json_hash(identity),
        }
        if batch:
            self.batches[key] = {
                "batch_id": str(batch.batch_id),
                "station_id": str(batch.station_id),
                "farm_managed": batch.farm_managed,
            }
        return key


def repo(inspections=(), advices=()):
    return SimpleNamespace(
        list_inspections=lambda: list(inspections),
        list_advices=lambda: list(advices),
        list_batches=lambda: pytest.fail("屏品质读取不能借生产批次目录权"),
    )


def read(tx, repository, modules=("inspections", "advice")):
    return l.read(tx, UNIT_ROW, repository, {"modules": modules}, NOW)


def test_exact_mapped_inspection_requires_current_narrow_batch_proof_not_batch_read():
    tx = Tx()
    tx.map("INSPECTION", INSPECTION, BATCH_ROW)
    result = read(tx, repo([INSPECTION]))
    item = result["inspections"][0]
    assert item["unit_id"] == UNIT and item["historical_only"] is True
    assert item["control_eligible"] is False and "created_by" not in item and "result_payload" not in item
    assert result["module_status"]["inspections"] == "OK"
    assert any("screen_legacy_batch" in sql for sql, _ in tx.calls)
    tx.batches.clear()
    assert read(tx, repo([INSPECTION]))["inspections"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"station_id": str(uuid4())},
        {"farm_managed": True},
        {"batch_id": str(uuid4())},
    ],
)
def test_batch_reassigned_or_managed_or_not_same_original_record_never_falls_back(change):
    tx = Tx()
    key = tx.map("INSPECTION", INSPECTION, BATCH_ROW)
    tx.batches[key].update(change)
    assert read(tx, repo([INSPECTION]))["inspections"] == []


def test_map_hash_drift_or_wrong_scope_goes_to_review_without_disclosing_record():
    tx = Tx()
    key = tx.map("INSPECTION", INSPECTION, BATCH_ROW)
    changed = replace(INSPECTION, revision_no=2)
    result = read(tx, repo([changed]))
    assert result["inspections"] == [] and result["module_status"]["inspections"] == "NEEDS_REVIEW"
    tx.proofs[key]["unit_id"] = str(uuid4())
    assert read(tx, repo([INSPECTION]))["module_status"]["inspections"] == "NEEDS_REVIEW"
    tx.proofs.clear()
    assert read(tx, repo([INSPECTION]))["module_status"]["inspections"] == "NO_DATA"


def test_only_original_finalized_not_cancelled_records_before_import_cutoff():
    for row in (
        replace(INSPECTION, finalized_at=None),
        replace(INSPECTION, cancelled_at=NOW),
        replace(INSPECTION, status=InspectionStatus.PENDING),
    ):
        tx = Tx()
        tx.map("INSPECTION", row, BATCH_ROW)
        assert read(tx, repo([row]))["inspections"] == []
    tx = Tx()
    key = tx.map("INSPECTION", INSPECTION, BATCH_ROW)
    tx.proofs[key]["cutoff_at"] = (NOW - timedelta(days=3)).isoformat()
    assert read(tx, repo([INSPECTION]))["module_status"]["inspections"] == "NEEDS_REVIEW"


def test_approved_current_mapped_advice_requires_its_existing_feature_permission():
    tx = Tx()
    tx.map("ADVICE", ADVICE)
    result = read(tx, repo(advices=[ADVICE]))
    assert result["advice"][0]["content"] == ADVICE.content
    assert "reviewer" not in result["advice"][0]
    tx.allowed.clear()
    assert read(tx, repo(advices=[ADVICE]))["module_status"]["advice"] == "FORBIDDEN"
    for row in (
        replace(ADVICE, review_status=AdviceStatus.REJECTED),
        replace(ADVICE, valid_until=NOW),
        replace(ADVICE, station_id=str(uuid4())),
    ):
        tx.allowed.add("iot.advice.read")
        tx.map("ADVICE", row)
        assert read(tx, repo(advices=[row]))["advice"] == []


def test_advice_paginates_all_approved_rows_and_has_finite_completeness_guard():
    tx = Tx()
    tx.map("ADVICE", ADVICE)
    calls = []

    def page(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            items=[ADVICE] if kwargs["after"] == "page2" else [],
            next_key=None if kwargs["after"] == "page2" else "page2",
        )

    # 空页带游标不是完整结果，不可继续并假装完整。
    repository = repo()
    repository.supports_phase4_keyset_pagination = True
    repository.page_advices = page
    assert read(tx, repository)["module_status"]["advice"] == "UNAVAILABLE"

    def valid_page(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            items=[ADVICE] if kwargs["after"] else [replace(ADVICE, station_id=str(uuid4()))],
            next_key=None if kwargs["after"] else "page2",
        )

    repository.page_advices = valid_page
    result = read(tx, repository)
    assert len(result["advice"]) == 1
    assert calls[-1] == {"after": "page2", "limit": 200, "review_status": AdviceStatus.APPROVED}


def test_disabled_or_underlying_iam_denied_module_is_not_global_screen_denial():
    tx = Tx()
    repository = repo()

    def denied():
        raise MetadataRepositoryError(403, "DENIED", "拒绝")

    repository.list_inspections = denied
    assert read(tx, repository)["module_status"]["inspections"] == "FORBIDDEN"
    assert read(tx, repository, modules=[])["module_status"] == {
        "inspections": "DISABLED",
        "advice": "DISABLED",
    }
