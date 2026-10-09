# ruff: noqa: F401,F811 -- isolated database fixtures
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_channel_telemetry import channel_setup
from test_control_pipeline import control_setup
from test_gateway_field_admission import field
from test_gateway_onboarding import setup
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.config_dispatch import GatewayHello
from huahai_iot.network_settings import NetworkControlService, canonical
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.network_settings import AdminNetworkRepository, ControlNetworkRepository

ROOT = Path(__file__).resolve().parents[2]
KEY = b"network-switch-isolated-key-32-bytes!"


@pytest.fixture
def network(db, setup, field, tmp_path):
    import base64
    import secrets

    from test_gateway_onboarding import control_key, mutate, provisioning, role_connect

    from huahai_iot.gateway_onboarding_service import OnboardingProofReceiver
    from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository

    local_setup = (field[0], field[1], field[2], setup[3], setup[4])
    state, delivery, keys, _, _ = provisioning(db, local_setup, tmp_path)
    state = mutate(field[0], state, "delivery", {"delivery_token": (token := secrets.token_urlsafe(48))})
    payload = delivery.deliver(state["id"], token)
    config = {}
    exec(base64.b64decode(payload["device_config_b64"]), config)
    caps = dict(
        max_devices=16,
        max_channels=64,
        app_version=setup[3].version,
        app_package_sha256=setup[3].package_sha256,
        local_health="HEALTHY",
    )
    proof = dict(
        session_id=state["id"], install_nonce=payload["install_nonce"], observed_at_ms=int(time.time() * 1000)
    )
    node = config["NODE_ID"]
    gateway = state["gateway_id"]
    parts = [
        "HH-GATEWAY-ONBOARDING-v1",
        state["id"],
        payload["install_nonce"],
        node,
        "1",
        "onboard-boot",
        "onboard-nonce",
        caps["app_version"],
        caps["app_package_sha256"],
        "16",
        "64",
        str(proof["observed_at_ms"]),
        "HEALTHY",
    ]
    proof["signature"] = hmac.new(
        bytes.fromhex(control_key(keys, node)), "\n".join(parts).encode(), hashlib.sha256
    ).hexdigest()
    caps["onboarding_proof"] = proof
    receiver = OnboardingProofReceiver(
        role_connect(db[0], "huahai_gateway_onboarding_worker"), control_directory=keys
    )
    assert receiver.handle_hello(
        "huahai/control/v1/devices/" + node + "/hello",
        dict(node=node, epoch=1, boot_id="onboard-boot", boot_nonce="onboard-nonce", capabilities=caps),
    )
    with psycopg.connect(db[0]) as c:
        c.execute((ROOT / "sql/postgresql/gateway_onboarding/005_network_settings.sql").read_text())
    connect = role_connect(db[0], "huahai_config_dispatch")
    control = ConfigDispatchRepository(connect)
    admin = AdminNetworkRepository(field[0].repo)
    worker = ControlNetworkRepository(connect)

    def hello(nonce="initial", mode="LTE", busy=False):
        return control.register_hello(
            GatewayHello.from_mapping(
                dict(
                    node=node,
                    epoch=1,
                    boot_nonce=nonce,
                    boot_id="network-boot",
                    reported_revision=None,
                    reported_hash=None,
                    capabilities=dict(
                        network_settings_v1=True,
                        network_mode=mode,
                        network_change_busy=busy,
                        local_health="HEALTHY",
                    ),
                )
            )
        )

    hello()
    sent = []

    class Publisher:
        def publish(self, topic, payload, **kwargs):
            sent.append((topic, json.loads(payload)))
            return True

    service = NetworkControlService(worker, SimpleNamespace(get_control_key=lambda _: KEY), Publisher())
    return admin, worker, service, hello, sent, gateway, node


def body(mode="WIFI", version=0):
    return dict(
        request_id=str(uuid4()),
        expected_version=version,
        mode=mode,
        ssid="field-router" if mode == "WIFI" else "",
        password="network-test-password" if mode == "WIFI" else "",
    )


def result(job, node, nonce, mode="WIFI", status="APPLIED"):
    value = dict(
        schema="HH-NETWORK-RESULT-v1",
        node=node,
        epoch=job["epoch"],
        nonce=nonce,
        boot_id="network-boot",
        request_id=job["request_id"],
        seq=job["seq"],
        payload_sha256=job["payload_sha256"],
        mode=mode,
        status=status,
    )
    value["signature"] = hmac.new(KEY, canonical(value), hashlib.sha256).hexdigest()
    return canonical(value)


def test_scope_cas_sequence_private_password_and_signed_new_network_proof(db, network):
    admin, worker, service, hello, sent, gateway, node = network
    current = admin.get(gateway)
    assert current["supported"] and current["online"] and current["current_mode"] == "LTE"
    p = body()
    saved = admin.create(gateway, p)
    assert saved["version"] == 1 and saved["status"] == "PENDING"
    assert admin.create(gateway, p) == saved
    assert "network-test-password" not in json.dumps(saved) and "request_hash" not in saved
    with pytest.raises(MetadataRepositoryError):
        admin.create(gateway, body(version=0))
    assert service.dispatch_one()
    offer = sent[-1][1]
    e = offer["envelope"]
    assert e["kind"] == "NETWORK_CHANGE"
    job = worker.for_result(p["request_id"], node)
    assert job["seq"] == e["seq"]
    hello("wifi-session", "WIFI", True)
    bad = json.loads(result(job, node, "wifi-session"))
    bad["signature"] = "0" * 64
    with pytest.raises(ValueError):
        service.handle_result(f"huahai/control/v1/devices/{node}/diagnostic", canonical(bad))
    assert admin.get(gateway)["status"] == "SENT"
    assert service.handle_result(
        f"huahai/control/v1/devices/{node}/diagnostic", result(job, node, "wifi-session")
    )
    assert admin.get(gateway)["status"] == "APPLIED" and admin.get(gateway)["version"] == 2
    assert sent[-1][1]["schema"] == "HH-NETWORK-CONFIRMED-v1"
    with psycopg.connect(db[0]) as c:
        assert (
            c.execute(
                "SELECT count(*) FROM iot.gateway_network_private WHERE request_id=%s", (p["request_id"],)
            ).fetchone()[0]
            == 0
        )
        c.execute("SET ROLE huahai_admin_login")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT * FROM iot.gateway_network_private")


def test_busy_expiry_late_old_result_does_not_overwrite_new_request(db, network):
    admin, worker, service, hello, sent, gateway, node = network
    p = body()
    admin.create(gateway, p)
    assert service.dispatch_one()
    job = worker.for_result(p["request_id"], node)
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.gateway_network_requests SET expires_at=now()-interval '1 minute',"
            "status='EXPIRED' WHERE request_id=%s",
            (p["request_id"],),
        )
    hello("restored-session", "LTE", False)
    newer = body("WIFI", 1)
    admin.create(gateway, newer)
    hello("restored-session-2", "LTE", True)
    assert not service.dispatch_one()  # queued next request waits for device receipt
    assert service.handle_result(
        f"huahai/control/v1/devices/{node}/diagnostic",
        result(job, node, "restored-session-2", "LTE", "ROLLED_BACK"),
    )
    current = admin.get(gateway)
    assert (
        current["request_id"] == newer["request_id"]
        and current["status"] == "PENDING"
        and current["version"] == 2
    )


def test_old_program_cross_scope_and_expired_hello_reject(db, network):
    admin, worker, service, hello, sent, gateway, node = network
    with pytest.raises(MetadataRepositoryError):
        admin.get(str(uuid4()))
    from test_gateway_onboarding import role_connect

    from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository

    Control = ConfigDispatchRepository(role_connect(db[0], "huahai_config_dispatch"))
    Control.register_hello(
        GatewayHello.from_mapping(
            dict(
                node=node,
                epoch=1,
                boot_nonce="old-code",
                boot_id="network-boot",
                reported_revision=None,
                reported_hash=None,
                capabilities={},
            )
        )
    )
    assert not admin.get(gateway)["supported"]
    with pytest.raises(MetadataRepositoryError):
        admin.create(gateway, body())
    hello("fresh")
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.sensor_control_state SET last_hello_at=now()-interval '5 minutes' "
            "WHERE gateway_id=%s",
            (gateway,),
        )
    assert not admin.get(gateway)["online"]
    with pytest.raises(MetadataRepositoryError):
        admin.create(gateway, body())


def test_same_connection_latest_busy_report_blocks_claim(network):
    admin, worker, service, hello, sent, gateway, node = network
    admin.create(gateway, body())
    hello("same-session", "LTE", False)
    hello("same-session", "LTE", True)
    assert service.dispatch_one() is False and sent == []
    hello("same-session", "LTE", False)
    assert service.dispatch_one() is True


def test_mqtt_rotation_idempotent_replay_preserves_accepted_request_while_network_busy(network):
    from huahai_iot_admin.mqtt_admin_repository import MqttAdminRepository

    admin, worker, service, hello, sent, gateway, node = network
    repo = admin.repository
    mqtt = MqttAdminRepository(repo)
    gw = repo.get_gateway(gateway)
    key = hashlib.sha256(b"network-replay-test-only").hexdigest()
    payload = dict(
        gateway_id=gateway,
        station_id=gw.station_id,
        action="ROTATE",
        expected_version=1,
        reason="isolated replay test",
    )
    accepted = mqtt.request(payload, key, str(uuid4()))
    hello("network-busy", "LTE", True)
    repeated = mqtt.request(payload, key, str(uuid4()))
    assert repeated["id"] == accepted["id"]


@pytest.mark.parametrize("terminal", ["CANCELLED", "FAILED"])
def test_historical_mqtt_terminal_request_does_not_block_healthy_network(db, network, terminal):
    from huahai_iot_admin.mqtt_admin_repository import MqttAdminRepository

    admin, _, _, _, _, gateway, _ = network
    repo = admin.repository
    gw = repo.get_gateway(gateway)
    mqtt = MqttAdminRepository(repo)
    accepted = mqtt.request(
        dict(
            gateway_id=gateway,
            station_id=gw.station_id,
            action="ROTATE",
            expected_version=1,
            reason="isolated historical terminal request",
        ),
        hashlib.sha256(terminal.encode()).hexdigest(),
        str(uuid4()),
    )
    with pytest.raises(MetadataRepositoryError) as blocked:
        admin.create(gateway, body())
    assert blocked.value.reason_code == "NETWORK_DEVICE_BUSY"
    if terminal == "CANCELLED":
        mqtt.cancel(
            accepted["id"], accepted["version"], hashlib.sha256(b"cancel-history").hexdigest(), str(uuid4())
        )
    else:
        with psycopg.connect(db[0]) as connection:
            connection.execute("SET LOCAL ROLE huahai_mqtt_provisioner")
            connection.execute(
                "UPDATE iot.mqtt_admin_requests SET status='FAILED' WHERE id=%s",
                (accepted["id"],),
            )
    current = admin.get(gateway)
    assert current["ready"] and current["online"]
    assert admin.create(gateway, body())["status"] == "PENDING"


def test_mqtt_and_network_lock_order_never_deadlocks(db, network):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    from huahai_iot_admin.mqtt_admin_repository import MqttAdminRepository

    admin, worker, service, hello, sent, gateway, node = network
    repo = admin.repository
    mqtt = MqttAdminRepository(repo)
    gw = repo.get_gateway(gateway)
    payload = dict(
        gateway_id=gateway,
        station_id=gw.station_id,
        action="ROTATE",
        expected_version=1,
        reason="isolated concurrency test",
    )
    key = hashlib.sha256(b"network-concurrency-test-only").hexdigest()

    def rotate():
        try:
            return mqtt.request(payload, key, str(uuid4()))
        except MetadataRepositoryError as e:
            assert getattr(e.__cause__, "sqlstate", None) != "40P01"
            return e.reason_code

    def net():
        try:
            return admin.create(gateway, body())
        except MetadataRepositoryError as e:
            assert getattr(e.__cause__, "sqlstate", None) != "40P01"
            return e.reason_code

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(copy_context().run, fn) for fn in (rotate, net)]
        values = [f.result(timeout=20) for f in futures]
    assert any(isinstance(v, dict) for v in values)
