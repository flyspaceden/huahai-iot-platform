"""Two-file, drift-checked weekly-trend overlay; restart only the admin API."""

import fcntl
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path("/opt/huahai-iot-platform")
INCOMING = Path("/data/releases/huahai-weekly-trend-20261026-r1/runtime")
BASE = Path("/data/backups/huahai-weekly-trend-20261026-r1/runtime")
EXPECTED_MANIFEST_SHA = "@MANIFEST_SHA@"
PATHS = {"src/huahai_iot_admin/screens.py", "src/huahai_iot_admin/screens_channels.py"}
PEERS = ["huahai-iot.service", "huahai-mqtt-ingest.service", "huahai-channel-worker.service"]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(argv):
    return subprocess.run(argv, check=True, capture_output=True, timeout=40).stdout


def trusted(path):
    for part in [path, *path.parents]:
        assert not part.is_symlink(), "Symlink path"
        if not part.exists():
            continue
        meta = part.stat()
        assert meta.st_uid == 0 and not meta.st_mode & 0o022, "Untrusted path owner or mode"


def peers():
    result = {}
    for service in PEERS:
        assert run(["systemctl", "is-active", service]).strip() == b"active"
        result[service] = int(run(["systemctl", "show", service, "-p", "MainPID", "--value"]).strip())
    return result


def ready():
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8081/readyz", timeout=3) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(0.25)
    raise RuntimeError("Admin readiness failed")


def atomic(path, raw):
    trusted(path)
    meta = path.stat() if path.exists() else (ROOT / "src/huahai_iot_admin/screens.py").stat()
    temp = path.with_name("." + path.name + ".weekly-" + uuid.uuid4().hex)
    try:
        with temp.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chown(temp, meta.st_uid, meta.st_gid)
        os.chmod(temp, stat.S_IMODE(meta.st_mode))
        assert sha(temp) == hashlib.sha256(raw).hexdigest()
        os.replace(temp, path)
        descriptor = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if temp.exists():
            temp.unlink()


def interrupted(*_):
    raise RuntimeError("Interrupted")


assert os.geteuid() == 0
assert len(sys.argv) == 2 and sys.argv[1] in ("--check", "--apply", "--rollback")
os.umask(0o077)
for sig in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, interrupted)
lock = open("/run/huahai-aquaculture-release.lock", "a+")  # noqa: SIM115 -- held until process exit
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
source = BASE if sys.argv[1] == "--rollback" else INCOMING
trusted(source)
assert sha(source / "manifest.json") == EXPECTED_MANIFEST_SHA
manifest = json.loads((source / "manifest.json").read_text())
assert set(manifest["files"]) == PATHS


def guards():
    for name, digest in manifest["guards"].items():
        p = Path(name)
        for part in [p, *p.parents]:
            assert not part.is_symlink(), "Guard symlink"
            if part.exists():
                expected = manifest["guard_metadata"][str(part)]
                meta = part.stat()
                actual = {"uid": meta.st_uid, "gid": meta.st_gid, "mode": stat.S_IMODE(meta.st_mode)}
                assert actual == expected and not meta.st_mode & 0o022, "Guard ownership drift"
        assert (sha(p) if p.exists() else None) == digest, "Guard drift: " + name


def restore():
    guards()
    originals = {}
    for name, item in manifest["files"].items():
        p = ROOT / name
        trusted(p)
        current = sha(p) if p.exists() else None
        assert current in (item["before"], item["after"]), "Refuse subsequent runtime"
        if item["before"] is not None:
            backup = BASE / Path(name).name
            trusted(backup)
            raw = backup.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == item["before"]
            originals[name] = raw
    for name in ["src/huahai_iot_admin/screens.py", "src/huahai_iot_admin/screens_channels.py"]:
        item = manifest["files"][name]
        p = ROOT / name
        if item["before"] is None:
            if p.exists():
                p.unlink()
        else:
            atomic(p, originals[name])
    run(["systemctl", "restart", "huahai-iot-admin.service"])
    ready()
    guards()


guards()
before_peers = peers()
if sys.argv[1] == "--rollback":
    restore()
    assert peers() == before_peers
    print(json.dumps({"status": "ROLLED_BACK", "backup": str(BASE), "peers_unchanged": True}))
    sys.exit(0)

ready()
trusted(BASE)
assert not BASE.exists(), "Inspect existing backup before retry"
for name, item in manifest["files"].items():
    target = ROOT / name
    staged = INCOMING / name
    trusted(target)
    trusted(staged)
    assert (sha(target) if target.exists() else None) == item["before"], "Runtime drift: " + name
    raw = staged.read_bytes()
    assert len(raw) == item["size"] and len(raw) < 1000000
    assert hashlib.sha256(raw).hexdigest() == item["after"]
    compile(raw, str(target), "exec")
if sys.argv[1] == "--check":
    print(json.dumps({"status": "DRY_RUN_READY", "files": 2, "guards_unchanged": True}))
    sys.exit(0)

BASE.mkdir(parents=True, mode=0o700)
(BASE / "manifest.json").write_bytes((INCOMING / "manifest.json").read_bytes())
(BASE / "install_runtime.py").write_bytes(Path(__file__).read_bytes())
for name, item in manifest["files"].items():
    if item["before"] is not None:
        raw = (ROOT / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == item["before"]
        (BASE / Path(name).name).write_bytes(raw)
try:
    # 原子替换历史查询代码，只重启管理API。
    for name in ["src/huahai_iot_admin/screens_channels.py", "src/huahai_iot_admin/screens.py"]:
        item = manifest["files"][name]
        assert (sha(ROOT / name) if (ROOT / name).exists() else None) == item["before"]
        atomic(ROOT / name, (INCOMING / name).read_bytes())
    run(["systemctl", "restart", "huahai-iot-admin.service"])
    ready()
    guards()
    assert peers() == before_peers
    after = {name: sha(ROOT / name) for name in PATHS}
    assert all(after[name] == item["after"] for name, item in manifest["files"].items())
    receipt = {
        "status": "APPLIED",
        "files": after,
        "backup": str(BASE),
        "ready": 200,
        "peers_unchanged": True,
        "guards_unchanged": True,
    }
    (BASE / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
except BaseException:
    restore()
    raise
print(json.dumps(receipt))
