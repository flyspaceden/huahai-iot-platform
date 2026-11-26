"""规则中心的权限、草稿/启用边界和试算副作用；全部假事务，不接旧库。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from huahai_iot_farm import alert_rule_center as c
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm.permissions import NEW_ALERT_PERMISSIONS, baseline, route_permission
from huahai_iot_farm.repository import FarmError

NOW = datetime(2026, 10, 21, 12, tzinfo=UTC)
UNIT, ORG, ACTOR, STATION = uuid4(), uuid4(), uuid4(), uuid4()


def definition(**changes):
    return {
        "title": "合成规则",
        "condition": {
            "op": "compare",
            "source": "WATER",
            "metric_code": 41206,
            "statistic": "LATEST",
            "comparison": "LT",
            "value": "4",
        },
        "severity": "WARNING",
        "sustain_seconds": 0,
        "recovery_seconds": 0,
        "stale_after_seconds": 120,
        "unit_ids": [str(UNIT)],
        **changes,
    }


class Tx:
    org, actor = ORG, ACTOR

    def __init__(self, codes=(), owner=True):
        self.codes, self.owner, self.writes, self.row = set(codes), owner, [], None

    def membership(self):
        return {"status": "ACTIVE"}

    def permissions(self):
        return self.codes

    def is_company_permission_owner(self):
        return self.owner

    def require(self, code):
        if code not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", code, 403)

    def resource(self, kind, value):
        if str(value) != str(UNIT):
            raise FarmError("RESOURCE_NOT_FOUND", "not found", 404)
        return {"unit_id": UNIT, "unit_type": "POND", "station_id": STATION}

    def all(self, sql, params=()):
        return []

    def one(self, sql, params=()):
        if "FROM farm.business_records" in sql:
            return {
                "record_id": params[1],
                "record_kind": getattr(self, "record_kind", "COMPANY_ALERT_RULE"),
                "original_author_id": uuid4(),
                "current_version": 1,
                "current_revision_id": uuid4(),
            }
        if "FROM farm.species_alert_standards" in sql:
            return None
        if "FROM farm.company_alert_rules" in sql:
            return self.row
        if sql.startswith("INSERT INTO farm.company_alert_rules"):
            self.row = {
                "organization_id": ORG,
                "rule_id": params[1],
                "title": params[2],
                "version": params[3],
                "status": self.row["status"] if self.row else "DRAFT",
                "draft_definition": params[4].obj,
                "record_id": params[5],
                "active_definition": self.row.get("active_definition") if self.row else None,
                "active_version": self.row.get("active_version") if self.row else None,
                "effective_at": NOW,
                "updated_at": NOW,
            }
            self.writes.append(("company_alert_rules", deepcopy(self.row)))
            return self.row
        if sql.startswith("UPDATE farm.company_alert_rules"):
            self.row.update(
                version=params[0],
                status=params[1],
                active_definition=params[2].obj if params[2] else None,
                active_version=params[3],
                effective_at=params[4],
            )
            return self.row
        return None

    def new_revision(self, kind, when, payload, **kwargs):
        self.last_revision = {"kind": kind, "payload": payload, **kwargs}
        return kwargs.get("record_id") or uuid4(), {
            "revision_id": uuid4(),
            "revision_no": 2 if kwargs.get("old") else 1,
        }

    def finish(self, record_id, revision):
        return {
            "record_id": record_id,
            "revision": revision["revision_no"],
            "review_status": "NONE" if self.last_revision.get("no_review") else "PENDING",
        }

    def execute(self, sql, params=()):
        self.writes.append((str(sql), params))

    def insert(self, table, row):
        self.writes.append((table, row))
        return {
            "created_at": NOW,
            **{key: value.obj if hasattr(value, "obj") else value for key, value in row.items()},
        }

    def command(self, route, body, fn):
        return {**fn(), "replayed": False}


class ExplanationTx(Tx):
    def __init__(self, bases=1, codes=("iot.alerts.read",)):
        super().__init__(codes)
        self.event = {
            "event_id": uuid4(), "organization_id": ORG, "unit_id": UNIT,
            "base_name": "事件当时基地", "pond_code": "34", "pond_name": "原塘名",
            "title": "本地合成低氧预警", "test_only": False, "value": 0,
            "alert_type": "RULE",
            "threshold_text": "下限4", "metric_label": "溶氧", "unit": "mg/L",
            "rule_version": 2, "evidence": {"condition_result": {"truth": "TRUE"}},
        }
        self.units = [{"unit_id": UNIT, "station_id": STATION, "base_name": "当前基地"}]
        if bases == 2:
            self.units.append({"unit_id": uuid4(), "station_id": uuid4(), "base_name": "第二基地"})
        self.location_reads = 0

    def one(self, sql, params=()):
        if "farm.company_business_type()" in sql:
            return {"business_type": "AQUACULTURE"}  # 水产公司：指标目录去掉锦鲤专用编码
        if "FROM farm.pond_alert_mutes" in sql:
            assert tuple(params) == (
                ORG, self.event["event_id"], self.actor, self.event["notification_generation"],
            )
            return {"exists": True} if getattr(self, "has_personal_mute", False) else None
        assert "WHERE organization_id=%s AND event_id=%s AND NOT test_only" in sql
        if (self.event["organization_id"], self.event["event_id"]) != tuple(params):
            return None
        return None if self.event["test_only"] else self.event

    def scope_sql(self, kind, alias):
        assert (kind, alias) == ("unit", "u")
        return "u.unit_id=ANY(%s::uuid[])", [[row["unit_id"] for row in self.units]]

    def all(self, sql, params=()):
        assert "JOIN iot.stations" in sql and "u.unit_id=ANY(%s::uuid[])" in sql
        assert params[0] == ORG
        self.location_reads += 1
        return self.units


@pytest.mark.parametrize("bases,show_base", [(1, False), (2, True)])
def test_explanation_uses_full_authorized_location_scope_and_frozen_event(bases, show_base):
    tx = ExplanationTx(bases)
    before = deepcopy(tx.event)
    value = c.explanation(tx, tx.event["event_id"])
    assert value["show_base_name"] is show_base
    assert value["location_label"] == ("事件当时基地 · " if show_base else "") + "34号塘"
    assert value["location_context"]["base_count"] == bases
    assert value["summary"]["current_value"] == 0
    assert value["rule_version"] == 2 and value["evidence"] == before["evidence"]
    assert value["type_label"] == "组合条件预警" and value["title"] == before["title"]
    assert value["base_name"] == "事件当时基地"
    assert tx.event == before and not tx.writes
    assert not {"organization_id", "test_only"} & value.keys()


@pytest.mark.parametrize("muted", [True, False])
def test_explanation_exposes_only_viewers_mute_for_this_event_generation(muted):
    tx = ExplanationTx()
    tx.event["notification_generation"] = 2
    tx.has_personal_mute = muted
    value = c.explanation(tx, tx.event["event_id"])
    assert value["notification_generation"] == 2 and value["muted"] is muted
    assert not tx.writes


@pytest.mark.parametrize("denied", ["function", "unit", "company", "test_only"])
def test_explanation_checks_access_before_reading_location(denied):
    tx = ExplanationTx(codes=() if denied == "function" else ("iot.alerts.read",))
    if denied == "unit":
        tx.event["unit_id"] = uuid4()
    if denied == "company":
        tx.event["organization_id"] = uuid4()
    if denied == "test_only":
        tx.event["test_only"] = True
    with pytest.raises(FarmError) as error:
        c.explanation(tx, tx.event["event_id"])
    assert error.value.status == (403 if denied == "function" else 404)
    assert tx.location_reads == 0 and not tx.writes


@pytest.fixture
def tx():
    return Tx()


def test_new_actions_do_not_silently_inherit_legacy_role_permissions():
    for role in ("FARMER", "PHOTO_MANAGER", "MANAGER", "COMPANY_ADMIN"):
        assert not NEW_ALERT_PERMISSIONS & baseline(role)
    assert route_permission("/organizations/a/alert-rules", "PUT") is None
    assert route_permission("/organizations/a/units/u/alert-plan", "GET") is None
    with pytest.raises(FarmError):
        c.catalog(Tx({"iot.alerts.read"}, owner=False))


def test_incomplete_draft_is_saved_but_cannot_be_checked_or_activated(tx):
    body = c.RuleSave(
        client_command_id=uuid4(),
        expected_version=0,
        definition={
            "title": "待核参数",
            "unit_ids": [str(UNIT)],
            "condition": {"op": "compare", "value": ""},
        },
        reason="合成草稿",
    )
    created = c.save(tx, body)
    assert created["status"] == "DRAFT" and created["active_definition"] is None
    assert created["draft_definition"]["condition"]["value"] == ""
    with pytest.raises(FarmError) as error:
        c.check(tx, created["rule_id"], c.RuleCheck(definition=created["draft_definition"]))
    assert error.value.code == "VALIDATION_FAILED"
    with pytest.raises(FarmError):
        c.action(
            tx,
            created["rule_id"],
            c.RuleAction(client_command_id=uuid4(), expected_version=1, reason="合成启用"),
            enabled=True,
        )
    assert tx.row["status"] == "DRAFT"


def test_draft_edit_preserves_active_revision_and_cas_rejects_stale_write(tx):
    body = c.RuleSave(client_command_id=uuid4(), expected_version=0, definition=definition(), reason="合成")
    created = c.save(tx, body)
    active = c.action(
        tx,
        created["rule_id"],
        c.RuleAction(client_command_id=uuid4(), expected_version=1, reason="合成启用"),
        enabled=True,
    )
    assert active["active_version"] == 2
    changed = definition(title="未生效标题")
    saved = c.save(
        tx,
        c.RuleSave(client_command_id=uuid4(), expected_version=2, definition=changed, reason="合成修改"),
        created["rule_id"],
    )
    assert saved["version"] == 3 and saved["active_version"] == 2
    assert saved["active_definition"]["title"] == "合成规则"
    assert saved["draft_definition"]["title"] == "未生效标题"
    with pytest.raises(FarmError) as error:
        c.save(
            tx,
            c.RuleSave(client_command_id=uuid4(), expected_version=2, definition=changed, reason="过期"),
            created["rule_id"],
        )
    assert error.value.code == "VERSION_CONFLICT"


def test_scope_guard_runs_before_saving_or_replaying_command(tx):
    other = str(uuid4())
    with pytest.raises(FarmError):
        c.save(
            tx,
            c.RuleSave(
                client_command_id=uuid4(),
                expected_version=0,
                definition=definition(unit_ids=[other]),
                reason="越界",
            ),
        )
    assert not tx.writes


def test_isolated_simulation_replays_fact_times_without_formal_side_effects(tx, monkeypatch):
    tx.codes.add("iot.telemetry.read")
    rows = [
        {
            "unit_id": UNIT,
            "metric_code": 41206,
            "value_text": "3",
            "observed_at": (NOW + timedelta(seconds=i)).isoformat(),
            "quality": "GOOD",
            "calibration_state": "VERIFIED",
            "source_type": "DEVICE",
            "current_source": True,
            "source": "WATER",
            "point_id": "p",
            "channel_id": "c",
        }
        for i in range(2)
    ]
    monkeypatch.setattr(c, "live_observations", lambda *args: (rows, False))
    result = c.create_simulation(
        tx,
        c.SimulationCreate(
            client_command_id=uuid4(),
            definition=definition(),
            unit_ids=[UNIT],
            start_at=NOW,
            end_at=NOW + timedelta(seconds=3),
            mode="CURRENT_HYPOTHESIS",
            reason="合成试算",
        ),
    )
    assert result["report"]["units"][0]["result"]["truth"] == "TRUE"
    assert result["report"]["units"][0]["segments"][0]["action"] == "OPEN"
    assert result["report"]["formal_events_written"] == result["report"]["outbox_written"] == 0
    assert [table for table, _ in tx.writes] == ["alert_simulations"]


def test_baseline_candidate_cannot_be_used_as_confirmed_fixed_version(tx):
    leaf = {
        **definition()["condition"],
        "statistic": "DEVIATION_PERCENT",
        "baseline_id": str(uuid4()),
        "baseline_version": 1,
    }
    with pytest.raises(FarmError) as error:
        c._baseline_for_rule(tx, leaf, definition())
    assert error.value.code == "DEPENDENCY_NOT_READY"


def test_test_only_worker_never_writes_state_events_or_outbox(tx):
    tx.codes |= {"iot.alerts.read", "iot.telemetry.read"}
    result = worker.evaluate(tx, now=NOW, test_only=True)
    assert result["test_only"] and not tx.writes


def test_unconfigured_weather_does_not_invent_forecast_or_accept_48h(tx, monkeypatch):
    from huahai_iot_farm import alert_weather

    monkeypatch.setattr(alert_weather.weather, "target", lambda *args: {"name": "合成基地"})
    result = c.forecast(tx, uuid4(), 24)
    assert result["state"] == "CONFIGURATION_REQUIRED" and result["items"] == []
    with pytest.raises(FarmError):
        c.forecast(tx, uuid4(), 48)


def test_missing_weather_window_keeps_reliable_or_condition_true():
    condition = {
        "op": "any",
        "alignment_seconds": 60,
        "conditions": [
            definition()["condition"],
            {**definition()["condition"], "source": "WEATHER_OBSERVED", "metric_code": 41101},
        ],
    }
    row = {
        "unit_id": UNIT,
        "metric_code": 41206,
        "value_text": "3",
        "observed_at": NOW.isoformat(),
        "source": "WATER",
        "source_type": "DEVICE",
        "quality": "GOOD",
        "calibration_state": "VERIFIED",
        "current_source": True,
        "point_id": "p",
        "channel_id": "c",
    }
    result = c._result(
        definition(condition=condition),
        [row],
        now=NOW,
        unit_id=UNIT,
        unavailable_sources={"WEATHER_OBSERVED"},
    )
    assert result["truth"] == "TRUE" and result["missing"]


def test_source_and_metric_semantics_are_validated_before_activation(tx):
    bad = definition(condition={**definition()["condition"], "metric_code": 41101})
    with pytest.raises(FarmError) as error:
        c.normalized(tx, bad)
    assert error.value.code == "VALIDATION_FAILED"


def test_activate_only_user_can_check_without_receiving_edit_permission(tx):
    tx.owner = False
    tx.codes = {c.RULE_ACTIVATE}
    result = c.check(tx, uuid4(), c.RuleCheck(definition=definition()))
    assert result["valid"] and result["can_activate"]
    assert not c.permissions(tx)["can_edit"]


def test_trigger_freezes_matched_species_stage_source_date_and_standard_version(tx, monkeypatch):
    from huahai_iot_farm import species_alerts

    species, standard = str(uuid4()), str(uuid4())
    entries = [
        {
            "entry_id": str(uuid4()),
            "species_id": species,
            "species_name": "合成鱼甲",
            "standard_id": standard,
            "source_label": "合成放养来源",
            "arrival_at": "2026-10-01T00:00:00+00:00",
            "active": True,
        }
    ]
    standards = [{"standard_id": standard, "stage_name": "原人工阶段", "version": 3}]
    monkeypatch.setattr(species_alerts, "_row", lambda *args: {"version": 7, "entries": entries})
    monkeypatch.setattr(species_alerts, "_catalog", lambda *args: (None, standards))
    spec = definition(species_ids=[species], standard_ids=[standard])
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": uuid4(), "base_name": "基地", "code": "1", "name": "塘"},
        {"truth": "TRUE", "observed_at": NOW.isoformat()},
        "OPEN",
        NOW,
        spec,
        {"mode": "DISABLED"},
    )
    event = next(value for table, value in tx.writes if table == "pond_alert_events")
    frozen = event["evidence"].obj["matched_sources"][0]
    standards[0].update(stage_name="修改后的阶段", version=4)
    entries[0]["species_name"] = "改名后的鱼"
    assert frozen["species_name"] == "合成鱼甲" and frozen["stage_name"] == "原人工阶段"
    assert frozen["standard_version"] == 3 and frozen["protection_version"] == 7
    assert frozen["arrival_at"] == "2026-10-01T00:00:00+00:00"
    assert not ({"supplier", "count", "other_unit_id"} & frozen.keys())


def test_or_with_reliable_measured_truth_and_missing_forecast_is_real_anomaly():
    water = {"truth": "TRUE", "condition": {"op": "compare", "source": "WATER"}}
    forecast = {"truth": "UNKNOWN", "condition": {"op": "compare", "source": "WEATHER_FORECAST"}}
    result = {"truth": "TRUE", "condition": {"op": "any"}, "children": [water, forecast]}
    assert not worker._requires_forecast(result)
    forecast["truth"] = "TRUE"
    result["condition"]["op"] = "all"
    assert worker._requires_forecast(result)


@pytest.mark.parametrize("change", ["version", "position", "provider_removed"])
def test_notification_reservation_rechecks_weather_binding_before_using_subscription(tx, monkeypatch, change):
    from huahai_iot_farm import alert_notifications
    from huahai_iot_farm.repository import digest

    tx.codes.add("iot.alerts.read")
    spec = definition()
    event = {
        "status": "ACTIVE",
        "notification_generation": 1,
        "rule_version": 2,
        "rule_id": uuid4(),
        "evidence": {
            "_company_rule": spec,
            "_company_rule_hash": digest(spec),
            "source_versions": [
                {
                    "input_source": "WEATHER_FORECAST",
                    "source_version": 1,
                    "forecast_batch_id": str(uuid4()),
                    "expires_at": (NOW + timedelta(hours=24)).isoformat(),
                }
            ],
        },
    }
    station = uuid4()
    position = {
        "organization_id": str(ORG),
        "station_id": str(station),
        "latitude": "31",
        "longitude": "121",
        "version": "1",
    }
    current = {
        "source_version": 1,
        "provider": "TENCENT_LOCATION",
        "station_snapshot": position,
        "organization_id": ORG,
        "station_id": station,
        "latitude": 31,
        "longitude": 121,
        "station_version": "1",
    }
    if change == "version":
        current["source_version"] = 2
    elif change == "position":
        current["latitude"] = 32
    else:
        current["provider"] = None

    def query(sql, params=()):
        if "FROM farm.business_users" in sql:
            return {"active": True}
        if "FROM farm.pond_alert_events" in sql:
            return event
        if "FROM farm.pond_alert_settings" in sql:
            return None
        if "FROM farm.company_alert_rules" in sql:
            return {"status": "ENABLED", "active_version": 2, "active_definition": spec}
        if "FROM farm.production_units u JOIN farm.alert_weather_sources" in sql:
            return current
        raise AssertionError("不得在来源失效后消耗订阅或访问接收人身份")

    monkeypatch.setattr(tx, "one", query)
    result = alert_notifications._reserve(tx, {"unit_id": UNIT, "event_id": uuid4()}, object(), 1, NOW)
    assert result is None and not tx.writes


def test_overview_combines_basic_and_company_plan_per_unit_and_keeps_unconfigured_gap(tx, monkeypatch):
    other = uuid4()
    units = [
        {
            "unit_id": value,
            "station_id": uuid4(),
            "base_name": "基地",
            "code": str(index),
            "name": "塘",
            "status": "ACTIVE",
        }
        for index, value in enumerate((UNIT, other))
    ]
    rule = {
        "rule_id": uuid4(),
        "title": "合成",
        "status": "ENABLED",
        "active_version": 1,
        "active_definition": definition(),
    }
    monkeypatch.setattr(c, "_units", lambda *args, **kwargs: units)
    monkeypatch.setattr(c, "_list", lambda *args, **kwargs: [rule])
    monkeypatch.setattr(c.species_alerts, "_catalog", lambda *args: (None, []))

    def query(sql, params=()):
        if "FROM farm.pond_alert_settings" in sql:
            return [{"unit_id": UNIT, "rules": [{"metric_code": 41206, "enabled": True}]}]
        return []

    monkeypatch.setattr(tx, "all", query)
    result = c.overview(tx)
    assert result["summary"]["enabled_units"] == 1
    assert result["summary"]["incomplete_units"] == 2
    assert any(issue.get("reason_code") == "NO_ACTIVE_PLAN" for issue in result["units"][1]["issues"])
    tx.owner, tx.codes = False, {c.RULE_READ}
    restricted = c.overview(tx)
    assert restricted["summary"]["enabled_units"] is None
    assert restricted["summary"]["incomplete_units"] is None


@pytest.mark.parametrize("previous_kind,new_kind", [("RULE", "FORECAST"), ("FORECAST", "RULE")])
def test_continuous_or_retires_previous_source_category_and_opens_current_fact(
    tx, monkeypatch, previous_kind, new_kind
):
    previous_id = uuid4()
    original = {
        "truth": "TRUE",
        "condition": {"op": "compare", "source": "WATER" if previous_kind == "RULE" else "WEATHER_FORECAST"},
    }
    old = {
        "event_id": previous_id,
        "alert_type": previous_kind,
        "evidence": {"condition_result": deepcopy(original)},
    }
    query = tx.one
    monkeypatch.setattr(
        tx,
        "one",
        lambda sql, params=(): old if "SELECT * FROM farm.pond_alert_events" in sql else query(sql, params),
    )
    result = {
        "truth": "TRUE",
        "observed_at": NOW.isoformat(),
        "condition": {"op": "any"},
        "children": [
            {
                "truth": "TRUE" if new_kind == "RULE" else "FALSE",
                "condition": {"op": "compare", "source": "WATER"},
            },
            {
                "truth": "TRUE" if new_kind == "FORECAST" else "FALSE",
                "condition": {"op": "compare", "source": "WEATHER_FORECAST"},
            },
        ],
    }
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": uuid4(), "base_name": "基地", "code": "1", "name": "塘"},
        result,
        "OPEN",
        NOW,
        definition(),
        {"mode": "DISABLED"},
    )
    retirement = next(params for sql, params in tx.writes if "SET status='RETIRED'" in sql)
    event = next(value for table, value in tx.writes if table == "pond_alert_events")
    assert retirement[1].obj["retired_reason"] == "SUPPORT_SOURCE_CHANGED"
    assert event["alert_type"] == new_kind and event["status"] == "ACTIVE"
    assert event["source_type"] == ("WEATHER_FORECAST" if new_kind == "FORECAST" else "DEVICE")
    assert event["evidence"].obj["previous_event_id"] == str(previous_id)
    assert old["evidence"]["condition_result"] == original
    assert not any("SET status='RECOVERED'" in str(sql) for sql, _ in tx.writes)


def test_simulation_read_rechecks_untried_units_referenced_by_full_definition(tx, monkeypatch):
    other = uuid4()
    simulation_id = uuid4()
    row = {
        "simulation_id": simulation_id,
        "unit_ids": [UNIT],
        "definition": definition(unit_ids=[str(UNIT), str(other)]),
    }
    monkeypatch.setattr(tx, "all", lambda *args: [row])
    monkeypatch.setattr(c, "_units", lambda *args, **kwargs: [{"unit_id": UNIT}])
    assert c.simulations(tx)["items"] == []
    with pytest.raises(FarmError) as error:
        c.simulations(tx, simulation_id)
    assert error.value.code == "RESOURCE_NOT_FOUND"
    monkeypatch.setattr(c, "_units", lambda *args, **kwargs: [{"unit_id": UNIT}, {"unit_id": other}])
    assert c.simulations(tx, simulation_id)["simulation_id"] == simulation_id


def test_activate_permission_can_publish_another_authors_scoped_draft_and_keeps_review(tx):
    created = c.save(
        tx,
        c.RuleSave(
            client_command_id=uuid4(), expected_version=0, definition=definition(), reason="合成作者草稿"
        ),
    )
    tx.owner, tx.codes = False, {c.RULE_READ, c.RULE_ACTIVATE}
    active = c.action(
        tx,
        created["rule_id"],
        c.RuleAction(client_command_id=uuid4(), expected_version=1, reason="独立生效权"),
        enabled=True,
    )
    assert active["status"] == "ENABLED" and active["review_status"] == "NONE"
    assert tx.last_revision["operation"] == "CORRECT"
    assert tx.last_revision["no_review"] is True
    with pytest.raises(FarmError):
        c.save(
            tx,
            c.RuleSave(
                client_command_id=uuid4(),
                expected_version=2,
                definition=definition(),
                reason="不能借生效权改草稿",
            ),
            created["rule_id"],
        )


def test_explicit_confirm_permission_uses_existing_revision_chain_without_author_bypass_for_edits(tx):
    tx.owner, tx.codes, tx.record_kind = False, {"iot.alert_baselines.confirm"}, "ALERT_BASELINE"
    before = {"record_id": uuid4()}
    receipt = c._action_audit(
        tx,
        "ALERT_BASELINE",
        before,
        c.RuleAction(client_command_id=uuid4(), expected_version=1, reason="人工确认"),
    )[2]
    assert receipt["review_status"] == "NONE"
    with pytest.raises(FarmError):
        c.require(tx, "iot.alert_baselines.edit")


@pytest.mark.parametrize("risk_code", ["AMMONIA", "NITRITE", "NUTRIENTS"])
def test_nutrient_draft_hypothesis_uses_shared_simulation_without_live_side_effects(tx, monkeypatch, risk_code):
    from huahai_iot_farm import nutrient_risk

    tx.codes.add("iot.telemetry.read")
    value = next(t["definition"] for t in nutrient_risk.templates() if t["code"] == risk_code)
    value.update(unit_ids=[str(UNIT)], risk_basis="仅合成历史试算", sustain_seconds=60,
                 recovery_seconds=60, stale_after_seconds=120)
    value["condition"]["alignment_seconds"] = 30
    rows = []
    for leaf in value["condition"]["conditions"]:
        code = leaf["metric_code"]
        leaf["value"] = "8" if code == 41202 else "25"
        if leaf["statistic"] != "LATEST":
            leaf.update(value="2", window_seconds=300, minimum_samples=5, max_gap_seconds=60,
                        minimum_coverage_percent="80")
        for offset in range(0, 721, 60):
            number = ("8.5" if code == 41202 else "28") if risk_code == "AMMONIA" else "1" if risk_code == "NITRITE" else "6" if offset % 120 else "3"
            rows.append({"unit_id": UNIT, "metric_code": code, "value_text": number,
                         "observed_at": (NOW + timedelta(seconds=offset)).isoformat(),
                         "quality": "GOOD", "calibration_state": "VERIFIED", "source_type": "DEVICE",
                         "current_source": True, "source": "WATER", "point_id": "p", "channel_id": str(code)})
    monkeypatch.setattr(c, "live_observations", lambda *args: (rows, False))
    result = c.create_simulation(tx, c.SimulationCreate(
        client_command_id=uuid4(), definition=value, unit_ids=[UNIT], start_at=NOW,
        end_at=NOW + timedelta(seconds=721), mode="CURRENT_HYPOTHESIS", reason="合成风险草稿试算"))
    report = result["report"]
    assert report["units"][0]["result"]["risk_assessment"]["nature"] == "INDIRECT_RISK"
    assert any(segment["action"] == "OPEN" for segment in report["units"][0]["segments"])
    assert report["formal_events_written"] == report["outbox_written"] == 0
    assert [table for table, _ in tx.writes] == ["alert_simulations"]
