from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_admin import screen_ponds as p
from huahai_iot_farm.repository import FarmError, serializable

ORG, BASE, OTHER_BASE, UNIT, OTHER_UNIT, POINT, OTHER_POINT, GATEWAY, ASSET = [str(uuid4()) for _ in range(9)]
NOW = datetime.now(UTC)
USER = SimpleNamespace(user_id=str(uuid4()))
STATION = SimpleNamespace(
    station_id=BASE,
    organization_id=ORG,
    data_truth="TEST_ONLY",
    source_type="TEST_GENERATOR",
    truth_label="本地合成",
)
CONFIG = {"modules": ["metrics", "trends", "devices", "alerts"], "metric_codes": [], "channel_refs": []}
UNIT_ROW = {
    "unit_id": UNIT,
    "organization_id": ORG,
    "station_id": BASE,
    "code": "1",
    "name": "一号塘",
    "unit_type": "POND",
    "status": "ACTIVE",
    "area_value": "10",
    "area_unit": "MU",
}


def proof(**patch):
    return {
        "managed": True,
        "resolution_state": "RESOLVED",
        "is_current": True,
        "physical_asset_id": ASSET,
        "unit_id": UNIT,
        "business_station_id": BASE,
        "deployment_period_id": "deployment",
        "installation_period_id": "installation",
        "effective_from": "2026-10-01T00:00:00Z",
        **patch,
    }


def channel(**patch):
    return {
        "gateway_id": GATEWAY,
        "channel_id": "oxygen",
        "asset_id": "technical-asset",
        "point_id": POINT,
        "metric_code": 41206,
        "name": "溶氧",
        "unit": "mg/L",
        "config_revision": 1,
        "binding_revision": 1,
        "gateway_code": "盒子一",
        "collection_provenance": proof(),
        **patch,
    }


def metadata(**patch):
    return {
        "point_id": POINT,
        "name": "溶氧探头",
        "attribution_state": "RESOLVED",
        "attribution": proof(),
        "channel_options": [{"channel_id": "oxygen", "metric_code": 41206}],
        **patch,
    }


def reading(**patch):
    return {
        "station_id": BASE,
        "gateway_id": GATEWAY,
        "channel_id": "oxygen",
        "point_id": POINT,
        "metric_code": 41206,
        "unit": "mg/L",
        "asset_id": "technical-asset",
        "observed_at": NOW.isoformat(),
        "collection_provenance": proof(),
        "config_revision": 1,
        "binding_revision": 1,
        "original": {
            "value_text": "3.125",
            "quality": "GOOD",
            "calibration_state": "UNVERIFIED",
            "source_type": "TEST_GENERATOR",
        },
        **patch,
    }


class Tx:
    org = ORG

    def __init__(self):
        self.allowed = {"iot.telemetry.read", "iot.alerts.read", "collection.read"}
        self.units = [deepcopy(UNIT_ROW)]
        self.metadata = [metadata()]
        self.current_channels = lambda: [channel()]
        self.canonical_channels = {}
        self.readings = [reading()]
        self.history = []
        self.device_rows = []
        self.legacy_readings = []
        self.legacy_alerts = []
        self.queries = []
        self.analysis = None
        self.member = {"membership_id": str(uuid4()), "version": 1}

    def membership(self):
        return self.member

    def permissions(self):
        return self.allowed.copy()

    def scope_sql(self, kind, alias):
        assert (kind, alias) == ("unit", "u")
        return "farm_scope_is_current", []

    def all(self, sql, params=()):
        self.queries.append((sql, params))
        if "WITH deployed AS MATERIALIZED" in sql:
            assert params[:3] == (ORG, UNIT, BASE)
            return self.device_rows
        if "farm.sensor_channel_instances" in sql:
            return []  # 探头没换过盒子
        if "farm.screen_followed_channels" in sql:
            return []
        assert "farm_scope_is_current" in sql and "u.station_id=%s" in sql
        assert "u.status='ACTIVE'" not in sql, "停用塘不得永久失去历史入口"
        return [row for row in self.units if row["station_id"] == str(params[1])]

    def resource(self, kind, identifier):
        assert kind == "unit"
        found = next((row for row in self.units if row["unit_id"] == str(identifier)), None)
        if found is None:
            raise FarmError("RESOURCE_NOT_FOUND", "资源不可访问", 404)
        return found

    def one(self, sql, params=()):
        self.queries.append((sql, params))
        if "to_regprocedure(%s)" in sql:
            return {"available": False}
        if "farm.pond_map_member()" in sql:
            return {"member": True}
        if "farm.resolve_collection_source" in sql:
            assert params[0] == params[3] and params[1] == params[4]
            assert "farm.collection_gateway_evidence(%s,%s)->>'config_hash'" in sql
            return {"proof": self.canonical_channels.get(params[6], {})}
        if "SELECT clock_timestamp()" in sql:
            return {"current_at": NOW}
        if "farm.screen_pond_legacy_alerts" in sql:
            return {"history": {"items": self.legacy_alerts,
                                "module_status": "OK" if self.legacy_alerts else "NO_DATA"}}
        if "farm.screen_pond_legacy_observations" in sql:
            return {"items": self.legacy_readings}
        if "farm.screen_pond_history_channels" in sql:
            return {"items": self.history}
        if "farm.screen_pond_current_channels" in sql:
            assert params == (UNIT,)
            return {"items": self.current_channels()}
        if "farm.alert_point_metadata" in sql:
            assert params == (UNIT,) and "clock_timestamp()" in sql
            return {"items": self.metadata}
        if "farm.pond_water_analysis_read" in sql:
            assert params == (UNIT,)
            return {"analysis": self.analysis}
        assert "farm.screen_pond_telemetry" in sql
        assert str(params[0]) == UNIT
        return {"items": self.readings}


def service(tx, *, linked=True):
    calls = []

    def run(actor, organization, callback):
        calls.append(actor)
        assert str(organization) == ORG and actor["iam_stations"] == [BASE]
        assert actor["admin_user_id"] == USER.user_id
        assert "platform_permission_admin" not in actor and "owner_permission_admin" not in actor
        return serializable(callback(tx))

    def repository_run(actor, organization, callback, *, read_only=False, admin_id=None, iam_stations=None,
                       **_screen):
        assert type(read_only) is bool
        return run({"user_id": actor, "admin_user_id": admin_id, "iam_stations": iam_stations},
                   organization, callback)

    return SimpleNamespace(
        repository=SimpleNamespace(linked_actor=lambda _: {"user_id": "linked"} if linked else None,
                                   run=repository_run),
        run=run,
        calls=calls,
    )


@pytest.fixture(autouse=True)
def alert_pages(monkeypatch):
    def center(tx, **options):
        assert options["status"] == "ACTIVE"
        if options.get("unit_id"):
            tx.resource("unit", options["unit_id"])
        tx.last_alert_options = options
        return {"items": [], "health": {"evaluation_state": "NOT_STARTED"}, "has_more": False}

    monkeypatch.setattr(p.alert_view, "center", center)
    monkeypatch.setattr(
        p.alert_presentation,
        "present",
        lambda tx, value: {**value, "location_context": {"single_base": True}},
    )


def test_directory_is_complete_current_user_company_base_and_keeps_inactive_history():
    tx = Tx()
    tx.units += [
        {**UNIT_ROW, "unit_id": OTHER_UNIT, "status": "INACTIVE"},
        {**UNIT_ROW, "unit_id": "foreign", "station_id": OTHER_BASE},
    ]
    result = p.catalog(service(tx), USER, STATION, "published")
    assert {row["unit_id"] for row in result["items"]} == {UNIT, OTHER_UNIT}
    assert result["total"] == 2 and result["complete"] is True
    assert result["viewer_id"] == USER.user_id and result["organization_id"] == ORG
    before = result["scope_fingerprint"]
    tx.allowed.remove("collection.read")
    assert p.catalog(service(tx), USER, STATION, "published")["scope_fingerprint"] != before
    tx.allowed.clear()
    assert {row["unit_id"] for row in p.catalog(service(tx), USER, STATION, "published")["items"]} == {
        UNIT,
        OTHER_UNIT,
    }


def test_unknown_or_cross_base_unit_rejected_before_base_channel_metadata():
    tx = Tx()
    loaded = []
    for identifier in (OTHER_UNIT, str(uuid4())):
        with pytest.raises(FarmError) as error:
            p.snapshot(
                service(tx), USER, STATION, "published", CONFIG, identifier, lambda: loaded.append(True)
            )
        assert error.value.status == 404
    assert loaded == []
    # 没有业务身份（办公室大屏幕账号）：不拿任何业务身份，交给库按电脑会话核对（不是大屏幕账号由库拒绝）
    unlinked = service(tx, linked=False)
    p.catalog(unlinked, USER, STATION, "published")
    assert unlinked.calls[-1]["user_id"] is None and unlinked.calls[-1]["screen_account"] is True


def test_snapshot_only_current_unit_points_and_readings_no_technical_provenance_leak():
    tx = Tx()
    foreign = channel(
        point_id=OTHER_POINT, channel_id="foreign", collection_provenance=proof(unit_id=OTHER_UNIT)
    )
    tx.readings += [
        reading(point_id=OTHER_POINT, channel_id="foreign", collection_provenance=proof(unit_id=OTHER_UNIT))
    ]
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [channel(), foreign])
    assert len(result["observations"]) == len(result["channels"]) == 1
    assert result["observations"][0]["value_text"] == "3.125"
    assert {row["unit_id"] for row in result["observations"]} == {UNIT}
    assert result["summary"]["gateway_count"] == result["summary"]["sensor_count"] == 1
    assert "collection_provenance" not in result["channels"][0]
    assert "collection_provenance" not in result["observations"][0]
    assert result["alert_page"]["health"]["evaluation_state"] == "NOT_STARTED"
    assert tx.last_alert_options["unit_id"] == UNIT


@pytest.mark.parametrize(
    "change", ["conflict", "different-installation", "different-deployment", "unproven", "wrong-base"]
)
def test_current_device_metadata_cannot_fall_back_to_technical_base_or_old_binding(change):
    tx = Tx()
    row = channel()
    if change == "conflict":
        tx.metadata[0]["attribution_state"] = "CONFLICT"
    else:
        key, value = {
            "different-installation": ("installation_period_id", "other"),
            "different-deployment": ("deployment_period_id", "other"),
            "unproven": ("resolution_state", "UNPROVEN"),
            "wrong-base": ("business_station_id", OTHER_BASE),
        }[change]
        row["collection_provenance"][key] = value
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [row])
    assert result["observations"] == result["channels"] == result["devices"] == []
    assert result["unassigned_policy"] == "NEEDS_REVIEW_NO_BASE_FALLBACK"


def test_legacy_requires_explicit_current_unit_binding_and_does_not_override_managed_proof():
    tx = Tx()
    tx.metadata[0]["attribution"] = {"managed": False, "unit_id": UNIT, "binding_id": "binding"}
    good = channel(collection_provenance=None)
    assert (
        len(p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [good])["channels"])
        == 1
    )
    bad = channel(collection_provenance=proof(resolution_state="UNPROVEN"))
    assert p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [bad])["channels"] == []


def test_missing_one_feature_is_module_forbidden_not_resource_failure():
    tx = Tx()
    tx.allowed = {"iot.telemetry.read"}
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [channel()])
    assert result["module_status"]["metrics"] == "OK"
    assert result["module_status"]["devices"] == result["module_status"]["alerts"] == "FORBIDDEN"
    assert result["alert_page"] is None and result["summary"]["active_alert_count"] is None


def test_published_refs_metrics_and_disabled_modules_are_not_implicitly_expanded():
    tx = Tx()
    config = {**CONFIG, "metric_codes": [41201]}
    result = p.snapshot(service(tx), USER, STATION, "published", config, UNIT, lambda: [channel()])
    assert result["module_status"]["metrics"] == "NOT_PUBLISHED"
    assert result["observations"] == []
    disabled = {**CONFIG, "modules": []}
    result = p.snapshot(
        service(tx),
        USER,
        STATION,
        "published",
        disabled,
        UNIT,
        lambda: pytest.fail("全部模块关闭不能读设备目录"),
    )
    assert set(result["module_status"].values()) == {"DISABLED"}


def test_unselected_critical_scope_and_exclusion_are_server_scoped():
    tx = Tx()
    value = p.critical(service(tx), USER, STATION, "published", CONFIG)
    assert value["excluded_unit_id"] is None and value["station_id"] == BASE
    assert tx.last_alert_options["severity"] == "CRITICAL" and tx.last_alert_options["station_id"] == BASE
    p.critical(service(tx), USER, STATION, "published", CONFIG, UNIT)
    assert tx.last_alert_options["exclude_unit_id"] == UNIT
    with pytest.raises(FarmError):
        p.critical(service(tx), USER, STATION, "published", CONFIG, OTHER_UNIT)


def _critical_row(alert_id, unit_id, unit_type):
    return {
        "alert_id": alert_id, "unit_id": unit_id, "unit_type": unit_type, "station_id": BASE,
        "severity": "CRITICAL", "status": "ACTIVE", "test_only": False, "source_type": "ALERT_ENGINE",
    }


def _critical_with(monkeypatch, rows):
    def center(tx, **options):
        tx.last_alert_options = options
        return {"items": rows, "has_more": False}

    monkeypatch.setattr(p.alert_view, "center", center)


def test_pond_screen_other_critical_lists_ponds_only(monkeypatch):
    """混合基地：塘口画面（带排除参数）的“其他塘紧急”不含地块严重预警和天气预警；
    不带排除参数（地块画面）照旧含地块。"""
    other = str(uuid4())
    rows = [_critical_row("p", other, "POND"), _critical_row("f", str(uuid4()), "FIELD"),
            _critical_row("w", None, None)]
    _critical_with(monkeypatch, rows)
    tx = Tx()
    pond_screen = p.critical(service(tx), USER, STATION, "published", CONFIG, UNIT)
    assert [i["alert_id"] for i in pond_screen["items"]] == ["p"]
    field_screen = p.critical(service(tx), USER, STATION, "published", CONFIG)
    assert [i["alert_id"] for i in field_screen["items"]] == ["p", "f", "w"]


def test_pond_only_base_other_critical_unchanged(monkeypatch):
    rows = [_critical_row("p1", str(uuid4()), "POND"), _critical_row("p2", str(uuid4()), "POND")]
    _critical_with(monkeypatch, rows)
    tx = Tx()
    got = p.critical(service(tx), USER, STATION, "published", CONFIG, UNIT)
    assert [i["alert_id"] for i in got["items"]] == ["p1", "p2"] and got["module_status"] == "OK"


def test_series_uses_sample_time_canonical_projection_not_current_channel_catalog_after_move():
    tx = Tx()
    tx.units[0]["status"] = "INACTIVE"
    tx.metadata = []
    old = NOW - timedelta(hours=1)
    tx.readings = [
        reading(observed_at=old.isoformat(), collection_provenance=proof(is_current=False)),
        reading(observed_at=NOW.isoformat(), collection_provenance=proof(unit_id=OTHER_UNIT)),
        reading(observed_at=old.isoformat(), point_id=OTHER_POINT),
    ]
    result = p.series(
        service(tx),
        USER,
        STATION,
        "published",
        CONFIG,
        UNIT,
        start=old - timedelta(minutes=1),
        end=NOW + timedelta(minutes=1),
        gateway=GATEWAY,
        channel="oxygen",
        point=POINT,
        metric=41206,
        buckets=48,
    )
    assert len(result["items"]) == 1 and result["items"][0]["observed_at"] == old.isoformat()
    assert result["sampling"] == result["aggregation_method"] == "LAST_OBSERVATION_PER_BUCKET"
    assert result["unit_status"] == "INACTIVE" and result["aggregated"] is False
    assert not any("alert_point_metadata" in sql for sql, _ in tx.queries)
    params = next(params for sql, params in tx.queries if "farm.screen_pond_telemetry" in sql)
    assert params[0] == UNIT and params[4] is False and params[5:7] == (GATEWAY, "oxygen")


@pytest.mark.parametrize("state", ["FORBIDDEN", "DISABLED", "NOT_PUBLISHED"])
def test_series_module_refusal_does_not_clear_valid_screen_or_query_other_sources(state):
    tx, config = Tx(), deepcopy(CONFIG)
    if state == "FORBIDDEN":
        tx.allowed = {"iot.alerts.read"}
    elif state == "DISABLED":
        config["modules"].remove("trends")
    else:
        config["channel_refs"] = [{"gateway_id": GATEWAY, "channel_id": "other"}]
    result = p.series(
        service(tx),
        USER,
        STATION,
        "published",
        config,
        UNIT,
        start=NOW - timedelta(hours=1),
        end=NOW,
        gateway=GATEWAY,
        channel="oxygen",
        point=POINT,
        metric=41206,
        buckets=48,
    )
    assert result["module_status"] == state and result["items"] == []
    assert not any("farm.screen_pond_telemetry" in sql for sql, _ in tx.queries)


@pytest.fixture
def http_scene():
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from huahai_iot_admin.models import AdminUser, DataTruth, OrganizationRecord, StationRecord, SystemRole
    from huahai_iot_admin.repository import InMemoryAdminRepository
    from huahai_iot_admin.screens import install_screen_routes

    tx = Tx()
    user = AdminUser(
        USER.user_id, "local", "本地大屏账号", "x", frozenset({SystemRole.ORG_ADMIN}), frozenset({ORG})
    )
    current = {"user": user, "channels": [channel()], "whole_station_reads": []}
    tx.current_channels = lambda: current["channels"]

    def station_catalog(station):
        current["whole_station_reads"].append(station.station_id)
        return current["channels"]

    repo = InMemoryAdminRepository(
        organizations=[
            OrganizationRecord(
                ORG, "本地公司", "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "合成", False
            )
        ],
        stations=[
            StationRecord(
                BASE, ORG, "base", "基地", "ACTIVE", "TEST_GENERATOR", DataTruth.TEST_ONLY, "合成", False
            ),
            StationRecord(
                OTHER_BASE,
                ORG,
                "other",
                "另基地",
                "ACTIVE",
                "TEST_GENERATOR",
                DataTruth.TEST_ONLY,
                "合成",
                False,
            ),
        ],
    )
    app = FastAPI()

    def require(request, csrf=False):
        if current["user"] is None:
            raise HTTPException(401)
        return SimpleNamespace(user=current["user"])

    install_screen_routes(
        app,
        repository=repo,
        require_session=require,
        success=lambda request, value: JSONResponse({"data": value}),
        api_error=lambda status, code, message: HTTPException(status, code),
        channel_reader=SimpleNamespace(catalog=station_catalog),
        farm_service=service(tx),
    )
    with TestClient(app, headers={"Idempotency-Key": "local"}) as client:
        yield client, current, tx, app


def publish_http(client, *, refs=None):
    prefix = "/api/iot/admin/v1"
    current = client.get(prefix + f"/stations/{BASE}/screen-draft").json()["data"]
    config = {**current["draft"]["config"], "channel_refs": refs or []}
    draft = client.patch(
        prefix + f"/stations/{BASE}/screen-draft",
        json={"expected_version": current["draft"]["version"], "config": config},
    )
    assert draft.status_code == 200, draft.text
    published = client.post(
        prefix + f"/stations/{BASE}/screen-publish",
        json={
            "expected_draft_version": draft.json()["data"]["draft"]["version"],
            "expected_screen_version": current["screen"]["version"],
            "reason": "本地测试",
        },
    )
    assert published.status_code == 200, published.text


def test_http_published_screen_gate_farm_intersection_and_viewer_identity(http_scene):
    from dataclasses import replace

    client, current, tx, _ = http_scene
    path = f"/api/iot/admin/v1/screens/{BASE}/ponds"
    assert client.get(path).status_code == 404
    publish_http(client)
    result = client.get(path)
    assert result.status_code == 200, result.text
    value = result.json()["data"]
    assert value["viewer_id"] == USER.user_id and value["items"][0]["unit_id"] == UNIT
    assert (
        value["station"]["station_id"] == BASE
        and value["screen"]["published_revision_id"] == value["revision_id"]
    )
    current["user"] = replace(current["user"], station_scopes=frozenset({OTHER_BASE}))
    assert client.get(path).status_code == 404
    current["user"] = None
    assert client.get(path).status_code == 401


def test_http_screen_only_read_mapping_and_unit_query_no_base_fallback(http_scene):
    from dataclasses import replace

    from huahai_iot_admin.models import SystemRole
    from huahai_iot_admin.permission_routes import route_permission

    client, current, tx, _ = http_scene
    publish_http(client)
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.VIEWER}))
    paths = [
        f"/screens/{BASE}/ponds",
        f"/screens/{BASE}/pond-critical-alerts",
        f"/screens/{BASE}/ponds/{UNIT}/snapshot",
    ]
    for path in paths:
        assert route_permission("/api/iot/admin/v1" + path, "GET").surface == "SCREEN"
        response = client.get("/api/iot/admin/v1" + path)
        assert response.status_code == 200, response.text
    assert [item["channel_id"] for item in response.json()["data"]["channels"]] == ["oxygen"]
    assert current["whole_station_reads"] == []
    assert [args for sql, args in tx.queries if "farm.screen_pond_current_channels" in sql] == [(UNIT,)]
    wrong = client.get(f"/api/iot/admin/v1/screens/{BASE}/ponds/{OTHER_UNIT}/snapshot")
    assert wrong.status_code == 404
    scoped = client.get(
        "/api/iot/admin/v1/screen-overview/pond-alerts",
        params={
            "organization_id": ORG,
            "station_id": BASE,
            "unit_id": UNIT,
        },
    )
    assert scoped.status_code == 200 and str(tx.last_alert_options["unit_id"]) == UNIT
    denied = client.get(
        "/api/iot/admin/v1/screen-overview/pond-alerts",
        params={
            "organization_id": ORG,
            "station_id": BASE,
            "unit_id": OTHER_UNIT,
        },
    )
    assert denied.status_code == 404


def test_http_old_channel_ref_no_longer_current_does_not_destroy_authorized_history(http_scene):
    client, current, tx, _ = http_scene
    publish_http(client, refs=[{"gateway_id": GATEWAY, "channel_id": "oxygen"}])
    current["channels"] = []
    tx.units[0]["status"] = "INACTIVE"
    path = f"/api/iot/admin/v1/screens/{BASE}"
    bootstrap = client.get(path + "/bootstrap")
    assert bootstrap.status_code == 200 and bootstrap.json()["data"]["available_channels"] == []
    assert bootstrap.json()["data"]["selection_state"] == "POND_SELECTION_REQUIRED"
    assert client.get(path + "/ponds").status_code == 200
    result = client.get(
        path + f"/ponds/{UNIT}/series",
        params={
            "time_from": (NOW - timedelta(hours=1)).isoformat(),
            "time_to": (NOW + timedelta(minutes=1)).isoformat(),
            "gateway_id": GATEWAY,
            "channel_id": "oxygen",
            "point_id": POINT,
            "metric_code": 41206,
        },
    )
    assert result.status_code == 200, result.text
    assert result.json()["data"]["unit_status"] == "INACTIVE"
    assert result.json()["data"]["items"][0]["unit_id"] == UNIT
    missing_identity = client.get(
        path + f"/ponds/{UNIT}/series",
        params={
            "time_from": NOW.isoformat(),
            "time_to": (NOW + timedelta(minutes=1)).isoformat(),
            "gateway_id": GATEWAY,
            "channel_id": "oxygen",
            "metric_code": 41206,
        },
    )
    assert missing_identity.status_code == 422


def planned_channel():
    target, instance = str(uuid4()), str(uuid4())
    planned = proof(
        basis="REGISTERED_PLAN",
        target_id=target,
        target_registered_at=NOW.isoformat(),
        technical_asset_id="technical-asset",
        point_id=POINT,
        channel_id="oxygen",
        metric_code=41206,
        config_revision=2,
        binding_revision=1,
        config_hash="a" * 64,
        channel_instance_id=instance,
        deployment_period_id=None,
        installation_period_id=None,
        control_eligible=False,
    )
    planned["config_target"] = {
        "target_id": target,
        "gateway_id": GATEWAY,
        "technical_asset_id": "technical-asset",
        "physical_asset_id": ASSET,
        "config_revision": 2,
        "config_hash": "a" * 64,
        "point_id": POINT,
        "recorded_at": NOW.isoformat(),
        "channel_instance_ids": [instance],
    }
    return channel(config_revision=2, collection_provenance=planned)


def test_planned_target_requires_stable_anchor_and_exact_current_config_evidence():
    tx = Tx()
    row = planned_channel()
    # 元数据可能来自旧配置，只以不变锚点核同一实物，并独立检查当前配置证明。
    anchor = deepcopy(row["collection_provenance"])
    anchor["config_revision"], anchor["config_hash"] = 1, "old"
    tx.metadata = [metadata(attribution=anchor)]
    selected, _ = p._channels(tx, UNIT_ROW, [row], CONFIG)
    assert selected[0]["attribution_basis"] == "REGISTERED_PLAN"
    for mutate in (
        lambda proof: proof.update(target_id="other"),
        lambda proof: proof.update(channel_instance_id="other"),
        lambda proof: proof.update(binding_revision=2),
        lambda proof: proof["config_target"].update(gateway_id=OTHER_BASE),
        lambda proof: proof.update(config_target=None),
        lambda proof: proof.update(control_eligible=True),
    ):
        broken = deepcopy(row)
        mutate(broken["collection_provenance"])
        assert p._channels(tx, UNIT_ROW, [broken], CONFIG)[0] == []


def test_shared_legacy_point_keeps_independently_proven_probe_channels():
    tx = Tx()
    first, second = planned_channel(), planned_channel()
    physical = str(uuid4())
    second.update(channel_id="temperature", metric_code=41201, asset_id="second-probe")
    second["collection_provenance"].update(
        channel_id="temperature", metric_code=41201, technical_asset_id="second-probe",
        physical_asset_id=physical,
    )
    second["collection_provenance"]["config_target"].update(
        technical_asset_id="second-probe", physical_asset_id=physical,
    )
    tx.metadata = [metadata(
        attribution_state="CONFLICT", attribution=None,
        channel_options=[{"channel_id": row["channel_id"], "metric_code": row["metric_code"]}
                         for row in (first, second)],
    )]
    tx.canonical_channels = {row["channel_id"]: deepcopy(row["collection_provenance"])
                             for row in (first, second)}
    selected, _ = p._channels(tx, UNIT_ROW, [first, second], CONFIG)
    assert {row["physical_asset_id"] for row in selected} == {ASSET, physical}
    assert tx.metadata[0]["attribution_state"] == "CONFLICT"
    for patch in (
        {"unit_id": OTHER_UNIT}, {"business_station_id": OTHER_BASE},
        {"resolution_state": "UNPROVEN"}, {"is_current": False},
        {"binding_revision": 99}, {"physical_asset_id": None},
        {"managed": False},
        {"point_id": OTHER_POINT}, {"control_eligible": True},
    ):
        broken = deepcopy(second)
        broken["collection_provenance"].update(patch)
        assert p._channels(tx, UNIT_ROW, [broken], CONFIG)[0] == []
    forged = deepcopy(second)
    forged["collection_provenance"]["target_id"] = "forged-target"
    forged["collection_provenance"]["config_target"]["target_id"] = "forged-target"
    assert p._channels(tx, UNIT_ROW, [forged], CONFIG)[0] == []
    tx.canonical_channels[second["channel_id"]]["resolution_state"] = "UNPROVEN"
    assert p._channels(tx, UNIT_ROW, [second], CONFIG)[0] == []


def test_shared_point_after_actual_box_move_keeps_each_probe_identity():
    tx = Tx()
    row = channel(collection_provenance=proof(basis="ACTUAL_DEPLOYMENT", point_id=POINT))
    tx.metadata = [metadata(attribution_state="CONFLICT", attribution=None)]
    tx.canonical_channels["oxygen"] = deepcopy(row["collection_provenance"])
    selected, _ = p._channels(tx, UNIT_ROW, [row], CONFIG)
    assert selected[0]["physical_asset_id"] == ASSET
    sql, params = next(item for item in tx.queries if "farm.resolve_collection_source" in item[0])
    assert params[2] is None and params[3:5] == (GATEWAY, 1)
    tx.canonical_channels["oxygen"]["installation_period_id"] = "another-installation"
    assert p._channels(tx, UNIT_ROW, [row], CONFIG)[0] == []


def test_history_channel_catalog_and_series_use_exact_physical_and_output_unit():
    tx = Tx()
    tx.metadata = []
    tx.history = [
        {
            **channel(),
            "physical_asset_id": ASSET,
            "first_observed_at": NOW.isoformat(),
            "last_observed_at": NOW.isoformat(),
            "source_types": ["DEVICE"],
            "point_name": "别塘当前名",
        }
    ]
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [])
    assert result["channels"] == [] and result["history_channels"][0]["physical_asset_id"] == ASSET
    assert result["history_channels"][0]["point_name"] is None and result["module_status"]["trends"] == "OK"
    result = p.series(
        service(tx),
        USER,
        STATION,
        "published",
        CONFIG,
        UNIT,
        start=NOW - timedelta(hours=1),
        end=NOW + timedelta(minutes=1),
        gateway=GATEWAY,
        channel="oxygen",
        point=POINT,
        metric=41206,
        buckets=48,
        physical=ASSET,
        asset="technical-asset",
        output_unit="mg/L",
    )
    assert result["requested_identity"]["physical_asset_id"] == ASSET
    assert result["requested_identity"]["asset_id"] == "technical-asset"
    query = next(params for sql, params in reversed(tx.queries) if "farm.screen_pond_telemetry" in sql)
    assert query[8:] == (ASSET, "technical-asset", 48, "mg/L", False)
    tx.readings[0]["unit"] = "ppm"
    assert (
        p.series(
            service(tx),
            USER,
            STATION,
            "published",
            CONFIG,
            UNIT,
            start=NOW - timedelta(hours=1),
            end=NOW + timedelta(minutes=1),
            gateway=GATEWAY,
            channel="oxygen",
            point=POINT,
            metric=41206,
            buckets=48,
            physical=ASSET,
            asset="technical-asset",
            output_unit="mg/L",
        )["items"]
        == []
    )


def test_truth_markers_are_server_owned_and_field_base_rejects_synthetic_current_and_history():
    tx = Tx()
    tx.history = [{**channel(), "source_types": ["TEST_GENERATOR"]}]
    field = SimpleNamespace(**{**vars(STATION), "data_truth": "FIELD", "source_type": "DEVICE"})
    result = p.snapshot(service(tx), USER, field, "published", CONFIG, UNIT, lambda: [channel()])
    assert not result["test_only"] and not result["synthetic_observations_allowed"]
    assert result["observations"] == [] and result["history_channels"] == []
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [channel()])
    assert result["test_only"] and result["synthetic_observations_allowed"]
    assert result["observations"][0]["source_type"] == "TEST_GENERATOR"
    assert result["observations"][0]["control_eligible"] is False


def test_only_screen_members_can_read_pond_numbers_without_opening_any_business_module():
    tx = Tx()
    tx.allowed.clear()
    assert p.catalog(service(tx), USER, STATION, "published")["items"][0]["unit_id"] == UNIT
    result = p.snapshot(
        service(tx),
        USER,
        STATION,
        "published",
        CONFIG,
        UNIT,
        lambda: pytest.fail("无模块权限不能读取基地通道"),
    )
    assert result["observations"] == [] and result["devices"] == [] and result["alert_page"] is None
    assert all(
        result["module_status"][name] == "FORBIDDEN"
        for name in ("metrics", "trends", "devices", "alerts", "legacy_metrics")
    )


def legacy_reading(**patch):
    return {
        "event_id": "old:event",
        "gateway_id": GATEWAY,
        "sensor_id": None,
        "metric_code": 41206,
        "value_text": "4.50",
        "unit": None,
        "observed_at": NOW.isoformat(),
        "received_at": NOW.isoformat(),
        "source_type": "TEST_GENERATOR",
        "quality": "GOOD",
        "unit_id": UNIT,
        "station_id": BASE,
        "organization_id": ORG,
        "attribution_basis": "LEGACY_CONFIRMED",
        "manifest_id": str(uuid4()),
        "historical_only": True,
        "control_eligible": False,
        "read_only": True,
        **patch,
    }


def test_mapped_v1_history_stays_separate_keeps_unknown_unit_and_never_invents_probe():
    tx = Tx()
    tx.metadata, tx.readings = [], []
    tx.legacy_readings = [legacy_reading()]
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [])
    old = result["legacy_observations"][0]
    assert (
        old["unit"] is None and old["sensor_id"] is None and "channel_id" not in old and "point_id" not in old
    )
    assert result["observations"] == result["channels"] == []
    assert result["summary"]["point_count"] == 0 and result["module_status"]["legacy_metrics"] == "OK"
    query = next(params for sql, params in tx.queries if "screen_pond_legacy_observations" in sql)
    assert query[2] - query[1] == 31 * 24 * 3600 * 1000
    field = SimpleNamespace(**{**vars(STATION), "data_truth": "FIELD", "source_type": "DEVICE"})
    assert (
        p.snapshot(service(tx), USER, field, "published", CONFIG, UNIT, lambda: [])["legacy_observations"]
        == []
    )
    tx.legacy_readings[0]["unit_id"] = OTHER_UNIT
    with pytest.raises(FarmError, match="归属"):
        p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [])


def test_deployed_gateway_without_sensor_or_reading_is_not_lost_or_claimed_online():
    tx = Tx()
    tx.metadata, tx.readings = [], []
    tx.device_rows = [
        {
            "kind": "GATEWAY",
            "equipment_id": GATEWAY,
            "gateway_id": GATEWAY,
            "physical_asset_id": None,
            "name": "塘口盒子",
        }
    ]
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [])
    assert result["summary"]["gateway_count"] == 1
    assert result["devices"][0]["online_status"] == "UNKNOWN" and result["devices"][0]["last_seen_at"] is None
    tx.device_rows *= 2
    with pytest.raises(FarmError) as error:
        p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: [])
    assert error.value.status == 409


def test_device_publication_filters_do_not_leak_other_sensor_of_same_gateway():
    tx = Tx()
    other_asset = str(uuid4())
    tx.device_rows = [
        {
            "kind": "GATEWAY",
            "equipment_id": GATEWAY,
            "gateway_id": GATEWAY,
            "physical_asset_id": None,
            "name": "盒子",
        },
        {
            "kind": "SENSOR",
            "equipment_id": ASSET,
            "gateway_id": GATEWAY,
            "physical_asset_id": ASSET,
            "name": "已发布",
        },
        {
            "kind": "SENSOR",
            "equipment_id": other_asset,
            "gateway_id": GATEWAY,
            "physical_asset_id": other_asset,
            "name": "未发布",
        },
    ]
    config = {**CONFIG, "channel_refs": [{"gateway_id": GATEWAY, "channel_id": "oxygen"}]}
    result = p.snapshot(service(tx), USER, STATION, "published", config, UNIT, lambda: [channel()])
    assert {row["equipment_id"] for row in result["devices"]} == {GATEWAY, ASSET}
    hidden = {**config, "metric_codes": [41208]}
    result = p.snapshot(service(tx), USER, STATION, "published", hidden, UNIT, lambda: [channel()])
    assert result["devices"] == [] and result["module_status"]["metrics"] == "NOT_PUBLISHED"


def test_alert_fields_whitelist_keeps_display_state_without_handler_names(monkeypatch):
    event = {"alert_id": "e", "unit_id": UNIT, "station_id": BASE, "status": "ACTIVE", "severity": "WARNING",
             "test_only": False, "source_type": "ALERT_ENGINE", "pond_name": "测试1", "location_label": "测试1",
             "display_state": "CLAIMED", "claimed_by_name": "张三", "handled_by_name": "李四", "note": "x"}
    monkeypatch.setattr(p.alert_presentation, "present", lambda tx, page: {**page, "items": [event]})
    item = p._alert_page(Tx(), unit_id=UNIT, station_id=BASE)["items"][0]
    assert item["display_state"] == "CLAIMED" and item["pond_name"] == "测试1"
    assert not {"claimed_by_name", "handled_by_name", "note"} & set(item)


def test_formal_alert_projection_rejects_test_wrong_pond_and_excludes_technical_fields(monkeypatch):
    tx = Tx()
    event = {
        "alert_id": "event",
        "unit_id": UNIT,
        "station_id": BASE,
        "status": "ACTIVE",
        "severity": "CRITICAL",
        "test_only": False,
        "source_type": "DEVICE",
        "evidence": {"node_id": "private"},
        "control_generation": 10,
    }
    monkeypatch.setattr(p.alert_presentation, "present", lambda tx, page: {**page, "items": [event]})
    result = p._alert_page(tx, unit_id=UNIT, station_id=BASE)
    assert "evidence" not in result["items"][0] and "control_generation" not in result["items"][0]
    for change in (
        {"test_only": True},
        {"source_type": "TEST_GENERATOR"},
        {"unit_id": OTHER_UNIT},
        {"station_id": OTHER_BASE},
    ):
        original = dict(event)
        event.update(change)
        with pytest.raises(FarmError) as error:
            p._alert_page(tx, unit_id=UNIT, station_id=BASE)
        assert error.value.status == 503
        event.clear()
        event.update(original)


def test_nullable_physical_source_is_explicit_before_bucketing_and_not_a_fake_identifier():
    tx = Tx()
    unknown = reading(collection_provenance=proof(managed=False, physical_asset_id=None))
    known = reading()
    tx.readings = [unknown, known]
    kwargs = dict(
        start=NOW - timedelta(hours=1),
        end=NOW + timedelta(minutes=1),
        gateway=GATEWAY,
        channel="oxygen",
        point=POINT,
        metric=41206,
        buckets=48,
        asset="technical-asset",
        output_unit="mg/L",
    )
    chosen = p.series(
        service(tx), USER, STATION, "published", CONFIG, UNIT, unregistered_source=True, **kwargs
    )
    assert len(chosen["items"]) == 1 and chosen["items"][0]["physical_asset_id"] is None
    assert chosen["requested_identity"]["physical_asset_id"] is None
    assert chosen["requested_identity"]["unregistered_source"] is True
    query = next(params for sql, params in reversed(tx.queries) if "screen_pond_telemetry" in sql)
    assert len(query) == 13 and query[8] is None and query[12] is True
    # 默认仍保持wildcard；多来源是否冲突由取桶前的SQL判断，假事务不冒充其集成证明。
    tx.readings = [unknown]
    default = p.series(service(tx), USER, STATION, "published", CONFIG, UNIT, **kwargs)
    assert default["requested_identity"]["unregistered_source"] is False
    query = next(params for sql, params in reversed(tx.queries) if "screen_pond_telemetry" in sql)
    assert query[12] is False
    before = len(tx.queries)
    with pytest.raises(FarmError) as error:
        p.series(
            service(tx),
            USER,
            STATION,
            "published",
            CONFIG,
            UNIT,
            physical=ASSET,
            unregistered_source=True,
            **kwargs,
        )
    assert error.value.status == 422 and len(tx.queries) == before


def test_http_nullable_source_query_echoes_true_and_rejects_uuid_conflict(http_scene):
    client, _, tx, _ = http_scene
    publish_http(client)
    tx.readings = [reading(collection_provenance=proof(managed=False, physical_asset_id=None))]
    params = {
        "time_from": (NOW - timedelta(hours=1)).isoformat(),
        "time_to": (NOW + timedelta(minutes=1)).isoformat(),
        "gateway_id": GATEWAY,
        "point_id": POINT,
        "channel_id": "oxygen",
        "metric_code": 41206,
        "asset_id": "technical-asset",
        "output_unit": "mg/L",
        "unregistered_source": "true",
    }
    path = f"/api/iot/admin/v1/screens/{BASE}/ponds/{UNIT}/series"
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    value = response.json()["data"]
    assert value["requested_identity"]["unregistered_source"] is True
    assert value["items"][0]["physical_asset_id"] is None
    conflict = client.get(path, params={**params, "physical_asset_id": ASSET})
    assert conflict.status_code == 422
    assert client.get(path, params={**params, "unregistered_source": "unknown"}).status_code == 422


def test_farm_legacy_screen_read_faces_do_not_reach_base_business_data(http_scene):
    import inspect
    from dataclasses import replace

    client, current, tx, app = http_scene
    preview_route = next(route for route in app.routes if route.path.endswith("/screen-preview"))
    closure = inspect.getclosurevars(preview_route.endpoint).nonlocals
    station_for = inspect.getclosurevars(closure["station_for"]).nonlocals
    repo = inspect.getclosurevars(station_for["get_station"]).nonlocals["repo"]
    attempted = []

    def forbidden_live(*args, **kwargs):
        attempted.append(True)
        pytest.fail("Farm未选塘的旧入口不能查询基地业务数据")

    # 所有旧业务读层均设哨兵；B塘资料即使位于相同IAM基地也不能借预览/候选取出。
    for name in (
        "list_gateways",
        "list_sensors",
        "query_latest_telemetry",
        "query_telemetry_series",
        "list_alerts",
        "list_batches",
        "list_inspections",
        "list_advices",
        "list_metrics",
    ):
        setattr(repo, name, forbidden_live)
    current["channels"] = [channel(point_id=OTHER_POINT, asset_id="pond-b-private")]
    inner = inspect.getclosurevars(closure["snapshot_data"]).nonlocals["snapshot_data_inner"]
    reader = inspect.getclosurevars(inner).nonlocals["channel_reader"]
    reader.catalog = forbidden_live
    reader.observations = forbidden_live
    reader.summary = forbidden_live
    original_get_station = repo.get_station
    repo.get_station = lambda identifier: (
        replace(original_get_station(identifier), gateway_count=9, sensor_count=18)
        if original_get_station(identifier)
        else None
    )
    repo.list_stations = lambda: [repo.get_station(BASE), repo.get_station(OTHER_BASE)]

    draft_path = f"/api/iot/admin/v1/stations/{BASE}/screen-draft"
    draft = client.get(draft_path)
    assert draft.status_code == 200
    body = draft.json()["data"]
    assert body["available_channels"] == body["metrics"] == []
    assert body["candidate_state"] == "POND_SELECTION_REQUIRED"
    existing_ref = {"gateway_id": GATEWAY, "channel_id": "oxygen"}
    saved = client.patch(
        draft_path,
        json={
            "expected_version": body["draft"]["version"],
            "config": {**body["draft"]["config"], "channel_refs": [existing_ref]},
        },
    )
    assert saved.status_code == 200
    assert saved.json()["data"]["draft"]["config"]["channel_refs"] == [existing_ref]
    assert saved.json()["data"]["available_channels"] == []
    duplicate = client.patch(
        draft_path,
        json={
            "expected_version": saved.json()["data"]["draft"]["version"],
            "config": {**body["draft"]["config"], "channel_refs": [existing_ref, existing_ref]},
        },
    )
    assert duplicate.status_code == 422
    preview = client.post(f"/api/iot/admin/v1/stations/{BASE}/screen-preview")
    assert preview.status_code == 200
    value = preview.json()["data"]
    assert value["layout_only"] is value["snapshot"]["layout_only"] is True
    assert value["mode"] == value["snapshot"]["mode"] == "LAYOUT_ONLY"
    assert value["selection_state"] == "POND_SELECTION_REQUIRED"
    assert all(
        value["snapshot"][name] == []
        for name in (
            "observations",
            "devices",
            "alerts",
            "inspections",
            "advice",
            "channels",
            "history_channels",
            "legacy_observations",
        )
    )
    assert "gateway_count" not in value["station"] and "sensor_count" not in value["station"]
    publish_http(client, refs=[existing_ref])
    prefix = f"/api/iot/admin/v1/screens/{BASE}"
    bootstrap = client.get(prefix + "/bootstrap")
    assert bootstrap.status_code == 200
    data = bootstrap.json()["data"]
    assert data["available_channels"] == data["available_metric_codes"] == data["metrics"] == []
    assert "channel_refs" not in data["revision"]["config"]
    assert "published_by" not in data["revision"] and "hash" not in data["revision"]
    assert "gateway_count" not in data["station"] and "sensor_count" not in data["station"]
    for response in (
        client.get(prefix + "/snapshot"),
        client.get(
            prefix + "/series",
            params={
                "metric_code": 41206,
                "time_from": (NOW - timedelta(hours=1)).isoformat(),
                "time_to": NOW.isoformat(),
            },
        ),
    ):
        assert response.status_code == 422 and response.json()["detail"] == "POND_REQUIRED"
    overview = client.get("/api/iot/admin/v1/screen-overview").json()["data"]
    assert overview["gateway_count"] is None and overview["sensor_count"] is None
    assert all("gateway_count" not in item and "sensor_count" not in item for item in overview["items"])
    assert overview["station_count"] == 2 and overview["total"] == 2
    assert attempted == [] and tx.queries == []


def test_legacy_open_history_is_separate_from_active_counts_alert_page_and_critical_feed():
    from test_screen_legacy_alerts import row as historical

    tx = Tx()
    tx.legacy_alerts = [historical(organization_id=ORG, station_id=BASE, unit_id=UNIT, severity='CRITICAL')]
    result = p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT, lambda: [])
    assert len(result['legacy_alerts']) == 1 and result['module_status']['legacy_alerts'] == 'OK'
    assert result['legacy_alerts'][0]['original_status'] == 'OPEN'
    assert result['alerts'] == result['alert_page']['items'] == []
    assert result['summary']['active_alert_count'] == result['summary']['critical_alert_count'] == 0
    assert p.critical(service(tx), USER, STATION, 'published', CONFIG)['items'] == []
    tx.allowed.remove('iot.alerts.read')
    denied = p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT, lambda: [])
    assert denied['legacy_alerts'] == [] and denied['module_status']['legacy_alerts'] == 'FORBIDDEN'


def test_fast_snapshot_does_not_wait_for_history_catalog_and_default_stays_compatible(monkeypatch):
    tx = Tx()
    def unavailable(*args, **kwargs):
        raise RuntimeError('history catalog deliberately blocked')
    monkeypatch.setattr(p, '_history_channels', unavailable)
    result = p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT, include_history=False)
    assert len(result['channels']) == len(result['observations']) == 1
    assert result['module_status']['metrics'] == 'OK'
    assert result['module_status']['devices'] in {'OK', 'NO_DATA'}
    assert result['module_status']['alerts'] == 'OK'
    assert result['history_channels'] == []
    with pytest.raises(RuntimeError, match='deliberately blocked'):
        p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT)



def test_fast_snapshot_preserves_every_non_directory_field():
    tx = Tx()
    tx.history = [{**channel(), 'physical_asset_id': ASSET, 'source_types': ['DEVICE']}]
    regular = p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT)
    fast = p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT, include_history=False)
    assert regular['history_channels'] and fast['history_channels'] == []
    assert {key: value for key, value in regular.items() if key != 'history_channels'} == {
        key: value for key, value in fast.items() if key != 'history_channels'
    }


def test_independent_history_catalog_keeps_full_sources_and_does_not_read_current_values(monkeypatch):
    tx = Tx()
    tx.history = [{**channel(), 'physical_asset_id': ASSET, 'source_types': ['DEVICE']},
                  {**channel(), 'physical_asset_id': None, 'source_types': ['DEVICE']}]
    start, end = NOW - timedelta(days=31), NOW
    calls = []
    def catalog(actual_tx, unit, since_ms, until_ms):
        assert actual_tx is tx
        calls.append((unit, since_ms, until_ms))
        return {'state': 'READY', 'items': tx.history}
    monkeypatch.setattr(p.history_projection, 'read_catalog', catalog)
    result = p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT, start=start, end=end)
    assert result['complete'] is result['read_only'] is True
    assert result['module_status'] == 'OK'
    assert [item['physical_asset_id'] for item in result['items']] == [ASSET, None]
    assert result['time_from'] == start.isoformat() and result['time_to'] == end.isoformat()
    assert not any('screen_pond_current_channels' in sql or 'screen_pond_telemetry(' in sql
                   for sql, _ in tx.queries)
    assert calls == [(UNIT, p._milliseconds(start), p._milliseconds(end))]
    assert not any('screen_pond_history_channels' in sql for sql, _ in tx.queries)


@pytest.mark.parametrize('start,end', [(NOW, NOW), (NOW, NOW - timedelta(seconds=1)),
                                      (NOW - timedelta(days=31, seconds=1), NOW), (NOW, None)])
def test_history_catalog_rejects_invalid_window_before_query(start, end):
    tx = Tx()
    with pytest.raises(FarmError) as error:
        p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT, start=start, end=end)
    assert error.value.status == 422 and not tx.queries


def test_history_catalog_forbidden_disabled_wrong_pond_and_over_limit():
    tx = Tx()
    tx.allowed.remove('iot.telemetry.read')
    denied = p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT)
    assert denied['module_status'] == 'FORBIDDEN'
    assert not any('screen_pond_history_channels' in sql for sql, _ in tx.queries)
    tx.allowed.add('iot.telemetry.read')
    disabled = p.history_channels(service(tx), USER, STATION, 'published', {**CONFIG, 'modules': []}, UNIT)
    assert disabled['module_status'] == 'DISABLED'
    with pytest.raises(FarmError) as error:
        p.history_channels(service(tx), USER, STATION, 'published', CONFIG, OTHER_UNIT)
    assert error.value.status == 404
    tx.history = [channel()] * 1001
    with pytest.raises(FarmError) as error:
        p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT)
    assert error.value.code == 'SCREEN_HISTORY_CHANNEL_LIMIT_EXCEEDED'


def test_http_screen_only_independent_history_and_fast_snapshot(http_scene):
    from dataclasses import replace

    from huahai_iot_admin.models import SystemRole
    from huahai_iot_admin.permission_routes import route_permission
    client, current, tx, _ = http_scene
    publish_http(client)
    current['user'] = replace(current['user'], roles=frozenset({SystemRole.VIEWER}))
    tx.history = [{**channel(), 'physical_asset_id': ASSET, 'source_types': ['DEVICE']}]
    path = f'/api/iot/admin/v1/screens/{BASE}/ponds/{UNIT}'
    response = client.get(path + '/snapshot?include_history=false')
    assert response.status_code == 200, response.text
    assert response.json()['data']['channels'] and response.json()['data']['history_channels'] == []
    assert not any('screen_pond_history_channels' in sql for sql, _ in tx.queries)
    assert route_permission(path + '/history-channels', 'GET').surface == 'SCREEN'
    response = client.get(path + '/history-channels')
    assert response.status_code == 200, response.text
    assert response.json()['data']['complete'] is True and len(response.json()['data']['items']) == 1
    assert client.get(path.replace(UNIT, OTHER_UNIT) + '/history-channels').status_code == 404
    assert client.get(path + '/history-channels', params={'time_from': NOW.isoformat()}).status_code == 422
    assert client.get(path + '/snapshot?include_history=invalid').status_code == 422
    assert current['whole_station_reads'] == []


def test_ready_history_index_serves_week_without_scanning_original_history(monkeypatch):
    tx = Tx()
    old = NOW - timedelta(days=6)
    source = {**channel(), 'physical_asset_id': ASSET, 'source_types': ['DEVICE']}
    calls = []

    def indexed_series(actual_tx, unit, metric, start, end, **options):
        calls.append((actual_tx, unit, metric, start, end, options))
        return {'state': 'READY', 'items': [reading(observed_at=old.isoformat())]}

    monkeypatch.setattr(p.history_projection, 'read_catalog',
                        lambda *_: {'state': 'READY', 'items': [source]})
    monkeypatch.setattr(p.history_projection, 'read_series', indexed_series)
    catalog = p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT,
                                 start=NOW-timedelta(days=7), end=NOW)
    assert catalog['items'][0]['physical_asset_id'] == ASSET
    result = p.series(service(tx), USER, STATION, 'published', CONFIG, UNIT,
                      start=NOW-timedelta(days=7), end=NOW, gateway=GATEWAY,
                      channel='oxygen', point=POINT, metric=41206, physical=ASSET,
                      asset='technical-asset', output_unit='mg/L', buckets=48)
    assert len(result['items']) == 1 and result['items'][0]['observed_at'] == old.isoformat()
    assert result['aggregation_method'] == 'LAST_OBSERVATION_PER_BUCKET' and result['aggregated'] is False
    assert calls[0][1:3] == (UNIT, 41206)
    assert calls[0][5] == dict(gateway=GATEWAY, channel='oxygen', point=POINT, physical=ASSET,
                              asset='technical-asset', buckets=48, output_unit='mg/L',
                              unregistered_source=False)
    assert not any('farm.screen_pond_history_channels' in sql or
                   ('farm.screen_pond_telemetry' in sql and params[4] is False)
                   for sql, params in tx.queries)


@pytest.mark.parametrize('state', ['BUILDING', 'STALE', 'CONTRACT_MISMATCH', 'UNAVAILABLE'])
def test_updating_history_index_is_not_empty_success_or_an_expensive_fallback(monkeypatch, state):
    tx = Tx()
    monkeypatch.setattr(p.history_projection, 'read_catalog', lambda *_: {'state': state, 'items': []})
    monkeypatch.setattr(p.history_projection, 'read_series', lambda *_, **__: {'state': state, 'items': []})
    def catalog():
        return p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT)
    def series():
        return p.series(service(tx), USER, STATION, 'published', CONFIG, UNIT,
                         start=NOW-timedelta(hours=1), end=NOW, gateway=GATEWAY,
                         channel='oxygen', point=POINT, metric=41206, buckets=48)
    if state in {'BUILDING', 'STALE'}:
        for value in (catalog(), series()):
            assert value['items'] == [] and value['complete'] is False
            assert value['module_status'] == 'UPDATING'
        value = p.snapshot(service(tx), USER, STATION, 'published', CONFIG, UNIT)
        assert value['module_status']['trends'] == 'UPDATING' and len(value['observations']) == 1
    else:
        for read in (catalog, series):
            with pytest.raises(FarmError) as error:
                read()
            assert error.value.status == 503 and error.value.code == 'HISTORY_INDEX_UNAVAILABLE'
    assert not any('farm.screen_pond_history_channels' in sql or
                   ('farm.screen_pond_telemetry' in sql and params[4] is False)
                   for sql, params in tx.queries)


def test_week_without_index_does_not_start_slow_legacy_scan():
    tx = Tx()
    with pytest.raises(FarmError) as error:
        p.series(service(tx), USER, STATION, 'published', CONFIG, UNIT,
                 start=NOW-timedelta(days=7), end=NOW, gateway=GATEWAY,
                 channel='oxygen', point=POINT, metric=41206, buckets=48)
    assert error.value.code == 'HISTORY_INDEX_UNAVAILABLE' and error.value.status == 503
    assert not any('farm.screen_pond_telemetry' in sql for sql, _ in tx.queries)
    with pytest.raises(FarmError) as error:
        p.history_channels(service(tx), USER, STATION, 'published', CONFIG, UNIT,
                           start=NOW-timedelta(days=7), end=NOW)
    assert error.value.code == 'HISTORY_INDEX_UNAVAILABLE' and error.value.status == 503
    assert not any('farm.screen_pond_history_channels' in sql for sql, _ in tx.queries)


def test_week_limit_is_checked_before_any_history_read():
    tx = Tx()
    with pytest.raises(FarmError) as error:
        p.series(service(tx), USER, STATION, 'published', CONFIG, UNIT,
                 start=NOW-timedelta(days=7, seconds=1), end=NOW, gateway=GATEWAY,
                 channel='oxygen', point=POINT, metric=41206, buckets=48)
    assert error.value.status == 422 and not tx.queries


def test_http_screen_alert_explanation_is_readonly_and_scoped(http_scene, monkeypatch):
    from dataclasses import replace
    from huahai_iot_admin.models import SystemRole
    from huahai_iot_admin.permission_routes import route_permission

    client, current, tx, _ = http_scene
    event_id = str(uuid4())
    original_one = tx.one
    calls = []

    original_all = tx.all
    alert = {"alert_id": event_id, "organization_id": ORG, "unit_id": UNIT, "station_id": BASE,
             "kind": "WATER", "metric_code": 41206, "severity": "CRITICAL", "condition": "ACTIVE",
             "handling": "CLAIMED", "last_value": 3.1, "threshold_text": "低于 4 mg/L",
             "opened_at": NOW, "recovered_at": None}

    def one(sql, params=()):
        if "SELECT a.* FROM farm.alerts a" in sql:
            assert "a.organization_id=%s" in sql and "a.unit_id=%s" in sql and "=%s" in sql
            return alert if tuple(map(str, params)) == (ORG, event_id, UNIT, BASE) else None
        return original_one(sql, params)

    def all_rows(sql, params=()):
        if "FROM farm.alert_logs l" in sql:
            calls.append(str(params[1]))
            assert "display_name" not in sql and "l.note" not in sql  # 大屏不查处理人姓名与备注
            return [{"at": NOW, "kind": "HANDLED", "measures": ["AERATOR_ON"]}]
        return original_all(sql, params)

    monkeypatch.setattr(tx, "one", one)
    monkeypatch.setattr(tx, "all", all_rows)
    path = f"/api/iot/admin/v1/screens/{BASE}/ponds/{UNIT}/alerts/{event_id}/explanation"
    assert route_permission(path, "GET").surface == "SCREEN"
    assert client.get(path).status_code == 404  # 未发布不得绕过门禁。
    publish_http(client)
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.VIEWER}))
    response = client.get(path)
    assert response.status_code == 200, response.text
    value = response.json()["data"]
    assert value["station_id"] == BASE and value["unit_id"] == UNIT and value["read_only"]
    assert value["alert"]["alert_id"] == event_id and value["alert"]["handling"] == "CLAIMED"
    assert value["logs"][0]["kind"] == "HANDLED" and value["logs"][0]["measure_labels"] == ["开增氧机"]
    assert not {"actor_name", "note", "handled_by_name", "claimed_by_name"} & (
        set(value["logs"][0]) | set(value["alert"])
    )
    assert value["alert"]["title"].endswith("严重预警")
    assert calls == [event_id]
    assert client.post(path).status_code == 405
    assert client.get(path.replace(event_id, str(uuid4()))).status_code == 404
    assert client.get(path.replace(UNIT, OTHER_UNIT)).status_code == 404
    assert client.get(path.replace(BASE, OTHER_BASE)).status_code == 404
    assert client.get(path.replace(event_id, "bad-id")).status_code == 422
    tx.allowed.remove("iot.alerts.read")
    assert client.get(path).status_code == 403
    assert calls == [event_id]
    current["user"] = None
    assert client.get(path).status_code == 401


def test_screen_explanation_disabled_module_rejects_before_event_read(monkeypatch):
    tx = Tx()
    with pytest.raises(FarmError) as error:
        p.alert_explanation(service(tx), USER, STATION, "published", {"modules": []}, UNIT, uuid4())
    assert error.value.status == 403
    assert not any("farm.alerts" in sql for sql, _ in tx.queries)


def test_current_channel_preserves_probe_address_for_duplicate_metric_names():
    first = channel(bus_id="rs485-1", modbus_address=4, attribution_basis="REGISTERED_PLAN")
    second = channel(bus_id="rs485-1", modbus_address=20, attribution_basis="REGISTERED_PLAN", asset_id="new-probe", channel_id="oxygen-20")
    views = [p._channel_view(row) for row in (first, second)]
    assert [row["modbus_address"] for row in views] == [4, 20]
    assert all(row["bus_id"] == "rs485-1" and row["gateway_code"] == "盒子一" for row in views)
    assert all(row["name"] == "溶氧" for row in views)
    assert views[0]["asset_id"] != views[1]["asset_id"]


ANALYSIS_CHANNELS = {"temp": 41201, "ph": 41202, "oxygen": 41206}


def snapshot_with(tx, *, modules=None, permissions=None, metric_codes=None):
    """本塘发布了水温、pH、溶氧三路通道；metric_codes 是大屏指标白名单（空 = 全部）。"""
    if permissions is not None:
        tx.allowed = set(permissions)
    tx.metadata = [metadata(channel_options=[{"channel_id": cid, "metric_code": code}
                                             for cid, code in ANALYSIS_CHANNELS.items()])]
    config = {**CONFIG, "modules": modules} if modules is not None else CONFIG
    if metric_codes is not None:
        config = {**config, "metric_codes": metric_codes}
    catalog = [channel(channel_id=cid, metric_code=code) for cid, code in ANALYSIS_CHANNELS.items()]
    return p.snapshot(service(tx), USER, STATION, "published", config, UNIT, lambda: catalog)


@pytest.mark.parametrize("computed_at", [NOW, NOW.strftime("%Y-%m-%dT%H:%M:%SZ")])
def test_snapshot_carries_water_analysis(computed_at):
    tx = Tx(); tx.analysis = {"computed_at": computed_at, "status": "OK", "method_version": 1, "payload": {"status": "OK", "level": "LOW", "items": []}}
    assert snapshot_with(tx)["water_analysis"]["level"] == "LOW"
    assert snapshot_with(tx, metric_codes=[41201, 41202, 41206])["water_analysis"]["level"] == "LOW"


@pytest.mark.parametrize("missing", [41201, 41202, 41206])
def test_snapshot_water_analysis_needs_all_inputs_published(missing):
    tx = Tx()
    tx.analysis = {"computed_at": NOW, "status": "OK", "method_version": 1, "payload": {"status": "OK"}}
    published = [code for code in (41201, 41202, 41206) if code != missing]
    assert snapshot_with(tx, metric_codes=published)["water_analysis"] is None
    assert not any("pond_water_analysis_read" in sql for sql, _ in tx.queries)


def test_snapshot_water_analysis_requires_metrics_and_telemetry():
    tx = Tx(); tx.analysis = {"computed_at": NOW, "status": "OK", "method_version": 1, "payload": {"status": "OK"}}
    assert snapshot_with(tx, modules=["alerts"])["water_analysis"] is None
    assert snapshot_with(tx, permissions=[])["water_analysis"] is None
    assert not any("pond_water_analysis_read" in sql for sql, _ in tx.queries)


@pytest.mark.parametrize("kind,expected", [
    ("replaced_box", True), ("other_point", False), ("two_matches", False), ("other_station", False),
])
def test_snapshot_aeration_advice_matches_by_station_point_and_metric(monkeypatch, kind, expected):
    """换网关后只认站点+测点+41206 且恰好一条；网关/通道/资产不再写死。"""
    from huahai_iot_admin import aeration_advice as a
    monkeypatch.setattr(a, "YONGXING_STATION", "other" if kind == "other_station" else BASE)
    monkeypatch.setattr(a, "DO_POINT", OTHER_POINT if kind == "other_point" else POINT)
    calls, sizes, original = [], [], a.reported_oxygen_channel
    monkeypatch.setattr(a, "reported_oxygen_channel",
                        lambda station_id, rows: sizes.append(len(rows)) or original(station_id, rows))
    monkeypatch.setattr(a, "predict_from_reported_channels",
                        lambda station, rows, *_: calls.append(rows) or {"state": "BASELINE"})
    rows = [channel(gateway_id="07ffd967-new-box", asset_id="32ebaaf0-new-asset")]
    if kind == "two_matches":
        rows.append(channel(channel_id="oxygen-2", gateway_id="07ffd967-new-box"))
    tx = Tx()
    options = [{"channel_id": r["channel_id"], "metric_code": 41206} for r in rows]
    tx.metadata = [metadata(channel_options=options)]
    result = p.snapshot(service(tx), USER, STATION, "published", CONFIG, UNIT, lambda: rows,
                        advice_reader=object())
    assert sizes == [len(rows)] and bool(calls) is expected
    assert (result["aeration_advice"] is not None) is expected
