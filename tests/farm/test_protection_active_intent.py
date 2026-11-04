"""启停意图只认显式操作；旧missing序列化及原命令摘要保持。"""

from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from huahai_iot_farm import species_alerts as s
from huahai_iot_farm.repository import FarmError, digest


def body(entry):
    return {"client_command_id": uuid4(), "expected_version": 2, "reason": "核对来源阶段", "entries": [entry]}


def test_missing_new_intent_preserves_old_nested_dump_and_command_hash_exactly():
    entry = {"entry_id": uuid4(), "species_id": uuid4(), "standard_id": None, "active": False}
    old = body(entry)
    parsed = s.ProtectionSave(**old)
    expected = {
        **old,
        "client_command_id": str(old["client_command_id"]),
        "entries": [{**entry, "entry_id": str(entry["entry_id"]), "species_id": str(entry["species_id"])}],
    }
    assert parsed.model_dump(mode="json") == expected
    assert "active_intent" not in parsed.entries[0].model_dump()
    assert digest({"route": "pond-species-alerts:unit", "payload": parsed.model_dump(mode="json")}) == digest(
        {"route": "pond-species-alerts:unit", "payload": expected}
    )


def test_explicit_null_is_keep_and_remains_distinct_from_legacy_missing():
    entry = {"entry_id": uuid4(), "species_id": uuid4(), "active": False}
    old = body(entry)
    missing = s.ProtectionSave(**old)
    keep = s.ProtectionSave(**{**old, "entries": [{**entry, "active_intent": None}]})
    assert "active_intent" not in missing.model_dump(mode="json")["entries"][0]
    assert keep.model_dump(mode="json")["entries"][0]["active_intent"] is None
    assert digest(missing.model_dump(mode="json")) != digest(keep.model_dump(mode="json"))


@pytest.mark.parametrize("intent,active", [("ACTIVATE", True), ("DEACTIVATE", False)])
def test_explicit_active_intent_is_valid_only_when_matching_active_boolean(intent, active):
    entry = {"entry_id": uuid4(), "species_id": uuid4(), "active": active, "active_intent": intent}
    assert s.ProtectionSave(**body(entry)).entries[0].active_intent == intent
    with pytest.raises(ValueError):
        s.ProtectionSave(**body({**entry, "active": not active}))


def test_client_cannot_supply_server_active_decision_audit_pointer():
    with pytest.raises(ValueError):
        s.ProtectionSave(
            **body(
                {
                    "entry_id": uuid4(),
                    "species_id": uuid4(),
                    "active": False,
                    "manual_active_intent_revision_id": str(uuid4()),
                }
            )
        )


@pytest.mark.parametrize("active", [True, False])
def test_actual_stage_projection_keeps_source_active_and_intent_but_uses_latest_stage(monkeypatch, active):
    entry_id, standard_id = str(uuid4()), str(uuid4())
    entry = {
        "entry_id": entry_id,
        "active": active,
        "standard_id": None,
        "manual_active_intent": "DEACTIVATE" if not active else "ACTIVATE",
    }
    monkeypatch.setattr(
        s,
        "resolve_stage_at",
        lambda *_args, **_kwargs: {
            "resolution": "KNOWN",
            "versions": [],
            "standard_id": standard_id,
            "active": not active,
        },
    )
    result = s._stage_projection([entry], [], None, str(uuid4()), keep_active=True)[0]
    assert result["active"] is active and result["standard_id"] == standard_id
    assert (
        result["manual_active_intent"] == entry["manual_active_intent"] and result["manual_override"] is True
    )


@pytest.mark.parametrize(
    "intent,active",
    [
        (None, False),
        ("ACTIVATE", True),
        ("DEACTIVATE", False),
        ("MISSING", False),
    ],
)
def test_save_keeps_or_replaces_only_explicit_intent_with_server_revision_pointer(
    monkeypatch, intent, active
):
    actor, org, unit, entry_id, species, previous_revision, revision_id = [uuid4() for _ in range(7)]
    previous = {
        "entry_id": str(entry_id),
        "species_id": str(species),
        "standard_id": None,
        "active": False,
        "origin": "PRODUCTION",
        "manual_override": True,
        "manual_active_intent": "DEACTIVATE",
        "manual_active_intent_revision_id": str(previous_revision),
        "active_intent": "DEACTIVATE",
    }
    before = {"version": 4, "record_id": uuid4(), "entries": [previous]}
    captured = []

    class Tx:
        def is_company_permission_owner(self):
            return True

        def resource(self, kind, identity):
            assert kind == "unit" and identity == unit
            return {"unit_id": unit, "station_id": uuid4()}

        def command(self, _route, _body, apply):
            return apply()

    tx = Tx()
    tx.org, tx.actor = org, actor
    monkeypatch.setattr(s, "_lock", lambda *_args: None)
    monkeypatch.setattr(s, "_row", lambda *_args: before)
    monkeypatch.setattr(s, "_catalog", lambda *_args: ({}, []))
    monkeypatch.setattr(s, "options", lambda *_args: [{"species_id": str(species), "name": "原鱼种"}])
    monkeypatch.setattr(s, "validate_standard_reference", lambda *_args: None)
    monkeypatch.setattr(s, "_cycle", lambda *_args: None)
    monkeypatch.setattr(
        s,
        "_revision",
        lambda *_args, **_kwargs: (
            before["record_id"],
            {"revision_id": revision_id},
            {"review_status": "PENDING"},
        ),
    )
    monkeypatch.setattr(s, "_store", lambda _tx, _unit, _cycle, entries, *_args: captured.extend(entries))
    monkeypatch.setattr(s, "compile_settings", lambda *_args: None)
    monkeypatch.setattr(s, "read", lambda *_args: {})
    item = {"entry_id": entry_id, "species_id": species, "active": active}
    if intent != "MISSING":
        item["active_intent"] = intent
    command = s.ProtectionSave(
        client_command_id=uuid4(),
        expected_version=4,
        reason="只修改有效阶段",
        entries=[item],
    )
    original_dump = command.model_dump(mode="json")
    s.save(tx, unit, command)
    explicit = intent in {"ACTIVATE", "DEACTIVATE"}
    assert captured[0]["manual_active_intent"] == (intent if explicit else "DEACTIVATE")
    assert captured[0]["manual_active_intent_revision_id"] == str(
        revision_id if explicit else previous_revision
    )
    assert ("active_intent" in captured[0]) is (intent != "MISSING")
    if intent != "MISSING":
        assert captured[0]["active_intent"] == intent
    assert captured[0]["active"] is active and command.model_dump(mode="json") == original_dump
    if explicit:
        assert captured[0]["active_intent_state"] == "CONFIRMED"
    elif intent is None:
        contradiction = s.ProtectionSave(
            **{
                **original_dump,
                "client_command_id": str(uuid4()),
                "entries": [{**original_dump["entries"][0], "active": True}],
            }
        )
        with pytest.raises(FarmError, match="明确选择"):
            s.save(tx, unit, contradiction)


@pytest.mark.parametrize(
    "kind,expected,unknown",
    [
        ("KEEP", True, False),
        ("DEACTIVATE_THEN_KEEP", False, False),
        ("LEGACY_UNKNOWN", False, True),
        ("STAGE_ONLY", True, False),
        ("LEGACY_STAGE_UNKNOWN", False, True),
        ("PRIOR_EXPLICIT_POINTER", False, False),
        ("PRIOR_POINTER_OTHER", False, True),
        ("STAGE_OTHER_SOURCE", True, False),
    ],
)
def test_restored_current_source_uses_latest_phase_and_only_explicit_active_intent(
    monkeypatch, kind, expected, unknown
):
    org, actor, unit, cycle, entry, species, original_stage, latest_stage, source_record = [
        uuid4() for _ in range(9)
    ]
    base_entry = {
        "entry_id": str(entry),
        "species_id": str(species),
        "standard_id": str(original_stage),
        "active": True,
        "origin": "PRODUCTION",
        "source_record_id": str(source_record),
        "manual_override": True,
        "source_label": "放养来源",
        "arrival_at": "2026-10-28T20:00:00Z",
    }
    current = {
        **base_entry,
        "standard_id": str(latest_stage),
        "active": False,
        "manual_override": kind != "STAGE_ONLY",
    }
    history_entry = {
        "entry_id": str(entry),
        "species_id": str(species),
        "standard_id": str(latest_stage),
        "active": False,
    }
    if kind not in {
        "LEGACY_UNKNOWN",
        "LEGACY_STAGE_UNKNOWN",
        "PRIOR_EXPLICIT_POINTER",
        "PRIOR_POINTER_OTHER",
        "STAGE_OTHER_SOURCE",
    }:
        history_entry["active_intent"] = None
    history = [
        {
            "version": 5,
            "entries": [{**current, **history_entry}],
            "revision_id": uuid4(),
            "stage_entry_ids": [],
        }
    ]
    if kind == "DEACTIVATE_THEN_KEEP":
        history.insert(
            0,
            {
                "version": 4,
                "entries": [{**current, **history_entry, "active_intent": "DEACTIVATE"}],
                "revision_id": uuid4(),
                "stage_entry_ids": [],
            },
        )
    if kind in {"STAGE_ONLY", "LEGACY_STAGE_UNKNOWN"}:
        history[0]["stage_entry_ids"] = [str(entry)]
    if kind in {"PRIOR_EXPLICIT_POINTER", "PRIOR_POINTER_OTHER"}:
        history[0]["entries"][0].update(
            manual_active_intent="DEACTIVATE",
            manual_active_intent_revision_id=str(
                history[0]["revision_id"] if kind == "PRIOR_EXPLICIT_POINTER" else uuid4()
            ),
        )
    if kind == "STAGE_OTHER_SOURCE":
        history[0]["stage_entry_ids"] = [str(uuid4())]
    before = {"unit_id": unit, "cycle_id": None, "version": 5, "entries": [current]}
    stored = []

    class Tx:
        pass

    tx = Tx()
    tx.org, tx.actor = org, actor
    tx._restored_transfer_cycles = {
        str(cycle): {"before_context": {"species_protection": {"version": 2, "cycle_id": str(cycle)}}}
    }
    tx.resource = lambda kind, identity, *_args: (
        {"unit_id": unit} if kind == "unit" and str(identity) == str(unit) else pytest.fail("跨塘读取")
    )
    tx.one = lambda query, params=(): (
        {"entries": [base_entry]} if "pond_species_alert_versions" in query else pytest.fail(query)
    )

    def read(query, params=()):
        if "FROM farm.unit_cycles" in query:
            return [{"cycle_id": cycle, "unit_id": unit, "state": "OPEN"}]
        if "FROM farm.pond_species_alerts" in query:
            return [before]
        if "pond_species_alert_versions" in query:
            return history
        pytest.fail(query)

    tx.all = read
    monkeypatch.setattr(s, "_lock", lambda *_args: None)
    monkeypatch.setattr(
        s, "source_contexts", lambda *_args: ({str(cycle): {str(source_record): base_entry}}, {})
    )
    monkeypatch.setattr(s, "_catalog", lambda *_args: ({}, []))
    monkeypatch.setattr(s, "_enrich", lambda entries, *_args: entries)
    monkeypatch.setattr(s, "_stage_rows", lambda *_args: [])
    monkeypatch.setattr(s, "_production_stage_changes", lambda *_args: [])

    def store(_tx, _unit, _cycle, entries, *_args):
        stored.append(deepcopy(entries))
        before.update(entries=deepcopy(entries), cycle_id=_cycle, version=before["version"] + 1)
        return before["version"]

    monkeypatch.setattr(s, "_store", store)
    monkeypatch.setattr(s, "compile_settings", lambda *_args: None)
    s.sync_production(tx, {"revision_id": uuid4(), "record_id": uuid4(), "occurred_at": datetime.now(UTC)})
    assert stored[0][0]["active"] is expected
    assert stored[0][0]["standard_id"] == str(latest_stage)
    assert (stored[0][0].get("source_issue") == "ACTIVE_INTENT_UNPROVEN") is unknown
    tx._restored_transfer_cycles = {}
    s.sync_production(tx, {"revision_id": uuid4(), "record_id": uuid4(), "occurred_at": datetime.now(UTC)})
    assert before["entries"][0]["active"] is expected
    assert before["entries"][0]["standard_id"] == str(latest_stage)
    assert (before["entries"][0].get("source_issue") == "ACTIVE_INTENT_UNPROVEN") is unknown
