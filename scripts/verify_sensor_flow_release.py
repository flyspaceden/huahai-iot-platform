"""Read-only release checks; the private login helper never prints credentials."""
import hashlib
import json
import runpy
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://iot-admin.huahainongke.com"
EXPECTED_CONFIG = "3413fcca4ae2c06781f6686d06b0e1de51f56fbdb04607e9a03555d0e926a817"


def verify():
    manifest = json.loads((ROOT / "output/sensor-flow-20261020-r1/edge/manifest.json").read_text())
    assets = []
    for name, record in manifest["files"].items():
        with urllib.request.urlopen(ORIGIN + "/" + name, timeout=20) as response:
            raw = response.read()
            assert response.status == 200
        assert len(raw) == record["size"] and hashlib.sha256(raw).hexdigest() == record["sha256"], name
        assets.append(name)
    with urllib.request.urlopen(ORIGIN + "/sensor-onboarding", timeout=20) as response:
        assert hashlib.sha256(response.read()).hexdigest() == manifest["files"]["index.html"]["sha256"]
    try:
        urllib.request.urlopen(ORIGIN + "/api/iot/admin/v1/screens", timeout=20)
        raise AssertionError("ANONYMOUS_API_MUST_REJECT")
    except urllib.error.HTTPError as error:
        assert error.code == 401
    helper = runpy.run_path("/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-hk-air-address-20261009/scripts/live_hk_gateway_step.py")
    api = helper["Admin"]()
    try:
        api.login()
        config = api.call("/gateways/" + helper["GATEWAY"] + "/configuration")
        digest = hashlib.sha256(config["payload"].encode()).hexdigest()
        assert digest == EXPECTED_CONFIG
        payload = json.loads(config["payload"])
        drafts = [api.call("/sensor-model-templates/drafts/" + identifier) for identifier in ("71a6b965-c352-41b1-aeb0-967e2dea9537", "dcf074ba-adb6-4f1d-8fa1-77939c9e6d09")]
        result = {"commit": manifest["commit"], "public_assets_verified": len(assets), "onboarding_route": 200, "anonymous_api": 401,
                  "config": {"desired": config["desired_revision"], "reported": config["reported_revision"], "status": config["sync_status"], "sha256": digest, "devices": len(payload["devices"]), "channels": sum(len(d["channels"]) for d in payload["devices"])},
                  "drafts": [{"id": d["draft_id"], "revision": d["revision"], "status": d["status"]} for d in drafts]}
    finally:
        api.close()
    (ROOT / "output/sensor-flow-live-verification.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    print(json.dumps(verify(), sort_keys=True))
