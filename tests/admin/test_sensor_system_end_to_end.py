"""Opt-in full sensor path: TLS MQTT -> PostgreSQL -> TDengine -> reads.

This acceptance test is intentionally skipped unless the caller supplies an
isolated PostgreSQL DSN, an isolated loopback TDengine endpoint/password, the
Docker-backed TLS Mosquitto fixture opt-in, and ``HUAI_SENSOR_SYSTEM_E2E=1``.
It never targets a deployment endpoint and never marks a row STORED directly.
"""

# ruff: noqa: F401,F811 -- the PostgreSQL fixture is injected by pytest

from __future__ import annotations

import base64
import importlib.util
import json
import os
import secrets
import shutil
import ssl
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_mqtt_admin_postgres import actor_repo, db  # noqa: F401

from huahai_iot.channel_read import ChannelReadRepository
from huahai_iot.config_control_service import EphemeralGrantIssuer, create_download_app
from huahai_iot.config_dispatch import ConfigDispatchService, control_topic
from huahai_iot.mqtt_identity import device_acls
from huahai_iot.mqtt_ingest import MQTTIngestRunner, create_client
from huahai_iot.mqtt_storage import PostgresMQTTStore
from huahai_iot.mqtt_v2_storage import ChannelMQTTStore, ChannelTDWriter, process_channel_once
from huahai_iot.mqtt_versioned_store import VersionedMQTTStore
from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository

ROOT = Path(__file__).resolve().parents[2]
E2E_ENABLED = os.getenv("HUAI_SENSOR_SYSTEM_E2E") == "1"
PG_DSN_CONFIGURED = bool(os.getenv("HUAI_MQTT_TEST_DSN"))
TD_URL_CONFIGURED = bool(os.getenv("HUAI_CHANNEL_TD_TEST_URL"))
TD_PASSWORD_CONFIGURED = bool(os.getenv("HUAI_CHANNEL_TD_TEST_PASSWORD"))
DOCKER_CONFIGURED = shutil.which("docker") is not None

pytestmark = pytest.mark.skipif(
    not (
        E2E_ENABLED
        and PG_DSN_CONFIGURED
        and TD_URL_CONFIGURED
        and TD_PASSWORD_CONFIGURED
        and DOCKER_CONFIGURED
    ),
    reason=(
        "requires HUAI_SENSOR_SYSTEM_E2E=1, explicit isolated HUAI_MQTT_TEST_DSN, "
        "loopback HUAI_CHANNEL_TD_TEST_URL/password, and Docker"
    ),
)

KEY = b"0123456789abcdef0123456789abcdef"
MIN_OBSERVED_MS = 946_684_800_000


def _load_v2_module(name: str, filename: str):
    directory = str(ROOT / "firmware/ed1_v2")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    path = ROOT / "firmware/ed1_v2" / filename
    spec = importlib.util.spec_from_file_location(f"_sensor_e2e_{name}_{uuid4().hex}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load {filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migration_sql(path: Path) -> str:
    return "\n".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("\\")
    )


def _td_request(endpoint: str, password: str, statement: str) -> dict[str, object]:
    parsed = urlsplit(endpoint)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("TDengine e2e endpoint must be loopback HTTP")
    token = base64.b64encode(f"root:{password}".encode("ascii")).decode("ascii")
    request = Request(
        endpoint.rstrip("/") + "/rest/sql",
        data=statement.encode("utf-8"),
        headers={"Authorization": f"Basic {token}", "Content-Type": "text/plain"},
        method="POST",
    )
    with urlopen(request, timeout=10) as response:  # noqa: S310 - loopback endpoint checked above
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict) or value.get("code") != 0:
        raise RuntimeError("isolated TDengine statement failed")
    return value


class _Clock:
    def __init__(self):
        self.tick = 0
        self.wall_seconds = int(time.time())

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, current, previous):
        return current - previous

    def sleep_ms(self, amount):
        self.tick += amount

    def gmtime(self, _seconds):
        return (1970,)

    def time(self):
        return self.wall_seconds


class _UART:
    """Two deterministic raw-soil responses on one simulated RS485 bus."""

    def __init__(self, crc16):
        self._crc16 = crc16
        self._pending = b""

    def any(self):
        return len(self._pending)

    def read(self, size):
        value, self._pending = self._pending[:size], self._pending[size:]
        return value

    def write(self, request):
        if type(request) is not bytes or len(request) < 6:
            return 0
        address = request[0]
        # The first register differs by physical address; both events are
        # emitted in one scheduler turn and therefore share observed_at_ms.
        raw_value = 282 if address == 1 else 275
        body = bytes((address, request[1], 4, raw_value >> 8, raw_value & 0xFF, 0, 0))
        self._pending = body + self._crc16(body)
        return len(request)


class _Runtime:
    tls_verified = True

    def __init__(self, client):
        self.client = client

    def prepare(self):
        return True

    def mqtt_factory(self):
        return self.client


class _PahoDeviceAdapter:
    """Small real-Paho adapter implementing the firmware Application seam."""

    def __init__(self, *, port: int, ca_file: Path, username: str, password: str, client_id: str):
        import paho.mqtt.client as mqtt

        self._connected = threading.Event()
        self._subscribed: dict[int, list[int]] = {}
        self._subscribed_event = threading.Event()
        self._callback = None
        self.trace = []
        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
            reconnect_on_failure=False,
        )
        self._client.tls_set(ca_certs=str(ca_file), cert_reqs=ssl.CERT_REQUIRED)
        self._client.username_pw_set(username, password)
        self._client.on_connect = lambda *_args: self._connected.set()
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message
        self._port = port

    def _on_subscribe(self, _client, _userdata, mid, reason_codes, _properties):
        self._subscribed[mid] = [reason.value for reason in reason_codes]
        self._subscribed_event.set()

    def _on_message(self, _client, _userdata, message):
        self.trace.append(("message", message.topic))
        if self._callback is not None:
            self._callback(message.topic.encode("ascii"), bytes(message.payload))

    def set_callback(self, callback):
        self.trace.append("set_callback")
        self._callback = callback

    def connect(self):
        self.trace.append("connect")
        self._connected.clear()
        self._client.connect("localhost", self._port, keepalive=30)
        self._client.loop_start()
        if not self._connected.wait(8):
            raise OSError("device MQTT connection timeout")

    def subscribe(self, topic, qos):
        self.trace.append(("subscribe", topic, qos))
        self._subscribed_event.clear()
        _result, mid = self._client.subscribe(
            topic.decode("ascii") if isinstance(topic, bytes) else topic, qos=qos
        )
        if not self._subscribed_event.wait(8) or self._subscribed.get(mid) != [1]:
            raise OSError("device MQTT subscription denied")

    def publish(self, topic, raw, *, retain, qos):
        self.trace.append(("publish", topic, qos))
        info = self._client.publish(
            topic.decode("ascii") if isinstance(topic, bytes) else topic,
            raw,
            qos=qos,
            retain=retain,
        )
        # ``Application._handle_desired`` runs in Paho's network callback.
        # Waiting for PUBACK from that callback would block the same loop that
        # must receive PUBACK, turning a successfully queued message into a
        # false CONFIG_REJECTED.  End-to-end delivery is asserted below via
        # the real control ACK, STORED receipt, and database rows.
        if info.rc != 0:
            raise OSError("device MQTT publish unconfirmed")

    def check_msg(self):
        # Paho's loop thread dispatches callbacks; this is the firmware's
        # cooperative polling hook and intentionally does not bypass MQTT.
        return None

    def disconnect(self):
        self._client.disconnect()
        self._client.loop_stop()


def _config(node: str) -> GatewayConfiguration:
    return GatewayConfiguration.model_validate(
        {
            "node_id": node,
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": "soil-probe-1",
                    "point_id": "soil-point-1",
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "interval_seconds": 30,
                    "template": {
                        "template_id": "soil-dual",
                        "version": 1,
                        "source_ref": "isolated-e2e",
                        "blocks": [{"block_id": "soil", "function": 3, "start": 0, "count": 2}],
                        "outputs": [
                            {
                                "channel_key": "temperature",
                                "metric_code": 41301,
                                "unit": "℃",
                                "block_id": "soil",
                                "register_offset": 0,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            }
                        ],
                    },
                    "channels": [{"channel_id": "soil-temperature-1", "channel_key": "temperature"}],
                },
                {
                    "asset_id": "soil-probe-2",
                    "point_id": "soil-point-2",
                    "bus_id": "rs485-1",
                    "modbus_address": 2,
                    "interval_seconds": 30,
                    "template": {
                        "template_id": "soil-dual",
                        "version": 1,
                        "source_ref": "isolated-e2e",
                        "blocks": [{"block_id": "soil", "function": 3, "start": 0, "count": 2}],
                        "outputs": [
                            {
                                "channel_key": "temperature",
                                "metric_code": 41301,
                                "unit": "℃",
                                "block_id": "soil",
                                "register_offset": 0,
                                "data_type": "u16",
                                "byte_order": "AB",
                                "scale": 0.1,
                            }
                        ],
                    },
                    "channels": [{"channel_id": "soil-temperature-2", "channel_key": "temperature"}],
                },
            ],
        }
    )


def test_sensor_system_e2e_real_tls_mqtt_tdengine_and_public_reads(db, tmp_path):
    td_endpoint = os.environ["HUAI_CHANNEL_TD_TEST_URL"]
    td_password = os.environ["HUAI_CHANNEL_TD_TEST_PASSWORD"]
    parsed_td = urlsplit(td_endpoint)
    assert parsed_td.scheme == "http" and parsed_td.hostname in {"127.0.0.1", "localhost"}
    database = "sensor_e2e_" + uuid4().hex[:16]
    _td_request(td_endpoint, td_password, f"CREATE DATABASE {database} PRECISION 'ms' BUFFER 16")
    ddl = (ROOT / "sql/tdengine/002_channel_telemetry.sql").read_text(encoding="utf-8")
    _td_request(td_endpoint, td_password, ddl.replace("telemetry_channels", f"{database}.telemetry_channels"))

    mqtt_admin, station, gateway = actor_repo(db)
    with psycopg.connect(db[0]) as connection:
        for path in sorted((ROOT / "sql/postgresql/sensor_config").glob("*.sql")):
            connection.execute(_migration_sql(path))
        connection.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        connection.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,"
            "source_policy,credential_version,expires_at) SELECT gateway_id,node_id,node_id,node_id,"
            "'ACTIVE','SYNCED','TEST_ONLY',1,now()+interval '1 day' FROM iot.gateways WHERE gateway_id=%s "
            "ON CONFLICT DO NOTHING",
            (gateway,),
        )
        node = connection.execute(
            "SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)
        ).fetchone()[0]
        station_code = connection.execute(
            "SELECT station_code FROM iot.stations WHERE station_id=%s", (station,)
        ).fetchone()[0]
    config_repo = SensorConfigurationRepository(mqtt_admin.repository, CapabilityProfile())
    config_repo.save(gateway, _config(node), 0, "sensor-e2e-config")

    broker_spec = importlib.util.spec_from_file_location(
        "sensor_e2e_broker_fixture", ROOT / "scripts/test_mqtt_broker.py"
    )
    if broker_spec is None or broker_spec.loader is None:
        raise RuntimeError("TLS Mosquitto fixture unavailable")
    broker_fixture = importlib.util.module_from_spec(broker_spec)
    broker_spec.loader.exec_module(broker_fixture)

    def hook(port, ca_file, *, adapter_username, adapter_password, control, **_kwargs):
        control(
            {
                "command": "createRole",
                "rolename": "sensor-e2e-device-role",
                "acls": device_acls(node, control_enabled=True),
            }
        )
        device_password = secrets.token_urlsafe(32)
        control(
            {
                "command": "createClient",
                "username": node,
                "clientid": node,
                "password": device_password,
                "roles": [{"rolename": "sensor-e2e-device-role"}],
            }
        )
        for suffix in ("hello", "ack"):
            for acltype in ("subscribePattern", "publishClientReceive"):
                control(
                    {
                        "command": "addRoleACL",
                        "rolename": "adapter",
                        "acltype": "subscribeLiteral" if acltype == "subscribePattern" else acltype,
                        "topic": control_topic(node, suffix),
                        "allow": True,
                    }
                )
        control(
            {
                "command": "addRoleACL",
                "rolename": "adapter",
                "acltype": "publishClientSend",
                "topic": control_topic(node, "desired"),
                "allow": True,
            }
        )
        # The fixture's baseline adapter role publishes receipts only for its
        # node-a smoke test.  Grant this isolated ingest worker one exact
        # receipt topic for the generated gateway; telemetry subscribe remains
        # the fixture's bounded ``devices/+/telemetry`` pattern.
        control(
            {
                "command": "addRoleACL",
                "rolename": "adapter",
                "acltype": "publishClientSend",
                "topic": f"huahai/v1/devices/{node}/receipts",
                "allow": True,
            }
        )
        ingest_username = "sensor-e2e-ingest"
        ingest_password = secrets.token_urlsafe(32)
        control(
            {
                "command": "createClient",
                "username": ingest_username,
                "clientid": ingest_username,
                "password": ingest_password,
                "roles": [{"rolename": "adapter"}],
            }
        )

        adapter_password_file = tmp_path / "sensor-e2e-adapter.password"
        adapter_password_file.write_text(adapter_password, encoding="utf-8")
        adapter_password_file.chmod(0o600)
        control_client = create_client(
            host="localhost",
            port=port,
            client_id="adapter",
            username=adapter_username,
            password_file=str(adapter_password_file),
            ca_file=ca_file,
        )

        def publish_control(topic, payload, *, qos, retain):
            # This callback can run on the control client's network thread;
            # return queue acceptance and let that same loop receive PUBACK.
            return not control_client.publish(topic, payload, qos=qos, retain=retain).rc

        dispatch = ConfigDispatchRepository(
            lambda: _set_role_connection(db[0], "huahai_config_dispatch")
        )
        control_service = ConfigDispatchService(
            dispatch,
            key_vault=SimpleNamespace(get_control_key=lambda _node: KEY),
            publisher=SimpleNamespace(publish=publish_control),
            download_grant_issuer=EphemeralGrantIssuer(),
        )
        control_connected = threading.Event()
        control_subscribed = threading.Event()
        control_seen = []
        control_dispatch_calls = []
        control_results = []
        control_failures = []

        def on_control_connect(client, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                control_failures.append("CONNECTION_FAILED")
                return
            code, _ = client.subscribe(
                [(control_topic(node, "hello"), 1), (control_topic(node, "ack"), 1)]
            )
            if code != 0:
                control_failures.append("SUBSCRIBE_FAILED")
            control_connected.set()

        def on_control_subscribe(_client, _userdata, _mid, reason_codes, _properties):
            if not reason_codes or any(reason.value != 1 for reason in reason_codes):
                control_failures.append("SUBSCRIBE_DENIED")
            control_subscribed.set()

        def on_control_message(client, _userdata, message):
            topic = message.topic.decode("ascii") if isinstance(message.topic, bytes) else message.topic
            control_seen.append((topic, bytes(message.payload)))
            try:
                body = json.loads(bytes(message.payload).decode("utf-8"))
                if topic == control_topic(node, "hello"):
                    control_dispatch_calls.append(("hello", topic))
                    control_results.append(control_service.handle_hello(topic, body))
                elif topic == control_topic(node, "ack"):
                    control_dispatch_calls.append(("ack", topic))
                    control_service.handle_ack(topic, body)
            except Exception as error:  # pragma: no cover - diagnostic only
                control_failures.append(
                    (type(error).__name__, getattr(error, "reason_code", None))
                )
            finally:
                # ``create_client`` deliberately enables manual acknowledgements
                # for service clients.  This test callback is the real control
                # service subscriber, so acknowledge every QoS 1 delivery after
                # dispatching it; otherwise Mosquitto redelivers hello/ack and
                # the simulated device can process the same desired twice.
                if getattr(message, "qos", 0) == 1:
                    try:
                        client.ack(message.mid, message.qos)
                    except Exception as error:  # pragma: no cover - diagnostic only
                        control_failures.append(
                            ("ACK_FAILED", type(error).__name__, str(error))
                        )

        control_client.on_connect = on_control_connect
        control_client.on_subscribe = on_control_subscribe
        control_client.on_message = on_control_message
        control_client.connect("localhost", port, keepalive=30)
        control_client.loop_start()
        assert control_connected.wait(10), control_failures
        assert control_subscribed.wait(10), control_failures

        ingest_client = create_client(
            host="localhost",
            port=port,
            client_id=ingest_username,
            username=ingest_username,
            password_file=str(
                _write_secret_file(tmp_path / "sensor-e2e-ingest.password", ingest_password)
            ),
            ca_file=ca_file,
        )
        def mqtt_connection():
            return _set_role_connection(db[0], "huahai_mqtt")

        channel_store = ChannelMQTTStore(
            mqtt_connection,
            authorize_offer=dispatch.authorize_offer,
            allow_device=False,
            allow_test=True,
        )
        legacy_store = PostgresMQTTStore(
            mqtt_connection, allow_device=False, allow_test=True
        )
        versioned_store = VersionedMQTTStore(legacy_store, channel_store)
        ingest_runner = MQTTIngestRunner(ingest_client, versioned_store)
        ingest_failures = []

        def run_ingest():
            try:
                ingest_runner.run("localhost", port)
            except Exception as error:  # pragma: no cover - diagnostic only
                ingest_failures.append(type(error).__name__)

        ingest_thread = threading.Thread(target=run_ingest, daemon=True)
        ingest_thread.start()
        assert ingest_runner.ready.wait(10), ingest_failures

        td_writer = ChannelTDWriter(
            td_endpoint,
            auth=("root", td_password),
            database=database,
        )
        worker_store = ChannelMQTTStore(
            lambda: _set_role_connection(db[0], "huahai_worker"),
            authorize_offer=lambda *_: True,
            allow_test=True,
        )
        worker_stop = threading.Event()
        worker_failures = []

        def run_channel_worker():
            while not worker_stop.is_set():
                try:
                    if not process_channel_once(worker_store, td_writer):
                        worker_stop.wait(0.05)
                except Exception as error:  # pragma: no cover - diagnostic only
                    worker_failures.append(type(error).__name__)
                    worker_stop.wait(0.1)

        worker_thread = threading.Thread(target=run_channel_worker, daemon=True)
        worker_thread.start()

        download_app = create_download_app(dispatch)
        download_client = TestClient(download_app)
        download_calls = []

        class DownloadTransport:
            def fetch(self, path, grant=None):
                if not download_calls:
                    denied = download_client.get(path)
                    assert denied.status_code == 401
                headers = {} if grant is None else {"Authorization": f"Bearer {grant}"}
                response = download_client.get(path, headers=headers)
                download_calls.append((path, response.status_code))
                if response.status_code != 200:
                    raise OSError("isolated signed download failed")
                return response.content

        application = _load_v2_module("application", "application.py")
        scheduler_module = _load_v2_module("scheduler", "scheduler.py")
        outbox_module = _load_v2_module("outbox", "mqtt_outbox.py")
        config_store_module = _load_v2_module("config_store", "config_store.py")
        application._refresh_control_runtime()
        clock = _Clock()
        uart = _UART(__import__("huahai_iot.mqtt_v2", fromlist=("crc16",)).crc16)
        scheduler = scheduler_module.SerialScheduler(uart, clock, [])
        outbox = outbox_module.Outbox(str(tmp_path / "telemetry-v2.json"), node, stream_id="a" * 32)
        config_store = config_store_module.ConfigStore(str(tmp_path / "config-state"))

        def apply_snapshot(snapshot):
            scheduler.replace_devices(
                snapshot["devices"],
                config_revision=snapshot["revision"],
                config_epoch=application_instance.control_epoch if application_instance else 1,
            )
            return True

        application_instance = None
        device_adapter = _PahoDeviceAdapter(
            port=port,
            ca_file=ca_file,
            username=node,
            password=device_password,
            client_id=node,
        )
        application_instance = application.Application(
            node,
            clock,
            _Runtime(device_adapter),
            scheduler,
            outbox,
            config_store,
            KEY,
            apply_snapshot,
            download_transport=DownloadTransport(),
            capabilities={"max_devices": 16, "max_channels": 64},
            control_epoch=1,
            boot_nonce="sensor-e2e-nonce",
            boot_id="sensor-e2e-boot",
            nonce_factory=lambda: "sensor-e2e-nonce",
            boot_id_factory=lambda: "sensor-e2e-boot",
        )

        try:
            deadline = time.monotonic() + 35
            last_state = None
            last_stored = None
            while time.monotonic() < deadline:
                application_instance.step(clock.tick)
                clock.tick += 50
                if not outbox.items:
                    with psycopg.connect(db[0]) as connection:
                        state = connection.execute(
                            "SELECT sync_status, reported_revision FROM iot.sensor_configuration_state "
                            "WHERE gateway_id=%s",
                            (gateway,),
                        ).fetchone()
                        stored = connection.execute(
                            "SELECT count(*) FROM iot.channel_ingest WHERE gateway_id=%s AND state='STORED'",
                            (gateway,),
                        ).fetchone()[0]
                        last_state, last_stored = state, stored
                    if state == ("APPLIED", 1) and stored == 2:
                        break
                time.sleep(0.02)
            else:
                with psycopg.connect(db[0]) as diagnostic_connection:
                    diagnostic_rows = diagnostic_connection.execute(
                        "SELECT message_id,state,attempts FROM iot.channel_ingest "
                        "WHERE gateway_id=%s ORDER BY message_id",
                        (gateway,),
                    ).fetchall()
                    diagnostic_receipts = diagnostic_connection.execute(
                        "SELECT payload,sent_at FROM iot.channel_receipts "
                        "WHERE event_id IN (SELECT event_id FROM iot.channel_ingest WHERE gateway_id=%s)",
                        (gateway,),
                    ).fetchall()
                compact_trace = [
                    item if not (isinstance(item, tuple) and item and item[0] == "message")
                    else ("message", item[1])
                    for item in device_adapter.trace
                    if not (
                        isinstance(item, tuple)
                        and item
                        and item[0] == "publish"
                        and isinstance(item[1], bytes)
                        and item[1].endswith(b"/telemetry")
                    )
                ]
                telemetry_publishes = sum(
                    1
                    for item in device_adapter.trace
                    if isinstance(item, tuple)
                    and item
                    and item[0] == "publish"
                    and isinstance(item[1], bytes)
                    and item[1].endswith(b"/telemetry")
                )
                raise AssertionError(
                    f"e2e did not converge: app={application_instance.last_error!r}, "
                        f"queue={len(outbox.items)}, control={control_failures}, ingest={ingest_failures}, "
                        f"worker={worker_failures}, state={last_state}, stored={last_stored}, "
                        f"channel_rows={diagnostic_rows}, receipts={diagnostic_receipts}, "
                        f"clock={application_instance.clock_trusted}, "
                        f"adapter={compact_trace}, telemetry_publishes={telemetry_publishes}, "
                        f"control_seen={[(topic, len(payload)) for topic, payload in control_seen]}, "
                        f"dispatch_calls={control_dispatch_calls}, "
                        f"control_results={[item.reason_code for item in control_results]}"
                    )
            assert application_instance.last_error is None
            assert outbox.items == [], "STORED receipt must clear the V2 outbox"
            assert download_calls and all(status == 200 for _path, status in download_calls)
            applied_acks = [
                json.loads(payload)
                for topic, payload in control_seen
                if topic == control_topic(node, "ack")
                and json.loads(payload).get("status") == "APPLIED"
            ]
            assert applied_acks and applied_acks[0]["revision"] == 1

            def runtime_connection():
                return _set_role_connection(db[0], "huahai_runtime")

            public = ChannelReadRepository(runtime_connection).read(station_code)
            public_latest = {item["channel_id"]: item for item in public["latest"]}
            assert set(public_latest) == {"soil-temperature-1", "soil-temperature-2"}
            assert {item["metric_code"] for item in public_latest.values()} == {41301}
            assert {item["source_type"] for item in public_latest.values()} == {"TEST_GENERATOR"}
            assert sorted(item["value"] for item in public_latest.values()) == pytest.approx(
                [27.5, 28.2]
            )
            assert len({item["observed_at_ms"] for item in public_latest.values()}) == 1
            assert public["active_v2_nodes"] == [node]
            assert {item["channel_id"] for item in public["trends"]} == set(public_latest)
            assert all(item["observed_at_ms"] >= MIN_OBSERVED_MS for item in public["trends"])

            station_record = mqtt_admin.repository.get_station(station)
            admin = mqtt_admin.repository._protected_rpc(
                "gateway.read",
                "SELECT admin_rpc.channel_telemetry(%s::uuid)",
                (gateway,),
                organization_id=station_record.organization_id,
                station_id=station,
            )
            assert {item["channel_id"] for item in admin} == set(public_latest)
            assert {item["metric_code"] for item in admin} == {41301}
            with psycopg.connect(db[0]) as connection:
                rows = _td_request(
                    td_endpoint,
                    td_password,
                    f"SELECT observed_at_ms,`value`,channel_id FROM {database}.telemetry_channels",
                )
                assert rows.get("rows") == 2
                assert {item[0] for item in connection.execute(
                    "SELECT state FROM iot.channel_ingest WHERE gateway_id=%s", (gateway,)
                ).fetchall()} == {"STORED"}

            # Freeze a pair of revision-1 observations in the durable queue,
            # then edit the desired target to revision 2 before the worker
            # writes them.  The late queue must still resolve against its
            # archived revision-1 template and binding, never the new target.
            worker_stop.set()
            worker_thread.join(10)
            assert not worker_thread.is_alive()
            clock.tick += 30_000
            old_events = scheduler.step(clock.tick)
            assert {event["channel_id"] for event in old_events} == {
                "soil-temperature-1",
                "soil-temperature-2",
            }
            assert len({event["config_revision"] for event in old_events}) == 1
            assert {event["config_revision"] for event in old_events} == {1}
            application_instance._enqueue_scheduler_events(clock.tick, old_events)
            old_message_ids = {item["message_id"] for item in outbox.items}
            assert len(old_message_ids) == 2
            outbox.publish_pending(device_adapter, limit=8, clock=clock, time_budget_ms=1000)

            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with psycopg.connect(db[0]) as connection:
                    queued = connection.execute(
                        "SELECT count(*) FROM iot.channel_ingest WHERE gateway_id=%s "
                        "AND message_id = ANY(%s) AND state='QUEUED'",
                        (gateway, list(old_message_ids)),
                    ).fetchone()[0]
                if queued == 2:
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("revision-1 observations were not durably queued")

            edited_payload = _config(node).model_dump(mode="json")
            edited_payload["devices"][0]["interval_seconds"] = 60
            edited = GatewayConfiguration.model_validate(edited_payload)
            saved = config_repo.save(gateway, edited, 1, "sensor-e2e-config-v2")
            assert saved["revision"] == 2
            changed = config_repo.get(gateway)
            assert changed["desired_revision"] == 2
            assert changed["sync_status"] == "WAITING_DEVICE"

            assert process_channel_once(worker_store, td_writer)
            assert process_channel_once(worker_store, td_writer)
            deadline = time.monotonic() + 10
            while outbox.items and time.monotonic() < deadline:
                time.sleep(0.02)
            assert outbox.items == []
            with psycopg.connect(db[0]) as connection:
                frozen_rows = connection.execute(
                    "SELECT state,frozen->>'config_revision',frozen->>'binding_revision' "
                    "FROM iot.channel_ingest WHERE gateway_id=%s AND message_id = ANY(%s)",
                    (gateway, list(old_message_ids)),
                ).fetchall()
            assert frozen_rows == [("STORED", "1", "1"), ("STORED", "1", "1")]
        finally:
            worker_stop.set()
            ingest_runner.stopping.set()
            worker_thread.join(10)
            ingest_thread.join(10)
            control_client.disconnect()
            control_client.loop_stop()
            application_instance.runtime.client.disconnect()
            download_client.close()
            assert not worker_thread.is_alive()
            assert not ingest_thread.is_alive()

    try:
        broker_fixture.main(integration_hook=hook)
    finally:
        _td_request(td_endpoint, td_password, f"DROP DATABASE {database}")


def _set_role_connection(dsn: str, role: str):
    connection = psycopg.connect(dsn)
    connection.execute(f"SET ROLE {role}")
    return connection


def _write_secret_file(path: Path, value: str) -> Path:
    path.write_text(value, encoding="utf-8")
    path.chmod(0o600)
    return path
