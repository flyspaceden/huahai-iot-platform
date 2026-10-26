"""Freeze a narrow weekly-trend overlay on the inspected live aeration release."""

import hashlib
import json
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "output/weekly-trend-20261026-r1"
REMOTE = "/data/releases/huahai-weekly-trend-20261026-r1"
BACKUP = "/data/backups/huahai-weekly-trend-20261026-r1"
SQL_BEFORE = "9be5a8e498072204bc5379759e651abcc8166c6628a7e12ad2bb6b20d94f2db1"
SQL_AFTER = "0605e6ee86b049567122995780038233567573264b6e2b26a2f0ac1d142812d5"
FILES = {
    "src/huahai_iot_admin/screens.py": "9de430aeb9601d73e799542009709f64f7bb0576908d404f3274a8e93597524e",
    "src/huahai_iot_admin/screens_channels.py": (
        "6d61ad6dcbeadace61f31f27caf51aadb033a65bf4acc223d29897e858a0b928"
    ),
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def patch_proxy(text):
    marker = "    location ^~ /api/iot/admin/v1/ {\n"
    assert text.count(marker) == 1 and "/screens/[A-Za-z0-9_-]+/series$" not in text
    body = re.search(
        r"        if \(\$huahai_admin_route_allowed = 0\) \{ return 404; \}\n"
        r"        limit_except GET POST PATCH.*?        proxy_send_timeout 15s;\n",
        text,
        re.S,
    )
    assert body is not None
    scoped = (
        body[0]
        .replace("limit_except GET POST PATCH", "limit_except GET")
        .replace("proxy_read_timeout 15s;", "proxy_read_timeout 40s;")
    )
    block = '        location ~ "^/api/iot/admin/v1/screens/[A-Za-z0-9_-]+/series$" {\n'
    block += "".join("    " + line + "\n" for line in scoped.splitlines()) + "        }\n\n"
    candidate = text.replace(marker, marker + block, 1)
    assert candidate.replace(block, "", 1) == text
    return candidate


def write_manifest(folder, data):
    raw = json.dumps(data, sort_keys=True, indent=2).encode()
    (folder / "manifest.json").write_bytes(raw)
    return sha(raw)


def build():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    assert not git("status", "--porcelain", "--untracked-files=no"), "Commit first"
    assert set(git("diff", "--name-only", "74694ec", "HEAD", "--", "src").splitlines()) == set(FILES)
    assert set(git("diff", "--name-only", "74694ec", "HEAD", "--", "admin-web/src").splitlines()) == {
        "admin-web/src/ScreenTrend.tsx",
        "admin-web/src/ScreenTrend.test.tsx",
    }
    assert not OUTPUT.exists()
    inputs = json.loads((ROOT / "tmp/weekly-release-input.json").read_text())
    commit = git("rev-parse", "HEAD")
    runtime = OUTPUT / "runtime"
    runtime.mkdir(parents=True)
    records = {}
    for name, before in FILES.items():
        raw = (ROOT / name).read_bytes()
        compile(raw, name, "exec")
        target = runtime / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        records[name] = {"before": before, "after": sha(raw), "size": len(raw)}
    digest = write_manifest(
        runtime,
        {
            "commit": commit,
            "files": records,
            "guards": inputs["relay"]["guards"],
            "guard_metadata": inputs["relay"]["guard_metadata"],
        },
    )
    (runtime / "install_runtime.py").write_text(
        (ROOT / "scripts/install_weekly_runtime.py").read_text().replace("@MANIFEST_SHA@", digest)
    )
    sql = OUTPUT / "sql"
    sql.mkdir()
    raw = (ROOT / "sql/postgresql/screens/010_channel_summary_week.sql").read_bytes()
    (sql / "candidate.sql").write_bytes(raw)
    digest = write_manifest(sql, {"commit": commit, "candidate_sha256": sha(raw)})
    installer = (
        (ROOT / "scripts/install_trend_modes_sql.py")
        .read_text()
        .replace("huahai-trend-modes-20261023-r1", "huahai-weekly-trend-20261026-r1")
    )
    installer = installer.replace(
        'BEFORE = "f168e637e38367144b304ba2b984e50481f8805efb3b8c0aaa023ad5249e1ac0"',
        'BEFORE = "' + SQL_BEFORE + '"',
    ).replace('AFTER = "' + SQL_BEFORE + '"', 'AFTER = "' + SQL_AFTER + '"')
    (sql / "install_sql.py").write_text(installer.replace("@MANIFEST_SHA@", digest))
    proxies = {}
    for role, state in (("edge", inputs["edge"]), ("relay", inputs["relay"]["proxy"])):
        assert sha(state["text"].encode()) == state["sha256"]
        folder = OUTPUT / "proxy" / role
        folder.mkdir(parents=True)
        candidate = patch_proxy(state["text"]).encode()
        (folder / "candidate.conf").write_bytes(candidate)
        proxies[role] = sha(candidate)
        digest = write_manifest(
            folder, {"commit": commit, "before": state["sha256"], "after": sha(candidate)}
        )
        installer = (ROOT / "scripts/install_weekly_proxy.py").read_text()
        for key, value in {
            "@INCOMING@": REMOTE + "/proxy/" + role,
            "@BACKUP@": BACKUP + "/proxy/" + role,
            "@TARGET@": state["path"],
            "@MANIFEST_SHA@": digest,
        }.items():
            installer = installer.replace(key, value)
        (folder / "install_proxy.py").write_text(installer)
    edge = OUTPUT / "edge"
    edge.mkdir()
    dist = ROOT / "admin-web/dist/api"
    assets = sorted(p for p in dist.rglob("*") if p.is_file())
    assert len(assets) == 8 and 'content="api"' in (dist / "index.html").read_text()
    with tarfile.open(edge / "frontend.tar.gz", "w:gz") as archive:
        for path in assets:
            archive.add(path, arcname=path.relative_to(dist).as_posix())
    digest = write_manifest(
        edge,
        {
            "commit": commit,
            "expected_index": "90103969effb69d96b71f47958e00436b1bf8f52b7d09225f84fbc04cc521fa7",
            "expected_vhost": proxies["edge"],
            "archive_sha256": sha((edge / "frontend.tar.gz").read_bytes()),
            "files": {
                p.relative_to(dist).as_posix(): {"size": p.stat().st_size, "sha256": sha(p.read_bytes())}
                for p in assets
            },
        },
    )
    installer = (
        (ROOT / "scripts/install_sensor_onboarding_static.py")
        .read_text()
        .replace("/tmp/huahai-sensor-onboarding-20261010-r3", REMOTE + "/edge")
        .replace("/data/backups/huahai-sensor-onboarding-20261010-r3/edge", BACKUP + "/edge")
    )
    assert installer.count("len(members) == len(manifest['files']) == 7") == 1
    installer = installer.replace(
        "len(members) == len(manifest['files']) == 7", "len(members) == len(manifest['files']) == 8"
    ).replace("@MANIFEST_SHA@", digest)
    (edge / "install_edge.py").write_text(installer)
    for path in OUTPUT.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
    package = OUTPUT.with_suffix(".tar.gz")
    with tarfile.open(package, "w:gz") as archive:
        for path in sorted(OUTPUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=path.relative_to(OUTPUT).as_posix())
    return {
        "commit": commit,
        "package": str(package),
        "sha256": sha(package.read_bytes()),
        "index_sha256": sha((dist / "index.html").read_bytes()),
    }


if __name__ == "__main__":
    print(json.dumps(build(), sort_keys=True))
