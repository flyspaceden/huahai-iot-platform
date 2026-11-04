"""逐来源实际阶段的有权提交、CAS与复核；不连接数据库或设备。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_alert_rule_center import ACTOR, UNIT, Tx

from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.stage_timeline import StageChangesSave

STATION, ENTRY, FISH, FIRST, SECOND = [uuid4() for _ in range(5)]


def past(day):
    return datetime(2026, 10, day, tzinfo=UTC)


class StageTx(Tx):
    def __init__(self, codes=(s.SPECIES_PERMISSION,)):
        super().__init__(codes, owner=False)
        self.author, self.reviewer = ACTOR, False
        self.record_id, self.cycle_id = uuid4(), uuid4()
        self.headers, self.versions = {}, []
        self.catalog = [
            {
                "standard_id": str(key),
                "species_id": str(FISH),
                "species_name": "合成鱼",
                "stage_name": name,
                "version": 1,
                "limits": [{"metric_code": 41206, "lower": "4", "upper": None}],
            }
            for key, name in ((FIRST, "合成小阶段"), (SECOND, "合成大阶段"))
        ]
        self.row = {
            "version": 3,
            "record_id": self.record_id,
            "cycle_id": self.cycle_id,
            "entries": [
                {
                    "entry_id": str(ENTRY),
                    "species_id": str(FISH),
                    "species_name": "合成鱼",
                    "standard_id": str(FIRST),
                    "active": True,
                    "origin": "MANUAL",
                    "source_label": "人工登记",
                    "source_record_id": None,
                    "arrival_at": "不作实际时间",
                }
            ],
        }

    def membership(self):
        return {"is_reviewer": self.reviewer}

    def resource(self, kind, value):
        result = super().resource(kind, value)
        return {**result, "station_id": STATION}

    def one(self, sql, params=()):
        if "FROM farm.pond_species_alerts " in sql:
            return self.row
        if "FROM farm.species_alert_standards " in sql:
            return {"version": 1, "standards": self.catalog}
        if "FROM farm.site_settings " in sql:
            return {"business_timezone": "UTC", "version": 7}
        if "FROM farm.business_records" in sql:
            return {
                "record_id": self.record_id,
                "record_kind": "POND_SPECIES_ALERTS",
                "original_author_id": self.author,
                "current_version": self.row["version"],
                "current_revision_id": uuid4(),
            }
        if "FROM farm.unit_cycles " in sql:
            return {"cycle_id": self.cycle_id}
        return None

    def all(self, sql, params=()):
        if "FROM farm.pond_source_stage_changes " in sql:
            return [
                deepcopy(row)
                | {
                    "origin": self.headers[str(row["change_id"])]["origin"],
                    "source_record_id": self.headers[str(row["change_id"])]["source_record_id"],
                    "review_state": "EXEMPT" if self.reviewer else "PENDING",
                }
                for row in self.versions
                if self.headers[str(row["change_id"])]["current_version"] == row["version"]
            ]
        if "FROM farm.species " in sql:
            return [{"species_id": FISH, "name": "合成鱼"}]
        return []

    def execute(self, sql, params=()):
        super().execute(sql, params)
        if sql.startswith("INSERT INTO farm.pond_species_alerts"):
            self.row = {
                "version": params[2],
                "cycle_id": params[3],
                "entries": deepcopy(params[4].obj),
                "record_id": params[5] or self.row["record_id"],
            }
        if sql.startswith("UPDATE farm.pond_source_stage_changes"):
            self.headers[str(params[2])]["current_version"] = params[0]

    def insert(self, table, row):
        result = super().insert(table, row)
        if table == "pond_source_stage_changes":
            self.headers[str(row["change_id"])] = deepcopy(result)
        if table == "pond_source_stage_versions":
            self.versions.append(deepcopy(result))
        return result


def body(tx, *, standard=SECOND, when=None, operation="CREATE", **changes):
    item = {"entry_id": ENTRY, "operation": operation, **changes}
    if operation != "VOID":
        item.update(standard_id=standard, active=True, precision="INSTANT", effective_at=when or past(9))
    return StageChangesSave(
        client_command_id=uuid4(),
        expected_version=tx.row["version"],
        changes=[item],
        reason="后补已发生的实际阶段",
    )


@pytest.fixture
def tx(monkeypatch):
    current = StageTx()
    monkeypatch.setattr(s, "compile_settings", lambda *_: None)
    return current


def only_selects(tx):
    return all(table.startswith("SELECT ") for table, _ in tx.writes)


def test_legacy_stage_read_is_explicit_actual_time_required_without_using_arrival_or_changed(tx):
    value = s.stage_read(tx, UNIT)
    assert value["sources"][0]["actual_stage"]["resolution"] == "ACTUAL_TIME_REQUIRED"
    assert value["timezone_version"] == 7 and value["permissions"]["can_manage_species"]
    assert tx.writes == [] and tx.versions == []


def test_stage_submit_is_immediate_pending_and_freezes_only_server_owned_time_evidence(tx):
    value = s.save_stage_changes(tx, UNIT, body(tx))
    assert value["version"] == 4 and value["review_state"] == "PENDING"
    assert tx.last_revision["kind"] == "POND_SPECIES_ALERTS" and not tx.last_revision["no_review"]
    source = value["sources"][0]
    assert source["standard_id"] == str(SECOND)
    assert source["actual_stage"]["resolution"] == "KNOWN" and source["actual_stage"]["unreviewed"]
    event = tx.versions[0]
    assert event["effective_at"] == past(9).isoformat() and event["recorded_at"] > past(9)
    assert event["protection_version"] == 4 and event["record_id"] == tx.record_id
    assert not any(table.startswith("pond_alert_events") or "outbox" in table for table, _ in tx.writes)


def test_correcting_an_earlier_change_does_not_erase_later_phase_and_void_recomputes_remaining_proof(tx):
    first = s.save_stage_changes(tx, UNIT, body(tx, when=past(9)))
    early = first["sources"][0]["changes"][0]
    second = s.save_stage_changes(tx, UNIT, body(tx, standard=FIRST, when=past(12)))
    later = next(row for row in second["sources"][0]["changes"] if row["change_id"] != early["change_id"])
    current = s.save_stage_changes(
        tx,
        UNIT,
        body(tx, when=past(8), operation="CORRECT", change_id=early["change_id"], expected_change_version=1),
    )
    assert current["sources"][0]["standard_id"] == str(FIRST)
    assert len(tx.versions) == 3 and tx.versions[0]["effective_at"] == past(9).isoformat()
    current = s.save_stage_changes(
        tx, UNIT, body(tx, operation="VOID", change_id=later["change_id"], expected_change_version=1)
    )
    assert current["sources"][0]["standard_id"] == str(SECOND)
    assert tx.versions[-1]["operation"] == "VOID" and tx.versions[-1]["effective_at"] == later["effective_at"]


def test_both_protection_and_per_change_versions_are_cas_and_preserve_input(tx):
    original = body(tx)
    value = s.save_stage_changes(tx, UNIT, original)
    prior = value["sources"][0]["changes"][0]
    with pytest.raises(FarmError) as stale:
        s.save_stage_changes(tx, UNIT, original)
    assert stale.value.code == "VERSION_CONFLICT" and len(tx.versions) == 1
    correction = body(tx, operation="CORRECT", change_id=prior["change_id"], expected_change_version=2)
    with pytest.raises(FarmError) as stale:
        s.save_stage_changes(tx, UNIT, correction)
    assert stale.value.code == "VERSION_CONFLICT" and len(tx.versions) == 1
    assert correction.changes[0].expected_change_version == 2


def test_future_and_timezone_race_fail_before_revisions_or_formal_stage_writes(tx):
    with pytest.raises(FarmError) as future:
        s.save_stage_changes(tx, UNIT, body(tx, when=datetime.now(UTC) + timedelta(days=1)))
    assert future.value.code == "STAGE_ACTUAL_TIME_IN_FUTURE" and future.value.status == 422
    dated = StageChangesSave(
        client_command_id=uuid4(),
        expected_version=3,
        reason="真实日期",
        changes=[
            {
                "entry_id": ENTRY,
                "standard_id": SECOND,
                "precision": "DATE_ONLY",
                "actual_date": past(9).date(),
                "expected_timezone_version": 6,
            }
        ],
    )
    with pytest.raises(FarmError) as conflict:
        s.save_stage_changes(tx, UNIT, dated)
    assert conflict.value.code == "STAGE_TIMEZONE_VERSION_CONFLICT"
    assert only_selects(tx) and tx.versions == [] and not hasattr(tx, "last_revision")


def test_company_standard_right_never_grants_stage_write_author_or_pond_scope(tx):
    tx.codes = {s.STANDARD_PERMISSION}
    with pytest.raises(FarmError):
        s.save_stage_changes(tx, UNIT, body(tx))
    tx.codes = {s.SPECIES_PERMISSION}
    tx.author = uuid4()
    assert not s.stage_read(tx, UNIT)["permissions"]["can_manage_species"]
    with pytest.raises(FarmError) as denied:
        s.save_stage_changes(tx, UNIT, body(tx))
    assert denied.value.code == "SCOPE_FORBIDDEN" and tx.versions == []
    tx.author = ACTOR
    with pytest.raises(FarmError) as outside:
        s.save_stage_changes(tx, uuid4(), body(tx))
    assert outside.value.code == "RESOURCE_NOT_FOUND"
    wrong_source = body(tx).model_copy(
        update={"changes": [body(tx).changes[0].model_copy(update={"entry_id": uuid4()})]}
    )
    with pytest.raises(FarmError) as outside:
        s.save_stage_changes(tx, UNIT, wrong_source)
    assert outside.value.code == "RESOURCE_NOT_FOUND" and tx.versions == []


def test_untimed_legacy_update_does_not_borrow_the_previous_actual_stage_certificate(tx):
    s.save_stage_changes(tx, UNIT, body(tx))
    assert tx.row["entries"][0]["stage_change_ids"]
    old = s.ProtectionSave(
        client_command_id=uuid4(),
        expected_version=4,
        reason="旧端没有实际日期",
        entries=[{"entry_id": ENTRY, "species_id": FISH, "standard_id": FIRST, "active": True}],
    )
    s.save(tx, UNIT, old)
    value = s.stage_read(tx, UNIT)
    assert value["sources"][0]["actual_stage"]["resolution"] == "ACTUAL_TIME_REQUIRED"
    assert len(tx.versions) == 1 and tx.last_revision["no_review"] is False


def test_stage_row_limit_is_explicit_not_a_partial_complete_history(tx):
    tx.all = lambda *_: [{"entry_id": ENTRY}] * 2001
    with pytest.raises(FarmError, match="截断"):
        s.stage_read(tx, UNIT)


def test_production_stage_uses_actual_occurred_time_only_for_this_revision_sources(tx):
    record, revision_id = uuid4(), uuid4()
    source = {**tx.row["entries"][0], "origin": "PRODUCTION", "source_record_id": str(record)}
    revision = {
        "record_id": record,
        "revision_id": revision_id,
        "occurred_at": past(9),
        "operation": "CREATE",
    }
    pending = s._production_stage_changes(tx, UNIT, [source], revision)
    assert len(pending) == 1 and pending[0]["effective_at"] == past(9).isoformat()
    assert pending[0]["origin"] == "PRODUCTION" and pending[0]["recorded_at"] > past(9)
    s._write_stage_changes(tx, pending, revision, 4, record, "生产实际时间", "PRODUCTION_OCCURRED_AT")
    assert tx.versions[0]["record_id"] == record and tx.versions[0]["record_revision_id"] == revision_id
    assert tx.versions[0]["provenance"]["production_basis"]["occurred_at"] == past(9).isoformat()
    assert s._production_stage_changes(tx, UNIT, [source], {**revision, "record_id": uuid4()}) == []
    assert not hasattr(tx, "last_revision")  # 复用原生产修订，不生成NONE或新造现场记录。


def test_transfer_initial_time_is_transfer_actual_time_not_original_intake_arrival(tx):
    transfer = uuid4()
    source = {
        **tx.row["entries"][0],
        "origin": "PRODUCTION",
        "source_record_id": str(uuid4()),
        "last_transfer_record_id": str(transfer),
        "arrival_at": past(1).isoformat(),
    }
    pending = s._production_stage_changes(
        tx,
        UNIT,
        [source],
        {
            "record_id": transfer,
            "revision_id": uuid4(),
            "occurred_at": past(12),
            "operation": "CREATE",
        },
    )
    assert pending[0]["origin"] == "TRANSFER" and pending[0]["effective_at"] == past(12).isoformat()


def test_unrelated_production_correction_does_not_overwrite_manually_corrected_initial_stage(tx):
    record = uuid4()
    source = {**tx.row["entries"][0], "origin": "PRODUCTION", "source_record_id": str(record)}
    revision = {"record_id": record, "revision_id": uuid4(), "occurred_at": past(9), "operation": "CREATE"}
    pending = s._production_stage_changes(tx, UNIT, [source], revision)
    s._write_stage_changes(tx, pending, revision, 4, record, "初始依据", "PRODUCTION_OCCURRED_AT")
    prior = tx.versions[0]
    corrected = {
        **prior,
        "version": 2,
        "operation": "CORRECT",
        "effective_at": past(8).isoformat(),
        "lower_bound": past(8).isoformat(),
        "upper_bound": past(8).isoformat(),
    }
    tx.versions.append(corrected)
    tx.headers[str(prior["change_id"])]["current_version"] = 2
    # 数量等无关更正没有改变生产实际时间/初始阶段，不覆盖人工已更正的时间线。
    assert (
        s._production_stage_changes(
            tx, UNIT, [source], {**revision, "revision_id": uuid4(), "operation": "CORRECT"}
        )
        == []
    )
    changed_basis = s._production_stage_changes(tx, UNIT, [source], {**revision, "occurred_at": past(7)})
    assert changed_basis[0]["version"] == 3 and changed_basis[0]["effective_at"] == past(7).isoformat()
    assert tx.versions[0]["effective_at"] == past(9).isoformat()


def test_sync_production_stores_stage_with_original_production_revision_and_current_source_marker(
    tx, monkeypatch
):
    record = uuid4()
    source = {
        **tx.row["entries"][0],
        "origin": "PRODUCTION",
        "source_record_id": str(record),
        "arrival_at": past(9).isoformat(),
        "manual_override": False,
    }
    original_all = tx.all

    def query(sql, params=()):
        if "FROM farm.unit_cycles c " in sql:
            return [{"unit_id": UNIT, "cycle_id": tx.cycle_id, "state": "OPEN"}]
        if sql.startswith("SELECT * FROM farm.pond_species_alerts"):
            return [{**tx.row, "unit_id": UNIT}]
        return original_all(sql, params)

    tx.all = query
    monkeypatch.setattr(s, "source_contexts", lambda _: ({str(tx.cycle_id): {str(record): source}}, {}))
    revision = {"record_id": record, "revision_id": uuid4(), "occurred_at": past(9), "operation": "CREATE"}
    s.sync_production(tx, revision)
    assert tx.row["entries"][0]["stage_timing_state"] == "KNOWN"
    assert tx.row["entries"][0]["stage_change_ids"][0]["version"] == 1
    assert tx.versions[0]["record_revision_id"] == revision["revision_id"]
    assert tx.versions[0]["protection_version"] == 4 and not hasattr(tx, "last_revision")


def test_revoked_physical_source_cannot_present_its_stage_certificate_as_available(tx):
    s.save_stage_changes(tx, UNIT, body(tx))
    tx.row["entries"][0]["source_issue"] = "SOURCE_REVOKED"
    assert s.stage_read(tx, UNIT)["sources"][0]["actual_stage"]["resolution"] == "SOURCE_UNAVAILABLE"


def test_explicit_actual_time_can_resolve_only_the_same_untimed_legacy_phase_server_side(tx):
    s.save_stage_changes(tx, UNIT, body(tx, standard=FIRST))
    proof = tx.versions[0]["provenance"]["resolves_untimed"]
    assert proof == {"through_protection_version": 3, "standard_id": str(FIRST), "active": True}
    tx = StageTx()
    s.save_stage_changes(tx, UNIT, body(tx, standard=SECOND))
    assert "resolves_untimed" not in tx.versions[0]["provenance"]


def test_stage_necessary_standard_options_are_only_identity_and_stage_metadata(tx):
    assert tx.permissions() == {s.SPECIES_PERMISSION}
    value = s.stage_read(tx, UNIT)
    assert value["standard_options"] == [
        {key: standard[key] for key in ("standard_id", "species_id", "stage_name")} for standard in tx.catalog
    ]
    assert all(
        "limits" not in standard and "version" not in standard for standard in value["standard_options"]
    )
    assert not value["permissions"]["can_manage_standards"] and tx.writes == []
