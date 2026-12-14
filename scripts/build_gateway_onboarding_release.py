"""Build a public release candidate bound to verified live hashes; never deploy."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from build_ed1_v2_bundle import PACKAGE_FILES, ROOT_FILES, V1_SUPPORT_FILES, V2_SUPPORT_FILES
from patch_gateway_onboarding_nginx import patch_delivery, patch_routes

SOURCE_PATHS = frozenset(
    {
        "src/huahai_iot/config_control_service.py",
        "src/huahai_iot/mqtt_provision_worker.py",
        "src/huahai_iot/gateway_onboarding_service.py",
        "src/huahai_iot/credential_migration.py",
        "src/huahai_iot/mqtt_identity.py",
        "src/huahai_iot_admin/api.py",
        "src/huahai_iot_admin/production.py",
        "src/huahai_iot_admin/gateway_delivery_client.py",
        "src/huahai_iot_admin/gateway_onboarding.py",
        "src/huahai_iot_admin/models.py",
        "src/huahai_iot_admin/phase2.py",
        "src/huahai_iot_admin/postgres_repository.py",
    }
)
PUBLIC_FILES = (
    "sql/postgresql/gateway_onboarding/001_self_service.sql",
    "sql/postgresql/gateway_onboarding/004_credential_migration_profile.sql",
    "sql/postgresql/mqtt/014_credential_migrations.sql",
    "scripts/bootstrap_sensor_control_identity.py",
    "scripts/export_credential_migration.py",
    "scripts/ed1_stage_credential_migration.py",
    "scripts/run_gateway_onboarding_service.py",
    "scripts/register_gateway_install_bundle.py",
    "scripts/register_sensor_app_release.py",
    "scripts/patch_gateway_onboarding_nginx.py",
    "scripts/patch_sensor_nginx_routes.py",
    "deploy/gateway-onboarding/huahai-gateway-onboarding.service.example",
    "deploy/gateway-onboarding/onboarding.env.example",
    # 不带 config.example.py：线上同一路径是已登记 ED1 1.1.0 安装包认的旧版，不能被覆盖。
    "firmware/ed1_v2/config.v2.example.py",
)
NGINX_TARGETS = {
    "edge": {
        "/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf",
        "/www/server/panel/vhost/nginx/iot-admin.huahainongke.com.conf",
    },
    "iot": {
        "/etc/nginx/conf.d/01-huahai-admin-route-map.conf",
        "/etc/nginx/conf.d/huahai-iot-admin-relay.conf",
    },
}
DEVICE_PATHS = (
    {
        "manifest.json",
        "manifest.sha256",
        "source-map.json",
        "INSTALL.txt",
        "安装说明.md",
        "preflight/capability_probe.py",
        "root/isrgrootx1.pem",
        "support/isrgrootx1.pem",
    }
    | {"root/" + name for name in ROOT_FILES}
    | {"support/" + name for name in V1_SUPPORT_FILES}
    | {"support/" + name for name in V2_SUPPORT_FILES}
    | {"apps/candidate/" + name for name in PACKAGE_FILES}
)
ASSET_REF = re.compile(r"(?:assets/|\./)?([A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(?:js|css|geojson))")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def checked(path, maximum=2 * 1024 * 1024):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("CANDIDATE_SOURCE_INVALID")
    return path.read_bytes()


def tree_paths(folder):
    found = set()
    if folder.is_symlink():
        raise ValueError("CANDIDATE_TREE_SYMLINK")
    for source in folder.rglob("*"):
        if source.is_symlink():
            raise ValueError("CANDIDATE_TREE_SYMLINK")
        if source.is_file():
            found.add(source.relative_to(folder).as_posix())
    return found


def frontend_paths(folder):
    discovered = tree_paths(folder)
    required, pending = {"index.html"}, ["index.html"]
    while pending:
        path = pending.pop()
        raw = checked(folder / path)
        if not path.endswith((".html", ".js", ".css")):
            continue
        for name in ASSET_REF.findall(raw.decode()):
            dependency = "assets/" + name
            if dependency not in discovered:
                raise ValueError("CANDIDATE_ASSET_MISSING")
            if dependency not in required:
                required.add(dependency)
                pending.append(dependency)
    if discovered != required:
        raise ValueError("CANDIDATE_UNREFERENCED_FRONTEND_FILE")
    return required


def device_paths(folder):
    if tree_paths(folder) != DEVICE_PATHS:
        raise ValueError("CANDIDATE_UNKNOWN_DEVICE_FILE")
    manifest_raw = checked(folder / "manifest.json")
    if checked(folder / "manifest.sha256").decode().split()[0] != digest(manifest_raw):
        raise ValueError("CANDIDATE_DEVICE_MANIFEST_HASH")
    manifest = json.loads(manifest_raw)
    if {item["path"] for item in manifest["files"]} != set(PACKAGE_FILES):
        raise ValueError("CANDIDATE_DEVICE_FILE_LIST")
    for item in manifest["files"]:
        raw = checked(folder / "apps/candidate" / item["path"])
        if len(raw) != item["size"] or digest(raw) != item["sha256"]:
            raise ValueError("CANDIDATE_DEVICE_FILE_HASH")
    return DEVICE_PATHS


def build(root, output, overlay_root, overlay_manifest, edge_snapshot, iot_snapshot, firmware, evidence):
    import base64

    if output.exists():
        raise ValueError("CANDIDATE_OUTPUT_EXISTS")
    if set(overlay_manifest["files"]) != SOURCE_PATHS:
        raise ValueError("CANDIDATE_OVERLAY_PATHS_INVALID")
    output.mkdir(parents=True)
    files, nginx = {}, {}

    def save(name, raw):
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        files[name] = digest(raw)

    for name in sorted(SOURCE_PATHS):
        raw = checked(overlay_root / name)
        if digest(raw) != overlay_manifest["files"][name]["candidate_sha256"]:
            raise ValueError("CANDIDATE_OVERLAY_DRIFT")
        compile(raw, name, "exec")
        save("backend/" + name, raw)
    for name in PUBLIC_FILES:
        save("backend/" + name, checked(root / name))
    for label, snapshot, edge in [("edge", edge_snapshot, True), ("iot", iot_snapshot, False)]:
        records = snapshot["nginx_files"]
        if set(records) != NGINX_TARGETS[label]:
            raise ValueError("CANDIDATE_NGINX_BASELINE_INVALID")
        for original, record in records.items():
            raw = base64.b64decode(record["body_b64"], validate=True)
            if digest(raw) != record["sha256"]:
                raise ValueError("CANDIDATE_NGINX_HASH_INVALID")
            text = raw.decode()
            route_map = 'map "$request_method:$uri" $huahai_admin_route_allowed {' in text
            candidate = patch_routes(text) if route_map else patch_delivery(text, edge=edge)
            name = "nginx/" + label + "/" + ("route-map.conf" if route_map else "vhost.conf")
            save(name, candidate.encode())
            nginx[name] = {"target": original, "expected_before": record["sha256"]}
    for prefix, folder, paths in [
        ("frontend", root / "admin-web/dist/api", frontend_paths(root / "admin-web/dist/api")),
        ("device", firmware, device_paths(firmware)),
    ]:
        for relative in sorted(paths):
            save(prefix + "/" + relative, checked(folder / relative))
    evidence_raw = json.dumps(evidence, sort_keys=True, indent=2).encode()
    save("review-evidence.json", evidence_raw)
    save("registration/manifest.json", checked(firmware / "manifest.json"))
    save("registration/test-evidence.sha256", (digest(evidence_raw) + "\n").encode())
    for source in sorted((firmware / "apps/candidate").glob("*.py")):
        save("registration/files/" + source.name, checked(source))
    registration = output / "registration"
    for folder in (registration, registration / "files"):
        folder.chmod(0o700)
    for source in registration.rglob("*"):
        if source.is_file():
            source.chmod(0o600)
    save("source-overlay.json", json.dumps(overlay_manifest, sort_keys=True, indent=2).encode())
    manifest = {
        "status": "LOCAL_CANDIDATE_NOT_DEPLOYED",
        "files": files,
        "nginx": nginx,
        "device_acceptance": "PENDING",
        "existing_gateway_credentials_changed": False,
    }
    raw = json.dumps(manifest, sort_keys=True, indent=2).encode()
    (output / "manifest.json").write_bytes(raw)
    return {"files": len(files), "manifest_sha256": digest(raw)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in (
        "output",
        "overlay-root",
        "overlay-manifest",
        "edge-snapshot",
        "iot-snapshot",
        "firmware",
        "evidence",
    ):
        p.add_argument("--" + name, required=True, type=Path)
    args = p.parse_args()
    result = build(
        Path(__file__).resolve().parents[1],
        args.output,
        args.overlay_root,
        json.loads(args.overlay_manifest.read_text()),
        json.loads(args.edge_snapshot.read_text()),
        json.loads(args.iot_snapshot.read_text()),
        args.firmware,
        json.loads(args.evidence.read_text()),
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
