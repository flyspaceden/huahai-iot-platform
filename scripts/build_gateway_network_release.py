# ruff: noqa: E501 -- exact source anchors preserve the attested production formatting
"""Build a local, network-only release against an attested production source baseline."""

import argparse
import ast
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from build_ed1_v2_bundle import ROOT, build_bundle

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--baseline", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--frontend", type=Path, default=ROOT / "admin-web/dist/api")
args = parser.parse_args()
base = args.baseline.resolve()
output = args.output.resolve()
if output.exists():
    raise SystemExit("OUTPUT_ALREADY_EXISTS")
expected = {
    "src/huahai_iot_admin/api.py": "4fa9c98707bfd98ab3d69ea7009a26284922803be90305af51eedc56d86a1cd6",
    "src/huahai_iot_admin/production.py": "991d746e22ff0d3544daf88b9376d59af45b50e9d677b5d96133e40bba9d34c5",
    "src/huahai_iot/config_control.py": "fb99b179c4f2d360a7db27528418121a7acb04822403f1bec79e05d1d10ccd22",
    "src/huahai_iot/config_control_service.py": "9d1ae8bc0424883c44dfea5c02328674e005f566cc035e3e826a77839b3872c6",
}
for name, digest in expected.items():
    if hashlib.sha256((base / name).read_bytes()).hexdigest() != digest:
        raise SystemExit("PRODUCTION_BASELINE_CHANGED:" + name)
if not (args.frontend / "index.html").is_file():
    raise SystemExit("API_FRONTEND_BUILD_REQUIRED")
output.mkdir(parents=True)
target = output / "server"
target.mkdir()


def patch(name, changes):
    original = (base / name).read_text()
    content = original
    for old, new in changes:
        if content.count(old) != 1:
            raise SystemExit("Live baseline anchor mismatch: " + name)
        content = content.replace(old, new)
    ast.parse(content)
    p = target / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return {
        "before": hashlib.sha256(original.encode()).hexdigest(),
        "after": hashlib.sha256(content.encode()).hexdigest(),
    }


changes = {}
route = """    if current_settings.gateway_network_enabled:
        from .network_settings import AdminNetworkRepository, install_network_routes
        if not callable(getattr(repo, "_protected_rpc", None)):
            raise RuntimeError("network settings require protected PostgreSQL repository")
        install_network_routes(app, repository=AdminNetworkRepository(repo), authenticated_dependency=authenticated_dependency, write_dependency=write_dependency, api_error=AdminApiError, success=_success)
"""
changes["src/huahai_iot_admin/api.py"] = patch(
    "src/huahai_iot_admin/api.py",
    [
        (
            "    gateway_onboarding_enabled: bool = False",
            "    gateway_network_enabled: bool = False\n    gateway_onboarding_enabled: bool = False",
        ),
        (
            "    if current_settings.gateway_onboarding_enabled:\n",
            route + "    if current_settings.gateway_onboarding_enabled:\n",
        ),
    ],
)
changes["src/huahai_iot_admin/production.py"] = patch(
    "src/huahai_iot_admin/production.py",
    [
        (
            "settings=AdminSettings(require_login_mfa=False, gateway_onboarding_enabled=onboarding_enabled, sensor_config_enabled=sensor_enabled,",
            'settings=AdminSettings(require_login_mfa=False, gateway_network_enabled=os.getenv("HUAI_GATEWAY_NETWORK_ENABLED") == "true", gateway_onboarding_enabled=onboarding_enabled, sensor_config_enabled=sensor_enabled,',
        )
    ],
)
changes["src/huahai_iot/config_control.py"] = patch(
    "src/huahai_iot/config_control.py",
    [
        (
            'Literal["CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE"]',
            'Literal["CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE", "NETWORK_CHANGE"]',
        ),
        (
            'frozenset(("CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE"))',
            'frozenset(("CONFIG", "APP_RELEASE", "DIAGNOSTIC_READ", "ADDRESS_CHANGE", "NETWORK_CHANGE"))',
        ),
    ],
)
changes["src/huahai_iot/config_control_service.py"] = patch(
    "src/huahai_iot/config_control_service.py",
    [
        ("        self._budgets = {}", "        self.network_service = None\n        self._budgets = {}"),
        (
            '                if body.get("schema") == "HH-ADDRESS-RESULT-v1"',
            '                if body.get("schema") == "HH-NETWORK-RESULT-v1" and self.network_service is not None:\n                    self.network_service.handle_result(message.topic, message.payload)\n                elif body.get("schema") == "HH-ADDRESS-RESULT-v1"',
        ),
        (
            "if self.handler.diagnostic_service is not None or self.handler.address_service is not None:",
            "if self.handler.diagnostic_service is not None or self.handler.address_service is not None or self.handler.network_service is not None:",
        ),
        (
            "if self.handler.diagnostic_service is None and self.handler.address_service is None:",
            "if self.handler.diagnostic_service is None and self.handler.address_service is None and self.handler.network_service is None:",
        ),
        (
            "                self.handler.address_service.dispatch_one()",
            "                self.handler.address_service.dispatch_one()\n            if self.handler.network_service is not None:\n                self.handler.network_service.dispatch_one()",
        ),
        (
            "    for sig in (signal.SIGTERM, signal.SIGINT):",
            '    if _env_bool("HUAI_GATEWAY_NETWORK_ENABLED", False):\n        from .network_settings import NetworkControlService\n        from huahai_iot_admin.network_settings import ControlNetworkRepository\n        runner.handler.network_service = NetworkControlService(ControlNetworkRepository(factory), vault, client)\n    for sig in (signal.SIGTERM, signal.SIGINT):',
        ),
    ],
)
for name in (
    "src/huahai_iot/network_settings.py",
    "src/huahai_iot_admin/network_settings.py",
    "sql/postgresql/gateway_onboarding/005_network_settings.sql",
):
    p = target / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes((ROOT / name).read_bytes())
    changes[name] = {"before": None, "after": hashlib.sha256(p.read_bytes()).hexdigest()}
(target / "baseline-delta.json").write_text(json.dumps(changes, indent=2))
shutil.copytree(args.frontend, output / "web")
with tempfile.TemporaryDirectory(prefix="huahai-network-device-") as temporary:
    bundle = build_bundle(
        Path(temporary) / "bundle",
        version="1.3.0",
        target_hardware="ED1-V2",
        vendor_firmware_min="2.1.6",
        vendor_firmware_max="2.1.6",
    )
    device = output / "device"
    shutil.copytree(bundle["app_dir"], device / "apps/candidate")
    for name in ("manifest.json", "manifest.sha256", "source-map.json"):
        shutil.copyfile(Path(temporary) / "bundle" / name, device / name)
    device_hash = bundle["manifest_sha256"]
    device_size = bundle["manifest"]["total_size"]
files = {
    str(path.relative_to(output)): hashlib.sha256(path.read_bytes()).hexdigest()
    for path in sorted(output.rglob("*"))
    if path.is_file()
}
manifest = {
    "schema": "HH-GATEWAY-NETWORK-RELEASE-v1",
    "status": "LOCAL_CANDIDATE_NOT_DEPLOYED",
    "hardware": "ED1-V2",
    "vendor_firmware": "2.1.6",
    "app_version": "1.3.0",
    "device_manifest_sha256": device_hash,
    "device_package_bytes": device_size,
    "server_baseline": expected,
    "files": files,
    "no_root_or_support_upgrade": True,
    "credential_migration_activation": False,
}
(output / "release-manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
print("LOCAL_NETWORK_RELEASE", output)
print("DEVICE_VERSION", manifest["app_version"], "BYTES", device_size)
print("DEVICE_MANIFEST_SHA256", device_hash)
print("SERVER_NETWORK_ONLY_FILES", len(changes), "ARTIFACT_FILES", len(files))
