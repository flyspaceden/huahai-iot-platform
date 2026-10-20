"""Freeze the scoped parser/UI release using existing guarded installers."""

import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "38966af"
OUTPUT = ROOT / "output/water-probe-auto-20261020-r3"
REMOTE = "/data/releases/huahai-water-probe-auto-20261020-r3"
BACKUP = "/data/backups/huahai-water-probe-auto-20261020-r3"
MAPPER_SHA = "61e9e2dfdb960068961a4b7d4b5a7f92a7378d66b849d42aa5c1c506cb843821"
WATER_SHA = "6242d40ffb3aa8ce88ee09a2804331763dea827493da199794a444d7cd204419"
BEFORE = {
    "src/huahai_iot_admin/local_template_mapper.py": MAPPER_SHA,
    # r1 left this exact, unreferenced candidate on the separate /opt volume.
    "src/huahai_iot_admin/local_water_register_mapper.py": WATER_SHA,
}
INDEX = "fd9d24c4bb496c5cc830b5719b89b71b6c45e97d44242e40c378a60257579106"
VHOST = "16630a0079957b796b1ec1a30b37409f79409a1eba3c5732b705bd745c9e9af8"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def runtime_wrapper(manifest_sha):
    return f"""import json,sys
from pathlib import Path
import install_sensor_runtime_release as installer
installer.SERVICES=('huahai-iot.service','huahai-iot-admin.service')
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
    allowed = {
        "admin-web/src/SensorTemplateWorkspace.tsx",
        "admin-web/src/SensorReadProbe.tsx",
        "admin-web/src/WaterRangeReview.test.tsx",
        "admin-web/src/test/water-range-preview.tsx",
        "admin-web/water-range-preview.html",
    }
    assert set(git("diff", "--name-only", BASE, "HEAD", "--", "admin-web").splitlines()) <= allowed
    assert set(git("diff", "--name-only", BASE, "HEAD", "--", "src").splitlines()) == set(BEFORE)
    records = {}
    for name, before in BEFORE.items():
        raw = (ROOT / name).read_bytes()
        compile(raw, name, "exec")
        target = OUTPUT / "backend" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        records[name] = {"candidate_sha256": sha(raw), "expected_before": before}
    manifest = json.dumps({"files": records}, sort_keys=True).encode()
    (OUTPUT / "backend-manifest.json").write_bytes(manifest)
    shutil.copyfile(
        ROOT / "scripts/install_sensor_runtime_release.py", OUTPUT / "install_sensor_runtime_release.py"
    )
    (OUTPUT / "apply_runtime.py").write_text(runtime_wrapper(sha(manifest)))
    dist = ROOT / "admin-web/dist/api"
    files = sorted(path for path in dist.rglob("*") if path.is_file())
    assert len(files) == 8 and 'content="api"' in (dist / "index.html").read_text()
    assert all(p.name == "index.html" or p.parent == dist / "assets" for p in files)
    assert not any("LOCAL_QA_ONLY" in p.read_text(errors="replace") for p in files)
    edge = OUTPUT / "edge"
    edge.mkdir()
    with tarfile.open(edge / "frontend.tar.gz", "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=path.relative_to(dist).as_posix())
    front = {
        "commit": git("rev-parse", "HEAD"),
        "scope": "water probe parser and range review only",
        "expected_index": INDEX,
        "expected_vhost": VHOST,
        "archive_sha256": sha((edge / "frontend.tar.gz").read_bytes()),
        "files": {
            p.relative_to(dist).as_posix(): {"sha256": sha(p.read_bytes()), "size": p.stat().st_size}
            for p in files
        },
    }
    raw = json.dumps(front, sort_keys=True, indent=2).encode()
    (edge / "manifest.json").write_bytes(raw)
    installer = (ROOT / "scripts/install_sensor_onboarding_static.py").read_text()
    installer = installer.replace("/tmp/huahai-sensor-onboarding-20261010-r3", REMOTE + "/edge")
    installer = installer.replace("/data/backups/huahai-sensor-onboarding-20261010-r3/edge", BACKUP + "/edge")
    assert installer.count("len(members) == len(manifest['files']) == 7") == 1
    installer = installer.replace(
        "len(members) == len(manifest['files']) == 7", "len(members) == len(manifest['files']) == 8"
    )
    (edge / "install_edge.py").write_text(installer.replace("@MANIFEST_SHA@", sha(raw)))
    for path in OUTPUT.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    package = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(package, "w:gz") as archive:
        for path in sorted(OUTPUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=path.relative_to(OUTPUT).as_posix())
    return {
        "commit": front["commit"],
        "package": str(package),
        "package_sha256": sha(package.read_bytes()),
        "runtime_manifest_sha256": sha(manifest),
        "static_manifest_sha256": sha(raw),
        "index_sha256": front["files"]["index.html"]["sha256"],
    }


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
