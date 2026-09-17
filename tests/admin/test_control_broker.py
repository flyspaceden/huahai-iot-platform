"""Real local TLS broker plus PostgreSQL control handshake, ACL and applied ACK."""

# ruff: noqa: F401,F811 -- imported disposable fixtures
import importlib.util
import json
import secrets
import threading
from pathlib import Path
from types import SimpleNamespace

from test_channel_telemetry import channel_setup
from test_control_pipeline import acknowledgement, control_setup, hello
from test_mqtt_admin_postgres import db
from test_sensor_config_journal import journal

from huahai_iot.config_control_service import ControlRunner, EphemeralGrantIssuer
from huahai_iot.config_dispatch import ConfigDispatchService, control_acls, control_topic
from huahai_iot.mqtt_identity import device_acls
from huahai_iot.mqtt_ingest import create_client


def test_real_tls_control_delivery_and_cross_node_denial(control_setup, tmp_path):
    config, _, repo, _, _, gateway, node, _ = control_setup
    path = Path(__file__).resolve().parents[2] / "scripts/test_mqtt_broker.py"
    spec = importlib.util.spec_from_file_location("control_broker_fixture", path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)

    def hook(port, ca, *, device_client, adapter_username, adapter_password, control):
        password = secrets.token_urlsafe(32)
        control(
            {
                "command": "createRole",
                "rolename": "config-device",
                "acls": device_acls(node) + list(control_acls(node)),
            }
        )
        control(
            {
                "command": "createClient",
                "username": node,
                "clientid": node,
                "password": password,
                "roles": [{"rolename": "config-device"}],
            }
        )
        for acl in [
            {"acltype": "publishClientSend", "topic": control_topic(node, "desired"), "allow": True},
            *[
                {"acltype": kind, "topic": f"huahai/control/v1/devices/+/{suffix}", "allow": True}
                for suffix in ("hello", "ack")
                for kind in ("subscribePattern", "publishClientReceive")
            ],
        ]:
            control({"command": "addRoleACL", "rolename": "adapter", **acl})
        box = fixture.Client(port, ca, node, password, node)
        secret = tmp_path / "control-adapter-password"
        secret.write_text(adapter_password)
        secret.chmod(0o600)
        client = create_client(
            host="localhost",
            port=port,
            client_id="adapter",
            username=adapter_username,
            password_file=str(secret),
            ca_file=ca,
        )
        service = ConfigDispatchService(
            repo,
            key_vault=SimpleNamespace(get_control_key=lambda _: b"isolated-control-key-material-32!"),
            publisher=client,
            download_grant_issuer=EphemeralGrantIssuer(),
        )
        runner = ControlRunner(client, service)
        failures = []

        def run():
            try:
                runner.run("localhost", port)
            except Exception as error:
                failures.append(type(error).__name__)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            assert runner.ready.wait(10), failures
            assert box.subscribe(control_topic(node, "desired")) == [1]
            assert box.subscribe(control_topic("node-b", "desired")) == [135]
            assert box.subscribe("huahai/control/v1/devices/+/desired") == [135]
            assert box.publish(control_topic(node, "desired"), "{}") == 135
            assert box.publish(control_topic("node-b", "hello"), "{}") == 135
            assert box.publish(control_topic(node, "hello"), json.dumps(hello(node))) < 128
            fixture.wait(lambda: any(topic == control_topic(node, "desired") for topic, _ in box.messages))
            manifest = json.loads(
                next(raw for topic, raw in box.messages if topic == control_topic(node, "desired"))
            )["manifest"]
            assert config.get(gateway)["reported_revision"] is None
            assert box.publish(control_topic(node, "ack"), json.dumps(acknowledgement(node, manifest))) < 128
            fixture.wait(lambda: config.get(gateway)["reported_revision"] == 1)
            assert not failures
        finally:
            runner.stopping.set()
            thread.join(10)
            box.close()
            assert not thread.is_alive()

    fixture.main(integration_hook=hook)
