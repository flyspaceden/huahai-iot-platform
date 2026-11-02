"""冻结获准的单屏静态发布；复用现有原子安装和回退，不打包本地 Demo。"""
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "huahai-single-viewport-20261101-r1"
OUTPUT = ROOT / "outputs" / NAME
BEFORE_INDEX = "3c2378e39eef830405fe64cd45aea69fef755f7151c61a461f3dee1c82665df8"
BEFORE_VHOST = "fc7795b6bf2fde7a687885c8863e3b225cd7c4c0cd83cbb5abfc730860206a02"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def build():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    assert not git("status", "--porcelain", "--untracked-files=no"), "Commit first"
    assert not git("diff", "--name-only", "c5bf904", "HEAD", "--", "src", "sql"), "Frontend only"
    assert not OUTPUT.exists(), "Inspect an existing package before retrying"
    dist = ROOT / "admin-web/dist/api"
    files = sorted(path for path in dist.rglob("*") if path.is_file())
    assert len(files) == 8 and 'content="api"' in (dist / "index.html").read_text()
    assert all(path.name == "index.html" or path.parent == dist / "assets" for path in files)
    assert not any("single-screen-preview" in path.read_text(errors="replace") for path in files)
    OUTPUT.mkdir(parents=True)
    with tarfile.open(OUTPUT / "frontend.tar.gz", "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=path.relative_to(dist).as_posix())
    manifest = {
        "commit": git("rev-parse", "HEAD"),
        "expected_index": BEFORE_INDEX,
        "expected_vhost": BEFORE_VHOST,
        "archive_sha256": sha((OUTPUT / "frontend.tar.gz").read_bytes()),
        "files": {path.relative_to(dist).as_posix(): {"sha256": sha(path.read_bytes()), "size": path.stat().st_size} for path in files},
    }
    raw = json.dumps(manifest, sort_keys=True, indent=2).encode()
    (OUTPUT / "manifest.json").write_bytes(raw)
    installer = (ROOT / "scripts/install_sensor_onboarding_static.py").read_text()
    for before, after in {
        "/tmp/huahai-sensor-onboarding-20261010-r3": "/data/releases/" + NAME,
        "/data/backups/huahai-sensor-onboarding-20261010-r3/edge": "/data/backups/" + NAME + "/edge",
        "len(members) == len(manifest['files']) == 7": "len(members) == len(manifest['files']) == 8",
        "['nginx', '-t']": "['/www/server/nginx/sbin/nginx', '-t']",
        "@MANIFEST_SHA@": sha(raw),
    }.items():
        assert installer.count(before) == 1
        installer = installer.replace(before, after)
    compile(installer, "install_edge.py", "exec")
    (OUTPUT / "install_edge.py").write_text(installer)
    with tarfile.open(OUTPUT / "frontend.tar.gz") as archive:
        assert {entry.name for entry in archive} == set(manifest["files"])
    return {"commit": manifest["commit"], "index_sha256": manifest["files"]["index.html"]["sha256"], "manifest_sha256": sha(raw), "directory": str(OUTPUT)}


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
