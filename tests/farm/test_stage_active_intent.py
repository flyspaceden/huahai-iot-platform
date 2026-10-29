"""实际阶段仍可启停；新增意图不改变旧命令摘要或实际日期。"""

from uuid import uuid4

import pytest
from test_alert_rule_center import UNIT
from test_alert_rule_history import at as history_at
from test_alert_rule_history import bundle as history_bundle
from test_source_stage_facade import ENTRY, SECOND, StageTx, past
from test_stage_timeline import ADULT, FRY, at, event, resolve

from huahai_iot_farm import alert_rule_history as h
from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.cycle_lifecycle import restored_protection
from huahai_iot_farm.repository import digest
from huahai_iot_farm.stage_timeline import StageChangesSave


@pytest.mark.parametrize(
    "kind,active,known",
    [
        ("NULL_KEEP", True, True),
        ("ENUM_STOP", False, True),
        ("POINTER_STOP", False, True),
        ("LEGACY_UNKNOWN", False, False),
        ("OTHER_STAGE_SOURCE", True, True),
        ("OWN_STAGE_NULL", True, True),
    ],
)
def test_restoration_history_query_uses_actual_immutable_schema_without_revision_payload(
    monkeypatch,
    kind,
    active,
    known,
):
    import json
    import sqlite3

    tx = StageTx()
    unit, cycle, org, source_record = map(str, [UNIT, tx.cycle_id, tx.org, uuid4()])
    entry = {**tx.row["entries"][0], "origin": "PRODUCTION", "source_record_id": source_record}
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        ATTACH DATABASE ':memory:' AS farm;
        CREATE TABLE farm.record_revisions(revision_id TEXT,organization_id TEXT,record_id TEXT);
        CREATE TABLE farm.business_records(record_id TEXT,organization_id TEXT,record_kind TEXT);
        CREATE TABLE farm.pond_species_alert_versions(organization_id TEXT,unit_id TEXT,version INTEGER,
            cycle_id TEXT,entries TEXT,revision_id TEXT);
        CREATE TABLE farm.pond_source_stage_versions(organization_id TEXT,unit_id TEXT,entry_id TEXT,
            record_revision_id TEXT);
    """)
    revision, record = str(uuid4()), str(uuid4())
    db.execute("INSERT INTO farm.record_revisions VALUES(?,?,?)", (revision, org, record))
    db.execute("INSERT INTO farm.business_records VALUES(?,?,?)", (record, org, "POND_SPECIES_ALERTS"))
    snapshot = {**entry, "active": False}
    if kind in {"NULL_KEEP", "OWN_STAGE_NULL"}:
        snapshot["active_intent"] = None
    elif kind == "ENUM_STOP":
        snapshot["active_intent"] = "DEACTIVATE"
    elif kind == "POINTER_STOP":
        snapshot.update(manual_active_intent="DEACTIVATE", manual_active_intent_revision_id=revision)
    for version, saved in [(2, entry), (3, snapshot)]:
        db.execute(
            "INSERT INTO farm.pond_species_alert_versions VALUES(?,?,?,?,?,?)",
            (org, unit, version, cycle, json.dumps([saved]), revision),
        )
    if kind in {"OTHER_STAGE_SOURCE", "OWN_STAGE_NULL"}:
        db.execute(
            "INSERT INTO farm.pond_source_stage_versions VALUES(?,?,?,?)",
            (org, unit, entry["entry_id"] if kind == "OWN_STAGE_NULL" else str(uuid4()), revision),
        )

    def rows(query, params):
        query = query.replace("%s", "?").replace("sv.entry_id::text", "sv.entry_id")
        query = query.replace("ARRAY(SELECT sv.entry_id", "(SELECT json_group_array(sv.entry_id)")
        result = [dict(row) for row in db.execute(query, tuple(map(str, params)))]
        for row in result:
            for key in ["entries", "stage_entry_ids"]:
                if key in row:
                    row[key] = json.loads(row[key])
        return result

    tx._restored_transfer_cycles = {
        cycle: {"before_context": {"species_protection": {"version": 2, "cycle_id": cycle}}}
    }
    tx.resource = lambda *_: {"unit_id": unit}
    tx.one = lambda query, params=(): next(iter(rows(query, params)), None)
    tx.all = rows
    monkeypatch.setattr(s, "_stage_rows", lambda *_: [])
    result = restored_protection(tx, unit, cycle, [entry])[entry["entry_id"]]
    assert result["active"] is active and result["known"] is known
    db.close()


def command(tx, *, active=True, intent="MISSING", operation="CREATE", previous=None):
    change = {
        "entry_id": ENTRY,
        "standard_id": SECOND,
        "active": active,
        "precision": "INSTANT",
        "effective_at": past(9),
        "operation": operation,
    }
    if previous:
        change.update(change_id=previous["change_id"], expected_change_version=previous["version"])
    if intent != "MISSING":
        change["active_intent"] = intent
    return StageChangesSave(
        client_command_id=uuid4(), expected_version=tx.row["version"], changes=[change], reason="核对实际阶段"
    )


@pytest.mark.parametrize("operation", ["CREATE", "CORRECT"])
def test_stage_missing_intent_preserves_each_legacy_nested_dump_and_digest(operation):
    tx = StageTx()
    previous = {"change_id": uuid4(), "version": 3} if operation == "CORRECT" else None
    old = command(tx, active=False, operation=operation, previous=previous)
    expected = {
        "client_command_id": str(old.client_command_id),
        "expected_version": 3,
        "reason": "核对实际阶段",
        "changes": [
            {
                "precision": "INSTANT",
                "effective_at": past(9).isoformat().replace("+00:00", "Z"),
                "actual_date": None,
                "expected_timezone_version": None,
                "entry_id": str(ENTRY),
                "standard_id": str(SECOND),
                "active": False,
                "operation": operation,
                "change_id": str(previous["change_id"]) if previous else None,
                "expected_change_version": previous["version"] if previous else None,
            }
        ],
    }
    assert old.model_dump(mode="json") == expected
    assert digest(old.model_dump(mode="json")) == digest(expected)
    assert "active_intent" not in old.changes[0].model_dump()
    keep = command(tx, active=False, intent=None, operation=operation, previous=previous)
    assert keep.model_dump(mode="json")["changes"][0]["active_intent"] is None


@pytest.mark.parametrize("intent,active", [("ACTIVATE", True), ("DEACTIVATE", False)])
def test_stage_explicit_intent_matches_active_and_void_keeps_old_contract(intent, active):
    tx = StageTx()
    assert command(tx, intent=intent, active=active).changes[0].active_intent == intent
    with pytest.raises(ValueError):
        command(tx, intent=intent, active=not active)
    with pytest.raises(ValueError):
        StageChangesSave(
            client_command_id=uuid4(),
            expected_version=3,
            reason="撤销原变化",
            changes=[
                {
                    "entry_id": ENTRY,
                    "operation": "VOID",
                    "change_id": uuid4(),
                    "expected_change_version": 1,
                    "active_intent": None,
                }
            ],
        )


@pytest.mark.parametrize("operation", ["CREATE", "CORRECT"])
@pytest.mark.parametrize(
    "intent,submitted,expected",
    [
        (None, False, True),
        ("DEACTIVATE", False, False),
        ("ACTIVATE", True, True),
        ("MISSING", False, False),
    ],
)
def test_stage_save_keeps_untouched_active_but_preserves_real_and_legacy_switch(
    monkeypatch,
    operation,
    intent,
    submitted,
    expected,
):
    tx = StageTx()
    monkeypatch.setattr(s, "compile_settings", lambda *_: None)
    previous = None
    if operation == "CORRECT":
        s.save_stage_changes(tx, UNIT, command(tx))
        previous = tx.versions[-1]
    body = command(tx, active=submitted, intent=intent, operation=operation, previous=previous)
    original = body.model_dump(mode="json")
    result = s.save_stage_changes(tx, UNIT, body)
    assert result["sources"][0]["active"] is expected
    assert tx.versions[-1]["active"] is expected
    assert tx.versions[-1]["effective_at"] == past(9).isoformat()
    assert body.model_dump(mode="json") == original
    provenance = tx.versions[-1]["provenance"]
    if intent == "MISSING":
        assert "active_intent" not in provenance
    else:
        assert provenance["active_intent"] == intent


@pytest.mark.parametrize("earlier_active", [True, False])
def test_null_stage_history_ignores_paused_snapshot_and_keeps_prior_actual_source_state(earlier_active):
    first = {**event(FRY, when=at(1)), "active": earlier_active}
    changed = {
        **event(ADULT, when=at(9)),
        "active": not earlier_active,
        "provenance": {"active_intent": None},
    }
    result = resolve([first, changed], at(10))
    assert result["standard_id"] == str(ADULT) and result["active"] is earlier_active
    assert result["resolution"] == ("KNOWN" if earlier_active else "INACTIVE")
    assert result["versions"] == [
        {"change_id": str(changed["change_id"]), "version": 1},
        {"change_id": str(first["change_id"]), "version": 1},
    ]


def test_null_stage_with_no_source_state_evidence_does_not_claim_fish_absent_or_present():
    changed = {**event(ADULT, when=at(9)), "active": False, "provenance": {"active_intent": None}}
    result = resolve([changed], at(10))
    assert result["resolution"] == "ACTUAL_TIME_REQUIRED" and result["active"] is None


def test_stage_history_get_preserves_explicit_null_and_legacy_missing_without_schema_column(monkeypatch):
    tx = StageTx()
    monkeypatch.setattr(s, "compile_settings", lambda *_: None)
    s.save_stage_changes(tx, UNIT, command(tx))
    s.save_stage_changes(tx, UNIT, command(tx, intent=None))
    rows = s.stage_read(tx, UNIT)["sources"][0]["changes"]
    assert "active_intent" not in rows[0]
    assert rows[1]["active_intent"] is None
    assert tx.versions[0]["provenance"].get("active_intent", "MISSING") == "MISSING"
    assert tx.versions[1]["provenance"]["active_intent"] is None


def test_null_during_cycle_pause_keeps_current_pause_without_inventing_past_source_removal(monkeypatch):
    tx = StageTx()
    monkeypatch.setattr(s, "compile_settings", lambda *_: None)
    s.save_stage_changes(tx, UNIT, command(tx))
    tx.row["entries"][0]["active"] = False
    current = command(tx, active=False, intent=None)
    current.changes[0].effective_at = past(12)
    result = s.save_stage_changes(tx, UNIT, current)
    assert result["sources"][0]["active"] is False
    assert tx.versions[-1]["active"] is False
    assert result["sources"][0]["actual_stage"]["active"] is True


def test_history_rule_context_uses_prior_state_with_latest_phase_not_null_paused_boolean():
    data = history_bundle()
    data["rows"]["stages"][1].update(active=False, provenance={"active_intent": None})
    data["rows"]["protection"][1]["entries"][0]["active"] = False
    result = h.context_at(data, history_at(10))
    assert result["state"] == "READY" and result["applicability"] == "TRUE"
    assert result["sources"][0]["active"] is True
    assert result["sources"][0]["standard_id"] == data["rows"]["stages"][1]["standard_id"]


@pytest.mark.parametrize(
    "kind,active,known",
    [
        ("DEACTIVATE_THEN_KEEP", False, True),
        ("CORRECT_TO_KEEP", True, True),
        ("VOID", True, True),
        ("LEGACY_UNKNOWN", False, False),
        ("EARLIER_ACTIVATE", False, True),
    ],
)
def test_restore_uses_only_current_actual_stage_intents_not_superseded_or_voided_versions(
    monkeypatch,
    kind,
    active,
    known,
):
    tx = StageTx()
    source = {**tx.row["entries"][0], "origin": "PRODUCTION", "source_record_id": str(uuid4())}
    current = {**source, "active": False, "standard_id": str(SECOND)}
    cycle, unit = tx.cycle_id, UNIT
    tx._restored_transfer_cycles = {
        str(cycle): {"before_context": {"species_protection": {"version": 3, "cycle_id": str(cycle)}}}
    }
    previous, later = uuid4(), uuid4()
    row = {
        "unit_id": unit,
        "entry_id": source["entry_id"],
        "change_id": previous,
        "version": 1,
        "operation": "CREATE",
        "standard_id": SECOND,
        "active": False,
        "precision": "INSTANT",
        "lower_bound": past(9),
        "upper_bound": past(9),
        "recorded_at": past(10),
        "protection_version": 4,
        "origin": "MANUAL",
        "provenance": {"active_intent": "DEACTIVATE"},
    }
    stage_rows = [row]
    if kind in {"CORRECT_TO_KEEP", "VOID"}:
        stage_rows = [
            {
                **row,
                "version": 2,
                "protection_version": 5,
                "operation": "VOID" if kind == "VOID" else "CORRECT",
                "provenance": {"active_intent": None},
            }
        ]
    if kind == "LEGACY_UNKNOWN":
        stage_rows[0]["provenance"] = {}
    if kind == "EARLIER_ACTIVATE":
        stage_rows.append(
            {
                **row,
                "change_id": later,
                "lower_bound": past(8),
                "upper_bound": past(8),
                "protection_version": 5,
                "active": True,
                "provenance": {"active_intent": "ACTIVATE"},
            }
        )
    history = [
        {
            "version": 4,
            "entries": [{**current, "active_intent": "DEACTIVATE"}],
            "revision_id": uuid4(),
            "stage_entry_ids": [source["entry_id"]],
        },
        {
            "version": 5,
            "entries": [{**current, "active_intent": None}],
            "revision_id": uuid4(),
            "stage_entry_ids": [source["entry_id"]],
        },
    ]
    monkeypatch.setattr(s, "_stage_rows", lambda *_: stage_rows)
    tx.resource = lambda *_args: {"unit_id": unit}
    tx.one = lambda *_args: {"entries": [source]}
    tx.all = lambda *_args: history
    result = restored_protection(tx, unit, cycle, [source])[source["entry_id"]]
    assert result["active"] is active and result["known"] is known
    assert result["entry"]["standard_id"] == str(SECOND)


@pytest.mark.parametrize(
    "stop_kind,expected,known",
    [
        ("VOIDED", True, True),
        ("STILL_VALID", False, True),
        ("LEGACY_UNKNOWN", False, False),
        ("WRONG_SOURCE", False, False),
        ("MISSING_BASIS", False, False),
        ("PAUSED_BASIS", False, False),
        ("VOIDED_WITH_POINTER", True, True),
        ("CONFIG_STOP_AFTER", False, True),
        ("LEGACY_VOIDED", False, False),
    ],
)
def test_pre_void_manual_stop_revocation_restores_current_valid_production_source(
    monkeypatch,
    stop_kind,
    expected,
    known,
):
    tx = StageTx()
    source_record, start_id, stop_id = uuid4(), uuid4(), uuid4()
    stop_revision = uuid4()
    source = {**tx.row["entries"][0], "origin": "PRODUCTION", "source_record_id": str(source_record)}
    before = {
        **source,
        "active": False,
        "manual_active_intent": "DEACTIVATE",
        "stage_change_ids": [{"change_id": str(stop_id), "version": 1}],
    }
    if stop_kind in {"LEGACY_UNKNOWN", "LEGACY_VOIDED"}:
        before.pop("manual_active_intent")
    if stop_kind in {"VOIDED_WITH_POINTER", "CONFIG_STOP_AFTER"}:
        before["manual_active_intent_revision_id"] = str(
            stop_revision if stop_kind == "VOIDED_WITH_POINTER" else uuid4()
        )
    tx._restored_transfer_cycles = {
        str(tx.cycle_id): {
            "before_context": {"species_protection": {"version": 4, "cycle_id": str(tx.cycle_id)}}
        }
    }
    base = {
        "unit_id": UNIT,
        "entry_id": source["entry_id"],
        "version": 1,
        "operation": "CREATE",
        "standard_id": SECOND,
        "active": True,
        "precision": "INSTANT",
        "lower_bound": past(1),
        "upper_bound": past(1),
        "recorded_at": past(2),
        "protection_version": 2,
    }
    start = {
        **base,
        "change_id": start_id,
        "origin": "PRODUCTION",
        "source_record_id": source_record,
        "provenance": {
            "production_basis": {
                "record_id": str(source_record),
                "active": True,
                "occurred_at": past(1).isoformat(),
                "standard_id": str(SECOND),
            }
        },
    }
    stop = {
        **base,
        "change_id": stop_id,
        "origin": "MANUAL",
        "active": False,
        "lower_bound": past(9),
        "upper_bound": past(9),
        "recorded_at": past(10),
        "protection_version": 3,
        "provenance": {"active_intent": "DEACTIVATE"},
    }
    if stop_kind in {
        "VOIDED",
        "WRONG_SOURCE",
        "MISSING_BASIS",
        "PAUSED_BASIS",
        "VOIDED_WITH_POINTER",
        "CONFIG_STOP_AFTER",
        "LEGACY_VOIDED",
    }:
        stop.update(version=2, operation="VOID", protection_version=6)
    elif stop_kind == "LEGACY_UNKNOWN":
        stop["provenance"] = {}
    if stop_kind == "WRONG_SOURCE":
        start["source_record_id"] = uuid4()
    elif stop_kind == "MISSING_BASIS":
        start["provenance"] = {}
    elif stop_kind == "PAUSED_BASIS":
        start["active"] = False
        start["provenance"]["production_basis"]["active"] = False
    monkeypatch.setattr(s, "_stage_rows", lambda *_: [start, stop])
    tx.resource = lambda *_args: {"unit_id": UNIT}
    tx.one = lambda query, *_args: (
        {"record_revision_id": stop_revision, "provenance": {"active_intent": "DEACTIVATE"}}
        if "pond_source_stage_versions" in query
        else {"entries": [before]}
    )
    tx.all = lambda *_args: []
    result = restored_protection(tx, UNIT, tx.cycle_id, [source])[source["entry_id"]]
    assert result["active"] is expected and result["known"] is known
