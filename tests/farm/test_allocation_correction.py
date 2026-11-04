"""单笔分料更正：纯逻辑边界，不连接任何数据库。"""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from huahai_iot_farm import models as m
from huahai_iot_farm import warehouse
from huahai_iot_farm.repository import FarmError, Tx, digest
from huahai_iot_farm.service import FarmService

NOW = datetime(2026, 10, 31, 9, tzinfo=UTC)


def allocation_body(**changes):
    return {
        "client_command_id": str(uuid4()),
        "occurred_at": NOW.isoformat(),
        "note": "更正分料",
        "issue_line_id": str(uuid4()),
        "source_binding_revision_id": str(uuid4()),
        "allocations": [{"unit_id": str(uuid4()), "quantity_kg": "30"}],
        **changes,
    }


def correction(**changes):
    return m.Correction(client_command_id=uuid4(), expected_version=1, reason="现场核对", **changes)


def test_legacy_correction_has_unchanged_canonical_payload():
    identity = str(uuid4())
    previous = {
        "client_command_id": identity,
        "expected_version": 1,
        "reason": "现场核对",
        "mode": "REPLACE",
        "production": None,
        "inventory": None,
        "append_asset_ids": [],
    }
    for body in [m.Correction(**previous), m.Correction(**previous, allocation=None)]:
        assert body.model_dump(mode="json") == previous
        assert digest(body.model_dump(mode="json")) == digest(previous)


def test_allocation_correction_accepts_one_frozen_source_and_rejects_multiple_targets():
    body = allocation_body()
    parsed = correction(allocation=body)
    assert str(parsed.allocation.source_binding_revision_id) == body["source_binding_revision_id"]
    assert parsed.model_dump(mode="json")["allocation"] == m.MaterialAllocation(**body).model_dump(
        mode="json"
    )
    with pytest.raises(ValidationError):
        correction(allocation={**body, "allocations": body["allocations"] * 2})
    with pytest.raises(ValidationError):
        correction(allocation={**body, "occurred_at": "2026-10-31T09:00:00"})
    with pytest.raises(ValidationError):
        correction(allocation={**body, "allocations": [{**body["allocations"][0], "quantity_kg": "0"}]})


class AllocationTx:
    def __init__(self, body):
        self.org, self.actor, self.group, self.station, self.record = [uuid4() for _ in range(5)]
        self.issue = {
            "line_id": body.issue_line_id,
            "revision_id": body.source_binding_revision_id,
            "document_type": "ISSUE",
            "recipient_group_id": self.group,
            "recipient_unit_id": None,
            "lot_id": uuid4(),
        }
        self.body, self.writes, self.required, self.resources = body, [], [], []
        self.prior_issue, self.older_issue = uuid4(), uuid4()
        self.old = {
            "record_kind": "ALLOCATION",
            "record_id": self.record,
            "current_revision_id": uuid4(),
            "current_version": 1,
        }
        self.history = [
            {"source_issue_line_id": self.prior_issue},
            {"source_issue_line_id": self.older_issue},
        ]
        self.at_group = self.group

    def require(self, permission):
        self.required.append(permission)

    def execute(self, sql, params=()):
        assert "pg_advisory_xact_lock" in sql

    def one(self, sql, params=()):
        if "pg_attribute" in sql:
            return {"ready": True}
        if "inventory_line_versions" in sql:
            return self.issue
        if "management_groups" in sql:
            return {"group_id": self.group, "station_id": self.station}
        if "unit_group_at" in sql:
            assert params[1] == self.body.occurred_at
            return {"group_id": self.at_group}
        raise AssertionError(sql)

    def all(self, sql, params=()):
        if "source_issue_line_id FROM farm.material_allocations" in sql:
            assert self.record in params
            return self.history
        if "record_discrepancies" in sql:
            return []
        raise AssertionError(sql)

    def resource(self, kind, identity):
        self.resources.append((kind, identity))
        assert kind == "unit"
        return {"unit_id": identity, "station_id": self.station}

    def new_revision(self, kind, when, payload, **options):
        self.revision_options = options
        self.revision_payload = payload
        assert kind == "ALLOCATION" and when == self.body.occurred_at
        return options.get("record_id") or self.record, {"revision_id": uuid4(), "revision_no": 2}

    def insert(self, table, values):
        self.writes.append((table, deepcopy(values)))

    def finish(self, identity, revision):
        return {"record_id": identity, "revision_id": revision["revision_id"], "revision": 2}


def test_correction_preserves_id_frozen_source_and_rechecks_every_historical_issue(monkeypatch):
    body = m.MaterialAllocation(**allocation_body())
    tx = AllocationTx(body)
    old = deepcopy(tx.old)
    checked = []
    monkeypatch.setattr(warehouse, "destination_checks", lambda _tx, _revision, line: checked.append(line))
    response = warehouse.allocate(tx, body, old=tx.old, reason="更正现场分料")
    assert response["record_id"] == tx.record and response["revision"] == 2
    assert tx.revision_options["old"] == old and tx.old == old
    assert tx.revision_options["operation"] == "CORRECT"
    assert tx.revision_options["reason"] == "更正现场分料"
    assert tx.revision_options["record_id"] == tx.record
    assert tx.revision_payload["source_binding_revision_id"] == str(body.source_binding_revision_id)
    assert tx.required == ["allocations.create"]
    assert len(tx.writes) == 1 and tx.writes[0][0] == "material_allocations"
    row = tx.writes[0][1]
    assert row["allocation_id"] == tx.record
    assert row["source_binding_revision_id"] == body.source_binding_revision_id
    assert row["source_issue_line_id"] == body.issue_line_id and row["lot_id"] == tx.issue["lot_id"]
    assert row["to_unit_id"] == body.allocations[0].unit_id and row["quantity_kg"] == Decimal("30")
    assert set(checked) == {body.issue_line_id, tx.prior_issue, tx.older_issue}
    assert tx.resources == [("unit", body.allocations[0].unit_id)]


@pytest.mark.parametrize("invalid", ["kind", "many", "historical_group"])
def test_correction_rejects_wrong_type_multiple_rows_and_wrong_historical_group(monkeypatch, invalid):
    body = m.MaterialAllocation(**allocation_body())
    tx = AllocationTx(body)
    if invalid == "kind":
        tx.old["record_kind"] = "ISSUE"
    elif invalid == "many":
        body.allocations *= 2
    else:
        tx.at_group = uuid4()
    monkeypatch.setattr(warehouse, "destination_checks", lambda *_: None)
    with pytest.raises(FarmError):
        warehouse.allocate(tx, body, old=tx.old, reason="更正")
    assert tx.writes == []


def test_create_keeps_original_batch_response_and_does_not_create_warehouse_entries(monkeypatch):
    body = m.MaterialAllocation(**allocation_body())
    tx = AllocationTx(body)
    monkeypatch.setattr(warehouse, "destination_checks", lambda *_: None)
    result = warehouse.allocate(tx, body)
    assert len(result["records"]) == 1
    assert all(table == "material_allocations" for table, _ in tx.writes)
    assert not tx.revision_options.get("old")


class SummaryTx:
    def __init__(self):
        self.org, self.issue_id, self.issue_revision, self.lot = [uuid4() for _ in range(4)]
        self.a, self.b, self.allocation, self.old_revision, self.new_revision = [uuid4() for _ in range(5)]
        self.issue = {
            "line_id": self.issue_id,
            "revision_id": self.issue_revision,
            "lot_id": self.lot,
            "recipient_group_id": uuid4(),
            "recipient_unit_id": None,
            "from_warehouse_id": uuid4(),
            "quantity_kg": Decimal(100),
        }
        self.old = {
            "allocation_id": self.allocation,
            "revision_id": self.old_revision,
            "source_binding_revision_id": self.issue_revision,
            "to_unit_id": self.a,
            "quantity_kg": Decimal(30),
        }
        self.current = {**self.old, "revision_id": self.new_revision, "to_unit_id": self.b}
        self.uses = [
            {"source_binding_revision_id": self.issue_revision, "unit_id": self.a, "quantity_kg": Decimal(10)}
        ]
        self.returns = [
            {
                "return_issue_revision_id": self.issue_revision,
                "return_allocation_id": self.allocation,
                "return_allocation_revision_id": self.old_revision,
                "quantity_kg": Decimal(5),
            }
        ]

    def one(self, sql, params=()):
        return self.issue

    def all(self, sql, params=()):
        if "material_allocations a JOIN" in sql:
            return [self.current]
        if "material_uses u JOIN" in sql:
            return self.uses
        if "return_issue_line_id" in sql:
            return self.returns
        if "revision_id=ANY" in sql:
            return [self.issue]
        if "SELECT * FROM farm.material_allocations" in sql:
            return [self.old, self.current]
        raise AssertionError(sql)


def test_old_pond_return_is_counted_once_by_its_frozen_allocation_revision():
    tx = SummaryTx()
    result = warehouse.summary(tx, tx.issue_id)
    units = {row["unit_id"]: row for row in result["units"]}
    assert units[tx.a]["returned_kg"] == 5 and units[tx.a]["used_kg"] == 10
    assert units[tx.a]["unused_kg"] == -15
    assert units[tx.b]["received_kg"] == 30
    assert units[tx.b]["returned_kg"] == 0 and units[tx.b]["unused_kg"] == 30
    assert result["returned_kg"] == 5 and result["unused_kg"] == 85


def test_original_payload_exposes_only_one_current_frozen_allocation():
    record_id, revision_id, issue_id, binding, unit = [uuid4() for _ in range(5)]
    row = {
        "source_issue_line_id": issue_id,
        "source_binding_revision_id": binding,
        "to_unit_id": unit,
        "quantity_kg": Decimal("23.000"),
        "note": "现场更正",
    }

    class PayloadTx:
        org = uuid4()

        def one(self, sql, params=()):
            if "record_revisions" in sql:
                return {"occurred_at": NOW}
            if "material_allocations" in sql:
                assert revision_id in params
                return row
            return None

    output = FarmService.original_payload(
        None,
        PayloadTx(),
        {"record_id": record_id, "current_revision_id": revision_id, "record_kind": "ALLOCATION"},
    )
    parsed = m.AllocationCorrection.model_validate(output)
    assert parsed.issue_line_id == issue_id and parsed.source_binding_revision_id == binding
    assert parsed.allocations[0].unit_id == unit and parsed.allocations[0].quantity_kg == "23.000"
    assert parsed.note == "现场更正"


def test_full_record_access_checks_all_historical_ponds_not_random_first_revision():
    record, actor, a, b = [uuid4() for _ in range(4)]

    class ScopeTx:
        org = uuid4()

        def require(self, _):
            pass

        def permissions(self):
            return {"inventory.read"}

        def one(self, sql, params=()):
            if "business_records" in sql:
                return {
                    "record_kind": "ALLOCATION",
                    "record_id": record,
                    "original_author_id": actor,
                    "operation": "CORRECT",
                }
            if "material_allocations" in sql:
                return {"to_unit_id": a}
            raise AssertionError(sql)

        def all(self, sql, params=()):
            assert "organization_id" in sql and self.org in params
            return [{"to_unit_id": a}, {"to_unit_id": b}]

        def resource(self, kind, identity):
            assert kind == "unit"
            if identity == b:
                raise FarmError("SCOPE_FORBIDDEN", "当前没有该塘权限", 403)

    with pytest.raises(FarmError, match="当前没有该塘权限"):
        Tx.record(ScopeTx(), record)


def test_service_correction_replays_original_uuid_without_applying_again(monkeypatch):
    from huahai_iot_farm.repository import serializable

    record_id = uuid4()

    class CommandTx:
        command = Tx.command
        org, actor = uuid4(), uuid4()
        receipt = None
        version = 1
        calls = 0
        linked = []
        required = []

        def require(self, permission):
            self.required.append(permission)

        def execute(self, sql, params=()):
            assert "pg_advisory_xact_lock" in sql

        def one(self, sql, params=()):
            assert "command_receipts" in sql
            return self.receipt

        def all(self, sql, params=()):
            assert "command_records" in sql
            return self.linked

        def insert(self, table, row):
            if table == "command_receipts":
                self.receipt = {**row, "response": row["response"].obj}
            else:
                assert table == "command_records"
                self.linked.append(row)

        def record(self, identity, lock=False, edit=False):
            assert str(identity) == str(record_id) and edit
            return {
                "record_kind": "ALLOCATION",
                "record_id": record_id,
                "current_version": self.version,
                "operation": "CREATE",
            }

    tx = CommandTx()

    def apply(current, body, *, old, reason):
        assert current is tx and old["record_id"] == record_id and reason == "现场核对"
        tx.calls += 1
        tx.version += 1
        return {"record_id": record_id, "revision": tx.version, "revision_id": uuid4()}

    monkeypatch.setattr(warehouse, "allocate", apply)
    body = correction(allocation=allocation_body())
    response = FarmService.correction(None, tx, record_id, body)
    repeated = FarmService.correction(None, tx, record_id, body)
    assert serializable(response) | {"replayed": True} == repeated
    assert tx.calls == 1 and tx.version == 2
    assert repeated["replayed"] is True
    changed = body.model_copy(deep=True)
    changed.allocation.allocations[0].quantity_kg = "31"
    with pytest.raises(FarmError) as conflict:
        FarmService.correction(None, tx, record_id, changed)
    assert conflict.value.code == "COMMAND_PAYLOAD_CONFLICT"
    assert tx.calls == 1


@pytest.mark.parametrize("other", ["production", "inventory"])
def test_allocation_correction_cannot_mix_two_business_payloads(monkeypatch, other):
    allocation = allocation_body()
    source = {
        "production": {
            "client_command_id": str(uuid4()),
            "occurred_at": NOW.isoformat(),
            "event_type": "OBSERVATION",
            "unit_id": str(uuid4()),
        },
        "inventory": {
            "client_command_id": str(uuid4()),
            "occurred_at": NOW.isoformat(),
            "document_type": "PURCHASE",
            "lines": [{"lot_id": str(uuid4()), "quantity_kg": "2", "to_warehouse_id": str(uuid4())}],
        },
    }

    class ServiceTx:
        def command(self, route, payload, callback):
            return callback()

        def require(self, permission):
            pass

        def record(self, *args):
            return {"record_kind": "ALLOCATION", "current_version": 1, "operation": "CREATE"}

    def forbidden(*args, **kwargs):
        raise AssertionError("多种正文不得执行任何账务")

    monkeypatch.setattr(warehouse, "allocate", forbidden)
    monkeypatch.setattr(warehouse, "post", forbidden)
    monkeypatch.setattr("huahai_iot_farm.service.production.post", forbidden)
    with pytest.raises(FarmError) as failure:
        FarmService.correction(
            None, ServiceTx(), uuid4(), correction(allocation=allocation, **{other: source[other]})
        )
    assert failure.value.code == "VALIDATION_FAILED"


@pytest.mark.parametrize(("operation", "version"), [("VOID", 1), ("CORRECT", 2)])
def test_void_or_stale_revision_cannot_be_overwritten(monkeypatch, operation, version):
    class ServiceTx:
        def command(self, route, payload, callback):
            return callback()

        def require(self, permission):
            pass

        def record(self, *args):
            return {"record_kind": "ALLOCATION", "current_version": version, "operation": operation}

    monkeypatch.setattr(warehouse, "allocate", lambda *_args, **_kwargs: pytest.fail("不可覆盖旧/撤销版本"))
    with pytest.raises(FarmError) as failure:
        FarmService.correction(None, ServiceTx(), uuid4(), correction(allocation=allocation_body()))
    assert failure.value.code == "VERSION_CONFLICT" and failure.value.status == 409


def test_allocation_record_without_typed_scope_is_not_readable():
    class MissingTx:
        org = uuid4()

        def one(self, sql, params=()):
            return {"record_kind": "ALLOCATION", "operation": "CREATE"}

        def all(self, sql, params=()):
            return []

        def require(self, permission):
            pass

    with pytest.raises(FarmError) as failure:
        Tx.record(MissingTx(), uuid4())
    assert failure.value.code == "RESOURCE_NOT_FOUND"
