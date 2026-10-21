"""Freeze a narrow PHEC5 overlay and frontend against inspected live hashes."""

import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "bf52d6d"
NAME = "phec5-20261021-r1"
OUTPUT = ROOT / "output" / NAME
REMOTE = "/data/releases/huahai-" + NAME
BACKUP = "/data/backups/huahai-" + NAME
BEFORE = {
    "src/huahai_iot/metrics.py": "0f253a024f68e287706827a7f1b03aefc8f5135956d6d3c9fee599d030dc153c",
    "src/huahai_iot_admin/local_water_register_mapper.py": (
        "6242d40ffb3aa8ce88ee09a2804331763dea827493da199794a444d7cd204419"
    ),
}
INDEX = "4571fd847a06b09e0c3544c8b945f7a88df94e004b61723e432b44c65a4ab793"
VHOST = "16630a0079957b796b1ec1a30b37409f79409a1eba3c5732b705bd745c9e9af8"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def runtime_wrapper(manifest_sha):
    # Both overlay paths already exist: rollback never quarantines across /opt-/data.
    return f"""import json,sys
from pathlib import Path
import install_sensor_runtime_release as installer
installer.SERVICES=('huahai-iot.service','huahai-iot-admin.service',
 'huahai-mqtt-ingest.service','huahai-config-dispatch.service',
 'huahai-document-worker.service','huahai-channel-worker.service','huahai-config-download.service')
installer.TIMERS=()
installer.ONESHOTS=()
if '--apply' in sys.argv:
 Path({BACKUP!r}).mkdir(mode=0o700,exist_ok=True)
config=installer.ReleaseConfig(stage_src=Path({REMOTE!r}+'/backend/src'),
 backup_dir=Path({BACKUP!r}+'/runtime'),manifest=Path({REMOTE!r}+'/backend-manifest.json'),
 manifest_sha256={manifest_sha!r},required_paths=frozenset({list(BEFORE)!r}),wait_seconds=30)
try:
 print(json.dumps(installer.install(config,apply='--apply' in sys.argv),sort_keys=True))
except installer.ReleaseError as error:
 print(json.dumps({{'status':error.status,'reason':error.code}},sort_keys=True))
 raise SystemExit(2)
"""


def build():
    assert not git("status", "--porcelain", "--untracked-files=no"), "COMMIT_SOURCE_FIRST"
    assert not OUTPUT.exists(), "NEW_RELEASE_DIRECTORY_REQUIRED"
    assert set(git("diff", "--name-only", BASE, "HEAD", "--", "src").splitlines()) == set(BEFORE)
    assert not git("diff", "--name-only", BASE, "HEAD", "--", "firmware", "deploy", "dashboard")
    allowed = {
        "src/ScreenCapabilities.tsx",
        "src/ScreenCapabilities.test.tsx",
        "src/SensorTemplateWorkspace.tsx",
        "src/Phec5Review.test.tsx",
        "src/test/phec5-fixture.ts",
        "src/test/phec5-preview.tsx",
        "phec5-preview.html",
    }
    assert set(git("diff", "--name-only", BASE, "HEAD", "--", "admin-web").splitlines()) <= {
        "admin-web/" + p for p in allowed
    }
    records = {}
    for name, previous in BEFORE.items():
        raw = (ROOT / name).read_bytes()
        compile(raw, name, "exec")
        target = OUTPUT / "backend" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        records[name] = {"candidate_sha256": sha(raw), "expected_before": previous}
    runtime = json.dumps({"files": records}, sort_keys=True).encode()
    (OUTPUT / "backend-manifest.json").write_bytes(runtime)
    shutil.copyfile(
        ROOT / "scripts/install_sensor_runtime_release.py", OUTPUT / "install_sensor_runtime_release.py"
    )
    (OUTPUT / "apply_runtime.py").write_text(runtime_wrapper(sha(runtime)))
    dist = ROOT / "admin-web/dist/api"
    files = sorted(p for p in dist.rglob("*") if p.is_file())
    assert len(files) == 8 and 'content="api"' in (dist / "index.html").read_text()
    assert all(p.name == "index.html" or p.parent == dist / "assets" for p in files)
    assert all("LOCAL_QA_ONLY" not in p.read_text(errors="replace") for p in files)
    edge = OUTPUT / "edge"
    edge.mkdir()
    with tarfile.open(edge / "frontend.tar.gz", "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=path.relative_to(dist).as_posix())
    manifest = {
        "commit": git("rev-parse", "HEAD"),
        "scope": "PHEC5 reviewed parser and TDS/salinity display",
        "expected_index": INDEX,
        "expected_vhost": VHOST,
        "archive_sha256": sha((edge / "frontend.tar.gz").read_bytes()),
        "files": {
            p.relative_to(dist).as_posix(): {"sha256": sha(p.read_bytes()), "size": p.stat().st_size}
            for p in files
        },
    }
    raw = json.dumps(manifest, sort_keys=True, indent=2).encode()
    (edge / "manifest.json").write_bytes(raw)
    installer = (ROOT / "scripts/install_sensor_onboarding_static.py").read_text()
    assert installer.count("len(members) == len(manifest['files']) == 7") == 1
    installer = installer.replace("/tmp/huahai-sensor-onboarding-20261010-r3", REMOTE + "/edge")
    installer = installer.replace("/data/backups/huahai-sensor-onboarding-20261010-r3/edge", BACKUP + "/edge")
    installer = installer.replace(
        "len(members) == len(manifest['files']) == 7", "len(members) == len(manifest['files']) == 8"
    ).replace("@MANIFEST_SHA@", sha(raw))
    (edge / "install_edge.py").write_text(installer)
    for path in OUTPUT.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    package = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(package, "w:gz") as archive:
        for path in sorted(OUTPUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=path.relative_to(OUTPUT).as_posix())
    result = {
        "commit": manifest["commit"],
        "package": str(package),
        "package_sha256": sha(package.read_bytes()),
        "runtime_manifest_sha256": sha(runtime),
        "static_manifest_sha256": sha(raw),
        "index_sha256": manifest["files"]["index.html"]["sha256"],
    }
    (ROOT / "output" / (NAME + "-receipt.json")).write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
