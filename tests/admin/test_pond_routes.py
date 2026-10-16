from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot import remote_sensing_store as store
from huahai_iot_admin import remote_sensing
from huahai_iot_admin.models import AdminUser, DataTruth, OrganizationRecord, StationRecord, SystemRole
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.screens import install_screen_routes

P = "/api/iot/admin/v1/remote-sensing"
NOW = datetime(2026, 10, 16, 12, tzinfo=UTC)
HEADERS = {"X-CSRF-Token": "local-test-csrf", "Idempotency-Key": "test-boundary"}


@pytest.fixture
def pond_env(monkeypatch, tmp_path, pond_entry):
    values, stations, organizations = [], [], []
    for region, org in (("pinggang", "a"), ("maoming", "b")):
        sid = str(uuid4())
        value = pond_entry(region)["data"]
        job = "base-" + sid.replace("-", "")
        value.update(
            station_id=sid,
            job_id=job,
            config_revision=1,
            visibility="BASE",
            ownership_status="CONFIRMED",
            association="BASE_CLIPPED",
            dataset_id=job + "-r1-20261014-abcdef12",
            _image_path=str(tmp_path / "image.webp"),
        )
        config = {
            "enabled": True,
            "bbox_wgs84": value["bbox_wgs84"],
            "ownership_status": "CONFIRMED",
            "revision": 1,
            "updated_at": "2026-10-14T02:00:00Z",
        }
        stations.append(
            StationRecord(
                sid,
                org,
                sid,
                org,
                "ACTIVE",
                "DEVICE",
                DataTruth.FIELD_UNVERIFIED,
                "test",
                False,
                remote_monitoring=config,
            )
        )
        organizations.append(
            OrganizationRecord(org, org, "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "test", False)
        )
        values.append(value)
    pending = pond_entry()["data"]
    stations.append(
        StationRecord(
            pending["station_id"],
            "a",
            "pending",
            "pending",
            "ACTIVE",
            "DEVICE",
            DataTruth.FIELD_UNVERIFIED,
            "test",
            False,
        )
    )
    values.append(pending)
    repo = InMemoryAdminRepository(organizations=organizations, stations=stations)
    current = {
        "user": AdminUser(
            str(uuid4()), "u", "User", "unused", frozenset({SystemRole.ORG_ADMIN}), frozenset({"a"})
        )
    }
    reader = SimpleNamespace(catalog=lambda station: [], observations=lambda *args, **kwargs: [])
    app = FastAPI()

    def require(request, csrf=False):
        if current["user"] is None:
            raise HTTPException(401)
        if csrf and request.headers.get("X-CSRF-Token") != HEADERS["X-CSRF-Token"]:
            raise HTTPException(403)
        return SimpleNamespace(user=current["user"])

    monkeypatch.setattr(remote_sensing, "datasets", lambda: tuple(values))
    monkeypatch.setattr(remote_sensing, "LIVE_ROOT", tmp_path)
    install_screen_routes(
        app,
        repository=repo,
        require_session=require,
        success=lambda r, v: JSONResponse({"data": v}),
        api_error=lambda s, r, m: HTTPException(s, r),
        clock=lambda: NOW,
        channel_reader=reader,
    )
    return TestClient(app), current, values, repo, app.state.pond_boundary_store, reader, tmp_path


def drawing(value):
    west, south, _, _ = value["bbox_wgs84"]
    return {
        "expected_version": 0,
        "label": "人工补画塘",
        "boundary": {
            "type": "Polygon",
            "coordinates": [
                [
                    [west + 0.02, south + 0.02],
                    [west + 0.021, south + 0.02],
                    [west + 0.021, south + 0.021],
                    [west + 0.02, south + 0.021],
                    [west + 0.02, south + 0.02],
                ]
            ],
        },
    }


def test_drawing_is_persisted_idempotent_audited_and_does_not_change_sample_ownership(pond_env):
    client, _, values, _, saved, _, _ = pond_env
    value = values[0]
    path = P + "/" + value["dataset_id"]
    first = client.post(path + "/pond-boundaries", json=drawing(value), headers=HEADERS)
    assert first.status_code == 200, first.text
    assert client.post(path + "/pond-boundaries", json=drawing(value), headers=HEADERS).json() == first.json()
    detail = client.get(path).json()["data"]
    new = next(p for p in detail["ponds"] if p["label"] == "人工补画塘")
    assert new["verification"] == "CONFIRMED" and new["source"] == "MANUAL"
    assert new["observation"]["status"] == "NOT_EFFECTIVELY_OBSERVED"
    assert new["observation"]["water_area_m2"] is None
    assert len(saved.audit) == 1 and detail["boundary_version"] == 1
    assert detail["ownership_status"] == value["ownership_status"]
    assert detail["candidate_count"] == value["candidate_count"]
    reused = drawing(value) | {"label": "different"}
    assert client.post(path + "/pond-boundaries", json=reused, headers=HEADERS).status_code == 409
    assert (
        client.post(
            path + "/pond-boundaries", json=reused, headers=HEADERS | {"Idempotency-Key": "other"}
        ).status_code
        == 409
    )


def test_concurrent_same_nonce_first_writes_return_the_same_success(pond_env, monkeypatch):
    client, _, values, _, saved, _, _ = pond_env
    value = values[0]
    original = saved.get
    barrier = Barrier(2)

    def synchronized(station, scope):
        result = original(station, scope)
        if result is None:
            barrier.wait(timeout=10)
        return result

    monkeypatch.setattr(saved, "get", synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda _: client.post(
                    P + "/" + value["dataset_id"] + "/pond-boundaries", json=drawing(value), headers=HEADERS
                ),
                range(2),
            )
        )
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert len(saved.audit) == 1


def test_writes_and_history_recheck_base_company_pending_scope_and_csrf(pond_env):
    client, current, values, repo, saved, _, _ = pond_env
    for value in values[1:]:
        path = P + "/" + value["dataset_id"]
        assert client.get(path).status_code == 404
        assert client.post(path + "/pond-boundaries", json=drawing(value), headers=HEADERS).status_code == 404
        assert client.get(path + "/pond-history/" + value["ponds"][0]["pond_id"]).status_code == 404
    path = P + "/" + values[0]["dataset_id"]
    assert client.post(path + "/pond-boundaries", json=drawing(values[0])).status_code == 403
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.VIEWER}))
    assert not client.get(path).json()["data"]["can_edit_boundaries"]
    assert client.post(path + "/pond-boundaries", json=drawing(values[0]), headers=HEADERS).status_code == 403
    current["user"] = replace(current["user"], roles=frozenset({SystemRole.ORG_ADMIN}))
    station = repo.get_station(values[0]["station_id"])
    repo._stations[station.station_id] = replace(
        station, remote_monitoring=station.remote_monitoring | {"revision": 2}
    )
    assert client.get(path).status_code == 404
    assert client.post(path + "/pond-boundaries", json=drawing(values[0]), headers=HEADERS).status_code == 404
    assert not saved.audit


def test_history_is_paged_after_global_same_scene_deduplication_and_keeps_missing_values(pond_env):
    client, _, values, _, _, _, root = pond_env
    value = values[0]
    region = value["job_id"]
    newest = value["dataset_id"]
    same = newest[:-8] + "bbbbbbbb"
    older = newest.replace("20261014", "20261013")
    obs = deepcopy(value["ponds"][0]["observation"])
    pid = value["ponds"][0]["pond_id"]
    value["ponds"][0]["first_seen_at"] = "2026-10-13T03:00:00Z"
    (root / "history").mkdir()
    dates = {older: "2026-10-13T03:00:00Z", same: value["observed_at"], newest: value["observed_at"]}
    for ident, at in dates.items():
        row = obs | {"observed_at": at}
        if ident == older:
            row.update(status="NOT_EFFECTIVELY_OBSERVED", water_area_m2=None, water_quality=None)
        store.atomic_json(
            root / "history" / (ident + ".json"),
            {"dataset_id": ident, "observed_at": at, "ponds": [{"pond_id": pid, "observation": row}]},
        )
    state = {
        "schema_version": 2,
        "regions": {
            region: {
                "dataset_id": newest,
                "config_revision": 1,
                "observed_at": value["observed_at"],
                "checked_at": "2026-10-16T12:00:00Z",
                "next_check_at": "2026-10-21T12:00:00Z",
                "status": "UPDATED",
                "message": "updated",
                "history_head": newest,
            }
        },
    }
    from huahai_iot import pond_catalog

    parents = {older: None, same: older, newest: same}
    for ident in [older, same, newest]:
        snapshot = store.read_json(root / "history" / (ident + ".json"))
        store.atomic_json(
            root / "history-index" / (ident + ".json"),
            {
                "dataset_id": ident,
                "observed_at": snapshot["observed_at"],
                "previous_dataset_id": parents[ident],
                "scope_key": pond_catalog.scope_key(value),
                "station_id": value["station_id"],
                "observations_sha256": store.digest(store.json_bytes(snapshot)),
            },
        )
    store.atomic_json(root / "current.json", state)
    path = P + "/" + newest + "/pond-history/" + pid
    first = client.get(path + "?limit=1").json()["data"]
    second = client.get(path + "?limit=1&cursor=" + str(first["next_cursor"])).json()["data"]
    assert first["items"][0]["dataset_id"] == newest
    assert second["items"][0]["dataset_id"] == older and second["next_cursor"] is None
    assert second["items"][0]["water_area_m2"] is None


def test_profiles_bind_only_confirmed_pond_and_own_measurement_point(pond_env):
    client, _, values, _, _, reader, _ = pond_env
    value = values[0]
    pond = value["ponds"][0]
    path = P + "/" + value["dataset_id"]
    profile = {"expected_version": 0, "pond_id": pond["pond_id"], "water_type": "FRESH", "point_id": None}
    assert client.post(path + "/pond-profile", json=profile, headers=HEADERS).status_code == 422
    response = client.post(
        path + "/pond-boundaries",
        json={"expected_version": 0, "label": "一号塘", "source_pond_id": pond["pond_id"]},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    profile["expected_version"] = 1
    bad = profile | {"point_id": str(uuid4())}
    assert (
        client.post(
            path + "/pond-profile", json=bad, headers=HEADERS | {"Idempotency-Key": "profile-bad"}
        ).status_code
        == 422
    )
    point = str(uuid4())
    reader.catalog = lambda station: [{"point_id": point, "point_name": "一号塘测点", "metric_code": 41206}]
    profile["point_id"] = point
    saved = client.post(
        path + "/pond-profile", json=profile, headers=HEADERS | {"Idempotency-Key": "profile"}
    )
    assert saved.status_code == 200, saved.text
    assert client.get(path).json()["data"]["ponds"][0]["profile"] == {
        "water_type": "FRESH",
        "point_id": point,
        "updated_at": store.utc_text(NOW),
    }
