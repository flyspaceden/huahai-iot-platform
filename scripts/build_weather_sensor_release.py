"""Freeze a clean, exact-source weather release; never deploys it."""

import hashlib
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/weather-release-20261011-r1"
REMOTE = "/data/releases/huahai-weather-20261011-r1"
BASE = "c4300ed"
BEFORE = {
    "src/huahai_iot/metrics.py": "bc27de866e349486b117006d79294be1cb8bcdba3be035fc20ef5185fbf79353",
    "src/huahai_iot_admin/local_template_mapper.py": (
        "dee022b519369f6c4cb625144a6a2a22730e02cdad414d0efa9ac9bce21b4675"
    ),
    "src/huahai_iot_admin/local_weather_mapper.py": None,
}
EXPECTED_INDEX = "beb90ca76c6ced64f05ca2fa4f485c7fedaa919ea999b387d8ff716deab4ccfd"
EXPECTED_VHOST = "f22c2b00bde3d6d48d292841d5a4d77be647f5f4afa423aeea4b02231cdbdff9"
RUNTIME_WRAPPER = """
import json,sys
from pathlib import Path
import install_sensor_runtime_release as installer
installer.SERVICES=('huahai-iot.service','huahai-iot-admin.service','huahai-mqtt-ingest.service',
 'huahai-config-dispatch.service','huahai-document-worker.service','huahai-channel-worker.service',
 'huahai-config-download.service')
installer.TIMERS=()
installer.ONESHOTS=()
config=installer.ReleaseConfig(stage_src=Path(REMOTE+'/backend/src'),
 backup_dir=Path('/data/backups/huahai-weather-runtime-20261011-r1'),
 manifest=Path(REMOTE+'/backend-manifest.json'),manifest_sha256=MANIFEST_SHA,
 required_paths=frozenset(PATHS),wait_seconds=30)
print(json.dumps(installer.install(config,apply='--apply' in sys.argv),sort_keys=True))
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def build():
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("COMMITTED_CLEAN_CANDIDATE_REQUIRED")
    if OUTPUT.exists():
        raise ValueError("NEW_OUTPUT_DIRECTORY_REQUIRED")
    changed = set(git("diff", "--name-only", BASE, "--", "admin-web").splitlines())
    allowed = {
        "admin-web/src/" + name
        for name in (
            "ScreenCapabilities.tsx",
            "ScreenCapabilities.test.tsx",
            "SensorTemplateWorkspace.tsx",
            "WeatherTemplateReview.test.tsx",
            "test/weather-preview.tsx",
        )
    } | {"admin-web/weather-preview.html"}
    if not changed <= allowed:
        raise ValueError("UNRELATED_FRONTEND_CHANGE")
    OUTPUT.mkdir(parents=True)
    records = {}
    for relative, previous in BEFORE.items():
        path = ROOT / relative
        compile(path.read_bytes(), relative, "exec")
        target = OUTPUT / "backend" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        records[relative] = {"candidate_sha256": sha(target.read_bytes()), "expected_before": previous}
    backend_raw = json.dumps({"files": records}, sort_keys=True, separators=(",", ":")).encode()
    (OUTPUT / "backend-manifest.json").write_bytes(backend_raw)
    shutil.copyfile(
        ROOT / "scripts/install_sensor_runtime_release.py", OUTPUT / "install_sensor_runtime_release.py"
    )
    (OUTPUT / "apply_runtime.py").write_text(
        f"REMOTE={REMOTE!r}\nMANIFEST_SHA={sha(backend_raw)!r}\nPATHS={list(BEFORE)!r}\n" + RUNTIME_WRAPPER
    )
    build = ROOT / "admin-web/dist/api"
    paths = sorted(path for path in build.rglob("*") if path.is_file())
    assert len(paths) == 8 and 'content="api"' in (build / "index.html").read_text()
    assert all(
        path.relative_to(build).as_posix() == "index.html" or path.parent == build / "assets"
        for path in paths
    )
    edge = OUTPUT / "edge"
    edge.mkdir()
    with tarfile.open(edge / "frontend.tar.gz", "w:gz") as archive:
        for path in paths:
            archive.add(path, arcname=path.relative_to(build).as_posix())
    manifest = {
        "commit": git("rev-parse", "HEAD"),
        "scope": "weather catalog/parser/display; no firmware or identity changes",
        "expected_index": EXPECTED_INDEX,
        "expected_vhost": EXPECTED_VHOST,
        "archive_sha256": sha((edge / "frontend.tar.gz").read_bytes()),
        "files": {
            path.relative_to(build).as_posix(): {
                "sha256": sha(path.read_bytes()),
                "size": path.stat().st_size,
            }
            for path in paths
        },
    }
    raw = json.dumps(manifest, sort_keys=True, indent=2).encode()
    (edge / "manifest.json").write_bytes(raw)
    installer = (ROOT / "scripts/install_sensor_onboarding_static.py").read_text()
    installer = installer.replace("/tmp/huahai-sensor-onboarding-20261010-r3", REMOTE + "/edge")
    installer = installer.replace(
        "/data/backups/huahai-sensor-onboarding-20261010-r3/edge",
        "/data/backups/huahai-weather-static-20261011-r1/edge",
    )
    assert installer.count("len(members) == len(manifest['files']) == 7") == 1
    installer = installer.replace(
        "len(members) == len(manifest['files']) == 7", "len(members) == len(manifest['files']) == 8"
    )
    installer = installer.replace("@MANIFEST_SHA@", sha(raw))
    (edge / "install_edge.py").write_text(installer)
    for path in OUTPUT.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    archive_path = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(archive_path, "w:gz") as archive:
        for path in sorted(OUTPUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=path.relative_to(OUTPUT).as_posix())
    return {
        "commit": manifest["commit"],
        "archive": str(archive_path),
        "sha256": sha(archive_path.read_bytes()),
        "backend_files": len(records),
        "frontend_files": len(paths),
        "index_sha256": manifest["files"]["index.html"]["sha256"],
        "manifest_sha256": sha(raw),
        "backend_manifest_sha256": sha(backend_raw),
    }


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
