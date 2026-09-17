"""Root-reviewed cross-layer control/download/v2 admission on real isolated PostgreSQL."""

# ruff: noqa: F401,F811 -- shared disposable fixtures
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_channel_telemetry import channel_setup, packet
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.config_control_service import EphemeralGrantIssuer, create_download_app
from huahai_iot.config_dispatch import ConfigDispatchService, control_topic
from huahai_iot.sensor_configuration import GatewayConfiguration
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError


@pytest.fixture
def control_setup(db, channel_setup):
    config, store, worker, gateway, node, spec = channel_setup
    source = (
        Path(__file__).resolve().parents[2] / "sql/postgresql/sensor_config/003_control_dispatch.sql"
    ).read_text()
    with psycopg.connect(db[0]) as c:
        c.execute("\n".join(line for line in source.splitlines() if not line.startswith("\\")))

    def connect():
        connection = psycopg.connect(db[0])
        connection.execute("SET ROLE huahai_config_dispatch")
        return connection

    repo = ConfigDispatchRepository(connect)
    sent = []

    class Publisher:
        def publish(self, topic, payload, **kwargs):
            sent.append((topic, json.loads(payload), kwargs))
            return True

    service = ConfigDispatchService(
        repo,
        key_vault=SimpleNamespace(get_control_key=lambda _: b"isolated-control-key-material-32!"),
        publisher=Publisher(),
        download_grant_issuer=EphemeralGrantIssuer(),
    )
    store.authorize_offer = repo.authorize_offer
    return config, store, repo, service, sent, gateway, node, spec


def hello(node, nonce="boot-nonce-1", boot="boot-1"):
    return dict(
        node=node,
        epoch=1,
        boot_nonce=nonce,
        boot_id=boot,
        reported_revision=None,
        reported_hash=None,
        capabilities={},
    )


def acknowledgement(node, manifest, **overrides):
    value = {k: manifest[k] for k in ("epoch", "seq", "nonce", "revision", "payload_sha256")}
    value.update(node=node, ack_seq=1, boot_id="boot-1", status="APPLIED")
    value.update(overrides)
    return value


def test_real_control_offer_download_ack_and_v2_admission(control_setup):
    config, store, repo, service, sent, gateway, node, _ = control_setup
    result = service.handle_hello(control_topic(node, "hello"), hello(node))
    assert result.published and len(sent) == 1
    manifest = sent[0][1]["manifest"]
    grant = sent[0][1]["download_grant"]
    response = TestClient(create_download_app(repo)).get(
        manifest["download_path"], headers={"Authorization": "Bearer " + grant}
    )
    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == manifest["payload_sha256"]
    assert config.get(gateway)["reported_revision"] is None
    ack = service.handle_ack(control_topic(node, "ack"), acknowledgement(node, manifest))
    assert ack.accepted and ack.advanced
    assert config.get(gateway)["reported_revision"] == 1
    assert store.accept_raw(*packet(node))["status"] == "QUEUED"


def test_same_ack_id_different_contents_cannot_claim_cached_success(control_setup):
    config, _, _, service, sent, gateway, node, _ = control_setup
    service.handle_hello(control_topic(node, "hello"), hello(node))
    manifest = sent[0][1]["manifest"]
    first = acknowledgement(node, manifest)
    service.handle_ack(control_topic(node, "ack"), first)
    conflicting = service.handle_ack(control_topic(node, "ack"), {**first, "payload_sha256": "f" * 64})
    assert not conflicting.accepted and conflicting.reason_code == "ACK_ID_CONFLICT"
    assert config.get(gateway)["reported_revision"] == 1


def test_offline_latest_target_old_nonce_and_revocation(control_setup, db):
    config, _, repo, service, sent, gateway, node, spec = control_setup
    service.handle_hello(control_topic(node, "hello"), hello(node))
    old = sent[0][1]["manifest"]
    grant = sent[0][1]["download_grant"]
    spec["devices"][0]["interval_seconds"] = 30
    config.save(gateway, GatewayConfiguration.model_validate(spec), 1, "edit")
    result = service.handle_hello(control_topic(node, "hello"), hello(node, "boot-nonce-2", "boot-2"))
    assert result.offer.revision == 2
    rejected = service.handle_ack(control_topic(node, "ack"), acknowledgement(node, old, ack_seq=2))
    assert not rejected.accepted and config.get(gateway)["reported_revision"] is None
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.mqtt_identities SET status='REVOKED' WHERE gateway_id=%s", (gateway,))
    with pytest.raises(MetadataRepositoryError):
        service.handle_hello(control_topic(node, "hello"), hello(node))
    response = TestClient(create_download_app(repo)).get(
        old["download_path"], headers={"Authorization": "Bearer " + grant}
    )
    assert response.status_code in (403, 503)


def test_admin_cannot_forge_device_ack(control_setup, db):
    with psycopg.connect(db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT service_rpc.sensor_control_require_identity('x')")
