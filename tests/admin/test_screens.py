from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import (
    AdminUser,
    DataTruth,
    GatewayRecord,
    GatewayStatus,
    OrganizationRecord,
    SensorRecord,
    SensorStatus,
    StationRecord,
    SystemRole,
)
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.screens import ScreenConfig, install_screen_routes

P = "/api/iot/admin/v1"
NOW = datetime.now(UTC)


@pytest.fixture
def env():
    orgs = [
        OrganizationRecord(x, x, "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "TEST", False)
        for x in ("a", "b")
    ]
    stations = [
        StationRecord(
            x,
            o,
            x,
            x,
            "ACTIVE",
            "TEST_GENERATOR",
            DataTruth.TEST_ONLY,
            "TEST",
            False,
            province="广东省" if o == "a" else "广西壮族自治区",
            city="阳江" if o == "a" else "桂林",
        )
        for x, o in [("a1", "a"), ("a2", "a"), ("b1", "b")]
    ]
    repo = InMemoryAdminRepository(
        organizations=orgs,
        stations=stations,
        gateways=[GatewayRecord("g", "a1", "g", "g", auth_status=GatewayStatus.ACTIVE)],
        sensors=[SensorRecord("s", "g", "s", 42403, status=SensorStatus.ACTIVE)],
    )
    user = AdminUser("u", "u", "User", "x", frozenset({SystemRole.ORG_ADMIN}), frozenset({"a"}))
    current = {"user": user}
    app = FastAPI()

    class Channels:
        items = []
        rows = []
        summary_items = []
        summary_requests = []

        def catalog(self, station):
            return [c for c in self.items if c.get("station_id") == station.station_id]

        def observations(self, gateway_id, channel_id=None, **kwargs):
            return [
                r
                for r in self.rows
                if r.get("gateway_id") == gateway_id and (channel_id is None or r["channel_id"] == channel_id)
            ]

        def summary(self, station, channel, since_ms, until_ms, buckets):
            self.summary_requests.append(
                (station.station_id, channel["gateway_id"], channel["channel_id"], buckets)
            )
            return self.summary_items

    reader = Channels()
    app.state.channel_reader = reader

    def require(request, csrf=False):
        if current["user"] is None:
            raise HTTPException(401)
        if csrf and request.headers.get("X-CSRF-Token") != "ok":
            raise HTTPException(403)
        return SimpleNamespace(user=current["user"])

    def error(status, reason, message):
        return HTTPException(status, reason)

    install_screen_routes(
        app,
        repository=repo,
        require_session=require,
        success=lambda r, v: JSONResponse({"data": v}),
        api_error=error,
        clock=lambda: NOW,
        channel_reader=reader,
    )
    client = TestClient(app, headers={"X-CSRF-Token": "ok", "Idempotency-Key": "one"})
    return client, current, repo, app


@pytest.mark.parametrize("path", ["/screens", "/screen-overview"])
def test_directory_reads_organizations_once_and_refreshes_scope_next_request(env, monkeypatch, path):
    client, current, repo, _ = env
    calls = {"list": 0, "get": 0}
    original_list = repo.list_organizations
    original_get = repo.get_organization
    disabled = False

    def organizations():
        calls["list"] += 1
        return [replace(item, status="INACTIVE") if disabled else item for item in original_list()]

    def organization(*args):
        calls["get"] += 1
        return original_get(*args)

    monkeypatch.setattr(repo, "list_organizations", organizations)
    monkeypatch.setattr(repo, "get_organization", organization)
    result = client.get(P + path)
    assert result.status_code == 200
    assert {item["station_id"] for item in result.json()["data"]["items"]} == {"a1", "a2"}
    assert calls == {"list": 1, "get": 0}
    disabled = True
    result = client.get(P + path)
    assert result.status_code == 200
    assert result.json()["data"]["items"] == []
    assert calls == {"list": 2, "get": 0}, "Authorization metadata must not be cached across requests"


@pytest.mark.parametrize("path", ["/screens", "/screen-overview"])
@pytest.mark.parametrize("method", ["list_organizations", "list_stations"])
def test_directory_preserves_database_permission_failure(env, monkeypatch, path, method):
    client, _, repo, _ = env

    def denied():
        raise MetadataRepositoryError(403, "SCOPE_FORBIDDEN", "Permission changed")

    monkeypatch.setattr(repo, method, denied)
    result = client.get(P + path)
    assert result.status_code == 403
    assert result.json()["detail"] == "SCOPE_FORBIDDEN"


def publish(client, station="a1", title="A"):
    draft = client.get(f"{P}/stations/{station}/screen-draft").json()["data"]
    config = draft["draft"]["config"] | {"title": title}
    r = client.patch(
        f"{P}/stations/{station}/screen-draft",
        json={"expected_version": draft["draft"]["version"], "config": config},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        f"{P}/stations/{station}/screen-publish",
        json={
            "expected_draft_version": r.json()["data"]["draft"]["version"],
            "expected_screen_version": draft["screen"]["version"],
            "reason": "test",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_screen_catalog_reads_do_not_repeat_for_every_metric(env, monkeypatch):
    client, _, repo, _ = env
    publish(client)
    calls = {"gateways": 0, "sensors": 0}
    original_gateways = repo.list_gateways
    original_sensors = repo.list_sensors

    def gateways():
        calls["gateways"] += 1
        return original_gateways()

    def sensors():
        calls["sensors"] += 1
        return original_sensors()

    monkeypatch.setattr(repo, "list_gateways", gateways)
    monkeypatch.setattr(repo, "list_sensors", sensors)
    response = client.get(f"{P}/screens/a1/bootstrap")
    assert response.status_code == 200
    assert calls == {"gateways": 2, "sensors": 2}
    calls.update(gateways=0, sensors=0)
    response = client.get(f"{P}/stations/a1/screen-draft")
    assert response.status_code == 200
    assert calls == {"gateways": 1, "sensors": 1}


def test_scope_unpublished_and_revocation(env):
    c, current, repo, app = env
    assert c.get(P + "/screens").json()["data"]["total"] == 2
    assert c.get(P + "/screens/b1/bootstrap").status_code == 404
    assert c.get(P + "/screens/a1/bootstrap").status_code == 404
    publish(c)
    assert c.get(P + "/screens/a1/bootstrap").status_code == 200
    current["user"] = replace(
        current["user"], roles=frozenset({SystemRole.VIEWER}), station_scopes=frozenset({"a2"})
    )
    assert c.get(P + "/screens/a1/bootstrap").status_code == 404
    assert c.get(P + "/screens").json()["data"]["total"] == 0
    current["user"] = None
    assert c.get(P + "/screens/a1/bootstrap").status_code == 401


def test_map_metadata_is_scoped_before_returning_locations(env):
    c, current, _, _ = env
    rows = c.get(P + "/screen-overview").json()["data"]["items"]
    assert {row["station_id"] for row in rows} == {"a1", "a2"}
    assert {row["province"] for row in rows} == {"广东省"}
    assert all(row["city"] == "阳江" for row in rows)
    publish(c, station="a2")
    current["user"] = replace(
        current["user"], roles=frozenset({SystemRole.VIEWER}), station_scopes=frozenset({"a2"})
    )
    rows = c.get(P + "/screen-overview").json()["data"]["items"]
    assert [row["station_id"] for row in rows] == ["a2"]


def test_cas_immutable_publication_rollback_and_disable(env):
    c, _, _, app = env
    first = publish(c)
    c.headers["Idempotency-Key"] = "two"
    publish(c, title="B")
    assert first["revision"]["config"]["title"] == "A"
    assert (
        c.patch(
            P + "/stations/a1/screen-draft",
            json={"expected_version": 0, "config": ScreenConfig().model_dump()},
        ).status_code
        == 409
    )
    c.headers["Idempotency-Key"] = "rollback"
    body = {"revision_id": first["revision"]["revision_id"], "expected_screen_version": 2, "reason": "undo"}
    r = c.post(P + "/stations/a1/screen-rollback", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["revision"]["revision_id"] != first["revision"]["revision_id"]
    assert r.json()["data"]["revision"]["config"]["title"] == "A"
    assert c.post(P + "/stations/a1/screen-rollback", json=body).json() == r.json()
    assert (
        c.post(
            P + "/stations/a1/screen-status",
            json={"status": "DISABLED", "expected_screen_version": 3, "reason": "stop"},
        ).status_code
        == 200
    )
    assert c.get(P + "/screens/a1/bootstrap").status_code == 404
    assert len(app.state.screen_store.audit) == 6


def test_resource_and_config_injection_rejected(env):
    c, _, _, _ = env
    config = ScreenConfig().model_dump()
    assert (
        c.patch(
            P + "/stations/a1/screen-draft",
            json={"expected_version": 0, "config": config | {"logo_url": "https://evil"}},
        ).status_code
        == 422
    )
    assert (
        c.patch(
            P + "/stations/a1/screen-draft",
            json={"expected_version": 0, "config": config | {"metric_codes": [42404]}},
        ).status_code
        == 422
    )
    assert (
        c.patch(P + "/stations/b1/screen-draft", json={"expected_version": 0, "config": config}).status_code
        == 404
    )
    assert (
        c.patch(
            P + "/stations/a1/screen-draft",
            json={"expected_version": 0, "config": config | {"metric_codes": [42403]}},
        ).status_code
        == 200
    )


def test_templates_never_change_existing_screen(env):
    c, _, _, _ = env
    publish(c)
    config = ScreenConfig(company_name="New company").model_dump()
    assert (
        c.patch(
            P + "/organizations/a/screen-profile", json={"expected_version": 0, "config": config}
        ).status_code
        == 200
    )
    assert (
        c.post(
            P + "/organizations/a/screen-profile/publish", json={"expected_version": 1, "reason": "brand"}
        ).status_code
        == 200
    )
    assert c.get(P + "/screens/a1/bootstrap").json()["data"]["revision"]["config"]["company_name"] == ""
    assert (
        c.get(P + "/stations/a2/screen-draft").json()["data"]["draft"]["config"]["company_name"]
        == "New company"
    )


def test_expired_station_scope_never_widens(env):
    c, current, _, _ = env
    publish(c)
    current["user"] = replace(
        current["user"],
        station_scopes=frozenset(),
        station_scope_valid_until=(("a1", NOW - timedelta(seconds=1)),),
    )
    assert c.get(P + "/screens").json()["data"]["total"] == 0
    assert c.get(P + "/screens/a1/bootstrap").status_code == 404


def test_snapshot_preview_no_demo_fallback_and_window_bounds(env):
    c, _, _, _ = env
    publish(c)
    snapshot = c.get(P + "/screens/a1/snapshot")
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["data"]["observations"] == []
    assert snapshot.json()["data"]["module_status"]["metrics"] == "NO_DATA"
    assert snapshot.headers["Cache-Control"] == "private, no-store"
    assert c.post(P + "/stations/a1/screen-preview").json()["data"]["snapshot"]["observations"] == []
    assert (
        c.get(
            P + "/screens/a1/series",
            params={
                "metric_code": 42403,
                "time_from": (NOW - timedelta(days=2)).isoformat(),
                "time_to": NOW.isoformat(),
            },
        ).status_code
        == 422
    )
    assert (
        c.get(
            P + "/screens/a1/series",
            params={
                "metric_code": 42404,
                "time_from": (NOW - timedelta(hours=1)).isoformat(),
                "time_to": NOW.isoformat(),
            },
        ).status_code
        == 404
    )


def test_viewer_cannot_read_drafts_and_writes_require_csrf(env):
    c, current, _, _ = env
    c.headers.pop("X-CSRF-Token")
    assert c.get(P + "/stations/a1/screen-draft").status_code == 200
    assert (
        c.patch(
            P + "/stations/a1/screen-draft",
            json={"expected_version": 0, "config": ScreenConfig().model_dump()},
        ).status_code
        == 403
    )
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.VIEWER}))
    assert c.get(P + "/stations/a1/screen-draft").status_code == 403


def test_actual_tdengine_raw_projection_is_rendered(env):
    c, _, repo, _ = env
    publish(c)
    row = {
        "station_id": "a1",
        "sensor_id": "s",
        "metric_code": 42403,
        "observed_at": NOW.isoformat(),
        "original": {"value_text": "28.4", "quality": "GOOD", "source_type": "DEVICE"},
        "effective_overlay": None,
        "storage_source": "TDENGINE_READ_ONLY",
    }
    repo.query_latest_telemetry = lambda **kwargs: [row]
    repo.query_telemetry_series = lambda **kwargs: [row]
    data = c.get(P + "/screens/a1/snapshot").json()["data"]["observations"][0]
    assert data["value"] == "28.4" and data["quality"] == "GOOD"
    series = c.get(
        P + "/screens/a1/series",
        params={
            "metric_code": 42403,
            "time_from": (NOW - timedelta(hours=1)).isoformat(),
            "time_to": NOW.isoformat(),
        },
    )
    assert series.status_code == 200, series.text
    assert series.json()["data"]["items"][0]["value"] == "28.4"
    assert (
        c.get(
            P + "/screens/a1/series",
            params={
                "metric_code": 42403,
                "time_from": (NOW - timedelta(hours=1)).isoformat(),
                "time_to": NOW.isoformat(),
                "buckets": 48,
            },
        ).status_code
        == 422
    )
    assert (
        c.post(P + "/stations/a1/screen-preview").json()["data"]["snapshot"]["observations"][0]["value"]
        == "28.4"
    )


def test_history_requires_the_published_trend_module(env):
    c, _, _, _ = env
    publish(c)
    draft = c.get(P + "/stations/a1/screen-draft").json()["data"]
    config = draft["draft"]["config"] | {"modules": ["metrics"]}
    saved = c.patch(
        P + "/stations/a1/screen-draft",
        json={"expected_version": draft["draft"]["version"], "config": config},
    ).json()["data"]
    c.headers["Idempotency-Key"] = "disable-trend"
    published = c.post(
        P + "/stations/a1/screen-publish",
        json={
            "expected_draft_version": saved["draft"]["version"],
            "expected_screen_version": draft["screen"]["version"],
            "reason": "hide trends",
        },
    )
    assert published.status_code == 200, published.text
    params = {
        "metric_code": 42403,
        "time_from": (NOW - timedelta(hours=1)).isoformat(),
        "time_to": NOW.isoformat(),
    }
    assert c.get(P + "/screens/a1/series", params=params).status_code == 404


def test_directory_filters_and_overview_share_eligibility(env):
    c, current, _, _ = env
    publish(c)
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.VIEWER}))
    directory = c.get(P + "/screens", params={"organization_id": "a"}).json()["data"]
    overview = c.get(P + "/screen-overview", params={"organization_id": "a"}).json()["data"]
    assert directory["total"] == overview["total"] == 1
    assert directory["items"][0]["station_id"] == overview["items"][0]["station_id"]
    assert c.get(P + "/screens", params={"source_type": "DEVICE"}).json()["data"]["total"] == 0
    assert directory["filters"]["organizations"] == [{"organization_id": "a", "name": "a"}]


def test_v2_channel_identity_and_reported_revision_filter(env):
    c, _, _, app = env
    reader = app.state.channel_reader
    reader.items = [
        {
            "station_id": "a1",
            "gateway_id": "g",
            "channel_id": channel,
            "metric_code": 42403,
            "asset_id": "asset",
            "point_id": "point",
            "unit": "C",
            "config_revision": 2,
            "binding_revision": 1,
            "name": "Temperature",
        }
        for channel in ("one", "two")
    ]
    reader.rows = [
        {
            "gateway_id": "g",
            "channel_id": channel,
            "metric_code": 42403,
            "asset_id": "asset",
            "point_id": "point",
            "unit": "C",
            "config_revision": revision,
            "binding_revision": 1,
            "observed_at_ms": int(NOW.timestamp() * 1000),
            "value": value,
            "quality": "SUSPECT",
        }
        for channel, revision, value in [("one", 2, 20), ("two", 2, 30), ("one", 1, 99)]
    ]
    publish(c)
    data = c.get(P + "/screens/a1/snapshot").json()["data"]
    assert [(r["channel_id"], r["value"]) for r in data["observations"]] == [("one", 20), ("two", 30)]
    assert len(c.get(P + "/stations/a1/screen-draft").json()["data"]["available_channels"]) == 2
    params = {
        "gateway_id": "g",
        "channel_id": "one",
        "time_from": (NOW - timedelta(hours=1)).isoformat(),
        "time_to": NOW.isoformat(),
    }
    series = c.get(P + "/screens/a1/series", params=params)
    assert series.status_code == 200, series.text
    assert [r["value"] for r in series.json()["data"]["items"]] == [20]
    assert c.get(P + "/screens/a1/series", params=params | {"gateway_id": "other"}).status_code == 404
    reader.summary_items = [
        {
            "bucket_index": index,
            "value": 20 if index == 0 else None,
            "latest_value": 21 if index == 0 else None,
            "latest_observed_at_ms": int(NOW.timestamp() * 1000) - 1 if index == 0 else None,
            "latest_quality": "GOOD" if index == 0 else None,
            "latest_source_type": "DEVICE" if index == 0 else None,
            "sample_count": 1200 if index == 0 else 0,
        }
        for index in range(48)
    ]
    summary = c.get(P + "/screens/a1/series", params=params | {"buckets": 48})
    assert summary.status_code == 200, summary.text
    assert summary.json()["data"]["aggregated"] is True
    assert summary.json()["data"]["sample_count"] == 1200
    assert len(summary.json()["data"]["items"]) == 48
    assert summary.json()["data"]["items"][0]["latest_value"] == 21
    assert summary.json()["data"]["items"][0]["value"] == 20
    assert reader.summary_requests == [("a1", "g", "one", 48)]
    week = params | {"time_from": (NOW - timedelta(days=7)).isoformat(), "buckets": 48}
    assert c.get(P + "/screens/a1/series", params=week).status_code == 200
    assert reader.summary_requests[-1] == ("a1", "g", "one", 48)
    assert (
        c.get(
            P + "/screens/a1/series",
            params=week
            | {
                "time_from": (NOW - timedelta(days=7, milliseconds=1)).isoformat(),
            },
        ).status_code
        == 422
    )
    assert (
        c.get(
            P + "/screens/a1/series",
            params=week
            | {
                "time_from": (NOW - timedelta(days=7)).replace(tzinfo=None).isoformat(),
            },
        ).status_code
        == 422
    )
    assert (
        c.get(P + "/screens/a1/series", params={k: v for k, v in week.items() if k != "buckets"}).status_code
        == 422
    )
    assert c.get(P + "/screens/a1/series", params=week | {"gateway_id": "other"}).status_code == 404
    assert (
        c.get(P + "/screens/a1/series", params=params | {"gateway_id": "other", "buckets": 48}).status_code
        == 404
    )
    config = ScreenConfig(channel_refs=[{"gateway_id": "other", "channel_id": "one"}]).model_dump()
    assert (
        c.patch(P + "/stations/a1/screen-draft", json={"expected_version": 1, "config": config}).status_code
        == 422
    )


def test_partial_telemetry_failure_keeps_independent_modules(env):
    from huahai_iot.database import TDengineQueryError

    c, _, repo, _ = env
    publish(c)

    def unavailable(**kwargs):
        raise TDengineQueryError("unavailable", retryable=True)

    repo.query_latest_telemetry = unavailable
    data = c.get(P + "/screens/a1/snapshot").json()["data"]
    assert data["module_status"]["metrics"] == "UNAVAILABLE"
    assert data["module_status"]["devices"] == "OK"
    assert data["devices"][0]["gateway_id"] == "g"
    from huahai_iot_admin.metadata_repository import MetadataRepositoryError

    def forbidden(**kwargs):
        raise MetadataRepositoryError(403, "SCOPE_FORBIDDEN", "denied")

    repo.query_latest_telemetry = forbidden
    assert c.get(P + "/screens/a1/snapshot").status_code == 403


def test_auditor_and_org_admin_combination_never_expands_write_scope(env):
    c, current, _, _ = env
    original = current["user"]
    current["user"] = replace(original, roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
    published_b = publish(c, station="b1")
    current["user"] = replace(original, roles=frozenset({SystemRole.ORG_ADMIN, SystemRole.AUDITOR}))
    assert c.get(P + "/screens/b1/bootstrap").status_code == 200
    assert c.get(P + "/stations/b1/screen-draft").status_code == 404
    assert c.post(P + "/stations/b1/screen-preview").status_code == 404
    config = ScreenConfig().model_dump()
    assert (
        c.patch(P + "/stations/b1/screen-draft", json={"expected_version": 1, "config": config}).status_code
        == 404
    )
    assert (
        c.post(
            P + "/stations/b1/screen-publish",
            json={"expected_draft_version": 1, "expected_screen_version": 1, "reason": "forbidden"},
        ).status_code
        == 404
    )
    assert (
        c.post(
            P + "/stations/b1/screen-rollback",
            json={
                "revision_id": published_b["revision"]["revision_id"],
                "expected_screen_version": 1,
                "reason": "forbidden",
            },
        ).status_code
        == 404
    )
    assert (
        c.post(
            P + "/stations/b1/screen-status",
            json={"status": "DISABLED", "expected_screen_version": 1, "reason": "forbidden"},
        ).status_code
        == 404
    )
    assert c.get(P + "/stations/b1/screen-revisions").status_code == 404
    assert (
        c.patch(P + "/stations/a1/screen-draft", json={"expected_version": 0, "config": config}).status_code
        == 200
    )
    rows = {r["station_id"]: r for r in c.get(P + "/screens").json()["data"]["items"]}
    assert rows["a1"]["can_configure"] is True
    assert rows["b1"]["can_configure"] is False
