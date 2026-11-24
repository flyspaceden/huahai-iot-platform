"""真实时间线算法：迟到、边界、更正、撤销和地址冲突；无数据库。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import collection_timeline as t
from huahai_iot_farm.repository import FarmError

START = datetime(2026, 1, 1, tzinfo=UTC)


def event(day, unit, *, record=None, revision=1, operation="CREATE", gateway="box", change_kind="DEPLOY"):
    identifier = uuid4()
    payload = {"gateway_id": gateway, "deployment": {"unit_id": unit, "station_id": "base-" + unit}}
    if change_kind != "DEPLOY":
        payload = {"physical_asset_id": "probe", "installation": {"gateway_id": unit}}
    return {
        "change_id": identifier,
        "record_id": record or identifier,
        "revision": revision,
        "operation": operation,
        "change_kind": change_kind,
        "occurred_at": START + timedelta(days=day),
        "payload": payload,
    }


def test_backdated_insert_preserves_current_and_half_open_a_b_a_identity():
    rows = [event(0, "A"), event(10, "A"), event(5, "B")]
    original = deepcopy(rows)
    periods = t.periods(rows, "GATEWAY", "box")
    assert [p["unit_id"] for p in periods] == ["A", "B", "A"]
    assert t.at(periods, START + timedelta(days=5))["unit_id"] == "B"
    assert t.at(periods, START + timedelta(days=5, microseconds=-1))["unit_id"] == "A"
    assert t.at(periods, START + timedelta(days=20))["basis_change_id"] == rows[1]["change_id"]
    assert t.at(periods, START - timedelta(microseconds=1)) is None
    assert rows == original


def test_correction_moves_only_one_basis_and_void_retains_later_facts():
    a, b, c = event(0, "A"), event(5, "B"), event(10, "C")
    corrected = event(7, "B", record=b["record_id"], revision=2, operation="CORRECT")
    rows = [a, b, c, corrected]
    assert t.at(t.periods(rows, "GATEWAY", "box"), START + timedelta(days=6))["unit_id"] == "A"
    assert t.at(t.periods(rows, "GATEWAY", "box"), START + timedelta(days=20))["unit_id"] == "C"
    revoked = event(7, "B", record=b["record_id"], revision=3, operation="VOID")
    assert [p["unit_id"] for p in t.periods([*rows, revoked], "GATEWAY", "box")] == ["A", "C"]
    assert b["occurred_at"] == START + timedelta(days=5)


def test_registration_is_not_backfilled_and_all_outputs_share_one_installation():
    registered, transfer = (
        event(2, "source", change_kind="REGISTER"),
        event(4, "target", change_kind="TRANSFER"),
    )
    values = t.periods([transfer, registered], "SENSOR", "probe")
    assert t.at(values, START) is None
    assert t.at(values, START + timedelta(days=4))["gateway_id"] == "target"
    assert len(values) == 2


def test_first_actual_transfer_can_follow_a_declared_source_without_faking_installation_history():
    moved = event(4, "target", change_kind="TRANSFER")
    moved["payload"].update(source_gateway_id="source", source_installation={
        "gateway_id": "source", "technical_asset_id": "probe-config", "target_id": str(uuid4()),
        "assignment_basis": "REGISTERED_PLAN", "valid_from": START + timedelta(days=2),
        "resolution_state": "RESOLVED", "basis_change_id": None,
    })
    values = t.periods([moved], "SENSOR", "probe")
    assert len(values) == 1 and values[0]["basis_change_id"] == moved["change_id"]
    assert values[0]["resolution_state"] == "RESOLVED"
    assert t.at(values, START + timedelta(days=3)) is None


def test_future_or_unproven_plan_does_not_prove_the_transfer_source():
    moved = event(1, "target", change_kind="TRANSFER")
    moved["payload"].update(source_gateway_id="source", source_installation={
        "gateway_id": "source", "technical_asset_id": "probe-config", "target_id": str(uuid4()),
        "assignment_basis": "REGISTERED_PLAN", "valid_from": START + timedelta(days=2),
        "resolution_state": "RESOLVED", "basis_change_id": None,
    })
    assert t.periods([moved], "SENSOR", "probe")[0]["resolution_state"] == "UNPROVEN"
    moved['occurred_at'] = START + timedelta(days=3)
    moved['payload']['source_installation']['resolution_state'] = 'UNPROVEN'
    assert t.periods([moved], "SENSOR", "probe")[0]["resolution_state"] == "UNPROVEN"


def test_same_instant_different_bases_is_rejected_without_mutating_rows():
    rows = [event(1, "A"), event(1, "B")]
    before = deepcopy(rows)
    with pytest.raises(FarmError) as error:
        t.periods(rows, "GATEWAY", "box")
    assert error.value.code == "COLLECTION_PERIOD_CONFLICT" and rows == before


@pytest.mark.parametrize("value", [datetime(2026, 1, 1), "2026-01-01T00:00:00", None])
def test_time_requires_explicit_timezone(value):
    with pytest.raises(FarmError):
        t.instant(value)


def test_time_converts_offset_without_losing_microseconds():
    assert t.instant("2026-01-01T08:00:00.123456+08:00") == START.replace(microsecond=123456)


@pytest.mark.parametrize("touches,conflict", [(True, False), (False, True)])
def test_address_conflict_checks_time_and_does_not_reprogram_probe(touches, conflict):
    first = {
        "physical_asset_id": "one",
        "gateway_id": "box",
        "bus_id": "rs485",
        "modbus_address": 1,
        "valid_from": START,
        "valid_until": START + timedelta(days=1),
    }
    other = {
        **first,
        "physical_asset_id": "two",
        "valid_from": START + timedelta(days=1 if touches else 0),
        "valid_until": None,
    }
    before = deepcopy([first, other])
    if conflict:
        with pytest.raises(FarmError) as error:
            t.assert_addresses([first, other])
        assert error.value.code == "COLLECTION_ADDRESS_CONFLICT"
    else:
        t.assert_addresses([first, other])
    assert [first, other] == before


def test_more_than_one_thousand_logical_moves_do_not_disable_future_registration():
    rows = [event(i, "A") for i in range(1005)]
    periods = t.periods(rows, "GATEWAY", "box")
    assert len(periods) == 1005 and periods[-1]["valid_until"] is None
    assert periods[-1]["basis_change_id"] == rows[-1]["change_id"]


def test_control_only_events_never_create_collection_ownership_periods():
    paused = event(1, "ignored", change_kind="CONTROL_PAUSE")
    confirmed = event(2, "ignored", change_kind="CONTROL_RECONFIRM")
    assert t.periods([paused, confirmed], "GATEWAY", "box") == []
    assert t.periods([paused, confirmed], "SENSOR", "probe") == []


def test_semantic_identity_ignores_cadence_but_keeps_address_decoder_and_point():
    from copy import deepcopy

    device = {
        "asset_id": "physical-reference",
        "point_id": "point",
        "bus_id": "rs485",
        "modbus_address": 1,
        "interval_seconds": 30,
        "template": {
            "template_id": "tpl",
            "version": 1,
            "outputs": [{"channel_key": "do", "metric_code": 41206, "unit": "mg/L", "scale": "0.1"}],
            "blocks": [],
        },
    }
    config = {"buses": [{"bus_id": "rs485", "baudrate": 9600}]}
    channel = {"channel_key": "do"}
    original = t.channel_semantic(config, device, channel)
    device["interval_seconds"] = 60
    assert t.channel_semantic(config, device, channel) == original
    changed = deepcopy(device)
    changed["point_id"] = "another-point"
    assert t.channel_semantic(config, changed, channel) != original
    changed = deepcopy(device)
    changed["template"]["outputs"][0]["scale"] = "1.0"
    assert t.channel_semantic(config, changed, channel) != original


def test_late_source_contradiction_is_unproven_until_responsible_correction_without_rewriting_facts():
    registered = event(0, "A", change_kind="REGISTER")
    registered["payload"]["installation"]["technical_asset_id"] = "A-ref"

    def moved(day, source, target):
        row = event(day, target, change_kind="TRANSFER")
        row["payload"].update(
            source_gateway_id=source, source_installation={"technical_asset_id": source + "-ref"}
        )
        row["payload"]["installation"]["technical_asset_id"] = target + "-ref"
        return row

    later, late = moved(4, "A", "B"), moved(2, "A", "C")
    original = deepcopy([registered, later, late])
    periods = t.periods([registered, later, late], "SENSOR", "probe")
    assert periods[1]["resolution_state"] == "RESOLVED"
    current = periods[-1]
    assert current["resolution_state"] == "UNPROVEN"
    assert current["discrepancy_codes"] == ["COLLECTION_SOURCE_TIMELINE_CONFLICT"]
    assert set(current["related_change_ids"]) == {str(late["change_id"]), str(later["change_id"])}
    descendant = moved(6, "B", "D")
    assert (
        t.periods([registered, later, late, descendant], "SENSOR", "probe")[-1]["resolution_state"]
        == "UNPROVEN"
    )
    cancelled = {**deepcopy(late), "change_id": uuid4(), "operation": "VOID", "revision": 2}
    fixed = t.periods([registered, later, late, cancelled], "SENSOR", "probe")
    assert fixed[-1]["gateway_id"] == "B" and fixed[-1]["resolution_state"] == "RESOLVED"
    assert [registered, later, late] == original


def retire(day, *, plan=None, disposition="DETACHED"):
    identifier = uuid4()
    return {
        "change_id": identifier,
        "record_id": identifier,
        "revision": 1,
        "operation": "CREATE",
        "change_kind": "RETIRE",
        "occurred_at": START + timedelta(days=day),
        "payload": {"gateway_id": "box", "disposition": disposition, "closed_plan": plan},
    }


def test_retire_closes_open_deployment_and_later_deploy_starts_a_new_period():
    deployed, detached, reinstalled = event(0, "A"), retire(5), event(9, "B")
    periods = t.periods([deployed, detached, reinstalled], "GATEWAY", "box")
    assert [(p["unit_id"], p["valid_until"]) for p in periods] == [
        ("A", START + timedelta(days=5)),
        ("B", None),
    ]
    assert t.at(periods, START + timedelta(days=7)) is None  # 拆回到重装之间不在任何塘
    assert t.at(periods, START + timedelta(days=5, microseconds=-1))["unit_id"] == "A"


def test_retire_of_a_plan_only_box_writes_one_closing_period_and_nothing_after():
    plan = {"station_id": "base-A", "unit_id": "A", "valid_from": (START - timedelta(days=3)).isoformat()}
    row = retire(2, plan=plan, disposition="SCRAPPED")
    periods = t.periods([row], "GATEWAY", "box")
    assert periods == [{
        "station_id": "base-A", "unit_id": "A", "valid_from": START - timedelta(days=3),
        "valid_until": START + timedelta(days=2), "basis_change_id": row["change_id"],
    }]
    assert t.at(periods, START + timedelta(days=2)) is None
