import ast
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "firmware/ed1_v2"))
spec = importlib.util.spec_from_file_location("app_slots", ROOT / "firmware/ed1_v2/app_slots.py")
slots = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slots)


def package(files=None, version="v1"):
    files = files or {"application.py": b"print('candidate')\n", "scheduler.py": b"# scheduler\n"}
    entries = [
        {"path": path, "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        for path, payload in files.items()
    ]
    return {
        "schema": slots.PACKAGE_SCHEMA,
        "version": version,
        "target_hardware": "ED1-V1",
        "vendor_firmware_min": "1.0.0",
        "vendor_firmware_max": "2.0.0",
        "config_schema_min": "HH-CONFIG-v1",
        "config_schema_max": "HH-CONFIG-v1",
        "min_launcher_version": "1.0.0",
        "files": entries,
        "total_size": sum(item["size"] for item in entries),
    }, files


class Transport:
    def __init__(self, files):
        self.files = files
        self.paths = []

    def fetch(self, path):
        self.paths.append(path)
        return self.files[path]


def manager(tmp_path, files=None):
    manifest, files = package(files)
    transport = Transport(files)
    value = slots.AppSlots(
        str(tmp_path / "runtime"), transport,
        hardware="ED1-V1", vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    return value, manifest, files, transport


def install(value, manifest):
    raw = slots._portable_json(manifest).encode("utf-8")
    return value.install(manifest, manifest_raw=raw)


def test_manifest_and_relative_python_allowlist_are_strict():
    manifest, _ = package()
    assert slots.validate_manifest(
        manifest, hardware="ED1-V1", vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    ) is manifest
    for path in ("/application.py", "../escape.py", "a/../../escape.py", "application.txt",
                 "main.py", "boot.py", "factory.py", "credentials.py", "queue.py",
                 "bad\\path.py", ".hidden.py"):
        with pytest.raises(slots.AppSlotsError):
            slots.validate_package_path(path)
    with pytest.raises(slots.AppSlotsError, match="INVALID_MANIFEST_FIELDS"):
        slots.validate_manifest(dict(manifest, expression="raw + 1"))


def test_manifest_requires_verified_hardware_firmware_schema_and_launcher_context():
    manifest, _ = package()
    contexts = [
        {"hardware": "other"},
        {"vendor_firmware": "3.0.0"},
        {"config_schema": "HH-CONFIG-v2"},
        {"launcher_version": "0.9.0"},
    ]
    for context in contexts:
        kwargs = {
            "hardware": "ED1-V1",
            "vendor_firmware": "1.5.0",
            "config_schema": "HH-CONFIG-v1",
            "launcher_version": "1.0.0",
        }
        kwargs.update(context)
        with pytest.raises(slots.AppSlotsError):
            slots.validate_manifest(manifest, **kwargs)
    with pytest.raises(slots.AppSlotsError, match="COMPATIBILITY_CONTEXT_REQUIRED"):
        slots.validate_manifest(manifest)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.update(total_size=value["total_size"] + 1),
        lambda value: value["files"].append({"path": "application.py", "size": 0, "sha256": "0" * 64}),
        lambda value: value["files"][0].update(path="README.md"),
        lambda value: value["files"][0].update(size=True),
        lambda value: value["files"][0].update(sha256="A" * 64),
        lambda value: value.update(files=[]),
    ],
)
def test_manifest_sizes_hashes_paths_and_counts_are_rejected(mutate):
    manifest, _ = package()
    candidate = json.loads(json.dumps(manifest))
    mutate(candidate)
    with pytest.raises(slots.AppSlotsError):
        slots.validate_manifest(candidate)


def test_fixed_origin_transport_receives_only_origin_and_relative_path(tmp_path):
    manifest, files = package()
    calls = []

    def fetch(origin, path):
        calls.append((origin, path))
        return files[path]

    transport = slots.FixedOriginTransport("https://release.example/apps", fetch)
    value = slots.AppSlots(
        str(tmp_path / "runtime"), transport,
        hardware="ED1-V1", vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    install(value, manifest)
    assert calls == [
        ("https://release.example/apps", "application.py"),
        ("https://release.example/apps", "scheduler.py"),
    ]


def test_network_style_slot_transport_receives_exact_fixed_release_file_path(tmp_path):
    manifest, files = package({"application.py": b"candidate\n"})

    class NetworkDownload:
        runtime = object()

        def __init__(self):
            self.calls = []

        def fetch(self, path, grant=None):
            self.calls.append((path, grant))
            assert path == (
                "/api/iot/control/v1/devices/node-1/app-releases/v1/files/application.py"
            )
            return files["application.py"]

    transport = NetworkDownload()
    value = slots.AppSlots(
        str(tmp_path / "runtime"), transport, node_id="node-1",
        hardware="ED1-V1", vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    install(value, manifest)
    assert transport.calls == [(
        "/api/iot/control/v1/devices/node-1/app-releases/v1/files/application.py",
        None,
    )]


def test_duplicate_release_install_is_idempotent_and_does_not_reset_trial_attempts(tmp_path):
    value, manifest, _, transport = manager(tmp_path)
    install(value, manifest)
    first = value.trial_boot()
    calls_before = list(transport.paths)
    duplicate = install(value, manifest)
    assert duplicate == first
    assert value.state() == first
    assert transport.paths == calls_before


def test_install_stages_inactive_slot_and_preserves_protected_root_files(tmp_path):
    value, manifest, files, transport = manager(tmp_path)
    root = Path(value.root)
    root.mkdir()
    protected = {
        "main.py": b"stable launcher",
        "boot.py": b"vendor boot",
        "factory.py": b"factory",
        "credentials.bin": b"secret outside package",
        "telemetry-queue.json": b"queue",
    }
    for name, content in protected.items():
        (root / name).write_bytes(content)
    state = install(value, manifest)
    assert state["active_slot"] is None
    assert state["pending_slot"] == "A"
    assert state["status"] == "TRIAL_READY"
    assert (root / "apps/A/application.py").read_bytes() == files["application.py"]
    assert (root / "apps/A/scheduler.py").read_bytes() == files["scheduler.py"]
    for name, content in protected.items():
        assert (root / name).read_bytes() == content
    assert transport.paths == ["application.py", "scheduler.py"]


def test_managed_slot_keeps_exact_manifest_and_rehashes_files_before_use(tmp_path):
    value, manifest, files, _ = manager(tmp_path)
    install(value, manifest)
    raw = slots._portable_json(manifest).encode("utf-8")
    metadata = Path(value.root) / "apps" / "A" / slots.SLOT_MANIFEST_NAME
    assert metadata.read_bytes() == raw
    verified = value.verify_slot("A", "v1", slots.manifest_sha256(raw))
    assert verified["version"] == "v1"
    assert verified["package_sha256"] == slots.manifest_sha256(raw)

    # A parsed manifest that differs from the state fingerprint must not be
    # accepted merely because its listed files still happen to be present.
    metadata.write_bytes(raw.replace(b'"version":"v1"', b'"version":"v2"'))
    with pytest.raises(slots.AppSlotsError, match="SLOT_MANIFEST_MISMATCH"):
        value.verify_slot("A", "v1", slots.manifest_sha256(raw))
    # State inspection remains lightweight so the launcher can durably clear a
    # bad pending candidate instead of stranding a box in recovery.
    assert value.state()["pending_slot"] == "A"
    assert value.trial_boot()["status"] == "EMPTY"


def test_retry_cleans_only_matching_managed_staging_and_preserves_unknown_tree(tmp_path):
    value, first_manifest, _, _ = manager(tmp_path)
    install(value, first_manifest)
    value.trial_boot()
    value.mark_healthy()
    second_manifest, second_files = package({"application.py": b"v2\n"}, version="v2")
    raw = slots._portable_json(second_manifest).encode("utf-8")
    staging = Path(value.root) / "apps" / ".B.staging"
    staging.mkdir(parents=True)
    (staging / slots.SLOT_MANIFEST_NAME).write_bytes(raw)
    (staging / "application.py").write_bytes(b"partial")
    value.transport = Transport(second_files)
    state = install(value, second_manifest)
    assert state["pending_slot"] == "B"
    assert not staging.exists()
    assert (Path(value.root) / "apps" / "B" / "application.py").read_bytes() == b"v2\n"

    other, first_manifest, _, _ = manager(tmp_path / "untrusted")
    install(other, first_manifest)
    other.trial_boot()
    other.mark_healthy()
    second_manifest, second_files = package({"application.py": b"v2\n"}, version="v2")
    other.transport = Transport(second_files)
    unknown = Path(other.root) / "apps" / ".B.staging"
    unknown.mkdir(parents=True)
    user_file = unknown / "operator-note.txt"
    user_file.write_bytes(b"preserve")
    with pytest.raises(slots.AppSlotsError, match="STAGING_UNTRUSTED"):
        install(other, second_manifest)
    assert user_file.read_bytes() == b"preserve"


def test_power_cut_after_inactive_replace_cannot_make_old_rollback_load_new_code(
    tmp_path, monkeypatch,
):
    value, manifest1, _, _ = manager(tmp_path)
    install(value, manifest1)
    value.trial_boot()
    value.mark_healthy()
    manifest2, files2 = package({"application.py": b"v2\n"}, version="v2")
    value.transport = Transport(files2)
    install(value, manifest2)
    value.trial_boot()
    value.mark_healthy()

    manifest3, files3 = package({"application.py": b"v3\n"}, version="v3")
    value.transport = Transport(files3)

    def power_cut(_next_state):
        raise OSError("power cut after slot rename")

    monkeypatch.setattr(value, "_write_state", power_cut)
    with pytest.raises(OSError, match="power cut"):
        install(value, manifest3)

    # The old state still says A/v2 is the previous healthy slot, while A now
    # contains the newly renamed v3 directory.  Startup may keep healthy B,
    # but rollback must verify A and refuse to execute the wrong package.
    fresh = slots.AppSlots(
        value.root, Transport({}), hardware="ED1-V1", vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    assert fresh.state()["active_slot"] == "B"
    with pytest.raises(slots.AppSlotsError, match="SLOT_MANIFEST_MISMATCH"):
        fresh.rollback()


def test_local_bundle_bootstrap_initializes_a_pending_slot_and_rejects_extra_files(tmp_path):
    value, manifest, files, _ = manager(tmp_path)
    source = Path(value.root) / "apps" / "candidate"
    source.mkdir(parents=True)
    for name, payload in files.items():
        (source / name).write_bytes(payload)
    raw = slots._portable_json(manifest).encode("utf-8")
    state = value.bootstrap(str(source), manifest, raw)
    assert state["pending_slot"] == "A"
    assert state["pending_package_sha256"] == slots.manifest_sha256(raw)
    assert (Path(value.root) / "apps/A/application.py").read_bytes() == files["application.py"]

    second, manifest2, files2, _ = manager(tmp_path / "second")
    source2 = Path(second.root) / "apps" / "candidate"
    source2.mkdir(parents=True)
    for name, payload in files2.items():
        (source2 / name).write_bytes(payload)
    (source2 / "unreviewed.py").write_bytes(b"not in manifest")
    with pytest.raises(slots.AppSlotsError, match="BOOTSTRAP_FILE_SET_MISMATCH"):
        second.bootstrap(str(source2), manifest2, slots._portable_json(manifest2).encode("utf-8"))


def test_trial_boot_health_and_second_version_keep_previous_for_rollback(tmp_path):
    value, manifest, _, _ = manager(tmp_path)
    install(value, manifest)
    trial = value.trial_boot()
    assert trial["status"] == "TRIAL_BOOT"
    healthy = value.mark_healthy()
    assert healthy["active_slot"] == "A"
    assert healthy["active_version"] == "v1"
    assert healthy["previous_slot"] is None

    manifest2, files2 = package({"application.py": b"v2\n"}, version="v2")
    value.transport = Transport(files2)
    staged = install(value, manifest2)
    assert staged["active_slot"] == "A"
    assert staged["pending_slot"] == "B"
    assert staged["previous_slot"] == "A"
    assert value.trial_failure("boot-failed")["trial_attempts"] == 1
    assert value.trial_boot()["trial_attempts"] == 2
    rolled = value.revert()
    assert rolled["active_slot"] == "A"
    assert rolled["active_version"] == "v1"
    assert rolled["pending_slot"] is None
    assert rolled["status"] == "ROLLED_BACK"


def test_trial_attempt_limit_reverts_without_promoting_candidate(tmp_path):
    value, manifest, _, _ = manager(tmp_path)
    install(value, manifest)
    value.trial_boot()
    value.trial_failure("import-failed")
    value.trial_boot()
    value.trial_failure("still-failed")
    value.trial_boot()
    final = value.trial_failure("third-failure")
    assert final["status"] == "EMPTY"
    assert final["active_slot"] is None
    assert final["pending_slot"] is None


def test_explicit_rollback_targets_previous_healthy_slot_as_new_trial(tmp_path):
    value, manifest, _, _ = manager(tmp_path)
    install(value, manifest)
    value.trial_boot()
    value.mark_healthy()
    manifest2, files2 = package({"application.py": b"v2\n"}, version="v2")
    value.transport = Transport(files2)
    install(value, manifest2)
    value.trial_boot()
    value.mark_healthy()
    rollback = value.rollback()
    assert rollback["active_slot"] == "B"
    assert rollback["active_version"] == "v2"
    assert rollback["pending_slot"] == "A"
    assert rollback["pending_version"] == "v1"
    assert rollback["previous_slot"] == "B"


def test_bad_download_hash_or_size_leaves_active_state_unchanged(tmp_path):
    value, manifest, _, _ = manager(tmp_path)
    install(value, manifest)
    value.trial_boot()
    value.mark_healthy()
    old = value.state()
    manifest2, files2 = package({"application.py": b"changed\n"}, version="v2")
    broken = Transport({"application.py": b"tampered"})
    value.transport = broken
    with pytest.raises(slots.AppSlotsError, match="PACKAGE_FILE_HASH_MISMATCH"):
        install(value, manifest2)
    assert value.state() == old


def test_install_checks_free_space_before_creating_release_directories(tmp_path, monkeypatch):
    value, manifest, _, _ = manager(tmp_path)
    root = Path(value.root)
    monkeypatch.setattr(slots.os, "statvfs", lambda _path: (4096, 4096, 1, 1, 1))
    with pytest.raises(slots.AppSlotsError, match="INSUFFICIENT_SPACE"):
        install(value, manifest)
    assert not root.exists()


def test_unknown_space_check_fails_closed_for_ota(tmp_path, monkeypatch):
    value, manifest, _, _ = manager(tmp_path)
    monkeypatch.delattr(slots.os, "statvfs", raising=False)
    with pytest.raises(slots.AppSlotsError, match="SPACE_CHECK_UNAVAILABLE"):
        install(value, manifest)


def test_state_write_failure_preserves_prior_state_and_does_not_touch_root_files(tmp_path, monkeypatch):
    value, manifest, _, _ = manager(tmp_path)
    install(value, manifest)
    value.trial_boot()
    old = value.state()
    def fail_rename(source, target):
        raise OSError("power cut")

    monkeypatch.setattr(value.state_store, "_rename", fail_rename)
    with pytest.raises(OSError, match="power cut"):
        value.mark_healthy()
    assert value.state() == old


def test_corrupt_state_is_not_treated_as_empty_and_symlink_paths_are_rejected(tmp_path):
    value, manifest, _, _ = manager(tmp_path)
    install(value, manifest)
    record = value.state_store.load()
    Path(value.state_store._paths[record["slot"]]).write_bytes(b"{broken")
    with pytest.raises(slots.AppSlotsError, match="NO_VALID_SLOT_STATE"):
        value.state()

    outside = tmp_path / "outside"
    outside.mkdir()
    link_root = tmp_path / "link-runtime"
    link_root.symlink_to(outside, target_is_directory=True)
    linked = slots.AppSlots(
        str(link_root), Transport({}), hardware="ED1-V1",
        vendor_firmware="1.5.0", config_schema="HH-CONFIG-v1",
        launcher_version="1.0.0",
    )
    with pytest.raises(slots.AppSlotsError, match="APP_ROOT_UNTRUSTED"):
        linked.install(manifest, manifest_raw=slots._portable_json(manifest).encode("utf-8"))


def test_package_manager_never_imports_or_runs_candidate_source():
    tree = ast.parse((ROOT / "firmware/ed1_v2/app_slots.py").read_text())
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "importlib" not in imported
    calls = [node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name)]
    assert "eval" not in calls
    assert "exec" not in calls


def sized_package(hardware, total):
    sizes = [65536] * (total // 65536) + [total % 65536]
    manifest, _ = package()
    manifest["target_hardware"] = hardware
    manifest["files"] = [
        {"path": f"part{index}.py", "size": size, "sha256": "0" * 64} for index, size in enumerate(sizes)
    ]
    manifest["total_size"] = total
    return manifest


@pytest.mark.parametrize("hardware,limit", [("ED1-V1", 131072), ("ED1-V2", 131072), ("ED2-V1", 262144),
                                            ("OTHER", 131072), (["ED2-V1"], 131072)])
def test_package_limit_by_model(hardware, limit):
    assert slots.package_limit(hardware) == limit
    if type(hardware) is not str:
        return
    context = {"hardware": hardware, "vendor_firmware": "1.5.0", "launcher_version": "1.0.0"}
    assert slots.validate_manifest(sized_package(hardware, limit), **context)
    with pytest.raises(slots.AppSlotsError, match="INVALID_TOTAL_SIZE"):
        slots.validate_manifest(sized_package(hardware, limit + 1), **context)
    understated = dict(sized_package(hardware, limit + 1), total_size=1)
    with pytest.raises(slots.AppSlotsError, match="PACKAGE_TOTAL_TOO_LARGE"):
        slots.validate_manifest(understated, **context)


@pytest.mark.parametrize("hardware,accepted", [("ED1-V1", False), ("ED2-V1", True)])
def test_slot_cache_limit_by_model(tmp_path, hardware, accepted):
    manifest, files = package()
    manifest["target_hardware"] = hardware
    value = slots.AppSlots(
        str(tmp_path / "runtime"), Transport(files), hardware=hardware, vendor_firmware="1.5.0",
        config_schema="HH-CONFIG-v1", launcher_version="1.0.0",
    )
    slot = install(value, manifest)["pending_slot"]
    cache = tmp_path / "runtime/apps" / slot / "__pycache__"
    cache.mkdir()
    (cache / "application.pyc").write_bytes(bytes(131073))
    if accepted:
        assert value.verify_slot(slot)["slot"] == slot
    else:
        with pytest.raises(slots.AppSlotsError, match="SLOT_CACHE_INVALID"):
            value.verify_slot(slot)
