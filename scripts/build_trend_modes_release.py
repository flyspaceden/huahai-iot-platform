"""Package only the reviewed SQL function and existing frontend entry/assets."""

import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/trend-modes-20261023-r1"
REMOTE = "/data/releases/huahai-trend-modes-20261023-r1"
BACKUP = "/data/backups/huahai-trend-modes-20261023-r1"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def build():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    assert not git("status", "--porcelain", "--untracked-files=no"), "Commit source first"
    assert not OUTPUT.exists(), "Use a new release directory"
    source = git("rev-parse", "HEAD")
    sql = OUTPUT / "sql"
    sql.mkdir(parents=True)
    raw = (ROOT / "sql/postgresql/screens/009_channel_summary_latest.sql").read_bytes()
    (sql / "candidate.sql").write_bytes(raw)
    manifest = json.dumps({"commit": source, "candidate_sha256": sha(raw)}, sort_keys=True).encode()
    (sql / "manifest.json").write_bytes(manifest)
    (sql / "install_sql.py").write_text(
        (ROOT / "scripts/install_trend_modes_sql.py").read_text().replace("@MANIFEST_SHA@", sha(manifest))
    )
    dist = ROOT / "admin-web/dist/api"
    files = sorted(path for path in dist.rglob("*") if path.is_file())
    assert len(files) == 8 and 'content="api"' in (dist / "index.html").read_text()
    assert all(path.name == "index.html" or path.parent == dist / "assets" for path in files)
    assert all("本地测试数据 · 非现场读数" not in path.read_text(errors="replace") for path in files)
    edge = OUTPUT / "edge"
    edge.mkdir()
    with tarfile.open(edge / "frontend.tar.gz", "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=path.relative_to(dist).as_posix())
    manifest = json.dumps(
        {
            "commit": source,
            "scope": "history mean/last valid observation toggle",
            "expected_index": "d6c28037645fbe46bc3f226b2452e0e1dab269e222b7cbfa9ac61b25a8bf1bb0",
            "expected_vhost": "16630a0079957b796b1ec1a30b37409f79409a1eba3c5732b705bd745c9e9af8",
            "archive_sha256": sha((edge / "frontend.tar.gz").read_bytes()),
            "files": {
                path.relative_to(dist).as_posix(): {
                    "sha256": sha(path.read_bytes()),
                    "size": path.stat().st_size,
                }
                for path in files
            },
        },
        sort_keys=True,
        indent=2,
    ).encode()
    (edge / "manifest.json").write_bytes(manifest)
    installer = (ROOT / "scripts/install_sensor_onboarding_static.py").read_text()
    assert installer.count("len(members) == len(manifest['files']) == 7") == 1
    installer = installer.replace("/tmp/huahai-sensor-onboarding-20261010-r3", REMOTE + "/edge")
    installer = installer.replace("/data/backups/huahai-sensor-onboarding-20261010-r3/edge", BACKUP + "/edge")
    installer = installer.replace(
        "len(members) == len(manifest['files']) == 7", "len(members) == len(manifest['files']) == 8"
    )
    (edge / "install_edge.py").write_text(installer.replace("@MANIFEST_SHA@", sha(manifest)))
    for path in OUTPUT.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    package = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(package, "w:gz") as archive:
        for path in sorted(OUTPUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=path.relative_to(OUTPUT).as_posix())
    return {
        "commit": source,
        "package": str(package),
        "package_sha256": sha(package.read_bytes()),
        "index_sha256": sha((dist / "index.html").read_bytes()),
    }


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
