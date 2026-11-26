"""锦鲤通道指标目录登记：只走现有已鉴权的审批接口。

不直接写 SQL、不改权限、不下发设备命令。默认只检查；``--apply`` 才按
ADD -> review -> apply 走审批流程，幂等键稳定。已存在但字段不一致的指标
不覆盖，直接报错。凭据由外部 client provider 负责，不出现在本脚本和输出里。
"""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

from huahai_iot.metrics import physical_sanity_range, require_metric

# 白名单：只允许登记这两个新增编码。
KOI_CODES = (41212, 41213)
DEFAULT_HELPER = Path(
    "/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-hk-air-address-20261009"
    "/scripts/live_hk_gateway_step.py"
)


def metric_payload(code):
    if code not in KOI_CODES:
        raise ValueError("UNREVIEWED_CATALOG")
    metric = require_metric(code)
    minimum, maximum = physical_sanity_range(code)
    return {
        "action": "ADD",
        "code": code,
        "direction_domain": "STATION_REPORT",
        "name": metric.name,
        "unit": metric.unit,
        "value_type": "NUMBER",
        "recommended_interval_seconds": metric.recommended_interval_seconds,
        "display_interval_seconds": metric.display_interval_seconds,
        "valid_min": minimum,
        "valid_max": maximum,
        "allowed_station_types": [],
        "registry_status": "ACTIVE",
        "protocol_version": "v2.1+water",
        "metadata": {
            "storage": ["tdengine"],
            "capability_group": "water",
            "governed_extension": "2026-11-26",
            "calibration_verified": False,
            "automatic_control_enabled": False,
            "wire_range_not_water_quality_threshold": True,
        },
        "source_document_ref": "锦鲤通道一期计划 KOI_CHANNEL_PHASE1_PLAN_20261126 Task 4",
        "compatibility_plan": "Additive catalog; preserve existing codes, facts, bindings and quality. "
        "No device command. Probe model not yet selected; no sensor template added.",
        "schema_change_required": False,
        "base_version": 0,
    }


def _binding(item):
    return {name: item[name] for name in ("payload_hash", "object_hash", "scope_hash")}


def register(client, *, apply=False, codes=KOI_CODES):
    if tuple(codes) != KOI_CODES:
        raise ValueError("UNREVIEWED_CATALOG")
    principal = client.call("/me")
    if "PLATFORM_SUPER_ADMIN" not in principal.get("roles", []) or principal.get("mfa_assurance") is not True:
        raise ValueError("FRESH_AUTHENTICATED_ADMIN_REQUIRED")
    rows = client.call("/metrics?limit=200")
    if not isinstance(rows, list):
        raise ValueError("CATALOG_RESPONSE_INVALID")
    current = {row["code"]: row for row in rows}
    missing = []
    for code in KOI_CODES:
        metric = current.get(code)
        expected = metric_payload(code)
        if metric is None:
            missing.append(code)
        elif any(metric.get(field) != expected[field] for field in ("unit", "value_type", "registry_status")):
            raise ValueError(f"EXISTING_METRIC_CONFLICT:{code}")
    if not apply:
        return {
            "status": "READY_NOT_APPLIED",
            "missing_codes": missing,
            "existing_preserved": len(KOI_CODES) - len(missing),
        }
    results = []
    for code in missing:
        payload = metric_payload(code)
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        prefix = f"koi-catalog-20261126-{code}-{digest}"
        request = client.call("/metric-change-requests", payload, key=prefix + "-create")
        identifier = request["request_id"]
        request = client.call(f"/metric-change-requests/{identifier}")
        if request["status"] == "PENDING_REVIEW":
            client.call(
                f"/metric-change-requests/{identifier}/review",
                {
                    "version": request["version"],
                    "decision": "APPROVED",
                    **_binding(request),
                    "base_version": 0,
                },
                key=prefix + "-review",
            )
            request = client.call(f"/metric-change-requests/{identifier}")
        if request["status"] == "APPROVED":
            client.call(
                f"/metric-change-requests/{identifier}/apply",
                {"version": request["version"], **_binding(request)},
                key=prefix + "-apply",
            )
            request = client.call(f"/metric-change-requests/{identifier}")
        if request["status"] != "APPLIED":
            raise ValueError(f"METRIC_REQUEST_NOT_APPLIED:{code}:{request['status']}")
        results.append({"code": code, "request_id": identifier, "status": request["status"]})
    observed = {row["code"]: row for row in client.call("/metrics?limit=200")}
    for code in KOI_CODES:
        expected = metric_payload(code)
        if any(
            observed.get(code, {}).get(field) != expected[field]
            for field in ("unit", "value_type", "registry_status")
        ):
            raise ValueError(f"CATALOG_VERIFY_FAILED:{code}")
    return {"status": "APPLIED", "requests": results, "existing_preserved": len(KOI_CODES) - len(missing)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--client-helper", type=Path, default=DEFAULT_HELPER)
    args = parser.parse_args()
    if not args.client_helper.is_file() or args.client_helper.is_symlink():
        raise ValueError("TRUSTED_LOCAL_CLIENT_REQUIRED")
    spec = importlib.util.spec_from_file_location("koi_admin_client", args.client_helper)
    provider = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(provider)
    client = provider.Admin()
    try:
        client.login()
        print(json.dumps(register(client, apply=args.apply), sort_keys=True))
    finally:
        client.close()


if __name__ == "__main__":
    main()
