"""智能worker隔离演练：真实DSL/投影/状态机，假事务；不连接数据库或供应商。"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError

from huahai_iot_farm import alert_drills as d
from huahai_iot_farm import alert_rule_worker as worker
from huahai_iot_farm import point_profiles, pond_alerts, rule_engine
from huahai_iot_farm.repository import FarmError, digest

NOW = datetime(2026, 10, 23, 12, tzinfo=UTC)


def unpack(value):
    return deepcopy(value.obj if hasattr(value, "obj") else value)


class Tx:
    """仅模拟SQL存取；实际worker、条件判定和transition不替换。"""

    def __init__(self):
        self.org, self.actor, self.station, self.unit, self.point, self.rule_id, self.baseline_id = (
            uuid4() for _ in range(7)
        )
        self.run_id = uuid4()
        self.permissions = {
            "iot.alerts.read",
            "iot.alert_simulations.read",
            "iot.alert_simulations.run",
            "iot.telemetry.read",
        }
        self.allowed = True
        self.marker = f"RULE_DRILL:{self.run_id}"
        self.unit_row = {
            "unit_id": self.unit,
            "station_id": self.station,
            "unit_type": "POND",
            "status": "ACTIVE",
            "name": "1号塘",
            "code": "1",
        }
        self.binding = {
            "binding_id": str(uuid4()),
            "point_id": str(self.point),
            "valid_from": NOW - timedelta(days=1),
            "valid_until": None,
        }
        profile = point_profiles.project_rows(
            str(self.unit),
            [{"point_id": str(self.point), "observed_at": NOW}],
            {"changes": [], "legacy_bindings": [self.binding]},
        )[0]["point_profile"]
        leaf = {
            "op": "compare",
            "source": "WATER",
            "metric_code": 41206,
            "statistic": "LATEST",
            "comparison": "LT",
            "value": "4",
            "point_id": str(self.point),
        }
        deviation = {
            **leaf,
            "statistic": "DEVIATION_PERCENT",
            "value": "-20",
            "baseline_id": str(self.baseline_id),
            "baseline_version": 2,
        }
        definition = rule_engine.validate_definition(
            {
                "title": "合成水质组合",
                "unit_ids": [str(self.unit)],
                "condition": {"op": "all", "alignment_seconds": 0, "conditions": [leaf, deviation]},
                "severity": "CRITICAL",
                "sustain_seconds": 30,
                "recovery_seconds": 20,
                "stale_after_seconds": 120,
            }
        )
        self.rule = {
            "rule_id": self.rule_id,
            "status": "ENABLED",
            "active_version": 2,
            "active_definition": definition,
            "effective_at": NOW,
        }
        self.baseline = {
            "baseline_id": self.baseline_id,
            "version": 2,
            "status": "CONFIRMED",
            "unit_id": str(self.unit),
            "point_id": str(self.point),
            "metric_code": 41206,
            "value": "6",
            "unit": "mg/L",
            "valid_from": NOW - timedelta(days=1),
            "valid_until": NOW + timedelta(days=1),
            "position_snapshot": {"schema_version": 1, "points": {str(self.point): profile}},
        }
        self.states, self.events, self.receipts, self.sql = {}, [], {}, []

    def manifest(self):
        return d.DrillManifest(
            schema_version=1,
            run_id=self.run_id,
            organization_id=self.org,
            station_id=self.station,
            unit_id=self.unit,
            point_ids=(self.point,),
            rules=(
                d.RulePin(
                    rule_id=self.rule_id,
                    active_version=2,
                    definition_hash=digest(self.rule["active_definition"]),
                ),
            ),
            started_at=NOW,
        )

    def membership(self):
        if not self.allowed:
            raise FarmError("SCOPE_FORBIDDEN", "成员已撤销", 403)
        return {"status": "ACTIVE"}

    def require(self, permission):
        if permission not in self.permissions:
            raise FarmError("SCOPE_FORBIDDEN", "没有权限", 403)

    def resource(self, kind, identity):
        if not self.allowed or kind != "unit" or str(identity) != str(self.unit):
            raise FarmError("RESOURCE_NOT_FOUND", "无塘权限", 404)
        return dict(self.unit_row)

    def one(self, sql, params=()):
        self.sql.append(sql)
        if "company_source" in sql:
            return {
                "company_source": "TEST_GENERATOR",
                "company_truth": "TEST_ONLY",
                "company_marker": self.marker,
                "station_source": "TEST_GENERATOR",
                "station_truth": "TEST_ONLY",
                "station_marker": self.marker,
                "station_status": "ACTIVE",
                "base_name": "合成基地",
            }
        if "FROM farm.company_alert_rules" in sql:
            return deepcopy(self.rule) if params[1] == self.rule_id else None
        if "FROM farm.alert_baseline_versions" in sql:
            return deepcopy(self.baseline)
        if "FROM farm.company_alert_rule_states" in sql:
            return deepcopy(self.states.get((params[1], "AND NOT test_only" not in sql)))
        if "FROM farm.pond_alert_events" in sql:
            return next(
                (
                    deepcopy(e)
                    for e in self.events
                    if e["fingerprint"] == params[1] and e["status"] == "ACTIVE"
                ),
                None,
            )
        if sql.startswith("UPDATE farm.pond_alert_events"):
            event = next(e for e in self.events if e["event_id"] == params[-1])
            event["evidence"].update(unpack(params[0]))
            event.update(observed_at=params[1], updated_at=params[2], revision=event["revision"] + 1)
            return deepcopy(event)
        if "overview_iot" in sql or "alert_rule_observations" in sql:
            pytest.fail("演练不能查询正式遥测")
        return None

    def all(self, sql, params=()):
        self.sql.append(sql)
        if "FROM iot.measurement_points" in sql:
            return [{"point_id": self.point}]
        if "FROM farm.company_alert_rule_states" in sql:
            return [deepcopy(s) for s in self.states.values() if s["test_only"] is True]
        if "FROM farm.pond_alert_events" in sql:
            return [
                deepcopy(e)
                for e in self.events
                if e["test_only"] is True and e["evidence"]["drill"]["run_id"] == params[1]
            ]
        if "FROM farm.unit_point_bindings" in sql:
            return [dict(self.binding)]
        if "FROM farm.alert_point_profile_changes" in sql:
            return []
        return []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        if sql.startswith("INSERT INTO farm.company_alert_rule_states"):
            org, rule, unit, version, test, state, result, at = params
            self.states[(rule, test)] = {
                "organization_id": org,
                "rule_id": rule,
                "unit_id": unit,
                "rule_version": version,
                "test_only": test,
                "state": unpack(state),
                "result": unpack(result),
                "evaluated_at": at,
            }
        elif sql.startswith("UPDATE farm.pond_alert_events SET status='RECOVERED'"):
            event = next(e for e in self.events if e["event_id"] == params[-1])
            event.update(
                status="RECOVERED",
                recovered_at=params[0],
                updated_at=params[1],
                revision=event["revision"] + 1,
            )
            event["evidence"].update(unpack(params[2]))

    def insert(self, table, value):
        assert table == "pond_alert_events", "不允许写入发件箱或采样"
        row = {key: unpack(item) for key, item in value.items()}
        row.update(notification_generation=1, revision=1, recovered_at=None)
        self.events.append(row)
        return deepcopy(row)

    def command(self, route, body, fn):
        key, hashed = str(body.client_command_id), digest(body.model_dump(mode="json"))
        if key in self.receipts:
            old_hash, old = self.receipts[key]
            if old_hash != hashed:
                raise FarmError("COMMAND_PAYLOAD_CONFLICT", "命令内容改变", 409)
            return {**old, "replayed": True}
        result = fn()
        self.receipts[key] = hashed, result
        return {**result, "replayed": False}


def step(tx, index, at, value, *, sampled_at=None):
    return d.DrillStep(
        client_command_id=uuid4(),
        step_index=index,
        label=f"合成步骤{index}",
        evaluated_at=NOW + timedelta(seconds=at),
        samples=(
            d.DrillSample(
                event_id=uuid4(),
                point_id=tx.point,
                channel_id="synthetic-do",
                metric_code=41206,
                value_text=value,
                observed_at=NOW + timedelta(seconds=at if sampled_at is None else sampled_at),
                source_type="TEST_GENERATOR",
                test_only=True,
            ),
        ),
    )


def test_actual_smart_worker_persists_isolated_chain_and_never_queries_telemetry_or_outbox(monkeypatch):
    tx, points = Tx(), []
    manifest = tx.manifest()
    monkeypatch.setattr(pond_alerts, "_outbox", lambda *args: pytest.fail("测试事件不能进入outbox调用"))
    for index, (at, value, sampled_at) in enumerate(
        [
            (0, "6", 0),
            (10, "3", 10),
            (41, "3", 41),
            (61, "3", 41),
            (70, "6", 70),
            (100, "6", 70),
            (101, "6", 101),
            (110, "3", 110),
            (141, "3", 141),
        ]
    ):
        result = worker.evaluate_drill(tx, manifest, step(tx, index, at, value, sampled_at=sampled_at))
        assert result["test_only"] is True and result["evaluated_rules"] == 1
        points.append(d.read(tx, manifest))
    assert points[0]["rules"][0]["truth"] == "FALSE" and points[0]["items"] == []
    assert points[1]["rules"][0]["active"] is False and points[1]["items"] == []
    assert points[2]["items"][0]["status"] == points[3]["items"][0]["status"] == "ACTIVE"
    assert points[4]["items"][0]["status"] == points[5]["items"][0]["status"] == "ACTIVE"
    assert points[6]["items"][0]["status"] == "RECOVERED"
    assert len(points[-1]["items"]) == 2 and points[-1]["items"][-1]["status"] == "ACTIVE"
    assert points[2]["items"][0]["alert_id"] != points[-1]["items"][-1]["alert_id"]
    assert all(e["source_type"] == "TEST_GENERATOR" and e["test_only"] is True for e in tx.events)
    assert set(tx.states) == {(tx.rule_id, True)}
    assert all(value is False for value in points[-1]["policy"].values())
    assert points[-1]["capability"] == d.CAPABILITY and "evidence" not in points[-1]["items"][0]
    for item in points[-1]["items"]:
        assert item["alert_id"].startswith("drill:")
        assert not {"event_id", "notification_generation", "revision"} & item.keys()
        assert not any(str(event["event_id"]) in str(item) for event in tx.events)
        with pytest.raises(ValueError):
            from uuid import UUID

            UUID(item["alert_id"])
    assert not any("alert_rule_observations" in sql or "channel_ingest" in sql for sql in tx.sql)


def test_command_replay_rechecks_scope_markers_and_pinned_rule_before_returning_old_result():
    tx = Tx()
    manifest = tx.manifest()
    body = step(tx, 0, 0, "6")
    original = worker.evaluate_drill(tx, manifest, body)
    assert worker.evaluate_drill(tx, manifest, body)["replayed"] is True
    assert len(tx.states) == 1 and not tx.events
    tx.permissions.remove("iot.alert_simulations.run")
    with pytest.raises(FarmError) as error:
        worker.evaluate_drill(tx, manifest, body)
    assert error.value.status == 403
    tx.permissions.add("iot.alert_simulations.run")
    tx.rule["active_version"] += 1
    with pytest.raises(FarmError) as error:
        worker.evaluate_drill(tx, manifest, body)
    assert error.value.code == "VERSION_CONFLICT"
    assert original["test_only"] is True


@pytest.mark.parametrize("change", ["source", "bool", "coerced_bool", "point", "code", "time", "extra"])
def test_rejects_untrusted_or_out_of_scope_sample_context_before_writing(change):
    tx = Tx()
    manifest = tx.manifest()
    raw = step(tx, 0, 0, "3").model_dump(mode="json")
    item = raw["samples"][0]
    if change == "source":
        item["source_type"] = "DEVICE"
    if change == "bool":
        item["test_only"] = False
    if change == "coerced_bool":
        item["test_only"] = 1
    if change == "point":
        item["point_id"] = str(uuid4())
    if change == "code":
        item["metric_code"] = 999999
    if change == "time":
        item["observed_at"] = (NOW + timedelta(seconds=1)).isoformat()
    if change == "extra":
        item["collection_provenance"] = {"managed": False}
    with pytest.raises((ValidationError, FarmError)):
        worker.evaluate_drill(tx, manifest, raw)
    assert tx.states == {} and tx.events == []


def test_scope_run_marker_version_and_step_mismatch_fail_closed():
    tx = Tx()
    manifest = tx.manifest()
    tx.marker = "RULE_DRILL:another-run"
    with pytest.raises(FarmError):
        worker.evaluate_drill(tx, manifest, step(tx, 0, 0, "3"))
    assert not tx.states
    tx.marker = manifest.marker
    worker.evaluate_drill(tx, manifest, step(tx, 0, 0, "6"))
    with pytest.raises(FarmError):
        worker.evaluate_drill(tx, manifest, step(tx, 2, 10, "3"))
    tx.states[(tx.rule_id, True)]["result"]["drill"]["run_id"] = str(uuid4())
    with pytest.raises(FarmError):
        d.read(tx, manifest)


def test_read_does_not_return_events_when_current_permissions_or_pinned_configuration_changed():
    tx = Tx()
    manifest = tx.manifest()
    worker.evaluate_drill(tx, manifest, step(tx, 0, 0, "6"))
    tx.rule["active_definition"]["title"] = "另一版"
    with pytest.raises(FarmError):
        d.read(tx, manifest)
    tx.rule["active_definition"]["title"] = "合成水质组合"
    tx.permissions.remove("iot.alert_simulations.read")
    with pytest.raises(FarmError) as error:
        d.read(tx, manifest)
    assert error.value.status == 403


class Service:
    local_test_mode = True

    def __init__(self, tx):
        self.tx = tx

    def context(self, request, organization_id):
        return {"user_id": self.tx.actor}

    def run(self, actor, organization_id, operation):
        return operation(self.tx)


def app_with_drill(tx, *, host="testclient", local=True):
    app = FastAPI()
    service = Service(tx)
    service.local_test_mode = local

    @app.exception_handler(FarmError)
    async def error(request, exc):
        return JSONResponse({"error": {"reason_code": exc.code}}, status_code=exc.status)

    d.install_local_routes(app, service=service, manifest_loader=lambda identity: tx.manifest())
    return TestClient(app, client=(host, 12345))


def test_private_route_reads_persisted_state_only_and_rejects_wrong_run_company_or_remote_host():
    tx = Tx()
    manifest = tx.manifest()
    worker.evaluate_drill(tx, manifest, step(tx, 0, 0, "6"))
    path = f"/api/iot/farm/v1/organizations/{tx.org}/alert-drills/{tx.run_id}"
    client = app_with_drill(tx)
    response = client.get(path)
    assert response.status_code == 200 and response.json()["data"]["mode"] == "RULE_DRILL"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert client.post(path, json={"samples": []}).status_code == 405
    assert client.get(path.replace(str(tx.org), str(uuid4()))).status_code == 404
    assert client.get(path.replace(str(tx.run_id), str(uuid4()))).status_code == 404
    assert app_with_drill(tx, host="192.0.2.1").get(path).status_code == 404
    assert app_with_drill(tx, local=False).get(path).status_code == 404


def test_manifest_loader_does_not_accept_world_readable_or_symlink_files(tmp_path):
    tmp_path.chmod(0o700)
    tx = Tx()
    manifest = tx.manifest()
    path = tmp_path / f"{manifest.run_id}.json"
    path.write_text(manifest.model_dump_json())
    path.chmod(0o600)
    assert d.load_manifest(tmp_path, manifest.run_id) == manifest
    path.chmod(0o644)
    with pytest.raises(FarmError):
        d.load_manifest(tmp_path, manifest.run_id)
    path.chmod(0o600)
    link = tmp_path / f"{uuid4()}.json"
    link.symlink_to(path)
    with pytest.raises(FarmError):
        d.load_manifest(tmp_path, UUID_FROM_NAME(link))


def UUID_FROM_NAME(path):
    from uuid import UUID

    return UUID(path.stem)


def test_production_farm_router_does_not_install_local_drill_entry(tmp_path):
    from huahai_iot_farm.api import create_farm_app

    app = create_farm_app(
        lambda: pytest.fail("不能连接数据库"),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
    )
    assert not any("alert-drills" in getattr(route, "path", "") for route in app.routes)


def test_read_only_display_id_is_rejected_by_normal_mute_route_before_any_database_access(tmp_path):
    from huahai_iot_farm.api import create_farm_app

    tx = Tx()
    tx.rule["active_definition"]["sustain_seconds"] = 0
    manifest = tx.manifest()
    worker.evaluate_drill(tx, manifest, step(tx, 0, 0, "3"))
    item = d.read(tx, manifest)["items"][0]
    assert "notification_generation" not in item and item["alert_id"] != str(tx.events[0]["event_id"])
    app = create_farm_app(
        lambda: pytest.fail("显示ID必须在访问数据库前被拒绝"),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
    )
    response = TestClient(app).post(
        f"/api/iot/farm/v1/organizations/{tx.org}/alert-center/{item['alert_id']}/mute",
        json={"client_command_id": str(uuid4()), "notification_generation": 1},
    )
    # 旧 mute 路由已停用：不再解析请求体，也不会碰数据库；没有登录凭据 → 401（有登录则是 410 UPGRADE_REQUIRED）
    assert response.status_code == 401


@pytest.mark.parametrize("revoked", [False, True])
def test_public_sync_cannot_disclose_private_drill_receipt_even_to_original_actor(tmp_path, revoked):
    from huahai_iot_farm.api import create_farm_app

    tx = Tx()
    if revoked:
        tx.permissions.clear()
        tx.allowed = False
    response = {"run_id": str(tx.run_id), "unit_id": str(tx.unit), "phase": {"label": "PRIVATE_DRILL"}}
    receipt = {"receipt_id": uuid4(), "route_key": f"alert-drill-step:{tx.run_id}", "response": response}
    tx.one = lambda *args: receipt
    tx.with_base_units = lambda callback: callback(tx)
    app = create_farm_app(
        lambda: pytest.fail("不连接数据库"),
        private_storage_root=tmp_path,
        load_alert_provider_from_environment=False,
    )
    app.state.farm_service.context = lambda *args: {"user_id": tx.actor}
    app.state.farm_service.run = lambda actor, organization, callback: callback(tx)
    path = f"/api/iot/farm/v1/organizations/{tx.org}/sync/receipts/{uuid4()}"
    result = TestClient(app).get(path)
    assert (
        result.status_code == 404 and "PRIVATE_DRILL" not in result.text and str(tx.run_id) not in result.text
    )
    if not revoked:
        receipt["route_key"] = "unrelated-command"
        assert TestClient(app).get(path).status_code == 200


@pytest.mark.parametrize("fault", ["run", "unit", "rule_version", "state", "truth", "step_time"])
def test_corrupt_persisted_state_never_falls_back_to_old_or_partial_view(fault):
    tx = Tx()
    manifest = tx.manifest()
    worker.evaluate_drill(tx, manifest, step(tx, 0, 0, "6"))
    state = tx.states[(tx.rule_id, True)]
    if fault == "run":
        state["result"]["drill"]["run_id"] = str(uuid4())
    if fault == "unit":
        state["unit_id"] = uuid4()
    if fault == "rule_version":
        state["rule_version"] += 1
    if fault == "state":
        state["state"]["drill"]["step_index"] += 1
    if fault == "truth":
        state["result"]["truth"] = {"invalid": True}
    if fault == "step_time":
        state["evaluated_at"] += timedelta(seconds=1)
    with pytest.raises(FarmError):
        d.read(tx, manifest)
