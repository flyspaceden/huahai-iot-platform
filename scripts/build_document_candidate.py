"""Build a secret-free local candidate; online baselines remain a release gate.

This inventory is NOT an installer manifest: expected_before hashes must be
obtained from the actual servers before an installer manifest can be reviewed.
"""

import argparse
import hashlib
import io
import json
import tarfile
from pathlib import Path

from scripts.apply_sensor_config_migrations import FILES, load_bundle
from scripts.install_sensor_runtime_release import DOCUMENT_PATHS

MANIFEST = "deploy/sensor-config/reviewed-migrations-documents-20260921.json"
SCRIPTS = (
    "apply_sensor_config_migrations.py",
    "install_sensor_runtime_release.py",
    "patch_sensor_nginx_routes.py",
    "install_sensor_nginx_routes.py",
    "install_sensor_admin_static.py",
)


def build(root, destination):
    root, destination = Path(root).resolve(), Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError("CANDIDATE_DESTINATION_EXISTS")
    load_bundle(root / "sql/postgresql/sensor_config", root / MANIFEST)
    paths = set(DOCUMENT_PATHS) | {MANIFEST, "deploy/nginx-admin-route-map.conf.example", "pyproject.toml"}
    paths.update("sql/postgresql/sensor_config/" + name for name in FILES)
    paths.update("scripts/" + name for name in SCRIPTS)
    frontend = root / "admin-web/dist/api"
    if not (frontend / "index.html").is_file():
        raise ValueError("API_BUILD_REQUIRED")
    paths.update(p.relative_to(root).as_posix() for p in frontend.rglob("*") if p.is_file())
    members, inventory = {}, {}
    for name in sorted(paths):
        path = root / name
        if (
            path.is_symlink()
            or any(parent.is_symlink() for parent in path.parents if parent != root)
            or not path.is_file()
        ):
            raise ValueError("CANDIDATE_FILE_UNSAFE")
        raw = path.read_bytes()
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("CANDIDATE_FILE_TOO_LARGE")
        if name.endswith(".py"):
            compile(raw, name, "exec")
        members[name] = raw
        inventory[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    report = {
        "schema": "HUAI-DOCUMENT-CANDIDATE-v1",
        "deployable": False,
        "required_gate": "FRESH_ONLINE_HASHES_AND_REVIEWED_INSTALL_MANIFEST",
        "files": inventory,
    }
    destination.mkdir(parents=True)
    with tarfile.open(destination / "candidate.tar.gz", "w:gz") as archive:
        for name, raw in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(raw), 0o644
            archive.addfile(info, io.BytesIO(raw))
    report["archive_sha256"] = hashlib.sha256((destination / "candidate.tar.gz").read_bytes()).hexdigest()
    (destination / "inventory.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = build(args.root, args.output)
    print(
        json.dumps(
            {"files": len(result["files"]), "archive_sha256": result["archive_sha256"], "deployable": False}
        )
    )
