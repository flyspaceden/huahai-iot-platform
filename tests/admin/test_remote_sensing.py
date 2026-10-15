from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin import remote_sensing
from huahai_iot_admin.models import AdminUser, DataTruth, OrganizationRecord, StationRecord, SystemRole
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.screens import install_screen_routes

P = "/api/iot/admin/v1/remote-sensing"
NOW = datetime.now(UTC)


@pytest.fixture
def env(monkeypatch):
    actual = next(item for item in remote_sensing.datasets() if item["dataset_id"] == "pinggang-20261010")
    own = deepcopy(actual) | {
        "dataset_id": "own",
        "station_id": "own",
        "visibility": "BASE",
        "ownership_status": "CONFIRMED",
        "association": "BASE_CLIPPED",
    }
    other = deepcopy(own) | {"dataset_id": "other", "station_id": "other"}
    pending = deepcopy(actual) | {"dataset_id": "pending", "station_id": "own"}
    unbound = deepcopy(actual) | {"dataset_id": "unbound", "station_id": None}
    values = [own, other, pending, unbound]
    monkeypatch.setattr(remote_sensing, "datasets", lambda: tuple(values))
    organizations = [
        OrganizationRecord(o, o, "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "test", False)
        for o in ["a", "b"]
    ]
    stations = [
        StationRecord(s, o, s, s, "ACTIVE", "TEST_GENERATOR", DataTruth.TEST_ONLY, "test", False)
        for s, o in [("own", "a"), ("other", "b")]
    ]
    repo = InMemoryAdminRepository(organizations=organizations, stations=stations)
    user = AdminUser("u", "u", "User", "unused", frozenset({SystemRole.ORG_ADMIN}), frozenset({"a"}))
    current = {"user": user}
    app = FastAPI()

    def require(request, csrf=False):
        if current["user"] is None:
            raise HTTPException(401)
        return SimpleNamespace(user=current["user"])

    install_screen_routes(
        app,
        repository=repo,
        require_session=require,
        success=lambda r, v: JSONResponse({"data": v}),
        api_error=lambda status, reason, message: HTTPException(status, reason),
        clock=lambda: NOW,
    )
    return TestClient(app), current, values, repo


def test_company_catalog_and_assets_never_expose_other_or_unconfirmed_areas(env):
    client, _, _, _ = env
    response = client.get(P + "?organization_id=b")
    assert response.status_code == 200
    assert [v["dataset_id"] for v in response.json()["data"]["items"]] == ["own"]
    assert response.headers["Cache-Control"] == "private, no-store"
    assert "features" not in response.json()["data"]["items"][0]
    for dataset in ["other", "pending", "unbound", "missing"]:
        for suffix in ["", "/image"]:
            assert client.get(f"{P}/{dataset}{suffix}").status_code == 404
    detail = client.get(P + "/own").json()["data"]
    assert len(detail["features"]) == 245
    assert detail["image_url"] == P + "/own/image"
    image = client.get(detail["image_url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/webp"
    assert image.headers["cache-control"] == "private, no-store"


def test_water_screening_details_follow_existing_base_and_pending_ownership_guards(env):
    from huahai_iot.remote_sensing_store import WATER_QUALITY_POLICY

    client, current, values, _ = env
    for value in values:
        value["water_quality"] = deepcopy(WATER_QUALITY_POLICY)
        value["features"][0]["water_quality"] = {
            "chlorophyll": {"core_pixels": 0, "status": "DATA_INSUFFICIENT"},
            "turbidity": {"core_pixels": 0, "status": "DATA_INSUFFICIENT"},
        }
    own = client.get(P + "/own").json()["data"]
    assert own["water_quality"]["label"] == "遥感估算、未实测校准"
    assert own["features"][0]["water_quality"]["chlorophyll"]["core_pixels"] == 0
    assert "water_quality" not in client.get(P).json()["data"]["items"][0]
    for forbidden in ("pending", "other", "unbound"):
        assert client.get(P + "/" + forbidden).status_code == 404
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
    assert client.get(P + "/pending").json()["data"]["water_quality"] == WATER_QUALITY_POLICY


def test_platform_admin_can_read_all_including_unbound_and_pending(env):
    client, current, _, _ = env
    current["user"] = replace(
        current["user"], roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}), organization_scopes=frozenset()
    )
    assert {v["dataset_id"] for v in client.get(P).json()["data"]["items"]} == {
        "own",
        "other",
        "pending",
        "unbound",
    }
    assert client.get(P + "/pending").status_code == 200
    assert client.get(P + "/unbound/image").status_code == 200


def test_station_scope_and_live_revocation_apply_to_detail_and_image(env):
    client, current, _, _ = env
    assert client.get(P + "/own/image").status_code == 200
    current["user"] = replace(current["user"], organization_scopes=frozenset())
    assert client.get(P).json()["data"]["items"] == []
    assert client.get(P + "/own").status_code == 404
    assert client.get(P + "/own/image").status_code == 404
    current["user"] = replace(
        current["user"],
        roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
        station_scopes=frozenset({"other"}),
    )
    assert {v["dataset_id"] for v in client.get(P).json()["data"]["items"]} == {"other"}


def test_expired_organization_and_role_grants_fail_closed(env):
    client, current, _, _ = env
    current["user"] = replace(
        current["user"], organization_scope_valid_until=(("a", NOW - timedelta(seconds=1)),)
    )
    assert client.get(P + "/own/image").status_code == 404
    current["user"] = replace(
        current["user"], role_valid_until=((SystemRole.ORG_ADMIN, NOW - timedelta(seconds=1)),)
    )
    assert client.get(P).status_code == 403


def test_anonymous_requests_and_path_traversal_are_rejected(env):
    client, current, _, _ = env
    current["user"] = None
    for suffix in ["", "/own", "/own/image"]:
        assert client.get(P + suffix).status_code == 401
    current["user"] = AdminUser("u", "u", "User", "unused", frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
    assert client.get(P + "/..%2F..%2Fpyproject.toml/image").status_code == 404


def test_company_requires_clipped_confirmed_binding_even_if_visibility_is_base(env):
    client, _, values, _ = env
    values[0]["association"] = "TEMPORARY"
    assert client.get(P + "/own").status_code == 404


def test_fixed_base_catalog_never_returns_another_base_or_an_unbound_area(env):
    client, current, _, _ = env
    path = "/api/iot/admin/v1/screens/own/remote-sensing"
    assert [item["dataset_id"] for item in client.get(path).json()["data"]["items"]] == ["own"]
    assert client.get("/api/iot/admin/v1/screens/other/remote-sensing").status_code == 404
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
    assert {item["dataset_id"] for item in client.get(path).json()["data"]["items"]} == {"own", "pending"}


def test_real_pinggang_data_keeps_source_and_candidate_area_consistent():
    remote_sensing._datasets.cache_clear()
    value = next(item for item in remote_sensing.datasets() if item["dataset_id"] == "pinggang-20261010")
    assert value["visibility"] == "PLATFORM_ONLY" and value["ownership_status"] == "UNCONFIRMED"
    assert value["station_id"] == "8a8f96a4-ca51-409a-8ac2-418db39b3785"
    assert value["observed_at"].startswith("2026-10-10")
    assert len(value["features"]) == value["candidate_count"] == 245
    assert sum(f["area_m2"] for f in value["features"]) == value["water_area_m2"] == 1595200
    assert value["water_area_m2"] / (2000 / 3) == pytest.approx(value["water_area_mu"])
    assert all(
        f["status"] == "WATER_OBSERVED" and f["verification"] == "UNVERIFIED" for f in value["features"]
    )


def test_dynamic_results_and_historical_assets_follow_live_base_revision_and_ownership(
    env, monkeypatch, tmp_path
):
    from test_remote_monitoring import NOW as CHECKED
    from test_remote_monitoring import STATION, dynamic_result, registry
    from test_remote_sensing_refresh import item, prepared

    from huahai_iot import remote_sensing_refresh as refresh
    from huahai_iot import remote_sensing_store as store

    client, current, values, repo = env
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setattr(remote_sensing, "LIVE_ROOT", live)
    station = replace(
        repo._stations.pop("own"),
        station_id=STATION,
        remote_monitoring=registry(status="CONFIRMED")["stations"][0]["remote_monitoring"],
    )
    repo._stations[STATION] = station
    for value in values:
        if value["station_id"] == "own":
            value["station_id"] = STATION
    monkeypatch.setattr(remote_sensing, "datasets", lambda: tuple(values) + store.catalog(live))
    pending = client.get(P).json()["data"]
    assert pending["items"] == [] and pending["jobs"][0]["status"] == "QUEUED"

    def publish(revision=1, status="CONFIRMED"):
        targets = {
            k: v for k, v in store.targets(registry(revision, status)).items() if k.startswith("base-")
        }
        packet = refresh.build_packet(
            None,
            CHECKED,
            targets,
            find=lambda seed, *_: [item(seed)],
            classify=lambda *_: prepared(95),
            process=lambda seed, *_: dynamic_result(seed),
        )
        store.install_packet(packet, live, now=CHECKED, expected_targets=targets)
        return packet["datasets"][0]["data"]["dataset_id"]

    first = publish()
    assert [v["dataset_id"] for v in client.get(P).json()["data"]["items"]] == [first]
    assert client.get(P + "/" + first + "/image").status_code == 200
    assert [
        v["dataset_id"]
        for v in client.get("/api/iot/admin/v1/screens/" + STATION + "/remote-sensing").json()["data"][
            "items"
        ]
    ] == [first]
    repo._stations[STATION] = replace(
        station, remote_monitoring=registry(2)["stations"][0]["remote_monitoring"]
    )
    revised = client.get(P).json()["data"]
    assert revised["items"] == [] and revised["jobs"][0]["status"] == "WAITING_OWNERSHIP"
    assert "candidate_count" not in revised["jobs"][0] and "bbox_wgs84" not in revised["jobs"][0]
    second = publish(2, "UNCONFIRMED")
    for ident in [first, second]:
        for suffix in ["", "/image"]:
            assert client.get(P + "/" + ident + suffix).status_code == 404
    company = current["user"]
    current["user"] = replace(company, roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
    assert second in {v["dataset_id"] for v in client.get(P).json()["data"]["items"]}
    assert client.get(P + "/" + second + "/image").status_code == 200
    assert client.get(P + "/" + first + "/image").status_code == 404
    repo._stations[STATION] = replace(
        station, remote_monitoring=registry(3, enabled=False)["stations"][0]["remote_monitoring"]
    )
    assert client.get(P).json()["data"]["jobs"] == []
    assert client.get(P + "/" + second + "/image").status_code == 404
    current["user"] = replace(company, organization_scopes=frozenset())
    assert client.get(P).json()["data"] == {"items": [], "jobs": []}
