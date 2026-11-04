import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.adapt import PyFormat, Transformer
from psycopg.errors import ProgrammingError
from pydantic import ValidationError

from huahai_iot_farm import point_profiles as p
from huahai_iot_farm.permissions import NEW_ALERT_PERMISSIONS, baseline, route_permission
from huahai_iot_farm.repository import FarmError, authorize_command_receipt

NOW = datetime(2026, 10, 22, 10, tzinfo=UTC)
UNIT, POINT, ORG, ACTOR = uuid4(), uuid4(), uuid4(), uuid4()
BINDING = {
    "binding_id": str(uuid4()),
    "point_id": str(POINT),
    "valid_from": (NOW - timedelta(days=3)).isoformat(),
    "valid_until": None,
}
PROOF = {"managed": False, **BINDING}


def change(at=NOW, **patch):
    return {
        "unit_id": UNIT,
        "point_id": POINT,
        "change_id": uuid4(),
        "version": 1,
        "operation": "CREATE",
        "position_epoch": uuid4(),
        "position_action": "INITIAL",
        "actual_at": at,
        "measurement_role": "表层",
        "layer": "表层",
        "depth_m": "0.5",
        "attribution_snapshot": PROOF,
        **patch,
    }


def context(*rows):
    return {"changes": list(rows), "legacy_bindings": [BINDING]}


def reading(at=NOW, **patch):
    return {"unit_id": UNIT, "point_id": POINT, "observed_at": at, "value": "3", **patch}


def body(**patch):
    return p.ProfileSave(
        **{
            "client_command_id": uuid4(),
            "expected_version": 0,
            "point_id": POINT,
            "operation": "CREATE",
            "actual_at": NOW,
            "position_action": "INITIAL",
            "reason": "本地合成位置",
            **patch,
        }
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"actual_at": datetime.now(UTC) + timedelta(days=1)},
        {"actual_at": NOW.replace(tzinfo=None)},
        {"depth_m": "-0.1"},
        {"depth_m": "-0"},
        {"depth_m": "١"},
        {"depth_m": 0.5},
        {"actual_at": None},
        {"point_id": None},
        {"operation": "CREATE", "change_id": uuid4()},
        {"operation": "VOID", "change_id": uuid4(), "expected_change_version": 1},
        {"device_id": uuid4()},
        {"unit_id": uuid4()},
    ],
)
def test_contract_rejects_future_ambiguous_or_cross_device_payload(patch):
    with pytest.raises(ValidationError):
        body(**patch)


def test_move_can_record_unknown_attributes_without_fake_zero():
    value = body(position_action="MOVE")
    assert value.depth_m is None and value.layer is None and value.measurement_role is None
    assert body(depth_m="0").depth_m == "0"


def test_initial_registration_does_not_change_existing_location_epoch():
    before = p.resolve_profile(UNIT, POINT, NOW, context(), PROOF)
    after = p.resolve_profile(UNIT, POINT, NOW, context(change()), PROOF)
    assert before["state"] == "NOT_CONFIGURED" and after["state"] == "RESOLVED"
    assert before["position_epoch"] == after["position_epoch"]
    assert not before["has_moved"] and not after["has_moved"]


def test_move_is_applied_at_actual_sample_time_and_bounds_old_role():
    first = change()
    move_at = NOW + timedelta(hours=1)
    moved = change(move_at, position_action="MOVE", measurement_role="底层", layer="底层", depth_m="2")
    rows = p.project_rows(UNIT, [reading(), reading(move_at)], context(first, moved))
    assert rows[0]["measurement_role"] == "表层"
    assert rows[0]["point_profile"]["valid_until"] == move_at.isoformat()
    assert rows[0]["point_profile"]["position_valid_until"] == move_at.isoformat()
    assert rows[1]["measurement_role"] == "底层"
    assert rows[0]["point_profile"]["position_epoch"] != rows[1]["point_profile"]["position_epoch"]
    assert rows[1]["point_profile"]["has_moved"] is True


def test_initial_future_edge_does_not_fill_old_sample_role():
    rows = p.project_rows(
        UNIT, [reading(NOW - timedelta(seconds=1), measurement_role="假底层")], context(change())
    )
    assert "measurement_role" not in rows[0]
    assert rows[0]["point_profile"]["state"] == "NOT_CONFIGURED"
    assert rows[0]["point_profile"]["valid_until"] == NOW.isoformat()
    assert rows[0]["point_profile"]["position_valid_until"] is None


def test_attribute_registration_keeps_physical_deadline_at_next_real_move():
    first = change(NOW)
    moved = change(NOW + timedelta(hours=1), position_action="MOVE")
    before = p.resolve_profile(UNIT, POINT, NOW - timedelta(seconds=10), context(first, moved), PROOF)
    assert before["valid_until"] == NOW.isoformat()
    assert before["position_valid_until"] == moved["actual_at"].isoformat()
    expired_binding = {**PROOF, "valid_until": NOW + timedelta(minutes=30)}
    bounded = p.resolve_profile(UNIT, POINT, NOW, context(first, moved), expired_binding)
    assert bounded["position_valid_until"] == expired_binding["valid_until"].isoformat()
    voided = {**moved, "operation": "VOID", "version": 2}
    assert p.resolve_profile(UNIT, POINT, NOW, context(first, voided), PROOF)["position_valid_until"] is None


@pytest.mark.parametrize("state", ["UNPROVEN", "CONFLICT"])
def test_unknown_attributes_retain_proven_physical_deadline(state):
    first = change(NOW)
    if state == "UNPROVEN":
        first["attribution_snapshot"] = {**PROOF, "binding_id": str(uuid4())}
        rows = [first]
    else:
        rows = [first, change(NOW)]
    moved = change(NOW + timedelta(hours=1), position_action="MOVE")
    value = p.resolve_profile(UNIT, POINT, NOW, context(*rows, moved), PROOF)
    assert value["state"] == state
    assert value["position_valid_until"] == moved["actual_at"].isoformat()


def test_typo_correction_preserves_epoch_but_void_move_restores_initial():
    first = change()
    moved = change(NOW + timedelta(hours=1), position_action="MOVE", layer="错字")
    fixed = {**moved, "operation": "CORRECT", "version": 2, "layer": "底层"}
    original = p.resolve_profile(UNIT, POINT, NOW + timedelta(hours=2), context(first, moved), PROOF)
    corrected = p.resolve_profile(UNIT, POINT, NOW + timedelta(hours=2), context(first, fixed), PROOF)
    assert original["position_epoch"] == corrected["position_epoch"]
    voided = {**fixed, "operation": "VOID", "version": 3}
    restored = p.resolve_profile(UNIT, POINT, NOW + timedelta(hours=2), context(first, voided), PROOF)
    assert (
        restored["position_epoch"]
        == p.resolve_profile(UNIT, POINT, NOW, context(first), PROOF)["position_epoch"]
    )
    assert restored["has_moved"] is False


def test_equal_actual_times_conflict_without_guessing_last_writer():
    rows = p.project_rows(UNIT, [reading()], context(change(), change(position_action="MOVE")))
    assert rows[0]["point_profile"]["state"] == "CONFLICT"
    assert "measurement_role" not in rows[0]


def test_changed_attribution_does_not_reuse_old_water_layer():
    altered = {**PROOF, "binding_id": str(uuid4())}
    profile = p.resolve_profile(UNIT, POINT, NOW, context(change()), altered)
    assert profile["state"] == "UNPROVEN" and profile["has_moved"] is True
    assert profile["position_epoch"] is not None
    assert p.resolve_profile(UNIT, POINT, NOW, context(change()), None)["state"] == "UNPROVEN"


def test_unknown_move_does_not_publish_a_guessed_role():
    move = change(position_action="MOVE", measurement_role=None, layer=None, depth_m=None)
    row = p.project_rows(UNIT, [reading(measurement_role="伪造")], context(move))[0]
    assert row["point_profile"]["has_moved"] is True
    assert row["point_profile"]["depth_m"] is None and "measurement_role" not in row


def test_managed_position_uses_physical_source_proof_not_measurement_point_station():
    proof = {
        "managed": True,
        "resolution_state": "RESOLVED",
        "physical_asset_id": str(uuid4()),
        "effective_from": BINDING["valid_from"],
        "effective_until": NOW + timedelta(hours=2),
    }
    row = change(attribution_snapshot=proof)
    projected = p.project_rows(UNIT, [reading(collection_provenance=proof)], context(row))[0]
    assert projected["point_profile"]["state"] == "RESOLVED"
    assert projected["point_profile"]["valid_until"] == (NOW + timedelta(hours=2)).isoformat()
    wrong = {**proof, "resolution_state": "UNPROVEN"}
    assert (
        p.project_rows(UNIT, [reading(collection_provenance=wrong)], context(row))[0]["point_profile"][
            "state"
        ]
        == "UNPROVEN"
    )


class Tx:
    org, actor = ORG, ACTOR

    def __init__(self, codes=(p.CONFIGURE,), owner=False):
        self.codes, self.owner, self.writes = set(codes), owner, []
        self.head, self.latest, self.current = None, None, []
        self.history = []
        self.heads = []
        self.point = {
            "point_id": str(POINT),
            "name": "一号测点",
            "metric_codes": [41206],
            "channel_options": [{"channel_id": "do", "name": "溶氧", "metric_code": 41206}],
            "attribution_state": "RESOLVED",
            "attribution": PROOF,
        }

    def membership(self):
        return {"status": "ACTIVE"}

    def permissions(self):
        return self.codes

    def is_company_permission_owner(self):
        return self.owner

    def require(self, code):
        if code not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def resource(self, kind, identity):
        if kind != "unit" or str(identity) != str(UNIT):
            raise FarmError("RESOURCE_NOT_FOUND", "塘越权", 404)
        return {"unit_id": UNIT, "unit_type": "POND", "station_id": str(uuid4())}

    def scope_sql(self, *_):
        return "TRUE", []

    def one(self, sql, params=()):
        if sql == "SELECT clock_timestamp() AS current_at":
            return {"current_at": NOW}
        if "farm.alert_point_metadata(" in sql:
            return {"items": [deepcopy(self.point)]}
        if "FROM farm.alert_point_profiles" in sql:
            return self.head
        if "FROM farm.alert_point_profile_changes" in sql:
            if sql.startswith("SELECT 1"):
                return {"1": 1} if self.latest else None
            return self.latest
        return None

    def all(self, sql, params=()):
        if sql.startswith("SELECT point_id,version FROM farm.alert_point_profiles"):
            return self.heads
        if "FROM farm.alert_point_profile_changes" in sql:
            return self.current
        if "FROM farm.unit_point_bindings" in sql:
            return [BINDING]
        if "FROM farm.alert_point_profile_versions" in sql:
            return self.history
        if "FROM farm.production_units" in sql:
            return [
                {
                    "unit_id": UNIT,
                    "station_id": uuid4(),
                    "code": "34",
                    "name": "34号塘",
                    "base_name": "一基地",
                }
            ]
        return []

    def execute(self, sql, params=()):
        self.writes.append((sql, params))

    def insert(self, table, values):
        row = {key: value.obj if hasattr(value, "obj") else value for key, value in values.items()}
        self.writes.append((table, deepcopy(row)))
        if table == "alert_point_profiles":
            self.head = row
        if table == "alert_point_profile_versions":
            self.latest = row
            self.history.append(row)
        return row

    def command(self, route, command, apply):
        return apply() | {"replayed": False}


def test_independent_permission_and_scopes_run_before_command_or_history_read():
    assert {p.READ, p.CONFIGURE} <= NEW_ALERT_PERMISSIONS
    for role in ("FARMER", "MANAGER", "COMPANY_ADMIN", "PHOTO_MANAGER"):
        assert not {p.READ, p.CONFIGURE} & baseline(role)
    assert route_permission("/organizations/a/units/u/alert-points", "POST") is None
    for tx in (Tx(codes=[]), Tx(codes=["iot.telemetry.read"]), Tx(codes=["iot.alerts.read"])):
        with pytest.raises(FarmError):
            p.save(tx, UNIT, body())
        assert not tx.writes
    tx = Tx()
    with pytest.raises(FarmError):
        p.save(tx, uuid4(), body())
    assert not tx.writes


def test_rule_editor_gets_only_narrow_options_not_profile_history():
    tx = Tx(codes=["iot.alert_rules.edit"])
    value = p.options(tx, UNIT)
    assert value["permissions"] == {"can_read": False, "can_configure": False}
    assert set(value["points"][0]) == {
        "point_id",
        "name",
        "metric_codes",
        "channel_options",
        "attribution_state",
    }
    with pytest.raises(FarmError):
        p.read(tx, UNIT)


def test_create_move_and_correction_have_audit_no_review_no_device_mutation():
    tx = Tx()
    created = p.save(tx, UNIT, body())
    original = created["change"]
    assert created["review_state"] == "NONE" and created["version"] == 1
    assert original["changed_by"] == ACTOR
    tx.head = {"version": 1}
    fixed = p.save(
        tx,
        UNIT,
        body(
            operation="CORRECT",
            expected_version=1,
            change_id=original["change_id"],
            expected_change_version=1,
            position_action=None,
            measurement_role="底层",
            depth_m="1.5",
        ),
    )
    assert fixed["change"]["position_epoch"] == original["position_epoch"]
    assert fixed["change"]["version"] == 2 and fixed["change"]["operation"] == "CORRECT"
    assert not any(
        "iot.sensor_configuration" in str(write) or "collection_changes" in str(write) for write in tx.writes
    )


def test_cas_or_unproven_attribution_refuses_new_profile():
    tx = Tx()
    tx.head = {"version": 2}
    with pytest.raises(FarmError) as error:
        p.save(tx, UNIT, body())
    assert error.value.code == "VERSION_CONFLICT"
    tx = Tx()
    tx.point["attribution_state"] = "CONFLICT"
    with pytest.raises(FarmError) as error:
        p.save(tx, UNIT, body())
    assert error.value.code == "DEPENDENCY_NOT_READY"
    assert not any(write[0] == "alert_point_profiles" for write in tx.writes)


def test_initial_cannot_reset_position_epoch_after_existing_move():
    tx = Tx()
    tx.head, tx.latest = {"version": 1}, change(position_action="MOVE")
    with pytest.raises(FarmError) as error:
        p.save(tx, UNIT, body(expected_version=1))
    assert error.value.status == 422
    assert not any(write[0] == "alert_point_profile_versions" for write in tx.writes)


def test_correcting_initial_time_after_move_keeps_move_barrier_and_marks_conflict():
    initial = change()
    moved = change(NOW + timedelta(hours=1), position_action="MOVE")
    fixed = {**initial, "actual_at": NOW + timedelta(hours=2), "version": 2, "operation": "CORRECT"}
    old = p.resolve_profile(UNIT, POINT, NOW, context(initial), PROOF)
    value = p.resolve_profile(UNIT, POINT, NOW + timedelta(hours=3), context(fixed, moved), PROOF)
    assert value["state"] == "CONFLICT" and value["has_moved"] is True
    assert value["position_epoch"] != old["position_epoch"]
    assert value["movement_actual_at"] == moved["actual_at"]
    assert (
        p.baseline_status(
            {"status": "CONFIRMED", "position_snapshot": {"schema_version": 1, "points": {str(POINT): old}}},
            {"points": {str(POINT): value}},
        )["state"]
        == "RECONFIRM_REQUIRED"
    )


def test_reconfirm_permission_preserves_value_and_prior_immutable_snapshot(monkeypatch):
    from huahai_iot_farm import alert_rule_center as center

    tx = Tx(codes=["iot.alert_baselines.confirm"])
    tx.current = [change(position_action="MOVE")]
    before = {
        "organization_id": ORG,
        "baseline_id": uuid4(),
        "record_id": uuid4(),
        "unit_id": UNIT,
        "point_id": POINT,
        "version": 2,
        "status": "CONFIRMED",
        "value": "300",
        "unit": "mg/L",
        "provenance": "人工固定值",
        "position_snapshot": {"old": "保留"},
    }
    frozen_before = deepcopy(before)
    query = tx.one

    def one(sql, params=()):
        if sql.startswith("SELECT * FROM farm.alert_baselines"):
            return deepcopy(before)
        if sql.startswith("UPDATE farm.alert_baselines"):
            assert "value=" not in sql and "provenance=" not in sql and "unit=" not in sql
            return {**deepcopy(before), "version": 3, "position_snapshot": deepcopy(params[1].obj)}
        return query(sql, params)

    monkeypatch.setattr(tx, "one", one)
    monkeypatch.setattr(
        center,
        "_action_audit",
        lambda *_: (before["record_id"], {"revision_id": uuid4()}, {"review_status": "NONE"}),
    )
    result = center.confirm_baseline(
        tx,
        before["baseline_id"],
        center.RuleAction(client_command_id=uuid4(), expected_version=2, reason="人工重新确认当前位置"),
    )
    assert result["version"] == 3 and result["value"] == "300" and result["provenance"] == "人工固定值"
    assert result["position_snapshot"]["points"][str(POINT)]["has_moved"] is True
    assert before == frozen_before and tx.writes[-1][0] == "alert_baseline_versions"
    with pytest.raises(ValidationError):
        center.RuleAction(client_command_id=uuid4(), expected_version=3, reason="不允许携改", value="999")


def test_baseline_list_only_pauses_changed_point_and_does_not_claim_missing_point_ready():
    point_a, point_b = str(POINT), str(uuid4())
    old = {"state": "RESOLVED", "position_epoch": "before", "has_moved": False}
    moved = {"state": "RESOLVED", "position_epoch": "after", "has_moved": True}
    base = {
        "status": "CONFIRMED",
        "position_snapshot": {"schema_version": 1, "points": {point_a: old, point_b: old}},
    }
    value = p.baseline_status(base, {"points": {point_a: moved, point_b: old}})
    assert value["state"] == "PARTIAL"
    assert [row["state"] for row in value["points"]] == ["RECONFIRM_REQUIRED", "READY"]
    value = p.baseline_status({"status": "CONFIRMED", "point_id": POINT}, {"points": {}})
    assert value["state"] == "RECONFIRM_REQUIRED"


def test_point_directory_includes_timezone_metadata_without_reading_production_or_samples():
    tx = Tx(codes=[p.READ])
    result = p.read(tx, UNIT)
    assert result["business_timezone"] is None and result["timezone_version"] is None
    assert result["points"][0]["can_initialize"] is True
    assert "telemetry" not in result and "production" not in result


def test_current_metadata_uses_database_clock_when_application_clock_is_ahead(monkeypatch):
    application_now = NOW + timedelta(milliseconds=3)

    class ApplicationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return application_now

    tx = Tx(codes=[p.READ])
    calls = []
    one = tx.one

    def strict_database(sql, params=()):
        if "farm.alert_point_metadata(" in sql:
            selected_at = NOW if "clock_timestamp()" in sql else params[1]
            calls.append((sql, params, selected_at))
            if selected_at > NOW:
                raise FarmError("VALIDATION_FAILED", "数据库严格拒绝未来时间", 422)
        return one(sql, params)

    monkeypatch.setattr(p, "datetime", ApplicationClock)
    monkeypatch.setattr(tx, "one", strict_database)
    assert p.metadata(tx, UNIT)[0]["point_id"] == str(POINT)
    assert p.read(tx, UNIT)["points"][0]["point_id"] == str(POINT)
    assert p.baseline_snapshot(tx, UNIT)["confirmed_position_at"] == NOW.isoformat()
    assert all(selected_at == NOW for _, _, selected_at in calls)
    assert len(calls[0][1]) == 1 and "clock_timestamp()" in calls[0][0]
    explicit = NOW + timedelta(milliseconds=2)
    with pytest.raises(FarmError, match="严格拒绝未来时间"):
        p.metadata(tx, UNIT, explicit)
    assert calls[-1][1] == (UNIT, explicit)


def test_missing_database_clock_never_falls_back_to_application_clock(monkeypatch):
    tx = Tx(codes=[p.READ])
    one = tx.one
    monkeypatch.setattr(
        tx, "one", lambda sql, params=(): None if "AS current_at" in sql else one(sql, params)
    )
    with pytest.raises(FarmError) as error:
        p.read(tx, UNIT)
    assert error.value.code == "DEPENDENCY_NOT_READY"


@pytest.mark.parametrize(
    "snapshot",
    [
        None,
        {
            "schema_version": 1,
            "confirmed_position_at": NOW,
            "points": {str(POINT): {"change_id": uuid4(), "depth_m": "0.5"}},
        },
    ],
)
def test_baseline_history_uses_real_psycopg_jsonb_dumper_and_preserves_sql_null(snapshot):
    from huahai_iot_farm import alert_rule_center as center

    row = {
        "baseline_id": uuid4(),
        "unit_id": UNIT,
        "version": 2,
        "value": "300",
        "created_at": NOW,
        "position_snapshot": deepcopy(snapshot),
    }
    before = deepcopy(row)
    revision = {"revision_id": uuid4()}
    if snapshot is not None:
        with pytest.raises(ProgrammingError, match="cannot adapt type 'dict'"):
            Transformer().dump_sequence([snapshot], [PyFormat.AUTO])

    class DriverInsert:
        def insert(self, table, values):
            assert table == "alert_baseline_versions"
            params = Transformer().dump_sequence(list(values.values()), [PyFormat.AUTO] * len(values))
            encoded = params[list(values).index("position_snapshot")]
            if snapshot is None:
                assert values["position_snapshot"] is None and encoded is None
            else:
                decoded = json.loads(bytes(encoded))
                assert decoded["confirmed_position_at"] == NOW.isoformat()
                assert decoded["points"][str(POINT)]["change_id"] == str(
                    snapshot["points"][str(POINT)]["change_id"]
                )
            assert values["baseline_id"] == row["baseline_id"]
            assert values["value"] == "300" and values["revision_id"] == revision["revision_id"]

    center._baseline_history(DriverInsert(), row, revision, "保留固定版本")
    assert row == before


def test_historical_point_without_current_metadata_keeps_history_and_void_entry(monkeypatch):
    tx = Tx(codes=[p.READ])
    old_point = uuid4()
    tx.heads = [{"point_id": old_point, "version": 3}]
    tx.current = [change(point_id=old_point, layer="原底层", recorded_at=NOW)]
    calls = []
    one = tx.one

    def query(sql, params=()):
        calls.append(sql)
        return one(sql, params)

    monkeypatch.setattr(tx, "one", query)
    result = p.read(tx, UNIT)
    historical = next(point for point in result["points"] if str(point["point_id"]) == str(old_point))
    assert historical["attribution_state"] == historical["profile_state"] == "NOT_CURRENT"
    assert historical["name"] == "历史测点1 · 原底层"
    assert historical["version"] == 3 and historical["can_initialize"] is False
    assert historical["current_profile"] is None and historical["metric_codes"] == []
    assert sum("farm.alert_point_metadata(" in sql for sql in calls) == 1
    assert "technical_station_id" not in historical


def test_void_can_remove_bad_profile_even_if_current_attribution_unavailable():
    tx = Tx()
    original = p.save(tx, UNIT, body())["change"]
    tx.head = {"version": 1}
    tx.point["attribution_state"] = "CONFLICT"
    value = p.save(
        tx,
        UNIT,
        body(
            operation="VOID",
            expected_version=1,
            change_id=original["change_id"],
            expected_change_version=1,
            actual_at=None,
            position_action=None,
        ),
    )
    assert value["change"]["operation"] == "VOID"
    assert value["change"]["attribution_snapshot"] == original["attribution_snapshot"]


def test_receipt_replay_rechecks_config_permission_and_pond_scope():
    response = {"unit_id": UNIT, "point_id": POINT, "version": 1}
    with pytest.raises(FarmError):
        authorize_command_receipt(Tx(codes=[]), "alert-point-profile:x:y", response)
    with pytest.raises(FarmError):
        authorize_command_receipt(Tx(), "alert-point-profile:x:y", response | {"unit_id": uuid4()})
    assert authorize_command_receipt(Tx(), "alert-point-profile:x:y", response) == p.CONFIGURE


def test_public_profile_views_and_cached_receipts_strip_unnecessary_technical_proof():
    tx = Tx()
    extra = {"node_id": "不公开节点", "technical_station_id": str(uuid4()), "control_generation": 99}
    tx.point["attribution"] = {**PROOF, **extra}
    created = p.save(tx, UNIT, body())
    internal = tx.history[0]
    assert internal["attribution_snapshot"]["node_id"] == extra["node_id"]
    tx.current = [internal]
    viewed = p.read(tx, UNIT)["changes"][0]
    history = p.versions(tx, UNIT, POINT)["items"][0]
    cached = {"unit_id": UNIT, "point_id": POINT, "change": deepcopy(internal)}
    authorize_command_receipt(tx, "alert-point-profile:x:y", cached)
    for row in (created["change"], viewed, history, cached["change"]):
        assert not set(extra) & row["attribution_snapshot"].keys()
        assert row["attribution_snapshot"]["binding_id"] == PROOF["binding_id"]
        assert row["review_state"] == "NONE"
    assert internal["attribution_snapshot"]["control_generation"] == 99


def test_baseline_confirmation_freezes_all_points_without_rewriting_valid_window():
    tx = Tx(codes=["iot.alert_baselines.confirm"])
    tx.current = [change()]
    result = p.baseline_snapshot(tx, UNIT)
    assert result["schema_version"] == 1
    assert result["points"][str(POINT)]["state"] == "RESOLVED"
    assert result["points"][str(POINT)]["position_epoch"]
    assert not tx.writes and "valid_from" not in result and "valid_until" not in result


def test_truncated_context_fails_closed_instead_of_reading_partial_timeline():
    tx = Tx()
    tx.current = [change()] * 2001
    with pytest.raises(FarmError) as error:
        p.load_context(tx, UNIT)
    assert error.value.code == "DEPENDENCY_NOT_READY"


def test_migration_contract_preserves_history_and_uses_canonical_managed_resolver():
    sql = (Path(__file__).parents[2] / "sql/postgresql/farm/083_alert_point_profiles.sql").read_text()
    assert "farm.resolve_collection_source(" in sql and "farm.collection_managed(" in sql
    assert "p.station_id=ci" not in sql and "DELETE FROM" not in sql
    assert "farm.can_read_unit(unit_id)" in sql and "REVOKE ALL ON FUNCTION farm.alert_point_metadata" in sql
    assert "CREATE TRIGGER immutable_history" in sql and "position_snapshot" in sql
