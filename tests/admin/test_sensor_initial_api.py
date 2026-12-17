"""101固定HTTP合同的内存验证；身份/CSRF依赖照常执行，不调用SQL或硬件。"""

from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_initial_api import install_sensor_initial_routes

# 选型号时多给的几项（迁移 139）；已建的任务里没有
CHOICE = dict(display_name="溶氧", use_kind="WATER", factory_address=1, address_profile=None, platform=True)


def complete_with_sample(repo):
    repo.job.update(phase="COMPLETE", can_edit=False, read_only=True)
    repo.job["acceptance"].update(
        state="COMPLETE",
        accepted_ack=True,
        valid_sample=True,
        ack_at="2026-10-24T00:00:01Z",
        sample_observed_at="2026-10-24T00:00:02Z",
        completed_at="2026-10-24T00:00:03Z",
        source_type="TEST_GENERATOR",
        test_only=True,
    )
    repo.job["first_sample"] = dict(
        channel_key="oxygen",
        metric_code=41206,
        value=0,
        unit="mg/L",
        observed_at="2026-10-24T00:00:02Z",
        quality="SUSPECT",
        calibration_state="AUTO_CHECKED",
        source_type="TEST_GENERATOR",
        test_only=True,
    )


def test_first_completion_returns_only_the_frozen_sample_and_safe_task_diagnostics(scene):
    client, repo, ids, _ = scene
    complete_with_sample(repo)
    repo.job["first_sample"].update(private_key="never-return", node_id="other-node")
    response = client.get(
        f"/api/iot/admin/v1/sensor-initializations/{ids['task']}",
        params={"unit_id": ids["unit"]},
        headers=headers(),
    )
    assert response.status_code == 200
    sample = response.json()["data"]["first_sample"]
    assert sample["value"] == 0 and sample["quality"] == "SUSPECT"
    assert not {"private_key", "node_id"} & sample.keys()


@pytest.mark.parametrize(
    "patch",
    [
        dict(channel_key="other-probe"),
        dict(metric_code=41204),
        dict(unit="ppm"),
        dict(observed_at="2026-10-24T00:00:04Z"),
        dict(source_type="DEVICE"),
        dict(test_only=False),
        dict(value=True),
        dict(value="6.5"),
        dict(quality="BAD"),
    ],
)
def test_sample_must_match_this_completed_proof_not_latest_other_probe_or_test_source(scene, patch):
    client, repo, ids, _ = scene
    complete_with_sample(repo)
    repo.job["first_sample"].update(patch)
    response = client.get(
        f"/api/iot/admin/v1/sensor-initializations/{ids['task']}",
        params={"unit_id": ids["unit"]},
        headers=headers(),
    )
    assert response.status_code == 503


def test_rejection_and_probe_timeout_feedback_are_scoped_and_unknown_fields_are_removed(scene):
    client, repo, ids, _ = scene
    repo.job["configuration"].update(sync_status="FAILED", application_state="FAILED")
    repo.job["diagnostics"] = dict(
        checked_at="2026-10-24T00:00:10Z",
        ack_status="REJECTED",
        ack_error_code="CONFIG_APPLY_REJECTED",
        channels=[
            dict(
                channel_key="oxygen",
                status="TIMEOUT",
                error_code="SENSOR_RESPONSE_TIMEOUT",
                reported_at="2026-10-24T00:00:09Z",
                node_id="private-node",
            )
        ],
        payload="private-old-target",
    )
    route = f"/api/iot/admin/v1/sensor-initializations/{ids['task']}"
    result = client.get(route, params={"unit_id": ids["unit"]}, headers=headers())
    assert result.status_code == 200
    assert result.json()["data"]["configuration"]["sync_status"] == "FAILED"
    assert result.json()["data"]["diagnostics"]["channels"][0]["status"] == "TIMEOUT"
    assert "private-node" not in result.text and "private-old-target" not in result.text
    repo.job["diagnostics"]["channels"][0]["channel_key"] = "other-existing-probe"
    assert client.get(route, params={"unit_id": ids["unit"]}, headers=headers()).status_code == 503


@pytest.fixture
def scene():
    ids = {key: str(uuid4()) for key in ["org", "base", "unit", "gateway", "point", "task"]}
    frame = dict(
        mode="SENSOR_INITIALIZATION",
        organization_id=ids["org"],
        station_id=ids["base"],
        unit_id=ids["unit"],
        gateway_id=ids["gateway"],
        control_eligible=False,
    )
    model = dict(
        template_id="water-verified",
        version=1,
        model_name="溶氧探头",
        manufacturer="本地合成",
        outputs=[dict(channel_key="oxygen", metric_code=41206, metric_name="溶氧", unit="mg/L")],
    )
    job = dict(
        **frame,
        initialization_id=ids["task"],
        asset_id="new-" + ids["task"],
        name="本次新探头",
        point=dict(point_id=ids["point"], name="34号塘测点"),
        model=model,
        phase="DRAFT",
        version=1,
        can_edit=True,
        read_only=False,
        created_at="2026-10-24T00:00:00Z",
        acceptance=dict(
            state="PENDING",
            accepted_ack=False,
            valid_sample=False,
            ack_at=None,
            sample_observed_at=None,
            completed_at=None,
            source_type=None,
            test_only=None,
        ),
        new_device_config=None,
        configuration=dict(
            base_revision=3,
            target_revision=None,
            reported_revision=None,
            sync_status="NOT_CONFIGURED",
            application_state="NOT_SAVED",
        ),
    )
    config = dict(
        unit_id=ids["unit"],
        expected_task_version=1,
        expected_revision=3,
        bus_id="rs485-1",
        modbus_address=2,
        interval_seconds=30,
        enabled_channel_keys=["oxygen"],
    )

    class Repository:
        def __init__(self):
            self.calls = []
            self.job = deepcopy(job)
            self.fail = False

        def options(self, unit, gateway):
            self.calls.append(("options", unit, gateway))
            return dict(
                **frame,
                can_create=True,
                readiness=dict(state="READY", reason_code=None),
                configuration=dict(revision=3, reported_revision=3, sync_status="APPLIED"),
                buses=[
                    dict(
                        bus_id="rs485-1",
                        baudrate=9600,
                        data_bits=8,
                        parity="N",
                        stop_bits=1,
                        read_only=True,
                        occupied_addresses=[1],
                    )
                ],
                points=[job["point"]],
                models=[{**model, **CHOICE}],
                limits=dict(min_interval_seconds=10, max_interval_seconds=86400),
            )

        def list(self, unit, gateway, limit, cursor):
            self.calls.append(("list", unit, gateway, limit, cursor))
            return dict(unit_id=unit, items=[self.job], has_more=False, next_cursor=None)

        def create(self, body, key, trace):
            self.calls.append(("create", body, key, trace))
            return self.job

        def get(self, task, unit):
            self.calls.append(("get", task, unit))
            if self.fail:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "private SQL/owner/payload details")
            return self.job

        def preview(self, task, body):
            self.calls.append(("preview", task, body))
            return dict(
                **frame,
                initialization_id=task,
                task_version=1,
                expected_revision=3,
                revision=4,
                payload_hash="0" * 64,
                payload_size=200,
                noop=False,
                payload="private old config",
                new_device_config={
                    key: config[key]
                    for key in ["bus_id", "modbus_address", "interval_seconds", "enabled_channel_keys"]
                },
            )

        def save(self, task, body, key, trace):
            self.calls.append(("save", task, body, key, trace))
            return dict(
                job=self.job,
                replayed=False,
                submission=dict(
                    expected_task_version=body.expected_task_version,
                    expected_revision=body.expected_revision,
                    task_version_after_save=body.expected_task_version + 1,
                    configuration_revision=4,
                    payload_hash="0" * 64,
                    new_device_config={
                        field: getattr(body, field)
                        for field in ["bus_id", "modbus_address", "interval_seconds", "enabled_channel_keys"]
                    },
                ),
            )

    repo = Repository()
    app = FastAPI()

    def authenticated(request: Request):
        if request.headers.get("Authorization") != "Bearer local-memory-test":
            raise HTTPException(401)
        return object()

    authenticated_dependency = Depends(authenticated)

    def write(request: Request, principal=authenticated_dependency):
        if request.headers.get("X-CSRF-Token") != "local-memory-test":
            raise HTTPException(403)
        return principal

    def error(status, code, message):
        return HTTPException(status, detail={"reason_code": code, "message": message})

    def success(request, value, *, status_code=200):
        return JSONResponse({"data": value}, status_code=status_code)

    install_sensor_initial_routes(
        app,
        repository=repo,
        authenticated_dependency=authenticated_dependency,
        write_dependency=Depends(write),
        api_error=error,
        success=success,
    )
    return TestClient(app), repo, ids, config


def headers(write=False):
    result = {"Authorization": "Bearer local-memory-test"}
    if write:
        result.update({"X-CSRF-Token": "local-memory-test", "Idempotency-Key": "original-once-key"})
    return result


def test_options_need_auth_and_return_only_new_probe_minimum_metadata(scene):
    client, repo, ids, _ = scene
    path = "/api/iot/admin/v1/sensor-initialization-options"
    assert client.get(path, params={"unit_id": ids["unit"], "gateway_id": ids["gateway"]}).status_code == 401
    response = client.get(
        path, params={"unit_id": ids["unit"], "gateway_id": ids["gateway"]}, headers=headers()
    )
    assert response.status_code == 200 and response.json()["data"]["buses"][0]["read_only"] is True
    assert repo.calls == [("options", ids["unit"], ids["gateway"])]
    assert "payload" not in response.text and "node_id" not in response.text
    assert CHOICE.items() <= response.json()["data"]["models"][0].items()


def test_post_requires_csrf_and_original_key_before_repository(scene):
    client, repo, ids, config = scene
    path = "/api/iot/admin/v1/sensor-initializations/" + ids["task"] + "/save"
    assert client.post(path, json=config, headers=headers()).status_code == 403
    with_csrf = {"Authorization": "Bearer local-memory-test", "X-CSRF-Token": "local-memory-test"}
    assert client.post(path, json=config, headers=with_csrf).status_code == 428
    assert repo.calls == []
    first = client.post(path, json=config, headers=headers(True))
    second = client.post(path, json=config, headers=headers(True))
    assert first.status_code == second.status_code == 200
    assert [call[3] for call in repo.calls] == ["original-once-key", "original-once-key"]
    assert repo.calls[0][2].model_dump() == repo.calls[1][2].model_dump()


@pytest.mark.parametrize("field", ["desired", "devices", "buses", "node_id", "owner_id"])
def test_extra_full_configuration_or_owner_fields_never_reach_repository(scene, field):
    client, repo, ids, config = scene
    response = client.post(
        "/api/iot/admin/v1/sensor-initializations/" + ids["task"] + "/save",
        json={**config, field: "attempt"},
        headers=headers(True),
    )
    assert response.status_code == 422 and repo.calls == []


def test_private_bundle_fields_are_not_exposed_and_wrong_unit_is_rejected(scene):
    client, repo, ids, _ = scene
    repo.job.update(payload="old private full configuration", node_id="private-node", owner_id="other-owner")
    repo.job["model"]["blocks"] = [{"private": "old protocol"}]
    route = "/api/iot/admin/v1/sensor-initializations/" + ids["task"]
    response = client.get(route, params={"unit_id": ids["unit"]}, headers=headers())
    assert response.status_code == 200
    assert not {"payload", "node_id", "owner_id"} & response.json()["data"].keys()
    assert "blocks" not in response.json()["data"]["model"]
    repo.job["unit_id"] = str(uuid4())
    rejected = client.get(route, params={"unit_id": ids["unit"]}, headers=headers())
    assert rejected.status_code == 503 and "old private" not in rejected.text


def test_preview_does_not_return_old_wire_payload_or_claim_device_ack(scene):
    client, _, ids, config = scene
    response = client.post(
        "/api/iot/admin/v1/sensor-initializations/" + ids["task"] + "/preview",
        json=config,
        headers=headers(True),
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["device_applied"] is False and data["application_status"] == "PENDING_NOT_APPLIED"
    assert "payload" not in data and "private old" not in response.text


def test_safe_domain_error_does_not_echo_sql_or_private_metadata(scene):
    client, repo, ids, _ = scene
    repo.fail = True
    response = client.get(
        "/api/iot/admin/v1/sensor-initializations/" + ids["task"],
        params={"unit_id": ids["unit"]},
        headers=headers(),
    )
    assert response.status_code == 404 and "private SQL" not in response.text


def test_complete_requires_accepted_ack_own_sample_and_read_only_not_save_or_ack_only(scene):
    client, repo, ids, _ = scene
    path = "/api/iot/admin/v1/sensor-initializations/" + ids["task"]
    repo.job.update(phase="COMPLETE", can_edit=False, read_only=True)
    response = client.get(path, params={"unit_id": ids["unit"]}, headers=headers())
    assert response.status_code == 503
    repo.job["acceptance"].update(
        state="COMPLETE",
        accepted_ack=True,
        valid_sample=True,
        ack_at="2026-10-24T00:00:01Z",
        sample_observed_at="2026-10-24T00:00:02Z",
        completed_at="2026-10-24T00:00:03Z",
        source_type="TEST_GENERATOR",
        test_only=True,
    )
    response = client.get(path, params={"unit_id": ids["unit"]}, headers=headers())
    assert response.status_code == 200 and response.json()["data"]["can_edit"] is False
    assert "value" not in response.json()["data"]["acceptance"]
    repo.job["acceptance"]["test_only"] = False
    assert client.get(path, params={"unit_id": ids["unit"]}, headers=headers()).status_code == 503


def test_completed_initial_task_is_conflict_without_reopening_or_schema_error(scene):
    from huahai_iot.sensor_configuration import ConfigurationError

    client, repo, ids, config = scene

    def closed(*args):
        raise ConfigurationError("SENSOR_INITIAL_CLOSED")

    repo.save = closed
    response = client.post(
        "/api/iot/admin/v1/sensor-initializations/" + ids["task"] + "/save",
        json=config,
        headers=headers(True),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["reason_code"] == "SENSOR_INITIAL_CLOSED"
