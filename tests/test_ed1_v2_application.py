import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
spec = importlib.util.spec_from_file_location("application", ROOT / "firmware/ed1_v2/application.py")
application = importlib.util.module_from_spec(spec)
spec.loader.exec_module(application)

config_store_spec = importlib.util.spec_from_file_location(
    "_ed1_v2_test_config_store", ROOT / "firmware/ed1_v2/config_store.py"
)
config_store_module = importlib.util.module_from_spec(config_store_spec)
config_store_spec.loader.exec_module(config_store_module)
ConfigStore = config_store_module.ConfigStore

# Do not import the V2 queue through the shared top-level ``mqtt_outbox``
# name: the V1 integration test intentionally loads a different module under
# that name, and pytest may collect it first.  The application runtime itself
# also checks the V2-only OutboxError marker before importing its dependency.
outbox_spec = importlib.util.spec_from_file_location(
    "_ed1_v2_test_mqtt_outbox", ROOT / "firmware/ed1_v2/mqtt_outbox.py"
)
outbox_module = importlib.util.module_from_spec(outbox_spec)
outbox_spec.loader.exec_module(outbox_module)
Outbox = outbox_module.Outbox

from huahai_iot.config_dispatch import build_config_manifest  # noqa: E402
from huahai_iot.sensor_address_maintenance import (  # noqa: E402
    AddressChangeRequest,
)
from huahai_iot.sensor_address_maintenance import (  # noqa: E402
    signed_message as signed_address_message,
)
from huahai_iot.sensor_configuration import (  # noqa: E402
    CapabilityProfile,
    GatewayConfiguration,
    compile_configuration,
)
from huahai_iot.sensor_diagnostic import ReadRequest, signed_message  # noqa: E402

KEY = b"0123456789abcdef0123456789abcdef"
NODE = "node-01"
NONCE = "boot-nonce"
BOOT_ID = "boot-id"
GOOD_FRAME = "010304011a0000da08"


class Clock:
    def __init__(self, wall_seconds=1800000000):
        self.tick = 0
        self.wall_seconds = wall_seconds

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


class Runtime:
    tls_verified = True

    def __init__(self, client=None, prepared=True):
        self.client = client
        self.prepared = prepared
        self.prepare_calls = 0

    def prepare(self):
        self.prepare_calls += 1
        return self.prepared

    def mqtt_factory(self):
        if self.client is None:
            raise OSError("offline")
        return self.client


class Client:
    def __init__(self, messages=None, fail_connect=False):
        self.messages = list(messages or [])
        self.fail_connect = fail_connect
        self.callback = None
        self.published = []
        self.subscriptions = []
        self.connected = False

    def set_callback(self, callback):
        self.callback = callback

    def connect(self):
        if self.fail_connect:
            raise OSError("offline")
        self.connected = True

    def subscribe(self, topic, qos):
        self.subscriptions.append((topic, qos))

    def check_msg(self):
        if self.messages and self.callback is not None:
            topic, raw = self.messages.pop(0)
            self.callback(topic, raw)

    def publish(self, topic, raw, *, retain, qos):
        self.published.append((topic, json.loads(raw), retain, qos))

    def disconnect(self):
        self.connected = False


class Scheduler:
    def __init__(self, events=None):
        self.events = list(events or [])
        self.calls = []

    def step(self, now_ms):
        self.calls.append(now_ms)
        return list(self.events)


def private_config(tmp_path, *, upload=True):
    config = types.SimpleNamespace(
        NODE_ID=NODE,
        APP_ROOT=str(tmp_path),
        CONTROL_KEY_HEX=KEY.hex(),
        UPLOAD_ENABLED=upload,
        CONTROL_EPOCH=1,
        HARDWARE="ED1-V1",
        VENDOR_FIRMWARE="1.5.0",
        CONFIG_SCHEMA="HH-CONFIG-v1",
        LAUNCHER_VERSION="1.0.0",
        APP_VERSION="2.0.0",
        UART_BUS_ID="rs485-1",
        UART_BAUDRATE=9600,
        UART_DATA_BITS=8,
        UART_PARITY="N",
        UART_STOP_BITS=1,
        CONFIG_STATE_DIR=str(tmp_path / "state" / "config"),
        TELEMETRY_QUEUE_PATH=str(tmp_path / "state" / "telemetry-v2.json"),
    )
    config.validate = lambda: True
    return config


def telemetry_event(config_epoch=1, config_revision=1):
    return {
        "asset_id": "asset-1",
        "point_id": "plot-1",
        "channel_id": "channel-1",
        "channel_key": "temperature",
        "binding_revision": 1,
        "config_epoch": config_epoch,
        "config_revision": config_revision,
        "metric_code": 41301,
        "unit": "℃",
        "value": 28.2,
        "raw_frame_hex": GOOD_FRAME,
    }


def valid_snapshot_payload(node=NODE):
    configuration = GatewayConfiguration.model_validate(
        {
            "node_id": node,
            "buses": [{"bus_id": "rs485-1"}],
            "devices": [
                {
                    "asset_id": "asset-1",
                    "point_id": "plot-1",
                    "bus_id": "rs485-1",
                    "modbus_address": 1,
                    "template": {
                        "template_id": "soil-template",
                        "version": 1,
                        "source_ref": "fixture",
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
                    "channels": [{"channel_id": "channel-1", "channel_key": "temperature"}],
                }
            ],
        }
    )
    return compile_configuration(configuration, 1, CapabilityProfile()).payload


def make_app(
    tmp_path, *, client=None, prepared=True, events=None, download=None, commit=None, report_channels=None
):
    clock = Clock()
    runtime = Runtime(client, prepared=prepared)
    scheduler = Scheduler(events or [])
    outbox = Outbox(str(tmp_path / "telemetry-v2.json"), NODE, stream_id="a" * 32)
    store = ConfigStore(str(tmp_path / "state"))
    applied = []

    def apply(snapshot):
        applied.append(snapshot)
        return True

    if commit is not None:
        store.commit = commit
    app = application.Application(
        NODE,
        clock,
        runtime,
        scheduler,
        outbox,
        store,
        KEY,
        apply,
        download_transport=download,
        capabilities={"max_devices": 16, "max_channels": 64},
        control_epoch=1,
        boot_nonce=NONCE,
        boot_id=BOOT_ID,
        nonce_factory=lambda: NONCE,
        boot_id_factory=lambda: BOOT_ID,
        app_version="2.1.0",
        report_channels=report_channels,
    )
    return app, clock, runtime, scheduler, outbox, store, applied


def test_commissioning_hello_health_tracks_durable_slot_and_ack_cache_is_bounded(tmp_path):
    client = Client()
    app, *_ = make_app(tmp_path, client=client)
    state = {"status": "TRIAL_BOOT"}
    app.app_slots = types.SimpleNamespace(state=lambda: state)
    app.client = client
    app._publish_hello(0)
    assert client.published[-1][1]["capabilities"]["local_health"] == "UNKNOWN"
    state["status"] = "HEALTHY"
    app._publish_hello(30000)
    assert client.published[-1][1]["capabilities"]["local_health"] == "HEALTHY"
    sequences = [app._ack_sequence(("CONFIG", index)) for index in range(1000)]
    assert sequences == list(range(1, 1001))
    assert len(app._ack_cache) <= 128


def test_power_cut_recovery_prefers_newer_shared_release_over_old_per_kind_record(tmp_path):
    app, *_ = make_app(tmp_path)
    app.app_slots = types.SimpleNamespace(
        state=lambda: {
            "status": "ROLLED_BACK",
            "active_slot": "A",
            "active_package_sha256": "a" * 64,
        }
    )
    app.release_store = ConfigStore(str(tmp_path / "per-kind"))
    app.command_store = ConfigStore(str(tmp_path / "shared"))
    for store, seq, version, digest in (
        (app.release_store, 2, "old-failed", "b" * 64),
        (app.command_store, 5, "new-failed", "c" * 64),
    ):
        payload = application._json_bytes(application._sequence_body(1, seq, "APP_RELEASE", digest, version))
        store.commit(payload, 1, seq)
    recovered = app._load_trial_release()
    assert recovered.version == "new-failed" and recovered.seq == 5


def test_application_queues_scheduler_events_only_after_verified_clock_and_keeps_raw_evidence(tmp_path):
    app, clock, _, scheduler, outbox, _, _ = make_app(tmp_path, prepared=True, events=[telemetry_event()])
    # No client is present, but acquisition and durable local queueing still run.
    markers = app.step(0)
    assert "OBSERVATION_QUEUED" in markers
    assert scheduler.calls == [0]
    assert len(outbox.items) == 1
    payload = outbox.items[0]["payload"]
    assert payload["observed_at_ms"] == 1800000000000
    assert payload["raw_frame_hex"] == GOOD_FRAME
    assert clock.tick == 0


def test_application_never_uploads_unverified_clock_data(tmp_path):
    app, _, _, _, outbox, _, _ = make_app(tmp_path, prepared=False, events=[telemetry_event()])
    markers = app.step(0)
    assert "LOCAL_ONLY_CLOCK_UNVERIFIED" in markers
    assert outbox.items == []


def test_application_publishes_bounded_report_status_without_measurement_fallback(tmp_path):
    client = Client()
    app, _, _, _, _, _, _ = make_app(
        tmp_path,
        client=client,
        report_channels=lambda: [
            {"channel_id": "soil-temperature", "status": "OK", "last_read_at_ms": 1800000000000},
            {"channel_id": "soil-moisture", "status": "TIMEOUT", "error_code": "SENSOR_RESPONSE_TIMEOUT"},
            {"channel_id": "soil-ec", "status": "READ_ERROR", "error_code": "CRC_INVALID"},
        ],
    )
    app.step(0)  # prepare/connect/hello
    app.step(0)  # bounded status report
    reports = [item for item in client.published if item[0].endswith(b"/reported")]
    assert len(reports) == 1
    payload = reports[0][1]
    assert payload["schema"] == "HH-DEVICE-REPORT-v1"
    assert payload["node"] == NODE
    assert payload["nonce"] == NONCE and payload["boot_id"] == BOOT_ID
    assert payload["report_seq"] == 1
    assert payload["config_revision"] == 0
    assert payload["queue_pending"] == 0 and payload["clock_valid"] is True
    assert payload["channels"][1] == {
        "channel_id": "soil-moisture",
        "status": "TIMEOUT",
        "error_code": "SENSOR_RESPONSE_TIMEOUT",
    }
    assert all("value" not in channel for channel in payload["channels"])
    assert reports[0][2:] == (False, 1)


def test_application_rolls_64_report_channels_in_frames_of_at_most_16(tmp_path):
    client = Client()
    channels = [{"channel_id": "ch-" + str(index), "status": "DISABLED"} for index in range(64)]
    app, clock, _, _, _, _, _ = make_app(tmp_path, client=client, report_channels=lambda: channels)
    app.step(0)
    for tick in (0, 30000, 60000, 90000):
        clock.tick = tick
        app.step(tick)
    reports = [item[1] for item in client.published if item[0].endswith(b"/reported")]
    assert [len(item["channels"]) for item in reports] == [16, 16, 16, 16]
    assert [item["report_seq"] for item in reports] == [1, 2, 3, 4]
    assert [channel["channel_id"] for item in reports for channel in item["channels"]] == [
        "ch-" + str(index) for index in range(64)
    ]


def test_application_skips_report_when_status_provider_fails_instead_of_faking_values(tmp_path):
    client = Client()

    def broken_provider():
        raise RuntimeError("probe raw secret must not escape")

    app, _, _, _, _, _, _ = make_app(tmp_path, client=client, report_channels=broken_provider)
    app.step(0)
    app.step(0)
    assert not [item for item in client.published if item[0].endswith(b"/reported")]
    assert app.last_error == "REPORT_CHANNELS_UNAVAILABLE"


def test_application_can_report_no_configured_channels_without_zero_values(tmp_path):
    client = Client()
    app, _, _, _, _, _, _ = make_app(tmp_path, client=client, report_channels=lambda: [])
    app.step(0)
    app.step(0)
    reports = [item[1] for item in client.published if item[0].endswith(b"/reported")]
    assert len(reports) == 1
    assert reports[0]["channels"] == []
    assert "value" not in reports[0]


def test_matching_node_rate_limit_receipt_pauses_only_uploads_and_preserves_queue(tmp_path):
    client = Client()
    app, clock, _, scheduler, outbox, _, _ = make_app(tmp_path, client=client, report_channels=lambda: None)
    outbox.enqueue_event(telemetry_event(), observed_at_ms=1800000000000)
    app.step(0)
    retry = json.dumps(
        {
            "status": "RETRY",
            "scope": "NODE",
            "node_id": NODE,
            "reason_code": "RATE_LIMIT",
            "retry_after_seconds": 10,
            "retry_until": 1800000010,
        },
        separators=(",", ":"),
    ).encode()
    client.messages.append((b"huahai/v1/devices/node-01/receipts", retry))
    app.step(0)
    assert app.upload_pause_until_ms == 10000
    assert len(outbox.items) == 1
    assert not [item for item in client.published if item[0].endswith(b"/telemetry")]
    assert scheduler.calls == [0, 0]

    clock.tick = 10000
    app.step(10000)
    assert [item for item in client.published if item[0].endswith(b"/telemetry")]
    assert len(outbox.items) == 1  # PUBACK/transport publication never removes it.


def test_rate_limit_receipt_must_be_exactly_own_node_and_shape(tmp_path):
    client = Client()
    app, _, _, _, outbox, _, _ = make_app(tmp_path, client=client, report_channels=lambda: None)
    app.step(0)
    base = {
        "status": "RETRY",
        "scope": "NODE",
        "node_id": NODE,
        "reason_code": "RATE_LIMIT",
        "retry_after_seconds": 1,
        "retry_until": 1800000001,
    }
    for override in ({"node_id": "other-node"}, {"scope": "GATEWAY"}, {"extra": 1}):
        body = dict(base)
        body.update(override)
        client.messages.append((b"huahai/v1/devices/node-01/receipts", json.dumps(body).encode()))
        app.step(0)
    assert app.upload_pause_until_ms == 0
    assert outbox.items == []


def test_default_report_provider_uses_scheduler_health_state_and_sanitizes_errors(tmp_path):
    app, _, _, _, _, _, _ = make_app(tmp_path)

    class StateScheduler:
        devices = [
            {
                "asset_id": "asset-1",
                "enabled": True,
                "channels": [
                    {"channel_id": "channel-ok", "enabled": True},
                    {"channel_id": "channel-bad", "enabled": True},
                    {"channel_id": "channel-off", "enabled": False},
                ],
            }
        ]

        def state(self):
            return {
                "asset-1": {
                    "healthy": False,
                    "last_error": "SENSOR_RESPONSE_TIMEOUT",
                }
            }

    app.scheduler = StateScheduler()
    channels = app._channel_snapshot()
    assert channels == [
        {"channel_id": "channel-ok", "status": "TIMEOUT", "error_code": "SENSOR_RESPONSE_TIMEOUT"},
        {"channel_id": "channel-bad", "status": "TIMEOUT", "error_code": "SENSOR_RESPONSE_TIMEOUT"},
        {"channel_id": "channel-off", "status": "DISABLED"},
    ]


def test_v2_run_evicts_cached_v1_mqtt_outbox_module(tmp_path):
    v1_spec = importlib.util.spec_from_file_location(
        "_cached_ed1_v1_mqtt_outbox", ROOT / "firmware/ed1_v1/mqtt_outbox.py"
    )
    v1_module = importlib.util.module_from_spec(v1_spec)
    v1_spec.loader.exec_module(v1_module)
    previous = sys.modules.get("mqtt_outbox")
    sys.modules["mqtt_outbox"] = v1_module

    config = types.SimpleNamespace(
        NODE_ID=NODE,
        APP_ROOT=str(tmp_path),
        CONTROL_KEY_HEX=KEY.hex(),
        UPLOAD_ENABLED=True,
        CONTROL_EPOCH=1,
        CONFIG_STATE_DIR=str(tmp_path / "state" / "config"),
        TELEMETRY_QUEUE_PATH=str(tmp_path / "state" / "telemetry-v2.json"),
    )
    config.validate = lambda: True

    class UART:
        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    try:
        result = application.run(
            runtime=Runtime(client=None, prepared=True),
            config=config,
            root=str(tmp_path),
            clock=Clock(),
            uart=UART(),
            iterations=1,
        )
    finally:
        if previous is None:
            sys.modules.pop("mqtt_outbox", None)
        else:
            sys.modules["mqtt_outbox"] = previous
    assert hasattr(result["outbox"], "enqueue_event")
    assert result["outbox"].__class__.__module__ == "mqtt_outbox"


def test_v2_run_evicts_cached_template_codec_module(tmp_path):
    previous = sys.modules.get("template_codec")
    sys.modules["template_codec"] = types.SimpleNamespace()
    config = private_config(tmp_path)

    class UART:
        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    try:
        result = application.run(
            runtime=Runtime(client=None, prepared=True),
            config=config,
            root=str(tmp_path),
            clock=Clock(),
            uart=UART(),
            iterations=1,
        )
    finally:
        if previous is None:
            sys.modules.pop("template_codec", None)
        else:
            sys.modules["template_codec"] = previous
    assert callable(result["scheduler"].request_builder)


def test_run_upload_gate_happens_before_uart_or_runtime_initialization(tmp_path):
    config = private_config(tmp_path, upload=False)
    calls = []

    class RuntimeProbe:
        tls_verified = True

        def prepare(self):
            calls.append("prepare")
            return True

        def mqtt_factory(self):
            calls.append("mqtt_factory")
            return None

    class UARTProbe:
        def init(self, **_kwargs):
            calls.append("uart.init")

    with pytest.raises(application.ApplicationError, match="UPLOAD_DISABLED"):
        application.run(
            runtime=RuntimeProbe(),
            config=config,
            root=str(tmp_path),
            clock=Clock(),
            uart=UARTProbe(),
            iterations=1,
        )
    assert calls == []


def test_default_run_wires_slots_shared_sequence_transport_and_uart_settings(tmp_path):
    config = private_config(tmp_path)

    class Download:
        def fetch(self, _path, _grant=None):
            raise AssertionError("no download during cold boot")

    class RuntimeWithDownload(Runtime):
        def __init__(self):
            super().__init__(client=None, prepared=True)
            self.download_transport = Download()

    class UARTProbe:
        def __init__(self):
            self.init_calls = []

        def init(self, **kwargs):
            self.init_calls.append(kwargs)

        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    uart = UARTProbe()
    result = application.run(
        runtime=RuntimeWithDownload(),
        config=config,
        root=str(tmp_path),
        clock=Clock(),
        uart=uart,
        iterations=1,
    )
    app = result["application"]
    assert result["app_slots"] is app.app_slots
    assert result["command_store"] is app.command_store
    assert callable(app.command_min_seq) and callable(app.command_seq_accept)
    assert app.app_slots.transport is app.download_transport
    assert uart.init_calls == [
        {
            "baudrate": 9600,
            "bits": 8,
            "parity": None,
            "stop": 1,
            "timeout": 20,
        }
    ]
    # An authenticated address write consumes the shared sequence. Rebooting
    # with that journal must remain possible, and the next command must use a
    # strictly newer sequence (the 1.0.5 source rejected this journal kind).
    recorded = application._json_bytes(
        application._sequence_body(1, 43, "ADDRESS_CHANGE", "a" * 64, None)
    )
    result["command_store"].commit(recorded, 1, 43)
    rebooted = application.run(
        runtime=RuntimeWithDownload(), config=config, root=str(tmp_path),
        clock=Clock(), uart=UARTProbe(), iterations=1,
    )
    assert rebooted["application"].command_min_seq() == 44


def test_default_run_reconfigures_uart_and_rejects_multiple_snapshot_buses(tmp_path):
    config = private_config(tmp_path)
    uart_calls = []

    class UARTProbe:
        def init(self, **kwargs):
            uart_calls.append(kwargs)

        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    result = application.run(
        runtime=Runtime(client=None, prepared=True),
        config=config,
        root=str(tmp_path),
        clock=Clock(),
        uart=UARTProbe(),
        iterations=1,
    )
    app = result["application"]
    body = json.loads(valid_snapshot_payload().decode())
    body["buses"][0].update({"baudrate": 19200, "parity": "E", "stop_bits": 2})
    assert app.config_apply(body) is True
    assert uart_calls[-1] == {
        "baudrate": 19200,
        "bits": 8,
        "parity": 0,
        "stop": 2,
        "timeout": 20,
    }
    multiple = json.loads(valid_snapshot_payload().decode())
    multiple["buses"].append({"bus_id": "rs485-2"})
    with pytest.raises(application.ApplicationError, match="MULTIPLE_BUSES_UNSUPPORTED"):
        app.config_apply(multiple)


def test_default_scheduler_timing_covers_1200baud_125register_response(tmp_path):
    config = private_config(tmp_path)

    class UARTProbe:
        def init(self, **_kwargs):
            pass

        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    result = application.run(
        runtime=Runtime(client=None, prepared=True),
        config=config,
        root=str(tmp_path),
        clock=Clock(),
        uart=UARTProbe(),
        iterations=1,
    )
    body = json.loads(valid_snapshot_payload().decode())
    body["buses"][0]["baudrate"] = 1200
    body["devices"][0]["template"]["blocks"][0]["count"] = 125
    assert result["application"].config_apply(body) is True
    scheduler = result["application"].scheduler
    assert scheduler.timeout_ms >= 2292
    assert scheduler.timeout_ms <= 10000
    assert scheduler.inter_frame_delay_ms >= 30


def test_default_run_shared_sequence_allows_same_config_retry_after_commit_fault(tmp_path):
    config = private_config(tmp_path)
    payload = valid_snapshot_payload()
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce="not-used-before-connect",
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )

    # The application creates a fresh session nonce on connect, so sign the
    # desired frame with the nonce selected by the running instance below.
    client = Client()

    class Download:
        def fetch(self, _path):
            return payload

    class RuntimeWithDownload(Runtime):
        def __init__(self):
            super().__init__(client=client, prepared=True)
            self.download_transport = Download()

    class UARTProbe:
        def __init__(self):
            self.init_calls = []

        def init(self, **kwargs):
            self.init_calls.append(kwargs)

        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    # First create the composition to learn the actual session nonce, then
    # sign the exact desired manifest accepted by that session.
    result = application.run(
        runtime=RuntimeWithDownload(),
        config=config,
        root=str(tmp_path),
        clock=Clock(),
        uart=UARTProbe(),
        iterations=1,
    )
    app = result["application"]
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=app.boot_nonce,
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    original_commit = app.config_store.commit

    def fail_commit(*_args, **_kwargs):
        raise OSError("simulated power cut")

    app.config_store.commit = fail_commit
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", manifest.raw))
    app.step(0)
    rejected = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert rejected["status"] == "REJECTED"
    assert app.config_store.load() is None
    assert result["command_store"].load()["seq"] == 1

    app.config_store.commit = original_commit
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", manifest.raw))
    app.step(0)
    applied = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert applied["status"] == "APPLIED"
    assert applied["ack_seq"] == rejected["ack_seq"] + 1
    assert app.config_store.load()["seq"] == 1


def test_config_payload_revision_must_match_signed_manifest(tmp_path):
    payload = valid_snapshot_payload()
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        revision=2,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", manifest.raw)])

    class Download:
        def fetch(self, _path):
            return payload

    app, _, _, _, _, store, _ = make_app(tmp_path, client=client, download=Download())
    app.step(0)
    app.step(0)
    assert store.load() is None
    ack = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert ack["status"] == "REJECTED"
    assert ack["error_code"] == "CONFIG_REVISION_MISMATCH"


def test_config_apply_requires_literal_true(tmp_path):
    payload = valid_snapshot_payload()
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", manifest.raw)])

    class Download:
        def fetch(self, _path):
            return payload

    app, _, _, _, _, store, _ = make_app(tmp_path, client=client, download=Download())
    app.config_apply = lambda _snapshot: None
    app.step(0)
    app.step(0)
    assert store.load() is None
    ack = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert ack["status"] == "REJECTED"
    assert ack["error_code"] == "CONFIG_APPLY_REJECTED"


def test_shared_sequence_store_fault_restores_applied_scheduler_snapshot(tmp_path):
    payload = valid_snapshot_payload()
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", manifest.raw)])

    class Download:
        def fetch(self, _path):
            return payload

    app, _, _, _, _, store, _ = make_app(tmp_path, client=client, download=Download())
    restores = []
    app.config_restore = lambda previous: restores.append(previous)

    def sequence_fault(*_args):
        raise OSError("sequence journal power cut")

    app.command_seq_accept = sequence_fault
    app.step(0)
    app.step(0)
    assert restores == [None]
    assert store.load() is None
    ack = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert ack["status"] == "REJECTED"


def test_default_composition_passes_new_control_epoch_to_rebuilt_scheduler(tmp_path):
    config = private_config(tmp_path)
    payload = valid_snapshot_payload()
    client = Client()

    class Download:
        def fetch(self, _path):
            return payload

    class RuntimeWithDownload(Runtime):
        def __init__(self):
            super().__init__(client=client, prepared=True)
            self.download_transport = Download()

    class UARTProbe:
        def init(self, **_kwargs):
            pass

        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    result = application.run(
        runtime=RuntimeWithDownload(),
        config=config,
        root=str(tmp_path),
        clock=Clock(),
        uart=UARTProbe(),
        iterations=1,
    )
    app = result["application"]
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=2,
        nonce=app.boot_nonce,
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", manifest.raw))
    app.step(0)
    assert app.scheduler.config_epoch == 2


def test_startup_recovery_waits_for_fresh_offer_before_rollback_ack(tmp_path):
    from app_slots import AppSlots, manifest_sha256

    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    old_payload = b"old\n"
    candidate_payload = b"candidate\n"

    def make_package(version, payload):
        manifest = {
            "schema": "HH-APP-PACKAGE-v1",
            "version": version,
            "files": [
                {
                    "path": "application.py",
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            ],
            "total_size": len(payload),
            "target_hardware": "ED1-V1",
            "vendor_firmware_min": "1.0.0",
            "vendor_firmware_max": "2.0.0",
            "config_schema_min": "HH-CONFIG-v1",
            "config_schema_max": "HH-CONFIG-v1",
            "min_launcher_version": "1.0.0",
        }
        return manifest, json.dumps(
            manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode()

    old_manifest, old_raw = make_package("1.0.0", old_payload)
    candidate_manifest, candidate_raw = make_package("2.0.0", candidate_payload)

    class Transport:
        def __init__(self, payload):
            self.payload = payload

        def fetch(self, path, _grant=None):
            if path != "application.py":
                raise AssertionError(path)
            return self.payload

    manager = AppSlots(
        str(tmp_path / "runtime"),
        Transport(old_payload),
        hardware="ED1-V1",
        vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1",
        launcher_version="1.0.0",
    )
    # First make A the prior healthy application, then stage B as the release
    # whose three failed trial boots will be durably rolled back.
    manager.install(old_manifest, manifest_raw=old_raw)
    manager.trial_boot()
    manager.mark_healthy()
    manager.transport = Transport(candidate_payload)
    manager.install(candidate_manifest, manifest_raw=candidate_raw)
    command_store = ConfigStore(str(tmp_path / "runtime" / "state" / "control-sequence"))
    command_store.commit(
        application._json_bytes(
            application._sequence_body(1, 1, "APP_RELEASE", manifest_sha256(candidate_raw), "2.0.0")
        ),
        1,
        1,
    )
    for _ in range(3):
        manager.trial_boot()
        state = manager.trial_failure("BOOT_FAILED")
        if state["status"] == "ROLLED_BACK":
            break
    assert manager.state()["status"] == "ROLLED_BACK"

    _app, clock, runtime, scheduler, outbox, config_store, _ = make_app(tmp_path / "app")
    app = application.Application(
        NODE,
        clock,
        runtime,
        scheduler,
        outbox,
        config_store,
        KEY,
        lambda _snapshot: True,
        app_slots=manager,
        command_store=command_store,
        boot_nonce="pre-connect",
        boot_id="new-boot",
        nonce_factory=lambda: "new-session",
    )
    assert app._trial_release is not None
    # The old offer's sequence/nonce is not a valid ACK identity after a
    # reconnect.  Recovery waits for a newly signed offer and never stages
    # the failed package again.
    app._new_session_nonce()
    release = ReleaseRecord(
        "release-rollback",
        "2.0.0",
        candidate_manifest,
        candidate_raw,
        manifest_sha256(candidate_raw),
        "a" * 64,
    )
    fresh_offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=app.boot_nonce,
        seq=2,
        release=release,
    )
    from control_runtime import parse_release_offer

    app._handle_release_offer(parse_release_offer(fresh_offer.raw, expected_node=NODE), None)
    assert app._release_ack_queue[0][3] == "ROLLED_BACK"
    assert app._recovered_release is None
    app.client = Client()
    app._flush_release_acks()
    ack = app.client.published[-1][1]
    assert ack["status"] == "ROLLED_BACK"
    assert ack["seq"] == 2 and ack["nonce"] == "new-session"


def test_candidate_must_survive_trial_window_and_second_step_fault_rolls_back(tmp_path):
    class TrialSlots:
        def __init__(self):
            self.value = {
                "status": "TRIAL_BOOT",
                "pending_slot": "A",
                "pending_version": "2.0.0",
                "pending_package_sha256": "a" * 64,
                "active_slot": None,
                "active_version": None,
                "active_package_sha256": None,
            }
            self.failures = []
            self.healthy_calls = 0

        def state(self):
            return dict(self.value)

        def install(self, *_args, **_kwargs):
            return dict(self.value)

        def trial_failure(self, reason):
            self.failures.append(reason)
            self.value["status"] = "TRIAL_READY"
            return dict(self.value)

        def mark_healthy(self, *_args):
            self.healthy_calls += 1
            self.value["status"] = "HEALTHY"
            return dict(self.value)

    class CrashScheduler(Scheduler):
        def step(self, now_ms):
            self.calls.append(now_ms)
            if len(self.calls) == 2:
                raise RuntimeError("candidate crashed on second loop")
            return []

    clock = Clock()
    runtime = Runtime(client=None, prepared=True)
    scheduler = CrashScheduler()
    outbox = Outbox(str(tmp_path / "telemetry-v2.json"), NODE, stream_id="a" * 32)
    store = ConfigStore(str(tmp_path / "state"))
    slots = TrialSlots()
    app = application.Application(
        NODE,
        clock,
        runtime,
        scheduler,
        outbox,
        store,
        KEY,
        lambda _snapshot: True,
        app_slots=slots,
        boot_nonce=NONCE,
        boot_id=BOOT_ID,
    )
    app.step(0)
    assert slots.healthy_calls == 0
    markers = app.step(1000)
    assert slots.healthy_calls == 0
    assert slots.failures == ["LOCAL_HEALTH_FAILED"]
    assert slots.value["status"] == "TRIAL_READY"
    assert "REBOOT_PENDING" in markers


def test_default_release_composition_reports_reboot_trial_and_local_health(tmp_path):
    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    file_payload = b"candidate-application\n"
    package = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "1.0.0",
        "files": [
            {
                "path": "application.py",
                "size": len(file_payload),
                "sha256": hashlib.sha256(file_payload).hexdigest(),
            }
        ],
        "total_size": len(file_payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    package_raw = json.dumps(package, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    package_hash = hashlib.sha256(package_raw).hexdigest()
    release = ReleaseRecord(
        "release-default",
        "1.0.0",
        package,
        package_raw,
        package_hash,
        "a" * 64,
    )

    class Transport:
        def __init__(self):
            self.calls = []

        def fetch(self, path, _grant=None):
            self.calls.append(path)
            if path.endswith("/manifest"):
                return package_raw
            if path == "application.py":
                return file_payload
            raise AssertionError(path)

    first_client = Client()
    transport = Transport()

    class RuntimeWithDownload(Runtime):
        def __init__(self, client):
            super().__init__(client=client, prepared=True)
            self.download_transport = transport

    config = private_config(tmp_path)
    first = application.run(
        runtime=RuntimeWithDownload(first_client),
        config=config,
        root=str(tmp_path),
        clock=Clock(),
        uart=type(
            "UART",
            (),
            {
                "any": lambda self: 0,
                "read": lambda self, _size: None,
                "write": lambda self, value: len(value),
            },
        )(),
        iterations=1,
    )
    app = first["application"]
    offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=app.boot_nonce,
        seq=1,
        release=release,
    )
    reboots = []
    app.reboot_callback = lambda: reboots.append("reset")
    first_client.messages.append((b"huahai/control/v1/devices/node-01/desired", offer.raw))
    markers = app.step(0)
    assert first["app_slots"].state()["status"] == "TRIAL_READY"
    assert reboots == ["reset"]
    assert markers[-1] == "REBOOT_REQUESTED"
    staged_acks = [item[1] for item in first_client.published if item[0].endswith(b"/ack")]
    assert staged_acks[-1]["status"] == "REBOOT_PENDING"
    assert staged_acks[-1]["ack_seq"] == 1

    # Stable main.py records TRIAL_BOOT before loading the candidate.  A fresh
    # Application instance then marks local health after its first scheduler
    # turn even when the network cannot connect; the injected client here lets
    # us assert both durable ACKs and their shared monotonic sequence.
    manager = first["app_slots"]
    manager.trial_boot()
    second_client = Client()
    second_clock = Clock()
    second = application.run(
        runtime=RuntimeWithDownload(second_client),
        config=config,
        root=str(tmp_path),
        clock=second_clock,
        uart=type(
            "UART",
            (),
            {
                "any": lambda self: 0,
                "read": lambda self, _size: None,
                "write": lambda self, value: len(value),
            },
        )(),
        iterations=1,
        app_slots=manager,
    )
    second_app = second["application"]
    assert manager.state()["status"] == "TRIAL_BOOT"
    assert not [item for item in second_client.published if item[0].endswith(b"/ack")]

    # The server's new hello nonce produces a new signed offer/sequence.  The
    # device acknowledges that offer without reinstalling the candidate, then
    # waits for the local trial window before reporting HEALTHY.
    fresh_offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=second_app.boot_nonce,
        seq=2,
        release=release,
    )
    second_client.messages.append((b"huahai/control/v1/devices/node-01/desired", fresh_offer.raw))
    second_app.step(0)
    assert manager.state()["status"] == "TRIAL_BOOT"

    # Only a current-boot observation that was durably STORED can establish
    # truthful cloud confirmation; an old queue item must not do so.
    second_app._enqueue_scheduler_events(0, [telemetry_event()])
    message_id = second_app.outbox.items[0]["message_id"]
    second_app.step(1)  # bounded publish; item remains until STORED
    second_client.messages.append(
        (
            b"huahai/v1/devices/node-01/receipts",
            json.dumps({"message_id": message_id, "status": "STORED"}).encode(),
        )
    )
    second_app.step(2)  # validated STORED, still inside the trial window
    assert manager.state()["status"] == "TRIAL_BOOT"
    second_clock.tick = 30000
    second_app.step(30000)
    assert manager.state()["status"] == "HEALTHY"
    acks = [item[1] for item in second_client.published if item[0].endswith(b"/ack")]
    assert [item["status"] for item in acks] == ["TRIAL_BOOT", "HEALTHY"]
    assert [item["ack_seq"] for item in acks] == [1, 2]
    assert [item["seq"] for item in acks] == [2, 2]
    assert [item["cloud_confirmation"] for item in acks] == [None, True]
    assert all(item["version"] == "1.0.0" for item in acks)
    assert all(item["package_sha256"] == package_hash for item in acks)
    hello = next(raw for topic, raw, *_ in second_client.published if topic.endswith(b"/hello"))
    assert hello["capabilities"]["app_version"] == "1.0.0"
    assert hello["capabilities"]["app_package_sha256"] == package_hash
    assert all(item["nonce"] == hello["boot_nonce"] for item in acks)


def test_control_desired_is_verified_downloaded_applied_committed_then_acked(tmp_path):
    payload = valid_snapshot_payload()
    host_manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )
    desired = json.dumps(
        {"manifest": json.loads(host_manifest.raw), "download_grant": "grant"},
        separators=(",", ":"),
    ).encode()
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", desired)])

    class Download:
        def __init__(self):
            self.calls = []

        def fetch(self, path, grant):
            self.calls.append((path, grant))
            return payload

    download = Download()
    app, _, _, _, _, store, applied = make_app(tmp_path, client=client, download=download)
    app.step(0)  # Prepare/connect/hello.
    markers = app.step(0)  # check_msg handles desired.
    assert "CONNECTED" in markers
    current = store.load()
    assert current["payload"] == payload
    assert current["epoch"] == 1 and current["seq"] == 1
    assert applied and applied[0]["node_id"] == NODE
    assert download.calls == [(json.loads(host_manifest.raw)["download_path"], "grant")]
    acks = [item for item in client.published if item[0].endswith(b"/ack")]
    assert acks[-1][1]["status"] == "APPLIED"
    assert acks[-1][2:] == (False, 1)


def test_diagnostic_desired_reads_once_preserves_config_and_rejects_replay(tmp_path):
    request = ReadRequest(
        request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
        address=5, function=3, start=0, count=4, expires_at_ms=1800000030000,
    )
    raw = signed_message(request=request, node=NODE, epoch=1, nonce=NONCE, seq=7, key=KEY)
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", raw)])
    app, _, _, scheduler, _, store, _ = make_app(tmp_path, client=client)
    reads = []
    floor = [0]

    def read(*args):
        reads.append(args)
        return {"raw_frame_hex": "05030803e80117006800331ce7", "error_code": None}

    def accept(epoch, seq, kind, digest, version=None):
        floor[0] = seq + 1  # 和真程序的下限一样：上一条的序号加一
        return True

    scheduler.diagnostic_read = read
    app.command_min_seq = lambda: floor[0]
    app.command_seq_accept = accept
    app.step(0)
    app.step(0)
    assert reads == [("rs485-1", 5, 3, 0, 4)]
    results = [body for topic, body, *_ in client.published if topic.endswith(b"/diagnostic")]
    assert len(results) == 1 and results[0]["raw_frame_hex"] == "05030803e80117006800331ce7"
    assert store.load() is None
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", raw))
    app.step(0)
    assert len(reads) == 1 and app.last_error == "DIAGNOSTIC_SEQUENCE_REPLAY"


def test_diagnostic_timeout_retains_specific_reason_for_read_only_reconciliation(tmp_path):
    request = ReadRequest(
        request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
        address=2, function=3, start=0, count=1, expires_at_ms=1800000030000,
    )
    raw = signed_message(request=request, node=NODE, epoch=1, nonce=NONCE, seq=7, key=KEY)
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", raw)])
    app, _, _, scheduler, _, _, _ = make_app(tmp_path, client=client)

    def no_reply(*_):
        raise application.ApplicationError("SENSOR_RESPONSE_TIMEOUT")

    scheduler.diagnostic_read = no_reply
    app.command_min_seq = lambda: 0
    app.command_seq_accept = lambda *_: True
    app.step(0)
    app.step(0)
    results = [body for topic, body, *_ in client.published if topic.endswith(b"/diagnostic")]
    assert len(results) == 1
    assert results[0]["status"] == "FAILED"
    assert results[0]["error_code"] == "SENSOR_RESPONSE_TIMEOUT"


def test_signed_address_change_is_one_shot_and_emits_proof(tmp_path):
    request = AddressChangeRequest(
        request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
        profile_id="LD758C_ID_0064_V1", old_address=1, new_address=3,
        expires_at_ms=1800000030000, isolation_confirmed=True,
    )
    raw = signed_address_message(request=request, node=NODE, epoch=1, nonce=NONCE, seq=7, key=KEY)
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", raw)])
    app, _, _, scheduler, _, store, _ = make_app(tmp_path, client=client)
    calls = []
    floor = [0]

    def change(*args):
        calls.append(args)
        return ("APPLIED", bytes.fromhex("fa030200019c50"), bytes.fromhex("fa06006400039d9f"),
                bytes.fromhex("fa030200031d91"), bytes.fromhex("030302011e0b2c"), True, None)

    def accept(epoch, seq, kind, digest, version=None):
        floor[0] = seq + 1  # 和真程序的下限一样：上一条的序号加一
        return True

    scheduler.address_change = change
    app.command_min_seq = lambda: floor[0]
    app.command_seq_accept = accept
    app.step(0)
    app.step(0)
    assert calls == [("rs485-1", "LD758C_ID_0064_V1", 1, 3)]
    result = [body for topic, body, *_ in client.published if topic.endswith(b"/diagnostic")]
    assert result and result[0]["schema"] == "HH-ADDRESS-RESULT-v1"
    assert result[0]["write_echo_hex"] == "fa06006400039d9f"
    assert app.last_address_request_id == request.request_id
    assert app.last_address_status == "RESULT_APPLIED"
    app._publish_hello(0)
    hellos = [body for topic, body, *_ in client.published if topic.endswith(b"/hello")]
    assert hellos[-1]["capabilities"]["last_address_request_id"] == request.request_id
    assert hellos[-1]["capabilities"]["last_address_status"] == "RESULT_APPLIED"
    assert store.load() is None
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", raw))
    app.step(0)
    assert len(calls) == 1


@pytest.mark.parametrize("gap", [0, 1])
def test_back_to_back_commands_succeed_with_the_real_sequence_floor(tmp_path, gap):
    """连读三次、改设置后读、读后改地址，用程序自己算的序号下限，每条只发一次都要成。
    gap=1 是平台迁移 147 之后的发法（读数和改地址多跳一个，已装的旧程序也认），gap=0 是挨着发。"""
    class UART:
        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    class Download:
        def fetch(self, path, grant=None):
            return configuration(int(path.split("/")[-2]))

    def configuration(revision):
        body = json.loads(valid_snapshot_payload())
        return json.dumps({**body, "revision": revision}, sort_keys=True, separators=(",", ":")).encode()

    client = Client()
    runtime = Runtime(client)
    app = application.run(
        runtime=runtime, config=private_config(tmp_path), root=str(tmp_path), clock=Clock(), uart=UART(),
        download_transport=Download(), iterations=1,
    )["application"]
    frame = {"raw_frame_hex": "05030803e80117006800331ce7", "error_code": None}
    changed = ("APPLIED", bytes.fromhex("fa030200019c50"), bytes.fromhex("fa06006400039d9f"),
               bytes.fromhex("fa030200031d91"), bytes.fromhex("030302011e0b2c"), True, None)
    following = [1]
    topic = b"huahai/control/v1/devices/node-01/desired"

    def answers():
        return [body for sent_to, body, *_ in client.published if sent_to.endswith((b"/ack", b"/diagnostic"))]

    def deliver(raw):
        app.scheduler.diagnostic_read = lambda *_: frame
        app.scheduler.address_change = lambda *_: changed
        client.messages.append((topic, raw))
        app.step(0)
        return answers()[-1]["status"]

    def configure(revision):
        manifest = build_config_manifest(
            control_key=KEY, node=NODE, control_epoch=1, nonce=app.boot_nonce, seq=following[0],
            revision=revision, payload_sha256=hashlib.sha256(configuration(revision)).hexdigest())
        following[0] += 1
        return deliver(json.dumps({"manifest": json.loads(manifest.raw), "download_grant": "grant"}).encode())

    def command(sign, request):
        raw = sign(request=request, node=NODE, epoch=1, nonce=app.boot_nonce, seq=following[0] + gap, key=KEY)
        following[0] += 1 + gap
        status = deliver(raw)
        sent = len(answers())
        client.messages.append((topic, raw))  # 重放同一条：不再执行，也不再回结果
        app.step(0)
        assert len(answers()) == sent and app.last_error == "DIAGNOSTIC_SEQUENCE_REPLAY"
        return status

    def read():
        return command(signed_message, ReadRequest(
            request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
            address=5, function=3, start=0, count=4, expires_at_ms=1800000030000))

    def readdress():
        return command(signed_address_message, AddressChangeRequest(
            request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
            profile_id="LD758C_ID_0064_V1", old_address=1, new_address=3,
            expires_at_ms=1800000030000, isolation_confirmed=True))

    assert configure(1) == "APPLIED"
    assert [read(), read(), read()] == ["OK"] * 3
    assert configure(2) == "APPLIED"
    assert [read(), readdress(), read()] == ["OK", "APPLIED", "OK"]


def test_config_ack_sequence_is_independent_from_command_and_recovery_gets_new_seq(tmp_path):
    payload = valid_snapshot_payload()
    manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        revision=1,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )

    class Download:
        def fetch(self, _path):
            return payload

    wire = manifest.raw
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", wire)])
    app, _, _, _, _, store, _ = make_app(tmp_path, client=client, download=Download())
    app.config_apply = lambda _snapshot: False
    app.step(0)
    app.step(0)
    first = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert first["status"] == "REJECTED" and first["ack_seq"] == 1
    assert store.load() is None

    app.config_apply = lambda _snapshot: True
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", wire))
    app.step(0)
    second = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert second["status"] == "APPLIED" and second["ack_seq"] == 2
    assert store.load()["seq"] == 1

    # Replaying the now-applied command reproduces the same ACK bytes/seq,
    # while a status transition (REJECTED -> APPLIED) used a new sequence.
    client.messages.append((b"huahai/control/v1/devices/node-01/desired", wire))
    app.step(0)
    third = [item[1] for item in client.published if item[0].endswith(b"/ack")][-1]
    assert third == second


def test_ack_sequence_stays_monotonic_across_mqtt_reconnect_with_new_nonce(tmp_path):
    app, _, _, _, _, _, _ = make_app(tmp_path)
    client = Client()
    app.client = client
    app._session_nonce_ready = True
    manifest = types.SimpleNamespace(epoch=1, seq=1, revision=1, payload_sha256="a" * 64)
    app._publish_ack(manifest, "REJECTED", "CONFIG_APPLY_REJECTED")
    first = client.published[-1][1]
    app.nonce_factory = lambda: "reconnected"
    app._new_session_nonce()
    app._publish_ack(manifest, "REJECTED", "CONFIG_APPLY_REJECTED")
    second = client.published[-1][1]
    assert first["ack_seq"] == 1
    assert second["ack_seq"] == 2
    assert second["nonce"] == "reconnected"


def test_stored_before_recovered_release_offer_is_carried_into_healthy_ack(tmp_path):
    from control_runtime import parse_release_offer

    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    payload = b"candidate\n"
    manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "2.0.0",
        "files": [
            {"path": "application.py", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        ],
        "total_size": len(payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    package_raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    package_hash = hashlib.sha256(package_raw).hexdigest()
    release = ReleaseRecord("release-before-stored", "2.0.0", manifest, package_raw, package_hash, "a" * 64)
    app, _, _, _, _, _, _ = make_app(tmp_path)
    app.app_slots = types.SimpleNamespace(
        state=lambda: {
            "status": "HEALTHY",
            "active_slot": "A",
            "active_version": "2.0.0",
            "active_package_sha256": package_hash,
        }
    )
    app._recovered_release = application._ReleaseContext(1, 1, "2.0.0", package_hash)
    # This represents a validated STORED receipt arriving before the fresh
    # signed APP_RELEASE offer after reconnect.
    app._cloud_evidence_seen = True
    app.command_min_seq = lambda: 0
    offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=2,
        release=release,
    )
    assert app._handle_recovered_release_offer(parse_release_offer(offer.raw, expected_node=NODE)) is True
    assert app._release_wire_ready is True
    assert app._release_ack_queue[-1][-1] is True


def test_per_kind_release_identity_survives_higher_config_sequence_and_reboot(tmp_path):
    from control_runtime import parse_release_offer

    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    package_payload = b"candidate\n"
    package_manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "2.0.0",
        "files": [
            {
                "path": "application.py",
                "size": len(package_payload),
                "sha256": hashlib.sha256(package_payload).hexdigest(),
            }
        ],
        "total_size": len(package_payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    package_raw = json.dumps(package_manifest, sort_keys=True, separators=(",", ":")).encode()
    package_hash = hashlib.sha256(package_raw).hexdigest()

    class Slots:
        def __init__(self):
            self.value = {
                "status": "TRIAL_READY",
                "pending_slot": "B",
                "pending_version": "2.0.0",
                "pending_package_sha256": package_hash,
                "active_slot": "A",
                "active_version": "1.0.0",
                "active_package_sha256": "b" * 64,
            }

        def state(self):
            return dict(self.value)

        def install(self, *_args, **_kwargs):
            return dict(self.value)

    command_store = ConfigStore(str(tmp_path / "command"))
    release_store = ConfigStore(str(tmp_path / "release"))
    app, clock, runtime, scheduler, outbox, config_store, _ = make_app(tmp_path / "run")
    slots = Slots()
    app.app_slots = slots
    app.command_store = command_store
    app.release_store = release_store
    app.command_min_seq = lambda: 0

    def accept(epoch, seq, kind="CONFIG", payload_sha256=None, version=None):
        if kind == "APP_RELEASE" and version is None:
            version = package_manifest["version"]
        current = command_store.load()
        if current is not None:
            body = application._validate_sequence_record(current)
            if (body["epoch"], body["seq"]) == (epoch, seq):
                return body["kind"] == kind and body["payload_sha256"] == payload_sha256
        command_store.commit(
            application._json_bytes(application._sequence_body(epoch, seq, kind, payload_sha256, version)),
            epoch,
            seq,
        )
        return True

    app.command_seq_accept = accept
    release = ReleaseRecord(
        "release-config-interleave",
        "2.0.0",
        package_manifest,
        package_raw,
        package_hash,
        "a" * 64,
    )
    offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        release=release,
    )
    staged = app.stage_app_release(
        parse_release_offer(offer.raw, expected_node=NODE),
        package_manifest,
        package_raw,
        target_slot="B",
    )
    assert staged["pending_slot"] == "B"
    assert application._validate_sequence_record(release_store.load())["kind"] == "APP_RELEASE"

    config_payload = valid_snapshot_payload()
    config_manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=2,
        revision=1,
        payload_sha256=hashlib.sha256(config_payload).hexdigest(),
    )

    class Download:
        def fetch(self, _path):
            return config_payload

    app.download_transport = Download()
    app._handle_desired(config_manifest.raw)
    assert application._validate_sequence_record(command_store.load())["kind"] == "CONFIG"
    assert application._validate_sequence_record(release_store.load())["kind"] == "APP_RELEASE"

    slots.value["status"] = "TRIAL_BOOT"
    rebooted = application.Application(
        NODE,
        clock,
        runtime,
        scheduler,
        outbox,
        config_store,
        KEY,
        lambda _snapshot: True,
        app_slots=slots,
        command_store=command_store,
        release_store=release_store,
        boot_nonce=NONCE,
        boot_id=BOOT_ID,
    )
    assert rebooted._trial_release is not None
    assert rebooted._trial_release.version == "2.0.0"
    assert rebooted._trial_release.package_sha256 == package_hash


def test_global_app_identity_fallback_covers_release_store_power_cut(tmp_path):
    from control_runtime import parse_release_offer

    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    package_payload = b"candidate\n"
    package_manifest = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "2.0.0",
        "files": [
            {
                "path": "application.py",
                "size": len(package_payload),
                "sha256": hashlib.sha256(package_payload).hexdigest(),
            }
        ],
        "total_size": len(package_payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    package_raw = json.dumps(package_manifest, sort_keys=True, separators=(",", ":")).encode()
    package_hash = hashlib.sha256(package_raw).hexdigest()

    class Slots:
        def __init__(self):
            self.installed = False
            self.value = {
                "status": "TRIAL_READY",
                "pending_slot": "B",
                "pending_version": "2.0.0",
                "pending_package_sha256": package_hash,
                "active_slot": "A",
                "active_version": "1.0.0",
                "active_package_sha256": "b" * 64,
            }

        def state(self):
            return dict(self.value)

        def install(self, *_args, **_kwargs):
            self.installed = True
            return dict(self.value)

    class PowerCutStore:
        def __init__(self, slots):
            self.slots = slots

        def load(self):
            return None

        def commit(self, *_args, **_kwargs):
            assert self.slots.installed
            raise OSError("power cut after slot staging")

    command_store = ConfigStore(str(tmp_path / "command"))
    slots = Slots()
    app, clock, runtime, scheduler, outbox, config_store, _ = make_app(tmp_path / "run")
    app.app_slots = slots
    app.command_store = command_store
    app.release_store = PowerCutStore(slots)
    app.command_min_seq = lambda: 0

    def accept(epoch, seq, kind="CONFIG", payload_sha256=None, version=None):
        if kind == "APP_RELEASE" and version is None:
            version = package_manifest["version"]
        command_store.commit(
            application._json_bytes(application._sequence_body(epoch, seq, kind, payload_sha256, version)),
            epoch,
            seq,
        )
        return True

    app.command_seq_accept = accept
    release = ReleaseRecord(
        "release-store-power-cut",
        "2.0.0",
        package_manifest,
        package_raw,
        package_hash,
        "a" * 64,
    )
    offer = build_release_offer(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        release=release,
    )
    app.stage_app_release(
        parse_release_offer(offer.raw, expected_node=NODE),
        package_manifest,
        package_raw,
        target_slot="B",
    )
    slots.value["status"] = "TRIAL_BOOT"
    rebooted = application.Application(
        NODE,
        clock,
        runtime,
        scheduler,
        outbox,
        config_store,
        KEY,
        lambda _snapshot: True,
        app_slots=slots,
        command_store=command_store,
        release_store=PowerCutStore(slots),
        boot_nonce=NONCE,
        boot_id=BOOT_ID,
    )
    assert rebooted._trial_release is not None
    assert rebooted._trial_release.package_sha256 == package_hash


def test_stale_failed_app_identity_does_not_brick_healthy_old_slot(tmp_path):
    class Slots:
        def state(self):
            return {
                "status": "HEALTHY",
                "active_slot": "A",
                "active_version": "1.0.0",
                "active_package_sha256": "b" * 64,
            }

        def install(self, *_args, **_kwargs):
            return self.state()

    command_store = ConfigStore(str(tmp_path / "command"))
    release_store = ConfigStore(str(tmp_path / "release"))
    body = application._sequence_body(1, 3, "APP_RELEASE", "a" * 64, "2.0.0")
    raw = application._json_bytes(body)
    command_store.commit(raw, 1, 3)
    release_store.commit(raw, 1, 3)
    app, clock, runtime, scheduler, outbox, config_store, _ = make_app(tmp_path / "run")
    recovered = application.Application(
        NODE,
        clock,
        runtime,
        scheduler,
        outbox,
        config_store,
        KEY,
        lambda _snapshot: True,
        app_slots=Slots(),
        command_store=command_store,
        release_store=release_store,
        boot_nonce=NONCE,
        boot_id=BOOT_ID,
    )
    assert recovered._trial_release is None


def test_desired_commit_failure_never_sends_applied_ack(tmp_path):
    payload = valid_snapshot_payload()
    digest = hashlib.sha256(payload).hexdigest()
    host_manifest = build_config_manifest(
        control_key=KEY,
        node=NODE,
        control_epoch=1,
        nonce=NONCE,
        seq=1,
        revision=1,
        payload_sha256=digest,
    )
    desired = host_manifest.raw
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", desired)])

    class Download:
        def fetch(self, path):
            return payload

    def fail_commit(*args, **kwargs):
        raise OSError("power cut")

    app, _, _, _, _, store, _ = make_app(tmp_path, client=client, download=Download(), commit=fail_commit)
    app.step(0)
    app.step(0)
    assert store.load() is None
    acks = [item for item in client.published if item[0].endswith(b"/ack")]
    assert acks[-1][1]["status"] == "REJECTED"
    assert acks[-1][1].get("error_code") != "APPLIED"


def test_reconnect_failure_does_not_starve_scheduler_or_duplicate_local_events(tmp_path):
    client = Client(fail_connect=True)
    app, _, _, scheduler, outbox, _, _ = make_app(
        tmp_path, client=client, prepared=True, events=[telemetry_event()]
    )
    first = app.step(0)
    assert "OBSERVATION_QUEUED" in first
    assert scheduler.calls == [0]
    assert len(outbox.items) == 1
    second = app.step(1)
    assert scheduler.calls == [0, 1]
    assert len(outbox.items) == 2
    assert "NETWORK_BACKOFF" in second


def test_app_release_stages_with_shared_sequence_but_stays_trial_pending(tmp_path):
    class Slots:
        def __init__(self):
            self.calls = []

        def install(self, manifest, target_slot=None, manifest_raw=None, download_grant=None):
            self.calls.append((manifest, target_slot, manifest_raw, download_grant))
            return {"status": "TRIAL_READY", "pending_slot": "A"}

        def revert(self):
            self.calls.append(("revert",))

    app, _, _, _, _, _, _ = make_app(tmp_path, prepared=True)
    app.app_slots = Slots()
    app.command_min_seq = lambda: 0
    accepted = []
    app.command_seq_accept = lambda epoch, seq: accepted.append((epoch, seq)) or True
    from control_runtime import sign_control_envelope

    raw_manifest = b'{"schema":"HH-APP-PACKAGE-v1"}'
    envelope = sign_control_envelope(
        KEY, NODE, 1, NONCE, 1, "APP_RELEASE", payload_sha256=hashlib.sha256(raw_manifest).hexdigest()
    )
    result = app.stage_app_release(envelope, {"controlled": True}, raw_manifest, target_slot="A")
    assert result["status"] == "TRIAL_READY"
    assert accepted == [(1, 1)]
    assert app.app_slots.calls[0][1:] == ("A", raw_manifest, None)


def test_app_release_desired_wire_downloads_manifest_stages_files_and_reports_trial(tmp_path):
    from app_slots import AppSlots

    from huahai_iot.app_release import ReleaseRecord, build_release_offer

    file_payload = b"candidate-application\n"
    package = {
        "schema": "HH-APP-PACKAGE-v1",
        "version": "1.2.0",
        "files": [
            {
                "path": "application.py",
                "size": len(file_payload),
                "sha256": hashlib.sha256(file_payload).hexdigest(),
            }
        ],
        "total_size": len(file_payload),
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
    }
    package_raw = json.dumps(package, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    release = ReleaseRecord(
        "release-1",
        "1.2.0",
        package,
        package_raw,
        hashlib.sha256(package_raw).hexdigest(),
        "a" * 64,
    )
    offer = build_release_offer(
        control_key=KEY, node=NODE, control_epoch=1, nonce=NONCE, seq=1, release=release
    )

    class ReleaseTransport:
        def __init__(self):
            self.calls = []

        def fetch(self, path, grant=None):
            self.calls.append((path, grant))
            if path == offer.manifest_path:
                return package_raw
            if path == "application.py":
                return file_payload
            raise AssertionError(path)

    transport = ReleaseTransport()
    app, _, _, _, _, _, _ = make_app(tmp_path, client=None, prepared=True)
    app.download_transport = transport
    app.app_slots = AppSlots(
        str(tmp_path / "runtime"),
        transport,
        hardware="ED1-V1",
        vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1",
        launcher_version="1.0.0",
    )
    reports = []
    app.release_ack_callback = lambda *args: reports.append(args)
    client = Client(messages=[(b"huahai/control/v1/devices/node-01/desired", offer.raw)])
    app.runtime.client = client
    app.step(0)
    app.step(0)
    state = app.app_slots.state()
    assert state["pending_slot"] == "A"
    assert state["pending_version"] == "1.2.0"
    # Staging persists REBOOT_PENDING; the next stable-launcher startup emits
    # TRIAL_BOOT only after selecting and actually starting the candidate.
    assert reports and reports[-1][2] == "REBOOT_PENDING"
    assert transport.calls == [(offer.manifest_path, None), ("application.py", None)]


def test_application_starts_network_after_soft_reset_at_high_chip_uptime(tmp_path,monkeypatch):
    class HighClock(Clock):
        def __init__(self):
            super().__init__();self.tick=(1<<29)+1000
        def ticks_add(self,tick,amount):return (tick+amount)%(1<<30)
        def ticks_diff(self,current,previous):return (current-previous+(1<<29))%(1<<30)-(1<<29)
    monkeypatch.setitem(make_app.__globals__,'Clock',HighClock)
    app,clock,runtime,*_=make_app(tmp_path)
    app._prepare(clock.ticks_ms())
    assert app.clock_trusted is True


def test_onboarding_proof_binds_version_boot_nonce_capacity_and_timestamp(tmp_path):
    import hmac
    app,clock,runtime,*_=make_app(tmp_path,client=Client())
    app.onboarding={'session_id':'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa','install_nonce':'b'*48}
    app.app_package_sha256='a'*64
    assert app._connect(0)=='CONNECTED'
    messages=[raw for topic,raw,*_ in app.client.published if topic.endswith(b'/hello')]
    caps=messages[0]['capabilities'];proof=caps['onboarding_proof']
    parts=['HH-GATEWAY-ONBOARDING-v1',proof['session_id'],proof['install_nonce'],NODE,'1',BOOT_ID,NONCE,
           app.app_version,'a'*64,'16','64',str(proof['observed_at_ms']),'UNKNOWN']
    assert proof['signature']==hmac.new(KEY,'\n'.join(parts).encode(),hashlib.sha256).hexdigest()


def test_pending_identity_retries_new_connection_after_healthy_old_fallback(tmp_path):
    client = Client()
    app, clock, runtime, *_ = make_app(tmp_path, client=client)
    class Pending:
        use_previous = True
        selected_pending = False
        def proof(self, *_args):
            return None
        def retry_pending(self):
            self.use_previous = False
            return True
    identity = Pending()
    runtime.credential_store = identity
    app.clock_trusted = True
    app.client = client
    app.credential_retry_due_ms = 30000
    assert app._network(1000) == 'CONNECTED'
    assert identity.use_previous is True
    assert app._network(30000) == 'NETWORK_RETRY'
    assert identity.use_previous is False and app.client is None


def test_app_upgrade_or_rollback_waits_for_durable_identity_result(tmp_path):
    app,_,runtime,*_=make_app(tmp_path)
    runtime.credential_store=types.SimpleNamespace(status=lambda:{'request_id':'pending-id','committed':False})
    with pytest.raises(application.ApplicationError) as stopped:
        app.stage_app_release(None,{},b'{}')
    assert stopped.value.reason_code=='IDENTITY_MIGRATION_PENDING'


# ---- 调球机（CAMERA_PTZ） ----

from huahai_iot.camera_ptz_control import PtzRequest  # noqa: E402
from huahai_iot.camera_ptz_control import parse_result as parse_ptz_result  # noqa: E402
from huahai_iot.camera_ptz_control import signed_message as signed_ptz_message  # noqa: E402
from huahai_iot.config_dispatch import GatewayHello  # noqa: E402

DESIRED = b"huahai/control/v1/devices/node-01/desired"
PTZ_ID = "7d4f2a1e-3b6c-4d8e-9f01-23456789abcd"


def ptz_request(action="GOTO", expires_at_ms=1800000060000, **extra):
    values = {"request_id": PTZ_ID, "camera_no": 1, "preset_no": 3, "action": action,
              "direction": None, "step": None, "expires_at_ms": expires_at_ms}
    values.update(extra)
    return PtzRequest(**values)


class FakeCamera:
    """假相机模块：记录收到的请求；answer 是失败码（None = 排队并立刻回 OK）。"""

    def __init__(self, answer=None, position=(239.0, 0.0, 5.1)):
        self.answer = answer
        self.position = position
        self.requests = []

    def __call__(self, request, report):
        self.requests.append(request)
        if self.answer is None:
            report("OK", None, *self.position)
        return self.answer


def ptz_app(tmp_path, camera, messages=()):
    client = Client(messages=list(messages))
    app, clock, runtime, scheduler, outbox, store, applied = make_app(tmp_path, client=client)
    floor = [0]

    def accept(epoch, seq, kind, digest, version=None):
        floor[0] = seq + 1
        return True

    scheduler.camera = object()
    scheduler.camera_ptz = camera
    app.command_min_seq = lambda: floor[0]
    app.command_seq_accept = accept
    return app, client, scheduler


def ptz_results(client):
    return [(topic, body) for topic, body, *_ in client.published if topic.endswith(b"/diagnostic")]


def test_camera_ptz_goto_end_to_end(tmp_path):
    request = ptz_request()
    raw = signed_ptz_message(request=request, node=NODE, epoch=1, nonce=NONCE, seq=9, key=KEY)
    camera = FakeCamera()
    app, client, _ = ptz_app(tmp_path, camera, [(DESIRED, raw)])
    app.step(0)
    app.step(0)
    assert camera.requests == [json.loads(request.payload())]
    results = ptz_results(client)
    assert len(results) == 1
    topic, body = results[0]
    assert topic == b"huahai/control/v1/devices/node-01/diagnostic"
    wire = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")
    parsed = parse_ptz_result(wire, node=NODE, request=request, epoch=1, nonce=NONCE, seq=9,
                              digest=hashlib.sha256(request.payload()).hexdigest())
    assert len(body) == 14 and parsed["status"] == "OK" and body["boot_id"] == BOOT_ID
    assert (body["pan_deg"], body["tilt_deg"], body["zoom"]) == (239.0, 0.0, 5.1)


def test_camera_ptz_busy_reported_immediately(tmp_path):
    request = ptz_request()
    raw = signed_ptz_message(request=request, node=NODE, epoch=1, nonce=NONCE, seq=9, key=KEY)
    app, client, _ = ptz_app(tmp_path, FakeCamera("BUSY_ROUND"), [(DESIRED, raw)])
    app.step(0)
    app.step(0)
    bodies = [body for _, body in ptz_results(client)]
    assert len(bodies) == 1
    assert (bodies[0]["status"], bodies[0]["error_code"]) == ("FAILED", "BUSY_ROUND")
    assert (bodies[0]["pan_deg"], bodies[0]["tilt_deg"], bodies[0]["zoom"]) == (None, None, None)


def test_camera_ptz_scheduler_error_reported_once_without_crash(tmp_path):
    """相机模块抛错（如板子时间坏了 CAMERA_CLOCK_INVALID）回 FAILED，不打断主循环，也不重复回报。"""
    request = ptz_request()
    raw = signed_ptz_message(request=request, node=NODE, epoch=1, nonce=NONCE, seq=9, key=KEY)

    def broken(_request, report):
        raise application.ApplicationError("CAMERA_CLOCK_INVALID")

    def reported_then_broken(_request, report):
        report("FAILED", "PTZ_REJECTED", None, None, None)
        raise ValueError("boom")

    for camera, code in ((broken, "CAMERA_CLOCK_INVALID"), (reported_then_broken, "PTZ_REJECTED")):
        app, client, _ = ptz_app(tmp_path / code, camera, [(DESIRED, raw)])
        app.step(0)
        app.step(0)
        bodies = [body for _, body in ptz_results(client)]
        assert [(b["status"], b["error_code"]) for b in bodies] == [("FAILED", code)]
    plain = ptz_app(tmp_path / "plain", lambda *_: (_ for _ in ()).throw(ValueError("x")), [(DESIRED, raw)])
    plain[0].step(0)
    plain[0].step(0)
    assert [b["error_code"] for _, b in ptz_results(plain[1])] == ["CAMERA_INTERNAL_ERROR"]


def test_camera_ptz_replay_rejected(tmp_path):
    raw = signed_ptz_message(request=ptz_request(), node=NODE, epoch=1, nonce=NONCE, seq=9, key=KEY)
    camera = FakeCamera()
    app, client, _ = ptz_app(tmp_path, camera, [(DESIRED, raw)])
    app.step(0)
    app.step(0)
    client.messages.append((DESIRED, raw))
    app.step(0)
    app.step(0)
    assert len(camera.requests) == 1 and len(ptz_results(client)) == 1
    assert app.last_error == "CAMERA_PTZ_SEQUENCE_REPLAY"


def test_camera_ptz_bad_signature_or_expired_no_result(tmp_path):
    good = ptz_request()
    cases = {
        "INVALID_SIGNATURE": signed_ptz_message(request=good, node=NODE, epoch=1, nonce=NONCE, seq=9,
                                                key=b"f" * 32),
        "NONCE_MISMATCH": signed_ptz_message(request=good, node=NODE, epoch=1, nonce="old-nonce", seq=9,
                                             key=KEY),
        "CAMERA_PTZ_EXPIRED": signed_ptz_message(request=ptz_request(expires_at_ms=1799999990000), node=NODE,
                                                 epoch=1, nonce=NONCE, seq=9, key=KEY),
        "CAMERA_PTZ_EXPIRED_FAR": signed_ptz_message(request=ptz_request(expires_at_ms=1800000130000),
                                                     node=NODE, epoch=1, nonce=NONCE, seq=9, key=KEY),
    }
    for name, raw in cases.items():
        camera = FakeCamera()
        accepted = []
        app, client, _ = ptz_app(tmp_path / name, camera)
        app.command_seq_accept = accepted.append  # 返回 None：被调用即说明记了序号
        app.step(0)
        app._handle_desired(raw)
        assert app.last_error == name.replace("_FAR", "")
        app.step(0)
        assert camera.requests == [] and ptz_results(client) == [] and accepted == []


def test_camera_ptz_without_camera_module_only_sets_last_error(tmp_path):
    """ED1（调度器没有 camera_ptz）：不声明能力，收到也只记 last_error。"""
    raw = signed_ptz_message(request=ptz_request(), node=NODE, epoch=1, nonce=NONCE, seq=9, key=KEY)
    client = Client()
    app, *_ = make_app(tmp_path, client=client)
    accepted = []
    app.command_min_seq = lambda: 0
    app.command_seq_accept = lambda *args: accepted.append(args) or True
    app.step(0)
    app._handle_desired(raw)
    assert app.last_error == "CAMERA_PTZ_UNSUPPORTED"
    app.step(0)
    assert ptz_results(client) == [] and accepted == []
    hellos = [body for topic, body, *_ in client.published if topic.endswith(b"/hello")]
    assert hellos and all("camera_ptz_v1" not in body["capabilities"] for body in hellos)


def _frozen_230_validate_sequence_record(record):
    """2.3.0-ed2 版 _validate_sequence_record 的规则原样抄下（不导入新代码）：kind 白名单只有四种。"""
    body = json.loads(record["payload"].decode("utf-8"))
    assert type(body) is dict
    assert set(body) == {"schema", "kind", "epoch", "seq", "payload_sha256", "version"}
    assert body["schema"] == "HH-CONTROL-SEQUENCE-v1"
    assert body["kind"] in ("CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE")
    assert body["epoch"] == record["epoch"] and body["seq"] == record["seq"]
    assert type(body["payload_sha256"]) is str and len(body["payload_sha256"]) == 64
    assert all(char in "0123456789abcdef" for char in body["payload_sha256"])
    if body["kind"] == "APP_RELEASE":
        assert type(body["version"]) is str
    else:
        assert body["version"] is None
    return body


class _QuietUART:
    def any(self):
        return 0

    def read(self, _size):
        return None

    def write(self, value):
        return len(value)


def _configuration(revision):
    body = json.loads(valid_snapshot_payload())
    return json.dumps({**body, "revision": revision}, sort_keys=True, separators=(",", ":")).encode()


class _Download:
    def fetch(self, path, grant=None):
        return _configuration(int(path.split("/")[-2]))


def _run_app(tmp_path, client, **private):
    config = private_config(tmp_path)
    vars(config).update(private)
    return application.run(
        runtime=Runtime(client), config=config, root=str(tmp_path), clock=Clock(), uart=_QuietUART(),
        download_transport=_Download(), iterations=1,
    )["application"]


def test_camera_ptz_sequence_record_readable_by_old_slot(tmp_path):
    client = Client()
    app = _run_app(tmp_path, client)
    camera = FakeCamera()
    app.scheduler.camera = object()
    app.scheduler.camera_ptz = camera
    request = ptz_request()
    raw = signed_ptz_message(request=request, node=NODE, epoch=1, nonce=app.boot_nonce, seq=12, key=KEY)
    client.messages.append((DESIRED, raw))
    app.step(0)
    assert len(camera.requests) == 1 and ptz_results(client)[-1][1]["status"] == "OK"
    record = ConfigStore(str(tmp_path / "state" / "control-sequence")).load()
    body = _frozen_230_validate_sequence_record(record)
    assert body["kind"] == "DIAGNOSTIC_READ" and body["seq"] == 12
    assert body["payload_sha256"] == hashlib.sha256(request.payload()).hexdigest()
    assert app.command_min_seq() == 13


def test_existing_kinds_unchanged_after_camera_ptz(tmp_path):
    client = Client()
    app = _run_app(tmp_path, client)
    camera = FakeCamera()
    app.scheduler.camera = object()
    app.scheduler.camera_ptz = camera
    frame = {"raw_frame_hex": "05030803e80117006800331ce7", "error_code": None}
    changed = ("APPLIED", bytes.fromhex("fa030200019c50"), bytes.fromhex("fa06006400039d9f"),
               bytes.fromhex("fa030200031d91"), bytes.fromhex("030302011e0b2c"), True, None)

    def deliver(raw):
        app.scheduler.diagnostic_read = lambda *_: frame  # 配置下发后调度器会重建
        app.scheduler.address_change = lambda *_: changed
        client.messages.append((DESIRED, raw))
        app.step(0)
        return [body for topic, body, *_ in client.published if topic.endswith((b"/ack", b"/diagnostic"))][-1]

    ptz = signed_ptz_message(request=ptz_request(), node=NODE, epoch=1, nonce=app.boot_nonce, seq=3, key=KEY)
    assert deliver(ptz)["schema"] == "HH-CAMERA-PTZ-RESULT-v1"
    manifest = build_config_manifest(
        control_key=KEY, node=NODE, control_epoch=1, nonce=app.boot_nonce, seq=4, revision=1,
        payload_sha256=hashlib.sha256(_configuration(1)).hexdigest())
    ack = deliver(json.dumps({"manifest": json.loads(manifest.raw), "download_grant": "grant"}).encode())
    assert ack["status"] == "APPLIED"
    read = signed_message(request=ReadRequest(
        request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
        address=5, function=3, start=0, count=4, expires_at_ms=1800000030000),
        node=NODE, epoch=1, nonce=app.boot_nonce, seq=5, key=KEY)
    result = deliver(read)
    assert result["schema"] == "HH-DIAGNOSTIC-RESULT-v1" and result["status"] == "OK"
    address = signed_address_message(request=AddressChangeRequest(
        request_id="12478ebc-b614-49ed-af1f-b200534c5502", bus_id="rs485-1",
        profile_id="LD758C_ID_0064_V1", old_address=1, new_address=3,
        expires_at_ms=1800000030000, isolation_confirmed=True),
        node=NODE, epoch=1, nonce=app.boot_nonce, seq=6, key=KEY)
    result = deliver(address)
    assert result["schema"] == "HH-ADDRESS-RESULT-v1" and result["status"] == "APPLIED"
    assert len(camera.requests) == 1


def _hellos(client):
    return [body for topic, body, *_ in client.published if topic.endswith(b"/hello")]


def test_hello_declares_camera_ptz_only_with_camera(tmp_path):
    with_camera, client, _ = ptz_app(tmp_path / "on", FakeCamera())
    with_camera.step(0)
    with_camera._publish_hello(0)
    hello = _hellos(client)[-1]
    assert hello["capabilities"]["camera_ptz_v1"] is True
    assert len(json.dumps(hello, sort_keys=True, separators=(",", ":"), ensure_ascii=True)) <= 4096
    plain_client = Client()
    plain, *_ = make_app(tmp_path / "off", client=plain_client)
    plain.step(0)
    plain._publish_hello(0)
    assert "camera_ptz_v1" not in _hellos(plain_client)[-1]["capabilities"]


class RawClient(Client):
    def publish(self, topic, raw, *, retain, qos):
        self.raw = getattr(self, "raw", [])
        self.raw.append((topic, raw))
        super().publish(topic, raw, retain=retain, qos=qos)


def test_hello_wifi_ssid_hex_accepted_by_platform(tmp_path):
    client = RawClient()
    app = _run_app(tmp_path / "wifi", client, NETWORK_MODE="WIFI", WIFI_SSID="果园-2.4G")
    app.scheduler.camera = object()
    app.scheduler.camera_ptz = FakeCamera()
    app._publish_hello(0)
    raw = [value for topic, value in client.raw if topic.endswith(b"/hello")][-1]
    assert len(raw) <= 4096
    hello = GatewayHello.from_mapping(json.loads(raw.decode("ascii")), expected_node=NODE)
    assert hello.capabilities["wifi_ssid_hex"] == "果园-2.4G".encode().hex()
    assert hello.capabilities["camera_ptz_v1"] is True
    for name, private in {
        "long": {"NETWORK_MODE": "WIFI", "WIFI_SSID": "a" * 33},
        "empty": {"NETWORK_MODE": "WIFI", "WIFI_SSID": ""},
        "lte": {"NETWORK_MODE": "LTE", "WIFI_SSID": "果园-2.4G"},
        "lte-none": {"NETWORK_MODE": "LTE", "WIFI_SSID": None},
    }.items():
        other = RawClient()
        box = _run_app(tmp_path / name, other, **private)
        box._publish_hello(0)
        assert "wifi_ssid_hex" not in _hellos(other)[-1]["capabilities"]
    exact = RawClient()
    _run_app(tmp_path / "exact", exact, NETWORK_MODE="WIFI", WIFI_SSID="b" * 32)._publish_hello(0)
    assert _hellos(exact)[-1]["capabilities"]["wifi_ssid_hex"] == "62" * 32
