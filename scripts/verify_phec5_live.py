"""Scoped normal-API proof. Default read-only; --prepare-draft uploads locally parsed PDF."""

import argparse
import base64
import hashlib
import json
import runpy
import urllib.error
import urllib.request
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://iot-admin.huahainongke.com"
MANUAL = Path(
    "/Users/jamesheden/Library/Containers/com.tencent.xinWeChat/Data/Documents/"
    "xwechat_files/wxid_wh9yu90a76rl22_facf/temp/drag/"
    "RS-PHEC5-N01-3一体式五要素变送器用户手册.pdf"
)
ORG = "00000000-0000-0000-0000-000000000001"
EXPECTED_CONFIG = "3413fcca4ae2c06781f6686d06b0e1de51f56fbdb04607e9a03555d0e926a817"


def verify(prepare_draft=False):
    manifest = json.loads((ROOT / "output/phec5-20261021-r1/edge/manifest.json").read_text())
    for name, record in manifest["files"].items():
        with urllib.request.urlopen(ORIGIN + "/" + name, timeout=20) as response:
            raw = response.read()
            assert response.status == 200
        assert len(raw) == record["size"] and hashlib.sha256(raw).hexdigest() == record["sha256"]
    try:
        urllib.request.urlopen(ORIGIN + "/api/iot/admin/v1/screens", timeout=20)
        raise AssertionError("ANONYMOUS_API_MUST_REJECT")
    except urllib.error.HTTPError as error:
        assert error.code == 401
    helper = runpy.run_path(
        "/Users/jamesheden/Desktop/华海农业物联网/"
        "huahai-iot-platform-hk-air-address-20261009/scripts/live_hk_gateway_step.py"
    )
    api = helper["Admin"]()
    result = {"commit": manifest["commit"], "public_assets_verified": 8, "anonymous_api": 401}
    try:
        api.login()
        rows = api.call("/metrics?limit=200")
        metrics = [row for row in rows if row["code"] in (41210, 41211)]
        assert len(metrics) == 2 and all(
            row["unit"] == "ppm" and row["registry_status"] == "ACTIVE" for row in metrics
        )
        result["metrics"] = metrics
        before = api.call("/gateways/" + helper["GATEWAY"] + "/configuration")
        digest = hashlib.sha256(before["payload"].encode()).hexdigest()
        assert digest == EXPECTED_CONFIG
        if prepare_draft:
            content = MANUAL.read_bytes()
            digest_manual = hashlib.sha256(content).hexdigest()
            prefix = "phec5-local-20261021-" + digest_manual[:24]
            document = api.call(
                "/sensor-documents",
                {
                    "organization_id": ORG,
                    "template_id": str(uuid5(NAMESPACE_URL, ORG + ":phec5:" + digest_manual)),
                    "filename": MANUAL.name,
                    "declared_media_type": "application/pdf",
                    "content_base64": base64.b64encode(content).decode(),
                },
                key=prefix + "-upload",
            )
            parsed = api.call(
                "/sensor-documents/" + document["document_id"] + "/parse",
                {"expected_document_revision": document["revision"]},
                key=prefix + "-parse",
            )
            draft = api.call("/sensor-model-templates/drafts/" + parsed["draft_id"])
            assert draft["status"] == "DRAFT" and not draft["sample_frames"]
            candidate = draft["candidate"]
            assert [o["metric_code"] for o in candidate["outputs"]] == [41202, 41204, 41201, 41210, 41211]
            assert candidate["outputs"][1]["scale"] == 0
            assert len(candidate["range_options"][0]["options"]) == 2
            assert any("温度来源" in issue for issue in draft["unresolved_issues"])
            result["manual"] = {
                "sha256": digest_manual,
                "document_id": document["document_id"],
                "document_state": document["state"],
                "draft_id": draft["draft_id"],
                "draft_revision": draft["revision"],
                "draft_status": draft["status"],
                "parse_summary": parsed["parse_summary"],
                "blocks": candidate["blocks"],
                "outputs": candidate["outputs"],
                "range_options": candidate["range_options"],
                "unresolved_issues": draft["unresolved_issues"],
                "sample_count": 0,
            }
        after = api.call("/gateways/" + helper["GATEWAY"] + "/configuration")
        assert hashlib.sha256(after["payload"].encode()).hexdigest() == digest
        config = json.loads(after["payload"])
        result["configuration"] = {
            "desired": after["desired_revision"],
            "reported": after["reported_revision"],
            "status": after["sync_status"],
            "sha256": digest,
            "devices": len(config["devices"]),
            "channels": sum(len(d["channels"]) for d in config["devices"]),
        }
    finally:
        api.close()
    (ROOT / "output/phec5-live-verification.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-draft", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verify(args.prepare_draft), ensure_ascii=False, sort_keys=True))
