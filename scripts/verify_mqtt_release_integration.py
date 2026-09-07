"""Read-only guard: retain deployed aquaculture while adding MQTT routes."""

import ast
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOYED_FISH = "54f729ede39046d79909922424b1ed0798c0479e"
SHARED_API = "src/huahai_iot_admin/api.py"


def frozen(path):
    return subprocess.check_output(["git", "show", f"{DEPLOYED_FISH}:{path}"], cwd=ROOT)


class WithoutMQTT(ast.NodeTransformer):
    def visit_ImportFrom(self, node):
        return None if node.module in {"mqtt_admin", "mqtt_admin_repository"} else node

    def visit_Expr(self, node):
        if (
            isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "install_mqtt_admin_routes"
        ):
            return None
        return self.generic_visit(node)


def verify():
    manifest = json.loads(frozen("docs/aquaculture-release-manifest.json"))
    verified = []
    for path, expected in manifest.items():
        if path.startswith("admin-web/dist/") or path == SHARED_API:
            continue  # Combined admin bundle must be rebuilt; API checked semantically below.
        if hashlib.sha256((ROOT / path).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Deployed fish content changed: {path}")
        verified.append(path)
    for path in ("admin-web/src/AquacultureWorkspace.tsx", "admin-web/src/aquaculture.css"):
        if (ROOT / path).read_bytes() != frozen(path):
            raise ValueError(f"Deployed fish UI changed: {path}")
        verified.append(path)
    merged = WithoutMQTT().visit(ast.parse((ROOT / SHARED_API).read_text()))
    baseline = ast.parse(frozen(SHARED_API))
    if ast.dump(merged, include_attributes=False) != ast.dump(baseline, include_attributes=False):
        raise ValueError("Shared admin API changed outside MQTT installation")
    routes = (ROOT / "deploy/nginx-admin-route-map.conf.example").read_text()
    for route in ("/mqtt/stations/", "/mqtt/requests", "/aquaculture", "/rule$", "/scenario$", "/ack$"):
        if route not in routes:
            raise ValueError(f"Missing combined route: {route}")
    if routes.count("default 0;") != 1:
        raise ValueError("Route deny-by-default guard is not unique")
    print(
        json.dumps(
            {
                "deployed_fish": DEPLOYED_FISH,
                "preserved_files": len(verified),
                "shared_api": "MQTT-only additive changes",
                "status": "VERIFIED",
            }
        )
    )


if __name__ == "__main__":
    verify()
