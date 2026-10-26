import ast
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/install_weekly_runtime.py"
WATER = "src/huahai_iot_admin/screens.py"
MODULE = "src/huahai_iot_admin/screens_channels.py"
OLD = b"VERSION = 'old'\n"
NEW = b"VERSION = 'new'\n"
ADVICE = b"ADVICE = True\n"
OLD_CHANNEL = b"CHANNEL = 'old'\n"


def prepare(tmp_path, monkeypatch, mode, *, broken=False, fail_restart=False, corrupt=False):
    root, incoming, backup = [tmp_path / name for name in ("root", "incoming", "backup")]
    (root / Path(WATER).parent).mkdir(parents=True)
    (root / WATER).write_bytes(NEW if mode == "--rollback" else OLD)
    (root / MODULE).write_bytes(ADVICE if mode == "--rollback" else OLD_CHANNEL)
    files = {}
    for name, before, after in [(WATER, OLD, NEW), (MODULE, OLD_CHANNEL, ADVICE)]:
        staged = incoming / name
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(after)
        files[name] = {
            "before": hashlib.sha256(before).hexdigest() if before else None,
            "after": hashlib.sha256(after).hexdigest(),
            "size": len(after),
        }
    raw = json.dumps({"files": files, "guards": {}}).encode()
    incoming.mkdir(exist_ok=True)
    (incoming / "manifest.json").write_bytes(raw)
    if mode == "--rollback":
        backup.mkdir()
        (backup / "manifest.json").write_bytes(raw)
        (backup / "screens.py").write_bytes(b"corrupt" if corrupt else OLD)
        (backup / "screens_channels.py").write_bytes(OLD_CHANNEL)
    script_path = tmp_path / "installer.py"
    script_path.write_bytes(SCRIPT.read_bytes())
    replacements = {
        "/opt/huahai-iot-platform": str(root),
        "/data/releases/huahai-weekly-trend-20261026-r1/runtime": str(incoming),
        "/data/backups/huahai-weekly-trend-20261026-r1/runtime": str(backup),
        "/run/huahai-aquaculture-release.lock": str(tmp_path / "lock"),
        "@MANIFEST_SHA@": hashlib.sha256(raw).hexdigest(),
    }
    calls, ready_versions = [], []

    def fake_run(argv):
        calls.append(argv)
        if argv[1] == "is-active":
            return b"active\n"
        if argv[1] == "show":
            return b"123\n"
        if argv[1] == "restart" and fail_restart and (root / WATER).read_bytes() == NEW:
            raise RuntimeError("simulated new service failure")
        return b""

    def fake_ready():
        value = (root / WATER).read_bytes()
        ready_versions.append(value)
        if broken and value == NEW:
            raise RuntimeError("new service is not ready")

    class Rewrite(ast.NodeTransformer):
        def visit_Constant(self, node):
            if isinstance(node.value, str) and node.value in replacements:
                return ast.copy_location(ast.Constant(replacements[node.value]), node)
            return node

        def visit_FunctionDef(self, node):
            if node.name in ("run", "ready", "trusted"):
                arg = "argv" if node.name == "run" else "path" if node.name == "trusted" else ""
                return ast.parse(
                    "def " + node.name + "(" + arg + "):\n return fake_" + node.name + "(" + arg + ")"
                ).body[0]
            return self.generic_visit(node)

    tree = ast.fix_missing_locations(Rewrite().visit(ast.parse(SCRIPT.read_text())))
    monkeypatch.setattr(sys, "argv", [str(script_path), mode])
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda *args: None)
    monkeypatch.setattr(os, "fsync", lambda *args: None)

    def execute():
        exec(
            compile(tree, str(script_path), "exec"),
            {
                "__file__": str(script_path),
                "fake_run": fake_run,
                "fake_ready": fake_ready,
                "fake_trusted": lambda _: None,
            },
        )

    return root, backup, calls, ready_versions, execute


def test_cold_rollback_restores_old_source_before_readiness_even_if_new_service_is_broken(
    tmp_path, monkeypatch
):
    root, backup, calls, ready_versions, execute = prepare(tmp_path, monkeypatch, "--rollback", broken=True)
    with pytest.raises(SystemExit) as done:
        execute()
    assert done.value.code == 0
    assert (root / WATER).read_bytes() == OLD and (root / MODULE).read_bytes() == OLD_CHANNEL
    assert ready_versions == [OLD]
    assert ["systemctl", "restart", "huahai-iot-admin.service"] in calls


def test_corrupt_backup_refuses_before_any_runtime_file_is_changed(tmp_path, monkeypatch):
    root, backup, calls, ready_versions, execute = prepare(tmp_path, monkeypatch, "--rollback", corrupt=True)
    with pytest.raises(AssertionError):
        execute()
    assert (root / WATER).read_bytes() == NEW and (root / MODULE).read_bytes() == ADVICE
    assert not any(call[1] == "restart" for call in calls)


def test_dry_run_does_not_create_backup_or_change_runtime(tmp_path, monkeypatch):
    root, backup, calls, ready_versions, execute = prepare(tmp_path, monkeypatch, "--check")
    with pytest.raises(SystemExit) as done:
        execute()
    assert done.value.code == 0
    assert (
        (root / WATER).read_bytes() == OLD
        and (root / MODULE).read_bytes() == OLD_CHANNEL
        and not backup.exists()
    )


def test_failed_new_service_restores_old_files_and_keeps_backup(tmp_path, monkeypatch):
    root, backup, calls, ready_versions, execute = prepare(
        tmp_path, monkeypatch, "--apply", fail_restart=True
    )
    with pytest.raises(RuntimeError, match="simulated new service failure"):
        execute()
    assert (root / WATER).read_bytes() == OLD and (root / MODULE).read_bytes() == OLD_CHANNEL
    assert (backup / "screens.py").read_bytes() == OLD
    assert ready_versions[-1] == OLD


def test_readonly_guard_accepts_exact_existing_private_owner_and_rejects_permission_drift(tmp_path):
    import stat

    target = tmp_path / "private.env"
    target.write_bytes(b"not-a-real-secret")
    target.chmod(0o600)
    metadata = {
        str(p): {"uid": p.stat().st_uid, "gid": p.stat().st_gid, "mode": stat.S_IMODE(p.stat().st_mode)}
        for p in [target, *target.parents]
    }
    manifest = {
        "guards": {str(target): hashlib.sha256(target.read_bytes()).hexdigest()},
        "guard_metadata": metadata,
    }
    tree = ast.parse(SCRIPT.read_text())
    functions = [
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ("sha", "guards")
    ]
    namespace = {"manifest": manifest, "Path": Path, "hashlib": hashlib, "stat": stat}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(SCRIPT), "exec"), namespace)
    namespace["guards"]()
    target.chmod(0o620)
    with pytest.raises(AssertionError):
        namespace["guards"]()


def test_readonly_guard_refuses_a_changed_owner_snapshot(tmp_path):
    import stat

    target = tmp_path / "private.env"
    target.write_bytes(b"not-a-real-secret")
    metadata = {
        str(p): {"uid": p.stat().st_uid, "gid": p.stat().st_gid, "mode": stat.S_IMODE(p.stat().st_mode)}
        for p in [target, *target.parents]
    }
    metadata[str(target)]["uid"] += 1
    tree = ast.parse(SCRIPT.read_text())
    functions = [
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ("sha", "guards")
    ]
    namespace = {
        "manifest": {
            "guards": {str(target): hashlib.sha256(target.read_bytes()).hexdigest()},
            "guard_metadata": metadata,
        },
        "Path": Path,
        "hashlib": hashlib,
        "stat": stat,
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(SCRIPT), "exec"), namespace)
    with pytest.raises(AssertionError):
        namespace["guards"]()
