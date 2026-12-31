import ast
import hashlib
import importlib.util
import json
import runpy
import shutil
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_ed1_v2_bundle", ROOT / "scripts/build_ed1_v2_bundle.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)

main_spec = importlib.util.spec_from_file_location("_ed1_v2_test_main", ROOT / "firmware/ed1_v2/main.py")
main_module = importlib.util.module_from_spec(main_spec)
main_spec.loader.exec_module(main_module)


def test_bundle_contains_reviewed_v2_app_root_and_v1_network_support(tmp_path):
    result = builder.build_bundle(tmp_path / "bundle", source_root=ROOT)
    output = result["output_dir"]
    manifest = result["manifest"]
    raw = result["manifest_raw"]
    assert (output / "manifest.json").read_bytes() == raw
    assert hashlib.sha256(raw).hexdigest() == result["manifest_sha256"]
    assert {item["path"] for item in manifest["files"]} == set(builder.PACKAGE_FILES)
    assert not {item["path"] for item in manifest["files"]} & {"main.py", "boot.py", "factory.py"}
    for name in builder.ROOT_FILES:
        assert (output / "root" / name).is_file()
    for name in builder.V1_SUPPORT_FILES + (builder.PUBLIC_CA_FILE,):
        assert (output / "support" / name).is_file()
    assert (output / "INSTALL.txt").is_file()
    assert (output / "preflight/capability_probe.py").is_file()


def test_ota_exception_classes_do_not_call_missing_micropython_base_init():
    for name in builder.PACKAGE_FILES:
        tree = ast.parse((ROOT / "firmware/ed1_v2" / name).read_text())
        assert not any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "__init__"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "ValueError"
            for node in ast.walk(tree)
        ), name


def test_repeated_literal_pool_keeps_runtime_values_and_fstring_fragments():
    source = (
        b"VALUE='payload_sha256'\n"
        b"def check(item):\n"
        b"    return item['payload_sha256']=='payload_sha256' and VALUE=='payload_sha256'\n"
        b"def show():\n"
        b"    return f'prefix {VALUE} suffix'\n"
    )
    compact, _ = builder.compact_application_source(source)
    namespace = {}
    exec(compile(compact, "<reviewed bundle>", "exec"), namespace)
    assert namespace["check"]({"payload_sha256": "payload_sha256"}) is True
    assert namespace["show"]() == "prefix payload_sha256 suffix"


def test_local_compaction_preserves_public_keyword_arguments_and_reflection():
    source = (
        b"BASE=10\n"
        b"def calculate(value, increment=2):\n"
        b"    accumulated=value+increment\n"
        b"    accumulated=accumulated+BASE\n"
        b"    accumulated=accumulated+increment\n"
        b"    return accumulated\n"
        b"def reflective(value):\n"
        b"    accumulated=value+BASE\n"
        b"    return locals()['accumulated']\n"
    )
    compact, _ = builder.compact_application_source(source)
    namespace = {}
    exec(compile(compact, "<reviewed bundle>", "exec"), namespace)
    assert namespace["calculate"](value=3, increment=4) == 21
    assert namespace["reflective"](3) == 13


def test_address_capable_release_stays_within_installed_launcher_limit(tmp_path):
    result = builder.build_bundle(tmp_path / "address-capable", source_root=ROOT)
    assert result["manifest"]["total_size"] <= 128 * 1024
    assert result["manifest"]["total_size"] > 0


def test_bundle_manifest_is_accepted_by_device_package_validator(tmp_path):
    result = builder.build_bundle(tmp_path / "bundle", source_root=ROOT)
    import sys

    sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
    from app_slots import validate_manifest

    assert (
        validate_manifest(
            result["manifest"],
            hardware="ED1-V1",
            vendor_firmware="1.0.9",
            config_schema="HH-CONFIG-v1",
            launcher_version="1.0.0",
        )
        is result["manifest"]
    )


def test_compacted_address_runtime_executes_the_reviewed_exchange(tmp_path, monkeypatch):
    from huahai_iot.sensor_diagnostic import crc16

    bundle = builder.build_bundle(tmp_path / "bundle", source_root=ROOT)
    app_dir = bundle["app_dir"]
    monkeypatch.syspath_prepend(str(app_dir))
    monkeypatch.delitem(sys.modules, "template_codec", raising=False)
    packed = importlib.util.spec_from_file_location("_packed_address_scheduler", app_dir / "scheduler.py")
    module = importlib.util.module_from_spec(packed)
    packed.loader.exec_module(module)
    probe = bytes.fromhex("030302011e")
    frames = [bytes.fromhex(value) for value in (
        "fa030200019c50", "fa06006400039d9f", "fa030200031d91",
    )] + [probe + crc16(probe)]

    class UART:
        pending = b""

        def any(self):
            return len(self.pending)

        def read(self, size):
            value, self.pending = self.pending[:size], self.pending[size:]
            return value

        def write(self, raw):
            self.pending = frames.pop(0)
            return len(raw)

    class Clock:
        value = 0

        def ticks_ms(self):
            return self.value

        def ticks_diff(self, now, before):
            return now - before

        def sleep_ms(self, milliseconds):
            self.value += milliseconds

    scheduler = module.SerialScheduler(UART(), Clock(), [], bus_id="rs485-1")
    status, before, echo, after, measured, attempted, error = scheduler.address_change(
        "rs485-1", "LD758C_ID_0064_V1", 1, 3,
    )
    assert (status, attempted, error) == ("APPLIED", True, None)
    assert before.hex() == "fa030200019c50"
    assert echo.hex() == "fa06006400039d9f"
    assert after.hex() == "fa030200031d91"
    assert measured == probe + crc16(probe)


def test_bundle_does_not_include_private_configuration_or_overwrite_existing_output(tmp_path):
    result = builder.build_bundle(tmp_path / "bundle", source_root=ROOT)
    text = "\n".join(path.read_text(errors="ignore") for path in result["output_dir"].rglob("*.py"))
    assert 'CONTROL_KEY_HEX = ""' in text
    assert "device_config.py" not in {path.name for path in result["output_dir"].rglob("*")}
    with pytest.raises(builder.BundleError, match="OUTPUT_DIRECTORY_NOT_EMPTY"):
        builder.build_bundle(tmp_path / "bundle", source_root=ROOT)


def test_bundle_source_missing_fails_without_partial_release_claim(tmp_path):
    source = tmp_path / "source"
    (source / "firmware/ed1_v2").mkdir(parents=True)
    for name in builder.PACKAGE_FILES[:-1]:
        (source / "firmware/ed1_v2" / name).write_bytes(b"x")
    with pytest.raises(builder.BundleError, match="SOURCE_NOT_REGULAR"):
        builder.build_bundle(tmp_path / "bundle", source_root=source)


def test_firmware_sources_use_vendor_portable_helpers_not_cpython_only_conveniences():
    for name in (
        "control_runtime.py",
        "config_store.py",
        "scheduler.py",
        "app_slots.py",
        "application.py",
        "mqtt_outbox.py",
        "main.py",
    ):
        source = (ROOT / "firmware/ed1_v2" / name).read_text()
        assert "import stat" not in source
        assert "os.makedirs" not in source
        assert ".hexdigest(" not in source
        assert "sort_keys=" not in source


def test_root_main_dunder_main_bootstraps_slot_and_starts_injected_runtime(tmp_path, capsys):
    result = builder.build_bundle(tmp_path / "bundle", source_root=ROOT)
    device_root = tmp_path / "device"
    candidate = device_root / "apps" / "candidate"
    candidate.mkdir(parents=True)
    shutil.copytree(result["output_dir"] / "apps" / "candidate", candidate, dirs_exist_ok=True)
    (device_root / "manifest.json").write_bytes(result["manifest_raw"])

    config = types.SimpleNamespace(
        NODE_ID="node-main",
        BOOT_ID="boot-main",
        HARDWARE="ED1-V1",
        VENDOR_FIRMWARE="1.0.9",
        LAUNCHER_VERSION="1.0.0",
        CONFIG_SCHEMA="HH-CONFIG-v1",
        CONTROL_EPOCH=1,
        CONTROL_KEY_HEX="00" * 32,
        UPLOAD_ENABLED=True,
        WIFI_SSID="test-wifi",
        WIFI_PASSWORD="test-password",
        MQTT_HOST="iot-admin.huahainongke.com",
        MQTT_PORT=8883,
        MQTT_CLIENT_ID="node-main-client",
        MQTT_USERNAME="node-main-user",
        MQTT_PASSWORD="node-main-password",
        RELEASE_ORIGIN="https://iot-admin.huahainongke.com",
        CA_FILE="isrgrootx1.pem",
        APP_VERSION="2.0.0",
        UART_BUS_ID="rs485-1",
        UART_BAUDRATE=9600,
        UART_DATA_BITS=8,
        UART_PARITY="N",
        UART_STOP_BITS=1,
        APP_ROOT=str(device_root),
        APP_BUNDLE_MANIFEST_PATH=str(device_root / "manifest.json"),
        APP_BUNDLE_SOURCE_DIR=str(candidate),
        SUPPORT_PATH=str(device_root / "support"),
        CONFIG_STATE_DIR=str(device_root / "state" / "config"),
        TELEMETRY_QUEUE_PATH=str(device_root / "state" / "telemetry-v2.json"),
        TEST_ITERATIONS=1,
    )
    config.validate = lambda: True

    class Clock:
        def __init__(self):
            self.tick = 0

        def ticks_ms(self):
            return self.tick

        def ticks_diff(self, current, previous):
            return current - previous

        def sleep_ms(self, amount):
            self.tick += amount

        def gmtime(self, _seconds):
            return (1970,)

        def time(self):
            return 1800000000

    class UART:
        def any(self):
            return 0

        def read(self, _size):
            return None

        def write(self, value):
            return len(value)

    class Client:
        def __init__(self):
            self.connected = False
            self.subscriptions = []
            self.published = []

        def set_callback(self, callback):
            self.callback = callback

        def connect(self):
            self.connected = True

        def subscribe(self, topic, qos):
            self.subscriptions.append((topic, qos))

        def check_msg(self):
            return None

        def publish(self, topic, payload, *, retain, qos):
            self.published.append((topic, payload, retain, qos))

    fake_wifi = types.ModuleType("wifi_runtime")
    clients = []

    class TLSClient(Client):
        def __init__(self, *args, **kwargs):
            super().__init__()
            clients.append(self)

    fake_wifi.Client = TLSClient
    fake_wifi.VerifiedContext = lambda: object()
    fake_network = types.ModuleType("network")
    fake_network.STA_IF = 0

    class WLAN:
        def __init__(self, _interface):
            self.connected = True

        def active(self, _enabled):
            pass

        def isconnected(self):
            return self.connected

        def disconnect(self):
            self.connected = False

        def connect(self, _ssid, _password):
            self.connected = True

    fake_network.WLAN = WLAN
    fake_time = types.ModuleType("time")
    fake_time.tick = 0
    fake_time.ticks_ms = lambda: fake_time.tick
    fake_time.ticks_diff = lambda current, previous: current - previous
    fake_time.sleep_ms = lambda amount: setattr(fake_time, "tick", fake_time.tick + amount)
    fake_time.gmtime = lambda seconds=None: (1970,) if seconds == 0 else (2026,)
    fake_time.time = lambda: 1800000000
    fake_ntptime = types.ModuleType("ntptime")
    fake_ntptime.timeout = 5
    fake_ntptime.host = None
    fake_ntptime.settime = lambda: None
    fake_machine = types.ModuleType("machine")
    fake_machine.UART = lambda *args, **kwargs: UART()
    original_modules = {
        name: sys.modules.get(name)
        for name in (
            "device_config",
            "wifi_runtime",
            "machine",
            "application",
            "config_store",
            "mqtt_outbox",
            "scheduler",
            "control_runtime",
            "network_runtime",
            "network",
            "time",
            "ntptime",
        )
    }
    sys.modules["device_config"] = config
    sys.modules["wifi_runtime"] = fake_wifi
    sys.modules["machine"] = fake_machine
    sys.modules["network"] = fake_network
    sys.modules["time"] = fake_time
    sys.modules["ntptime"] = fake_ntptime
    for name in (
        "application",
        "config_store",
        "mqtt_outbox",
        "scheduler",
        "control_runtime",
        "network_runtime",
    ):
        sys.modules.pop(name, None)
    try:
        runpy.run_path(str(result["root_dir"] / "main.py"), run_name="__main__")
    finally:
        for name, original in original_modules.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original
    output = capsys.readouterr().out
    assert "application" in output and clients
    assert clients[0].connected is True
    assert any(topic.endswith(b"/hello") for topic, *_ in clients[0].published)


def test_local_trial_health_promotes_without_cloud_confirmation():
    class Manager:
        def __init__(self):
            self.calls = []

        def mark_healthy(self):
            self.calls.append("HEALTHY")
            return {"status": "HEALTHY"}

        def trial_failure(self, reason):
            self.calls.append(reason)
            return {"status": "ROLLED_BACK"}

    manager = Manager()
    assert main_module.trial_health(manager, True, False) == {"status": "HEALTHY"}
    assert manager.calls == ["HEALTHY"]


def test_root_launcher_rehashes_selected_slot_before_import(tmp_path, monkeypatch):
    root = tmp_path / "device"
    active = root / "apps" / "A"
    active.mkdir(parents=True)
    (active / "application.py").write_text("def run(**kwargs):\n    return {'started': 'verified'}\n")
    state = {
        "generation": 4,
        "status": "HEALTHY",
        "active_slot": "A",
        "active_version": "1.0.0",
        "active_package_sha256": "a" * 64,
        "pending_slot": None,
    }

    class Manager:
        def __init__(self):
            self.calls = []

        def state(self):
            return dict(state)

        def verify_slot(self, slot, version, package_sha256):
            self.calls.append((slot, version, package_sha256))

    manager = Manager()
    monkeypatch.setattr(main_module, "_manager", lambda *args, **kwargs: manager)
    config = types.SimpleNamespace(
        NODE_ID="node-main",
        APP_ROOT=str(root),
        UPLOAD_ENABLED=True,
        SUPPORT_PATH=str(root / "support"),
        TEST_ITERATIONS=1,
        validate=lambda: True,
    )
    previous = sys.modules.pop("application", None)
    try:
        result = main_module.run(root=str(root), runtime=types.SimpleNamespace(), config=config)
    finally:
        sys.modules.pop("application", None)
        if previous is not None:
            sys.modules["application"] = previous
    assert result == {"started": "verified"}
    assert manager.calls == [("A", "1.0.0", "a" * 64)]


def test_root_launcher_reselects_active_slot_after_exhausted_trial(tmp_path, monkeypatch):
    root = tmp_path / "device"
    active = root / "apps" / "A"
    pending = root / "apps" / "B"
    active.mkdir(parents=True)
    pending.mkdir(parents=True)
    (active / "application.py").write_text("def run(**kwargs):\n    return {'started': 'active'}\n")
    (pending / "application.py").write_text("raise RuntimeError('pending candidate must not import')\n")

    initial = {
        "generation": 4,
        "status": "TRIAL_BOOT",
        "active_slot": "A",
        "pending_slot": "B",
    }
    rolled_back = {
        "generation": 5,
        "status": "ROLLED_BACK",
        "active_slot": "A",
        "pending_slot": None,
    }

    class Manager:
        def __init__(self):
            self.calls = []

        def state(self):
            self.calls.append("state")
            return dict(initial)

        def trial_boot(self):
            self.calls.append("trial_boot")
            return dict(rolled_back)

    manager = Manager()
    monkeypatch.setattr(main_module, "_manager", lambda *args, **kwargs: manager)
    config = types.SimpleNamespace(
        NODE_ID="node-main",
        APP_ROOT=str(root),
        UPLOAD_ENABLED=True,
        SUPPORT_PATH=str(root / "support"),
        TEST_ITERATIONS=1,
    )
    config.validate = lambda: True
    runtime = types.SimpleNamespace(reboot=None)
    previous = sys.modules.pop("application", None)
    try:
        result = main_module.run(root=str(root), runtime=runtime, config=config, iterations=1)
    finally:
        sys.modules.pop("application", None)
        if previous is not None:
            sys.modules["application"] = previous
    assert result == {"started": "active"}
    assert manager.calls == ["state", "trial_boot"]


def test_root_launcher_reverts_corrupt_pending_slot_and_starts_verified_active(
    tmp_path,
    monkeypatch,
):
    sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
    from app_slots import AppSlots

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
        raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return manifest, raw

    old_payload = b"def run(**kwargs):\n    return {'started': 'A'}\n"
    bad_payload = b"raise RuntimeError('B must never import')\n"
    old_manifest, old_raw = make_package("1.0.0", old_payload)
    bad_manifest, bad_raw = make_package("2.0.0", bad_payload)

    class Transport:
        def __init__(self, payload):
            self.payload = payload

        def fetch(self, _path):
            return self.payload

    manager = AppSlots(
        str(tmp_path / "device"),
        Transport(old_payload),
        hardware="ED1-V1",
        vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1",
        launcher_version="1.0.0",
    )
    manager.install(old_manifest, manifest_raw=old_raw)
    manager.trial_boot()
    manager.mark_healthy()
    manager.transport = Transport(bad_payload)
    manager.install(bad_manifest, manifest_raw=bad_raw)
    manager.trial_boot()
    pending_path = Path(manager.root) / "apps" / "B" / "application.py"
    pending_path.write_bytes(b"tampered candidate\n")

    monkeypatch.setattr(main_module, "_manager", lambda *args, **kwargs: manager)
    config = types.SimpleNamespace(
        NODE_ID="node-main",
        APP_ROOT=str(tmp_path / "device"),
        UPLOAD_ENABLED=True,
        SUPPORT_PATH=str(tmp_path / "device" / "support"),
        TEST_ITERATIONS=1,
        validate=lambda: True,
    )
    previous = sys.modules.pop("application", None)
    try:
        result = main_module.run(
            root=str(tmp_path / "device"),
            runtime=types.SimpleNamespace(),
            config=config,
            iterations=1,
        )
    finally:
        sys.modules.pop("application", None)
        if previous is not None:
            sys.modules["application"] = previous
    assert result == {"started": "A"}
    assert manager.state()["status"] == "ROLLED_BACK"
    assert manager.state()["active_slot"] == "A"
    assert manager.state()["pending_slot"] is None


def test_root_launcher_reboots_after_durable_startup_rollback_then_reloads_old_once(tmp_path, monkeypatch):
    root = tmp_path / "device"
    active = root / "apps" / "A"
    pending = root / "apps" / "B"
    active.mkdir(parents=True)
    pending.mkdir(parents=True)
    (active / "application.py").write_text(
        "def run(**kwargs):\n    return {'started': 'old-after-rollback'}\n"
    )
    (pending / "application.py").write_text("raise RuntimeError('candidate startup fault')\n")

    trial_state = {
        "generation": 4,
        "status": "TRIAL_BOOT",
        "active_slot": "A",
        "pending_slot": "B",
    }
    rolled_state = {
        "generation": 5,
        "status": "ROLLED_BACK",
        "active_slot": "A",
        "pending_slot": None,
    }

    class Manager:
        def __init__(self):
            self.calls = []

        def state(self):
            self.calls.append("state")
            return dict(trial_state)

        def trial_boot(self):
            self.calls.append("trial_boot")
            return dict(trial_state)

        def trial_failure(self, reason):
            self.calls.append(reason)
            return dict(rolled_state)

    manager = Manager()
    monkeypatch.setattr(main_module, "_manager", lambda *args, **kwargs: manager)
    resets = []
    config = types.SimpleNamespace(
        NODE_ID="node-main",
        APP_ROOT=str(root),
        UPLOAD_ENABLED=True,
        SUPPORT_PATH=str(root / "support"),
        TEST_ITERATIONS=1,
    )
    config.validate = lambda: True
    runtime = types.SimpleNamespace(reboot=lambda: resets.append("reset"))
    # The healthy slot can already be on sys.path from an earlier run. The
    # launcher must move it ahead of B when falling back, not just leave it.
    monkeypatch.syspath_prepend(str(active))
    previous = sys.modules.pop("application", None)
    try:
        result = main_module.run(root=str(root), runtime=runtime, config=config, iterations=1)
    finally:
        sys.modules.pop("application", None)
        if previous is not None:
            sys.modules["application"] = previous
    assert result == {"started": "old-after-rollback"}
    assert resets == ["reset"]
    assert manager.calls == ["state", "trial_boot", "state", "APPLICATION_START_FAILED"]


def test_fallback_does_not_reuse_runtime_constructed_by_failed_candidate(tmp_path, monkeypatch):
    root = tmp_path / "device"
    active, pending = root / "apps/A", root / "apps/B"
    active.mkdir(parents=True)
    pending.mkdir(parents=True)
    (active / "application.py").write_text(
        "from types import SimpleNamespace\n"
        "def _build_runtime(config): return SimpleNamespace(tag='healthy')\n"
        "def run(**kwargs): return kwargs['runtime'].tag\n"
    )
    (pending / "application.py").write_text(
        "from types import SimpleNamespace\n"
        "def _build_runtime(config): return SimpleNamespace(tag='failed')\n"
        "def run(**kwargs): raise RuntimeError('startup failed')\n"
    )
    trial = {"generation": 4, "status": "TRIAL_BOOT", "active_slot": "A", "pending_slot": "B"}
    manager = types.SimpleNamespace(
        state=lambda: dict(trial),
        trial_boot=lambda: dict(trial),
        trial_failure=lambda _: {**trial, "generation": 5, "status": "ROLLED_BACK", "pending_slot": None},
    )
    monkeypatch.setattr(main_module, "_manager", lambda *a, **kw: manager)
    monkeypatch.setattr(main_module, "_device_reboot", lambda _: None)
    monkeypatch.syspath_prepend(str(active))
    config = types.SimpleNamespace(APP_ROOT=str(root), UPLOAD_ENABLED=True, validate=lambda: True)
    previous = sys.modules.pop("application", None)
    try:
        assert main_module.run(root=str(root), config=config, iterations=1) == "healthy"
    finally:
        sys.modules.pop("application", None)
        if previous is not None:
            sys.modules["application"] = previous


def test_root_launcher_reboots_after_nonterminal_startup_failure_without_repl(tmp_path, monkeypatch):
    root = tmp_path / "device"
    (root / "apps" / "B").mkdir(parents=True)
    (root / "apps" / "B" / "application.py").write_text("raise RuntimeError('candidate startup fault')\n")
    trial_state = {
        "generation": 4,
        "status": "TRIAL_BOOT",
        "active_slot": "A",
        "pending_slot": "B",
    }
    retry_state = {
        "generation": 5,
        "status": "TRIAL_READY",
        "active_slot": "A",
        "pending_slot": "B",
    }

    class Manager:
        def state(self):
            return dict(trial_state)

        def trial_boot(self):
            return dict(trial_state)

        def trial_failure(self, reason):
            assert reason == "APPLICATION_START_FAILED"
            return dict(retry_state)

    manager = Manager()
    monkeypatch.setattr(main_module, "_manager", lambda *args, **kwargs: manager)
    resets = []
    config = types.SimpleNamespace(
        NODE_ID="node-main",
        APP_ROOT=str(root),
        UPLOAD_ENABLED=True,
        SUPPORT_PATH=str(root / "support"),
        TEST_ITERATIONS=1,
    )
    config.validate = lambda: True
    runtime = types.SimpleNamespace(reboot=lambda: resets.append("reset"))
    previous = sys.modules.pop("application", None)
    try:
        result = main_module.run(root=str(root), runtime=runtime, config=config, iterations=1)
    finally:
        sys.modules.pop("application", None)
        if previous is not None:
            sys.modules["application"] = previous
    assert result == "RECOVERY_TRIAL_REBOOT_REQUIRED"
    assert resets == ["reset"]


def test_root_launcher_never_rebootstraps_nonpristine_empty_state(tmp_path, monkeypatch):
    class Manager:
        def state(self):
            return {
                "generation": 2,
                "status": "EMPTY",
                "active_slot": None,
                "pending_slot": None,
            }

        def bootstrap(self, *_args, **_kwargs):
            raise AssertionError("recovery state must not bootstrap repeatedly")

    manager = Manager()
    monkeypatch.setattr(main_module, "_manager", lambda *args, **kwargs: manager)
    config = types.SimpleNamespace(
        NODE_ID="node-main",
        APP_ROOT=str(tmp_path),
        UPLOAD_ENABLED=True,
    )
    config.validate = lambda: True
    assert (
        main_module.run(root=str(tmp_path), runtime=object(), config=config)
        == "RECOVERY_NO_VALID_APPLICATION_SLOT"
    )


CAMERA_FILES = {"camera_store.py", "camera_dahua.py", "camera_hw.py", "camera_uplink.py", "camera_worker.py",
                "camera_ptz.py"}


def test_bundles_have_expected_files_and_size(tmp_path):
    _build_both(tmp_path)


def _build_both(tmp_path):
    def build(hardware, vendor_firmware, **options):
        result = builder.build_bundle(
            tmp_path / hardware, target_hardware=hardware, vendor_firmware_min=vendor_firmware,
            vendor_firmware_max=vendor_firmware, **options
        )
        manifest = result["manifest"]
        assert manifest["target_hardware"] == hardware
        assert manifest["vendor_firmware_min"] == manifest["vendor_firmware_max"] == vendor_firmware
        return result, manifest["total_size"], {item["path"] for item in manifest["files"]}

    multi = {"board_ed2.py", "multi_bus.py", "segment_outbox.py", "net_link.py",
             "net_switch.py"} | CAMERA_FILES
    ed1, ed1_size, ed1_paths = build("ED1-V2", "2.1.6")
    ed2, ed2_size, ed2_paths = build("ED2-V1", "0.1.1", config_template="config.v2.example.py")
    assert ed1_size <= 131072 and ed1_paths == set(builder.PACKAGE_FILES)
    assert ed2_size <= 256144 and ed2_paths == set(builder.PACKAGE_FILES) | multi
    firmware = ROOT / "firmware/ed1_v2"
    old = (firmware / "config.example.py").read_bytes()
    assert hashlib.sha256(old).hexdigest().startswith("c84b28713b55")
    assert (ed1["root_dir"] / "config.example.py").read_bytes() == old
    assert (ed2["root_dir"] / "config.example.py").read_bytes() == (
        firmware / "config.v2.example.py"
    ).read_bytes()
    assert not (ed2["root_dir"] / "config.v2.example.py").exists()
    return ed1, ed2


def test_camera_files_only_in_ed2_package(tmp_path):
    ed1, ed2 = _build_both(tmp_path)
    camera = CAMERA_FILES
    ed2_files = {item["path"]: item["size"] for item in ed2["manifest"]["files"]}
    assert camera <= set(ed2_files)
    # 体积上限：单文件压缩后 ≤64KB，ED2 整包 ≤256KB，ED1 整包 ≤128KB；打印余量方便发版时记录
    ed1_files = {item["path"]: item["size"] for item in ed1["manifest"]["files"]}
    assert not [path for path in ed1_files if path.startswith("camera_")]
    app_room = 65536 - ed2_files["application.py"]
    ed2_room = 262144 - sum(ed2_files.values())
    ed1_room = 131072 - sum(ed1_files.values())
    print("SIZE_HEADROOM application.py", app_room, "ED2", ed2_room, "ED1", ed1_room)
    assert app_room >= 0, "application.py 压缩后超过 64KB"
    assert all(size <= 65536 for size in ed2_files.values())
    assert ed2_room >= 0, "ED2 整包超过 256KB"
    # application.py、control_runtime.py 两个型号共用，ED1 余量已经很小，改它们要先腾地方
    assert ed1_room >= 0, "ED1 整包超过 128KB，余量 %d 字节" % ed1_room
    # 相机模块要在换程序槽时清掉，不然同一次开机里会读到旧槽的
    main_source = (ROOT / "firmware/ed1_v2/main.py").read_text()
    assert all(f'"{path[:-3]}",' in main_source for path in camera)


def test_bundle_includes_camera_ptz(tmp_path):
    _ed1, ed2 = _build_both(tmp_path)
    assert "camera_ptz.py" in {item["path"] for item in ed2["manifest"]["files"]}


def test_ed1_bundle_grows_by_one_line_only(tmp_path):
    """联网切换对 ED1 只多 application.py 里那一行；去掉它再打一次，别的文件一个字节不差。"""
    text = (ROOT / "firmware/ed1_v2/application.py").read_text()
    lines = [line for line in text.splitlines(True) if "scheduler.app = app" in line]
    assert len(lines) == 1
    for name in ("ed1_v1", "ed1_v2"):
        shutil.copytree(ROOT / "firmware" / name, tmp_path / "source/firmware" / name)
    source = tmp_path / "source/firmware/ed1_v2/application.py"
    source.write_text(text.replace(lines[0], ""))
    files = []
    for number, root in enumerate((ROOT, tmp_path / "source")):
        result = builder.build_bundle(tmp_path / str(number), source_root=root, target_hardware="ED1-V2",
                                      vendor_firmware_min="2.1.6", vendor_firmware_max="2.1.6")
        files.append({item["path"]: item for item in result["manifest"]["files"]})
        assert result["manifest"]["total_size"] <= 131072
    new, old = files
    assert new.keys() == old.keys()
    assert [path for path in new if new[path] != old[path]] == ["application.py"]
    assert 0 < new["application.py"]["size"] - old["application.py"]["size"] <= 40


def test_unknown_model_is_not_packaged(tmp_path):
    with pytest.raises(builder.BundleError, match="TARGET_HARDWARE_UNSUPPORTED"):
        builder.build_bundle(tmp_path / "bundle", target_hardware="ED3-V1")
    assert not (tmp_path / "bundle").exists()


def test_new_model_refuses_old_config_template(tmp_path):
    with pytest.raises(builder.BundleError, match="CONFIG_TEMPLATE_UNSUPPORTED"):
        builder.build_bundle(tmp_path / "bundle", target_hardware="ED2-V1")
    assert not (tmp_path / "bundle").exists()


def test_bundle_command_line_selects_model(tmp_path):
    builder.main([
        str(tmp_path / "bundle"), "--version", "2.3.0", "--target-hardware", "ED2-V1",
        "--vendor-firmware", "0.1.1", "--config-template", "config.v2.example.py",
    ])
    manifest = json.loads((tmp_path / "bundle/manifest.json").read_bytes())
    assert (manifest["version"], manifest["target_hardware"]) == ("2.3.0", "ED2-V1")
    assert manifest["vendor_firmware_min"] == manifest["vendor_firmware_max"] == "0.1.1"
