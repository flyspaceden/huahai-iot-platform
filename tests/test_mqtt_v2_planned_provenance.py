"""计划归属通过真实V2验证器进入合成inbox；不连接网络、数据库或设备。"""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_metric_catalog_v2 import TOPIC, build_snapshot, configuration, packet, row, store
from test_metric_catalog_v2 import Cursor as InboxCursor

from huahai_iot import mqtt_v2_storage as module
from huahai_iot.mqtt_storage import MQTTStoreRejected

REAL_PROVENANCE = module.collection_provenance


@pytest.fixture
def planned():
    observed = datetime.now(UTC).replace(microsecond=0)
    ids = {
        key: str(uuid4())
        for key in (
            "gateway",
            "station",
            "organization_id",
            "business_station_id",
            "unit_id",
            "physical_asset_id",
            "channel_instance_id",
            "target_id",
            "point_id",
        )
    }
    sample = SimpleNamespace(
        node_id="synthetic",
        config_epoch=1,
        config_revision=1,
        channel_id="channel",
        binding_revision=1,
        observed_at_ms=int(observed.timestamp() * 1000),
        metric_code=53101,
    )
    frozen = {
        "asset_id": "asset",
        "point_id": ids["point_id"],
        "quality": "SUSPECT",
        "calibration_state": "UNVERIFIED",
        "control_eligible": False,
        "source_type": "TEST_GENERATOR",
    }
    at = (observed - timedelta(seconds=10)).isoformat()
    proof = {key: value for key, value in ids.items() if key not in {"gateway", "station"}}
    proof.update(
        managed=True,
        resolution_state="RESOLVED",
        reason_code="COLLECTION_TARGET_PLAN_PROVEN",
        technical_station_id=ids["station"],
        node_id=sample.node_id,
        basis="REGISTERED_PLAN",
        assignment_basis="REGISTERED_PLAN",
        target_registered_at=at,
        technical_asset_id="asset",
        channel_id=sample.channel_id,
        binding_revision=1,
        metric_code=sample.metric_code,
        config_revision=1,
        config_hash="a" * 64,
        deployment_period_id=None,
        deployment_version=None,
        installation_period_id=None,
        installation_version=None,
        effective_from=at,
        effective_until=None,
        is_current=True,
        control_generation=0,
        attribution_revision=0,
        control_eligible=False,
        config_target={
            "target_id": ids["target_id"],
            "gateway_id": ids["gateway"],
            "technical_asset_id": "asset",
            "physical_asset_id": ids["physical_asset_id"],
            "config_revision": 1,
            "config_hash": "a" * 64,
            "point_id": ids["point_id"],
            "recorded_at": at,
            "channel_instance_ids": [ids["channel_instance_id"]],
        },
    )
    return ids, sample, frozen, proof


class ProofCursor:
    def __init__(self, proof):
        self.proof, self.queries = proof, []

    def execute(self, sql, params):
        self.queries.append((sql, params))

    def fetchone(self):
        return (1, 1) if len(self.queries) == 1 else (self.proof,)


def resolve(planned):
    ids, sample, frozen, proof = planned
    return REAL_PROVENANCE(
        ProofCursor(proof),
        gateway=ids["gateway"],
        station=ids["station"],
        packet=SimpleNamespace(envelope=SimpleNamespace(payload=sample)),
        frozen=frozen,
        config_hash="a" * 64,
    )


def test_exact_registered_plan_accepts_no_installation_period_or_fake_positive_generation(planned):
    before = deepcopy(planned)
    result = resolve(planned)
    assert result["basis"] == "REGISTERED_PLAN" and result["config_target"] == planned[-1]["config_target"]
    assert result["installation_period_id"] is None and result["deployment_period_id"] is None
    assert result["control_generation"] == 0 and result["control_eligible"] is False
    assert planned == before


def test_unproven_plan_can_be_stored_as_unproven_without_control_or_claimed_pond(planned):
    proof = planned[-1]
    proof.update(resolution_state="UNPROVEN", unit_id=None, business_station_id=None, is_current=False)
    for key in ("basis", "assignment_basis", "target_id", "target_registered_at", "config_target"):
        proof.pop(key)
    result = resolve(planned)
    assert result["resolution_state"] == "UNPROVEN" and result["unit_id"] is None
    assert result["control_eligible"] is False and "config_target" not in result


def test_actual_gateway_with_new_probe_keeps_deployment_but_does_not_invent_sensor_installation(planned):
    proof = planned[-1]
    proof.update(
        assignment_basis="ACTUAL_DEPLOYMENT", deployment_period_id=str(uuid4()), deployment_version=2
    )
    assert resolve(planned)["installation_period_id"] is None


def test_plan_gateway_with_proven_sensor_installation_retains_that_separate_evidence(planned):
    proof = planned[-1]
    proof.update(installation_period_id=str(uuid4()), installation_version=2, config_target=None)
    result = resolve(planned)
    assert result["installation_period_id"] == proof["installation_period_id"]
    assert result["deployment_period_id"] is None and result["control_eligible"] is False


def test_plan_label_cannot_bypass_actual_validation_when_both_installation_periods_exist(planned):
    proof = planned[-1]
    proof.update(
        assignment_basis="ACTUAL_DEPLOYMENT",
        deployment_period_id=str(uuid4()),
        deployment_version=1,
        installation_period_id=str(uuid4()),
        installation_version=1,
    )
    with pytest.raises(MQTTStoreRejected, match="COLLECTION_PROVENANCE_INVALID"):
        resolve(planned)


def test_late_plan_sample_can_retain_historical_attribution_without_current_or_control_claim(planned):
    proof = planned[-1]
    proof.update(is_current=False, effective_until=datetime.now(UTC).isoformat())
    assert resolve(planned)["is_current"] is False


@pytest.mark.parametrize(
    "path,value",
    [
        (("basis",), "UNKNOWN"),
        (("reason_code",), "COLLECTION_PERIOD_PROVEN"),
        (("control_eligible",), True),
        (("control_eligible",), 0),
        (("quality",), "GOOD"),
        (("source_type",), "DEVICE"),
        (("calibration_state",), "VERIFIED"),
        (("target_id",), str(uuid4())),
        (("point_id",), str(uuid4())),
        (("technical_asset_id",), "another-probe"),
        (("channel_id",), "another-channel"),
        (("binding_revision",), True),
        (("binding_revision",), 2),
        (("metric_code",), 41201),
        (("config_revision",), 2),
        (("config_hash",), "b" * 64),
        (("control_generation",), -1),
        (("attribution_revision",), True),
        (("deployment_version",), 1),
        (("installation_period_id",), str(uuid4())),
        (("assignment_basis",), "ACTUAL_DEPLOYMENT"),
        (("target_registered_at",), "2099-01-01T00:00:00Z"),
        (("target_registered_at",), "2026-01-01T00:00:00"),
        (("config_target",), None),
        (("config_target", "gateway_id"), str(uuid4())),
        (("config_target", "physical_asset_id"), str(uuid4())),
        (("config_target", "point_id"), str(uuid4())),
        (("config_target", "config_revision"), True),
        (("config_target", "config_hash"), "b" * 64),
        (("config_target", "channel_instance_ids"), [str(uuid4())]),
        (("config_target", "channel_instance_ids"), []),
        (("config_target", "channel_instance_ids"), [{"invalid": True}]),
        (("config_target", "recorded_at"), "2099-01-01T00:00:00Z"),
        (("config_target", "recorded_at"), "2000-01-01T00:00:00Z"),
        (("config_target", "quality"), "GOOD"),
    ],
)
def test_plan_requires_exact_sample_and_complete_target_proof_without_qualification_upgrade(
    planned, path, value
):
    target = planned[-1]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(MQTTStoreRejected, match="COLLECTION_PROVENANCE_INVALID"):
        resolve(planned)


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"deployment_period_id": None},
        {"installation_version": 0},
        {"control_generation": 0},
        {"attribution_revision": 0},
        {"control_eligible": False},
    ],
)
def test_actual_installation_validation_is_not_relaxed_by_plan_support(planned, change):
    proof = planned[-1]
    for key in module._COLLECTION_PLAN_KEYS:
        proof.pop(key, None)
    proof.update(
        basis="ACTUAL_DEPLOYMENT",
        reason_code="COLLECTION_PERIOD_PROVEN",
        deployment_period_id=str(uuid4()),
        deployment_version=1,
        installation_period_id=str(uuid4()),
        installation_version=1,
        control_generation=1,
        attribution_revision=1,
    )
    proof.update(change)
    if change:
        with pytest.raises(MQTTStoreRejected, match="COLLECTION_PROVENANCE_INVALID"):
            resolve(planned)
    else:
        assert resolve(planned)["deployment_period_id"] == proof["deployment_period_id"]


@pytest.mark.parametrize("wrong_point", [False, True])
def test_real_v2_decoder_and_validator_queue_plan_without_upgrading_source_or_quality(
    planned, monkeypatch, wrong_point
):
    from test_metric_catalog import CODE
    from test_metric_catalog_v2 import NOW

    ids, _, _, proof = planned
    body = {**configuration(), "schema": "configuration", "revision": 1}
    body["devices"][0]["point_id"] = ids["point_id"]
    raw = json.dumps(body)
    config_hash = hashlib.sha256(raw.encode()).hexdigest()
    proof["metric_code"] = CODE
    proof["config_hash"] = proof["config_target"]["config_hash"] = config_hash
    registered = (datetime.fromtimestamp(NOW / 1000, UTC) - timedelta(seconds=10)).isoformat()
    proof["target_registered_at"] = proof["effective_from"] = registered
    proof["config_target"]["recorded_at"] = registered

    class Cursor(InboxCursor):
        def execute(self, sql, params=()):
            if "SELECT canonical_payload,payload_hash,station_id" in sql:
                self.result = (raw, config_hash, ids["station"], "synthetic")
            elif "pg_catalog.pg_proc" in sql:
                self.result = (1, 1)
            elif "SELECT farm.resolve_collection_source(" in sql:
                self.result = (proof,)
            else:
                super().execute(sql, params)

    target, cursor, _ = store(monkeypatch, build_snapshot([row()]), cursor=Cursor())
    monkeypatch.setattr(target, "_source", lambda *_: (ids["gateway"], ids["station"], "TEST_GENERATOR"))
    monkeypatch.setattr(module, "collection_provenance", REAL_PROVENANCE)
    if wrong_point:
        proof["point_id"] = str(uuid4())
        with pytest.raises(MQTTStoreRejected, match="COLLECTION_PROVENANCE_INVALID"):
            target.accept_raw(TOPIC, packet())
        assert cursor.writes == [] and cursor.frozen is None
        return
    assert target.accept_raw(TOPIC, packet())["status"] == "QUEUED"
    assert cursor.writes == ["clock", "inbox", "receipt"]
    assert cursor.frozen["source_type"] == "TEST_GENERATOR"
    assert cursor.frozen["quality"] == "SUSPECT" and cursor.frozen["calibration_state"] == "UNVERIFIED"
    assert cursor.frozen["control_eligible"] is False and cursor.frozen["observed_at_ms"] == NOW
    assert cursor.frozen["collection_provenance"]["config_target"] == proof["config_target"]
