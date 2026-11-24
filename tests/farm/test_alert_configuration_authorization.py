"""新配置按动作和全范围授权、固定免复核；普通事实与通用更正保持原门禁。"""

from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_alert_rule_center import ACTOR, NOW, ORG, UNIT, Tx, definition

from huahai_iot_farm import alert_rule_center as c
from huahai_iot_farm import alert_weather as w
from huahai_iot_farm import models as m
from huahai_iot_farm.repository import FarmError, digest
from huahai_iot_farm.repository import Tx as RepositoryTx


def test_non_author_can_edit_scoped_rule_without_review_and_keeps_original_author():
    tx = Tx({c.RULE_EDIT}, owner=False)
    first = c.save(
        tx, c.RuleSave(client_command_id=uuid4(), expected_version=0, definition=definition(), reason="草稿")
    )
    changed = c.save(
        tx,
        c.RuleSave(
            client_command_id=uuid4(),
            expected_version=1,
            definition=definition(title="其他创建人的规则也可改"),
            reason="公司授权修改",
        ),
        first["rule_id"],
    )
    assert changed["draft_definition"]["title"] == "其他创建人的规则也可改"
    assert changed["review_status"] == "NONE" and tx.last_revision["no_review"] is True
    assert tx.last_revision["old"]["original_author_id"] != ACTOR
    assert tx.last_revision["record_id"] == first["record_id"]
    with pytest.raises(FarmError) as error:
        c.save(
            tx,
            c.RuleSave(
                client_command_id=uuid4(),
                expected_version=2,
                definition=definition(unit_ids=[str(uuid4())]),
                reason="越塘",
            ),
            first["rule_id"],
        )
    assert error.value.code == "RESOURCE_NOT_FOUND"
    tx.codes = {c.RULE_READ, c.RULE_ACTIVATE}
    with pytest.raises(FarmError):
        c.save(
            tx,
            c.RuleSave(
                client_command_id=uuid4(), expected_version=2, definition=definition(), reason="没有编辑权"
            ),
            first["rule_id"],
        )


def test_non_author_baseline_editor_gets_new_candidate_version_without_review(monkeypatch):
    baseline_id, record_id = uuid4(), uuid4()
    tx = Tx({"iot.alert_baselines.edit"}, owner=False)
    tx.record_kind = "ALERT_BASELINE"
    before = {
        "baseline_id": baseline_id,
        "record_id": record_id,
        "version": 2,
        "unit_id": UNIT,
        "metric_code": 41206,
        "point_id": None,
        "value": "4",
        "unit": "mg/L",
        "status": "CONFIRMED",
        "provenance": "旧固定基线",
        "valid_from": NOW,
        "valid_until": NOW + timedelta(days=1),
        "created_by": uuid4(),
    }
    original = tx.one

    def query(sql, params=()):
        if "FROM farm.alert_baselines" in sql:
            return before
        if sql.startswith("UPDATE farm.alert_baselines"):
            return {**before, "version": params[0], "value": params[1], "status": "CANDIDATE"}
        return original(sql, params)

    monkeypatch.setattr(tx, "one", query)
    result = c.create_baseline(
        tx,
        c.BaselineCreate(
            client_command_id=uuid4(),
            expected_version=2,
            unit_id=UNIT,
            metric_code=41206,
            value="5",
            unit="mg/L",
            provenance="公司授权新候选",
            valid_from=NOW,
            valid_until=NOW + timedelta(days=1),
            reason="修改",
        ),
        baseline_id,
    )
    assert result["version"] == 3 and result["status"] == "CANDIDATE"
    assert result["record_id"] == record_id and result["review_status"] == "NONE"
    assert tx.last_revision["no_review"] is True
    assert before["version"] == 2 and before["status"] == "CONFIRMED"
    with pytest.raises(FarmError):
        c.confirm_baseline(
            tx,
            baseline_id,
            c.RuleAction(client_command_id=uuid4(), expected_version=2, reason="编辑权不附带确认"),
        )


def replay_tx(kind, route, permission, response, *, granted=None, allowed_units=None):
    tx = object.__new__(RepositoryTx)
    tx.org, tx.actor = ORG, ACTOR
    record_id, station_id = uuid4(), uuid4()
    body = m.Command(client_command_id=uuid4())
    receipt = {
        "receipt_id": uuid4(),
        "payload_hash": digest({"route": route, "payload": body.model_dump(mode="json")}),
        "response": response,
    }
    tx.execute = lambda *args: None
    tx.all = lambda *args: [{"record_id": record_id}]
    tx.is_company_permission_owner = lambda: False
    tx.permissions = lambda: set(granted if granted is not None else [permission])
    tx.membership = lambda: {"is_reviewer": False}
    visible = set(map(str, allowed_units or [UNIT]))

    def resource(resource_kind, selected, **kwargs):
        if resource_kind == "unit" and str(selected) not in visible:
            raise FarmError("RESOURCE_NOT_FOUND", "越塘", 404)
        return {"unit_id": UNIT, "station_id": station_id}

    tx.resource = resource

    def query(sql, params=()):
        if "FROM farm.command_receipts" in sql:
            return receipt
        if "FROM farm.business_records" in sql:
            return {"record_id": record_id, "record_kind": kind, "original_author_id": uuid4()}
        if "FROM farm.company_alert_rules" in sql:
            return {"draft_definition": definition(), "active_definition": None}
        if "FROM farm.alert_baselines" in sql:
            return {"unit_id": UNIT}
        if "FROM farm.alert_weather_sources" in sql:
            return {"station_id": station_id}
        raise AssertionError(sql)

    tx.one = query
    return tx, body


@pytest.mark.parametrize(
    "kind,route,permission",
    [
        ("COMPANY_ALERT_RULE", "alert-rule-save:rule", c.RULE_EDIT),
        ("COMPANY_ALERT_RULE", "alert-rule-activate:rule", c.RULE_ACTIVATE),
        ("ALERT_BASELINE", "alert-baseline-candidate:base", "iot.alert_baselines.edit"),
        ("ALERT_BASELINE", "alert-baseline-confirm:base", "iot.alert_baselines.confirm"),
        ("ALERT_WEATHER_SOURCE", "alert-weather-source:station", "iot.weather.configure"),
    ],
)
def test_non_author_command_replay_rechecks_exact_action_permission(kind, route, permission):
    response = {"draft_definition": definition()} if kind == "COMPANY_ALERT_RULE" else {"unit_id": str(UNIT)}
    tx, body = replay_tx(kind, route, permission, response)
    result = tx.command(route, body, lambda: pytest.fail("重放不能再次执行写入"))
    assert result["replayed"] is True
    tx.permissions = lambda: {c.RULE_READ}
    with pytest.raises(FarmError) as error:
        tx.command(route, body, lambda: pytest.fail("撤权后不得执行"))
    assert error.value.code == "SCOPE_FORBIDDEN"


def test_command_replay_also_rechecks_historical_response_units():
    route = "alert-rule-save:rule"
    tx, body = replay_tx(
        "COMPANY_ALERT_RULE",
        route,
        c.RULE_EDIT,
        {"draft_definition": definition(), "active_definition": definition(unit_ids=[str(uuid4())])},
    )
    with pytest.raises(FarmError) as error:
        tx.command(route, body, lambda: pytest.fail("不能重放历史越塘快照"))
    assert error.value.code == "RESOURCE_NOT_FOUND"


@pytest.mark.parametrize(
    "kind,permission",
    [("STOCK", "production.stock"), ("PURCHASE", "inventory.purchase"), ("PHOTO", "photos.read")],
)
def test_new_configuration_permissions_do_not_remove_normal_record_author_guard(kind, permission):
    tx = object.__new__(RepositoryTx)
    tx.org, tx.actor = ORG, ACTOR
    tx.permissions = lambda: {
        permission,
        c.RULE_EDIT,
        c.RULE_ACTIVATE,
        "iot.alert_baselines.edit",
        "iot.weather.configure",
    }  # 没有更正 / 撤销记录权限时，配置类权限不能用来改别人的记录（第三期起不再有指定复核负责人）
    tx.membership = lambda: {"is_reviewer": False}
    tx.one = lambda *args: {"record_id": uuid4(), "record_kind": kind, "original_author_id": uuid4()}
    with pytest.raises(FarmError) as error:
        tx.record(uuid4(), edit=True)
    assert error.value.code == "SCOPE_FORBIDDEN" and "他人记录" in error.value.message


@pytest.mark.parametrize("kind", ["STOCK", "PURCHASE", "PHOTO"])
def test_normal_business_revisions_still_require_review(kind):
    tx = object.__new__(RepositoryTx)
    tx.org, tx.actor = ORG, ACTOR
    tx.membership = lambda: {"is_reviewer": False}
    inserted = []
    tx.insert = lambda table, values: inserted.append((table, values)) or values
    tx.new_revision(kind, NOW, {"synthetic": True})
    revision = next(values for table, values in inserted if table == "record_revisions")
    assert revision["review_requirement"] == "REQUIRED"


@pytest.mark.parametrize("field,value", [("no_review", False), ("review_requirement", "REQUIRED")])
@pytest.mark.parametrize(
    "model,extra",
    [
        (c.RuleSave, {"expected_version": 0, "definition": definition()}),
        (c.RuleAction, {"expected_version": 1}),
        (
            c.BaselineCreate,
            {
                "unit_id": UNIT,
                "metric_code": 41206,
                "value": "4",
                "unit": "mg/L",
                "provenance": "合成",
                "valid_from": NOW,
                "valid_until": NOW + timedelta(days=1),
            },
        ),
        (w.SourceSave, {"expected_version": 0, "provider": "TENCENT_LOCATION"}),
    ],
)
def test_client_cannot_override_server_owned_review_policy(model, extra, field, value):
    with pytest.raises(ValidationError) as error:
        model(client_command_id=uuid4(), reason="合成", **extra, **{field: value})
    assert any(item["loc"] == (field,) and item["type"] == "extra_forbidden" for item in error.value.errors())


def test_non_author_can_edit_weather_source_without_review_but_not_without_base_scope(monkeypatch):
    from test_alert_weather import PROOF, STATION, STATION_ROW
    from test_alert_weather import Tx as WeatherTx

    class JournalWeatherTx(WeatherTx):
        new_revision, finish = Tx.new_revision, Tx.finish

        def __init__(self):
            super().__init__()
            self.original_author = uuid4()
            self.source = {
                **self.source,
                "organization_id": self.org,
                "station_id": STATION,
                "record_id": uuid4(),
                "updated_by": self.original_author,
                "updated_at": NOW,
            }

        def one(self, sql, params=()):
            if "FROM farm.business_records" in sql:
                return {
                    "record_id": self.source["record_id"],
                    "record_kind": "ALERT_WEATHER_SOURCE",
                    "original_author_id": self.original_author,
                    "current_version": 1,
                    "current_revision_id": uuid4(),
                }
            if sql.startswith("INSERT INTO farm.alert_weather_sources"):
                self.source = {
                    **self.source,
                    "version": params[2],
                    "provider": params[3],
                    "location_proof": params[4].obj,
                    "station_snapshot": params[5].obj,
                    "updated_by": params[7],
                    "observed_point_ids": params[8],
                }
                return self.source
            return super().one(sql, params)

    tx = JournalWeatherTx()
    tx.codes = {"iot.weather.configure"}
    monkeypatch.setattr(w.weather, "target", lambda *args: dict(STATION_ROW))
    result = w.save(
        tx,
        STATION,
        w.SourceSave(
            client_command_id=uuid4(),
            expected_version=1,
            provider="TENCENT_LOCATION",
            reason="非创建人的基地配置授权",
        ),
        PROOF,
    )
    assert result["version"] == 2 and result["review_status"] == "NONE"
    assert tx.last_revision["no_review"] is True
    assert tx.last_revision["old"]["original_author_id"] == tx.original_author != tx.actor
    tx.whole_station = False
    with pytest.raises(FarmError):
        w.save(
            tx,
            STATION,
            w.SourceSave(
                client_command_id=uuid4(),
                expected_version=2,
                provider="TENCENT_LOCATION",
                reason="无基地范围",
            ),
            PROOF,
        )
    tx.whole_station, tx.codes = True, {"iot.weather.read"}
    with pytest.raises(FarmError):
        w.save(
            tx,
            STATION,
            w.SourceSave(
                client_command_id=uuid4(),
                expected_version=2,
                provider="TENCENT_LOCATION",
                reason="没有配置动作权",
            ),
            PROOF,
        )


@pytest.mark.parametrize("granted", [[c.RULE_READ], [c.RULE_ACTIVATE]])
def test_generic_record_access_does_not_turn_read_or_activate_into_edit(granted):
    tx, _ = replay_tx("COMPANY_ALERT_RULE", "alert-rule-save:rule", c.RULE_EDIT, {}, granted=granted)
    with pytest.raises(FarmError) as error:
        tx.record(uuid4(), edit=True)
    assert error.value.code == "SCOPE_FORBIDDEN" and "没有这项操作权限" in error.value.message


def test_weather_config_write_routes_defer_to_configure_scope_guard_and_reads_stay_separate():
    from huahai_iot_farm.permissions import route_permission

    base = "/organizations/company/stations/station"
    assert route_permission(base + "/weather-sources", "PUT") is None
    assert route_permission(base + "/weather-forecast/refresh", "POST") is None
    assert route_permission(base + "/weather-sources", "GET") is None
    assert route_permission(base + "/weather-forecast", "GET") == "iot.weather.read"
    assert route_permission(base + "/weather", "GET") == "iot.weather.read"


@pytest.mark.parametrize("permission", ["iot.alert_baselines.edit", "iot.alert_baselines.confirm"])
def test_baseline_setting_actions_can_read_required_metadata_without_sensor_permissions(
    monkeypatch, permission
):
    tx = Tx({permission}, owner=False)
    baseline_id = uuid4()
    row = {"baseline_id": baseline_id, "unit_id": UNIT, "version": 2, "value": "4", "status": "CANDIDATE"}
    monkeypatch.setattr(
        c,
        "_units",
        lambda *args: [
            {"unit_id": UNIT, "station_id": uuid4(), "code": "34", "name": "34塘", "base_name": "基地"}
        ],
    )
    monkeypatch.setattr(tx, "all", lambda *args: [row])
    original = tx.one
    monkeypatch.setattr(
        tx, "one", lambda sql, params=(): row if "FROM farm.alert_baselines" in sql else original(sql, params)
    )
    assert c.baselines(tx)["items"][0]["baseline_id"] == baseline_id
    assert c.baseline_versions(tx, baseline_id)["items"][0]["value"] == "4"
    tx.codes.clear()
    with pytest.raises(FarmError):
        c.baselines(tx)


def test_configure_only_can_read_source_metadata_but_not_forecast_or_current_weather(monkeypatch):
    from test_alert_weather import STATION
    from test_alert_weather import Tx as WeatherTx

    tx = WeatherTx()
    tx.codes = {"iot.weather.configure"}
    # 只要落入天气事实读取链便报错，配置元数据不得依赖它。
    monkeypatch.setattr(
        w.weather,
        "target",
        lambda *args: (_ for _ in ()).throw(FarmError("SCOPE_FORBIDDEN", "没有天气事实读取权", 403)),
    )
    metadata = w.sources(tx, STATION)
    assert metadata["permissions"] == {"can_configure": True, "can_read_weather": False}
    assert metadata["observed"]["items"] == [] and metadata["forecast"]["batches"] == []
    with pytest.raises(FarmError):
        w.forecast(tx, STATION, 24)
    tx.whole_station = False
    with pytest.raises(FarmError):
        w.sources(tx, STATION)


def test_configure_only_station_options_are_scope_filtered_metadata(monkeypatch):
    from test_alert_weather import STATION
    from test_alert_weather import Tx as WeatherTx

    tx = WeatherTx()
    tx.codes = {"iot.weather.configure"}
    tx.scope_sql = lambda kind, alias: ("whole_base_scope", ["scope-parameter"])
    seen = []

    def query(sql, params=()):
        seen.append((sql, params))
        return [{"station_id": STATION, "name": "可配置基地", "source_version": 2}]

    tx.all = query
    result = w.source_options(tx)
    assert result["items"] == [{"station_id": STATION, "name": "可配置基地", "source_version": 2}]
    assert "whole_base_scope" in seen[0][0] and seen[0][1] == [tx.org, "scope-parameter"]
    assert not ({"value", "temperature_c", "readings", "forecast"} & result["items"][0].keys())


@pytest.mark.parametrize("existing", [False, True])
def test_forecast_event_uses_publication_time_when_water_sample_is_earlier(monkeypatch, existing):
    from huahai_iot_farm import alert_rule_worker as worker

    tx = Tx()
    water_at, issued_at = NOW - timedelta(minutes=2), NOW - timedelta(minutes=1)
    result = {
        "truth": "TRUE",
        "observed_at": water_at.isoformat(),
        "forecast_issued_at": issued_at.isoformat(),
        "condition": {"op": "all"},
        "children": [
            {"truth": "TRUE", "condition": {"op": "compare", "source": "WATER"}},
            {"truth": "TRUE", "condition": {"op": "compare", "source": "WEATHER_FORECAST"}},
        ],
    }
    old = {
        "event_id": uuid4(),
        "alert_type": "FORECAST",
        "test_only": False,
        "evidence": {},
        "observed_at": water_at,
    }
    updates = []
    original = tx.one

    def query(sql, params=()):
        if "SELECT * FROM farm.pond_alert_events" in sql:
            return old if existing else None
        if sql.startswith("UPDATE farm.pond_alert_events SET evidence"):
            updates.append((sql, params))
            return {**old, "observed_at": params[1]}
        return original(sql, params)

    monkeypatch.setattr(tx, "one", query)
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": uuid4(), "base_name": "基地", "code": "34", "name": "塘"},
        result,
        "OPEN",
        NOW,
        definition(),
        {"mode": "DISABLED"},
    )
    if existing:
        assert updates[0][1][1] == issued_at
        assert "observed_at=%s" in updates[0][0]
    else:
        event = next(row for table, row in tx.writes if table == "pond_alert_events")
        assert event["alert_type"] == "FORECAST" and event["observed_at"] == issued_at
        assert event["evidence"].obj["condition_result"]["observed_at"] == water_at.isoformat()


def test_old_forecast_results_without_clock_metadata_keep_observed_at_fallback():
    from huahai_iot_farm import alert_rule_worker as worker

    tx = Tx()
    result = {
        "truth": "TRUE",
        "observed_at": NOW.isoformat(),
        "condition": {"op": "compare", "source": "WEATHER_FORECAST"},
    }
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": uuid4(), "base_name": "基地", "code": "34", "name": "塘"},
        result,
        "OPEN",
        NOW,
        definition(),
        {"mode": "DISABLED"},
    )
    event = next(row for table, row in tx.writes if table == "pond_alert_events")
    assert event["observed_at"] == NOW


def test_configure_only_refresh_returns_metadata_while_batch_keeps_canonical_forecast():
    from test_alert_weather import STATION
    from test_alert_weather import Tx as WeatherTx

    tx = WeatherTx()
    tx.codes = {"iot.weather.configure"}
    request_id = w.prepare_refresh(
        tx, STATION, w.Refresh(client_command_id=uuid4(), expected_version=1, reason="配置验证")
    )["request"]["request_id"]
    assert w.claim_refresh(tx, request_id)["claimed"] is True
    value = {
        "state": "AVAILABLE",
        "issued_at": NOW.isoformat(),
        "valid_from": (NOW + timedelta(hours=1)).isoformat(),
        "valid_until": (NOW + timedelta(hours=24)).isoformat(),
        "items": [{"temperature_c": "30"}],
    }
    result = w.finish_refresh(tx, request_id, value)
    assert result["status"] == "COMPLETED"
    assert result["forecast"]["items"] == [] and result["forecast"]["data_access"] == "METADATA_ONLY"
    assert tx.batch["payload"]["items"] == [{"temperature_c": "30"}]
    tx.codes.add("iot.weather.read")
    assert w._refresh_value(tx, value)["items"] == [{"temperature_c": "30"}]


@pytest.mark.parametrize("required", [False, True])
def test_selected_certificate_boolean_controls_category_instead_of_greedy_tree(required):
    from huahai_iot_farm import alert_rule_worker as worker

    result = {
        "truth": "TRUE",
        "requires_forecast": required,
        "condition": {"op": "any"},
        "children": [
            {"truth": "TRUE", "condition": {"op": "compare", "source": "WATER"}},
            {"truth": "TRUE", "condition": {"op": "compare", "source": "WEATHER_FORECAST"}},
        ],
    }
    assert worker._requires_forecast(result) is required
    result.pop("requires_forecast")
    assert worker._requires_forecast(result) is False


@pytest.mark.parametrize("existing", [False, True])
def test_measured_event_uses_selected_observation_clock_instead_of_unselected_older_branch(
    monkeypatch, existing
):
    from huahai_iot_farm import alert_rule_worker as worker

    tx = Tx()
    observed, clock = NOW - timedelta(minutes=2), NOW - timedelta(seconds=10)
    result = {
        "truth": "TRUE",
        "requires_forecast": False,
        "clock_mode": "OBSERVATION",
        "clock_at": clock.isoformat(),
        "observed_at": observed.isoformat(),
        "condition": {"op": "compare", "source": "WATER"},
    }
    old = {
        "event_id": uuid4(),
        "alert_type": "RULE",
        "test_only": False,
        "evidence": {},
        "observed_at": observed,
    }
    updates = []
    original = tx.one

    def query(sql, params=()):
        if "SELECT * FROM farm.pond_alert_events" in sql:
            return old if existing else None
        if sql.startswith("UPDATE farm.pond_alert_events SET evidence"):
            updates.append(params)
            return {**old, "observed_at": params[1]}
        return original(sql, params)

    monkeypatch.setattr(tx, "one", query)
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": uuid4(), "base_name": "基地", "code": "34", "name": "塘"},
        result,
        "OPEN",
        NOW,
        definition(),
        {"mode": "DISABLED"},
    )
    event = next((row for table, row in tx.writes if table == "pond_alert_events"), None)
    assert (updates[0][1] if existing else event["observed_at"]) == clock


def test_aligned_engine_certificate_keeps_required_forecast_category_and_batch():
    from huahai_iot_farm import alert_rule_worker as worker

    station, batch = str(uuid4()), str(uuid4())
    issued = NOW - timedelta(seconds=30)
    water = definition()["condition"]
    predicted = {
        "op": "compare",
        "source": "WEATHER_FORECAST",
        "metric_code": 41101,
        "statistic": "MAX",
        "comparison": "GT",
        "value": "10",
        "forecast_hours": 24,
        "window_seconds": 86400,
        "minimum_samples": 2,
        "max_gap_seconds": 86400,
        "minimum_coverage_percent": "90",
    }
    ph = {**water, "metric_code": 41202, "value": "7"}
    condition = {
        "op": "all",
        "alignment_seconds": 60,
        "conditions": [{"op": "any", "alignment_seconds": 60, "conditions": [water, predicted]}, ph],
    }

    def reading(code, value, at, point, **extra):
        return {
            "event_id": str(uuid4()),
            "unit_id": UNIT,
            "metric_code": code,
            "value_text": value,
            "observed_at": at.isoformat(),
            "source": "WATER",
            "input_source": "WATER",
            "source_type": "DEVICE",
            "quality": "GOOD",
            "calibration_state": "VERIFIED",
            "current_source": True,
            "point_id": point,
            "channel_id": point,
            **extra,
        }

    rows = [reading(41206, "3", NOW - timedelta(seconds=120), "old-do"), reading(41202, "6", NOW, "ph")]
    rows.extend(
        reading(
            41101,
            "20",
            NOW + timedelta(hours=hour),
            station,
            source="WEATHER_FORECAST",
            input_source="WEATHER_FORECAST",
            source_type="WEATHER_FORECAST",
            calibration_state="NOT_APPLICABLE",
            valid_at=(NOW + timedelta(hours=hour)).isoformat(),
            issued_at=issued.isoformat(),
            expires_at=(NOW + timedelta(hours=25)).isoformat(),
            source_version=2,
            forecast_batch_id=batch,
        )
        for hour in (1, 24)
    )
    result = c._result(definition(condition=condition, stale_after_seconds=600), rows, now=NOW, unit_id=UNIT)
    assert result["truth"] == "TRUE" and result["requires_forecast"] is True
    assert worker._requires_forecast(result) is True
    assert result["source_versions"][0]["forecast_batch_id"] == batch
    tx = Tx()
    worker._event(
        tx,
        {"rule_id": uuid4(), "active_version": 2},
        {"unit_id": UNIT, "station_id": station, "base_name": "基地", "code": "34", "name": "塘"},
        result,
        "OPEN",
        NOW,
        definition(condition=condition),
        {"mode": "DISABLED"},
    )
    event = next(row for table, row in tx.writes if table == "pond_alert_events")
    assert event["alert_type"] == "FORECAST" and event["observed_at"] == issued


def test_selected_supporting_paths_resolve_exact_compare_nodes_instead_of_greedy_any():
    measured = {"truth": "TRUE", "condition": {"op": "compare", "source": "WATER"}}
    forecast = {"truth": "TRUE", "condition": {"op": "compare", "source": "WEATHER_FORECAST"}}
    ph = {"truth": "TRUE", "condition": {"op": "compare", "source": "WATER"}}
    result = {
        "truth": "TRUE",
        "condition": {"op": "all"},
        "supporting_paths": [[0, 1], [1]],
        "children": [{"truth": "TRUE", "condition": {"op": "any"}, "children": [measured, forecast]}, ph],
    }
    assert c.supporting_results(result) == [forecast, ph]
    assert c.supporting_results({"truth": "TRUE", "condition": {"op": "compare"}, "supporting_paths": [[]]})


@pytest.mark.parametrize("paths", [[], [[3]], [[True]], [[0]], "not-paths"])
def test_invalid_selected_supporting_paths_fail_explicitly(paths):
    result = {
        "truth": "TRUE",
        "condition": {"op": "all"},
        "supporting_paths": paths,
        "children": [{"truth": "FALSE", "condition": {"op": "compare", "source": "WATER"}}],
    }
    with pytest.raises(FarmError) as error:
        c.supporting_results(result)
    assert error.value.code == "DEPENDENCY_NOT_READY"


def test_selected_input_indices_use_filtered_available_rows_without_timestamp_or_event_id_guessing(
    monkeypatch,
):
    from huahai_iot_farm import rule_engine

    rows = [
        {"source": "WEATHER_OBSERVED", "metric_code": 41101, "source_version": 11, "point_id": "unavailable"},
        {
            "source": "WEATHER_FORECAST",
            "metric_code": 41101,
            "source_version": 22,
            "forecast_batch_id": "selected-batch",
            "point_id": "forecast",
        },
    ]
    monkeypatch.setattr(
        rule_engine,
        "evaluate_condition",
        lambda *args, **kwargs: {"truth": "TRUE", "evidence": [], "supporting_input_indices": [0]},
    )
    result = c._result(definition(), rows, now=NOW, unit_id=UNIT, unavailable_sources={"WEATHER_OBSERVED"})
    assert result["source_versions"] == [
        {
            "source_version": 22,
            "forecast_batch_id": "selected-batch",
            "point_id": "forecast",
            "input_source": "WEATHER_FORECAST",
        }
    ]


@pytest.mark.parametrize("indices", [[True], [-1], [1], None, "0", []])
def test_invalid_selected_input_indices_fail_without_freezing_the_wrong_source(monkeypatch, indices):
    from huahai_iot_farm import rule_engine

    monkeypatch.setattr(
        rule_engine,
        "evaluate_condition",
        lambda *args, **kwargs: {"truth": "TRUE", "evidence": [], "supporting_input_indices": indices},
    )
    with pytest.raises(FarmError) as error:
        c._result(definition(), [{"source": "WATER"}], now=NOW, unit_id=UNIT)
    assert error.value.code == "DEPENDENCY_NOT_READY"


def test_old_flat_evidence_without_input_indices_still_freezes_its_source_version(monkeypatch):
    from huahai_iot_farm import rule_engine

    monkeypatch.setattr(
        rule_engine,
        "evaluate_condition",
        lambda *args, **kwargs: {
            "truth": "TRUE",
            "condition": {"op": "compare"},
            "evidence": [{"event_id": "legacy"}],
        },
    )
    result = c._result(
        definition(),
        [
            {
                "source": "WEATHER_FORECAST",
                "metric_code": 41101,
                "event_id": "legacy",
                "source_version": 2,
                "forecast_batch_id": "old-contract",
            }
        ],
        now=NOW,
        unit_id=UNIT,
    )
    assert result["source_versions"][0]["forecast_batch_id"] == "old-contract"


def test_permission_owner_without_weather_read_uses_configuration_metadata_and_never_gets_forecast_values():
    from test_alert_weather import STATION
    from test_alert_weather import Tx as WeatherTx

    tx = WeatherTx()
    tx.codes = {"iot.weather.configure"}
    tx.is_company_permission_owner = lambda: True
    metadata = w.sources(tx, STATION)
    assert metadata["permissions"]["can_configure"] is True
    assert metadata["permissions"]["can_read_weather"] is False
    assert w._refresh_value(tx, {"state": "AVAILABLE", "items": [{"temperature_c": "30"}]})["items"] == []
    with pytest.raises(FarmError):
        w.forecast(tx, STATION, 24)
