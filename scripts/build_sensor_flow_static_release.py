"""Freeze only the approved sensor-task frontend, with exact live baselines."""
import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "2c6d691"
NAME = "sensor-flow-20261020-r1"
OUTPUT = ROOT / "output" / NAME
REMOTE = "/data/releases/huahai-" + NAME + "/edge"
BACKUP = "/data/backups/huahai-" + NAME + "/edge"
INDEX = "6396bb4680fbe0956df5b0db692583f684ffffc8a5b086c06fff254a42936f89"
VHOST = "16630a0079957b796b1ec1a30b37409f79409a1eba3c5732b705bd745c9e9af8"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def build():
    assert not git("status", "--porcelain", "--untracked-files=no"), "COMMIT_SOURCE_FIRST"
    assert not OUTPUT.exists(), "NEW_RELEASE_DIRECTORY_REQUIRED"
    assert not git("diff", "--name-only", BASE, "HEAD", "--", "src", "sql", "firmware", "deploy", "dashboard"), "FRONTEND_ONLY"
    allowed = {
        "src/App.tsx", "src/types.ts", "src/api/http.ts", "src/api/http.test.ts",
        "src/PhoneLogin.tsx", "src/PhoneLogin.test.tsx",
        "src/SensorConfigurationWorkspace.tsx", "src/SensorOnboardingPortal.tsx",
        "src/SensorOnboardingWorkspace.tsx", "src/SensorOnboardingWorkspace.test.tsx",
        "src/SensorOnboardingFlow.test.tsx", "src/SensorReadProbe.tsx", "src/SensorReadProbe.test.tsx",
        "src/SensorTemplateWorkspace.tsx", "src/WaterRangeReview.test.tsx",
        "src/SensorDocumentUploader.tsx", "src/SensorDocumentResume.test.tsx",
        "src/sensorOnboardingTask.ts", "src/sensorOnboardingTask.test.ts", "src/sensor-onboarding.css",
        "src/test/sensor-flow-fixture.ts", "src/test/sensor-flow-preview.tsx",
        "sensor-flow-preview.html", "sensor-flow-mobile-preview.html",
    }
    changed = set(git("diff", "--name-only", BASE, "HEAD", "--", "admin-web").splitlines())
    assert changed <= {"admin-web/" + name for name in allowed}, changed - {"admin-web/" + name for name in allowed}
    dist = ROOT / "admin-web/dist/api"
    files = sorted(p for p in dist.rglob("*") if p.is_file())
    assert len(files) == 8 and 'content="api"' in (dist / "index.html").read_text()
    assert all(p.name == "index.html" or p.parent == dist / "assets" for p in files)
    assert all("LOCAL_QA_ONLY" not in p.read_text(errors="replace") and "qa-ammonia" not in p.read_text(errors="replace") for p in files)
    edge = OUTPUT / "edge"
    edge.mkdir(parents=True)
    with tarfile.open(edge / "frontend.tar.gz", "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=path.relative_to(dist).as_posix())
    manifest = {"commit": git("rev-parse", "HEAD"), "scope": "continuous sensor onboarding frontend only",
                "expected_index": INDEX, "expected_vhost": VHOST,
                "archive_sha256": sha((edge / "frontend.tar.gz").read_bytes()),
                "files": {p.relative_to(dist).as_posix(): {"sha256": sha(p.read_bytes()), "size": p.stat().st_size} for p in files}}
    raw = json.dumps(manifest, sort_keys=True, indent=2).encode()
    (edge / "manifest.json").write_bytes(raw)
    installer = (ROOT / "scripts/install_sensor_onboarding_static.py").read_text()
    assert installer.count("len(members) == len(manifest['files']) == 7") == 1
    installer = installer.replace("/tmp/huahai-sensor-onboarding-20261010-r3", REMOTE).replace("/data/backups/huahai-sensor-onboarding-20261010-r3/edge", BACKUP)
    installer = installer.replace("len(members) == len(manifest['files']) == 7", "len(members) == len(manifest['files']) == 8").replace("@MANIFEST_SHA@", sha(raw))
    compile(installer, "install_edge.py", "exec")
    (edge / "install_edge.py").write_text(installer)
    package = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(package, "w:gz") as archive:
        for path in sorted(OUTPUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=path.relative_to(OUTPUT).as_posix())
    result = {"commit": manifest["commit"], "package": str(package), "package_sha256": sha(package.read_bytes()), "static_manifest_sha256": sha(raw), "index_sha256": manifest["files"]["index.html"]["sha256"]}
    (ROOT / "output" / (NAME + "-receipt.json")).write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
