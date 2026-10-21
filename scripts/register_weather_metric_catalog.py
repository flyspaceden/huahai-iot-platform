"""Reviewed weather catalog via existing authenticated approval RPCs only.

No direct SQL, permission changes, device commands or automatic model calls.
Default is inspection; --apply follows ADD -> review -> apply with stable
idempotency keys. Existing mismatched/deprecated metrics are not overwritten.
The client provider keeps credentials outside this script and its output.
"""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

from huahai_iot.metrics import physical_sanity_range, require_metric

WEATHER_CODES = (41103, 41104, 41111, 41112, 41115, 41116, 41117, 41118, 41119, 41120)
PHEC5_CODES = (41210, 41211)
SOURCE = "docs/WEATHER_SENSOR_ONBOARDING_20261011.md; manufacturer register table pages12-13"
DEFAULT_HELPER = Path(
    "/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-hk-air-address-20261009"
    "/scripts/live_hk_gateway_step.py"
)


def metric_payload(code):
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
        "protocol_version": "v2.1+water" if 41200 <= code < 41300 else "v2.1+weather",
        "metadata": {
            "storage": ["tdengine"],
            "capability_group": "water" if 41200 <= code < 41300 else "weather",
            "governed_extension": "2026-10-21"
            if code in PHEC5_CODES
            else "2026-10-12"
            if code == 41209
            else "2026-10-11",
            "calibration_verified": False,
            "automatic_control_enabled": False,
            **(
                {
                    "unit_basis": "manufacturer_reported_ppm",
                    "not_equivalent_to": ["PSU", "‰"],
                    "wire_range_not_water_quality_threshold": True,
                }
                if code in PHEC5_CODES
                else {}
            ),
            **({"rainfall_period": "UNCONFIRMED"} if code == 41117 else {}),
        },
        "source_document_ref": "docs/PHEC5_AUTO_ONBOARDING_20261021.md; RS-PHEC5-N01-3 V1.2 pp4,9-10"
        if code in PHEC5_CODES
        else "docs/WATER_SENSOR_CHANNELS_20261012.md; RS-BA-N01-2 V1.2 pp4,9"
        if code == 41209
        else SOURCE,
        "compatibility_plan": "Additive catalog; preserve existing codes, facts, bindings and quality. "
        "No device command. Actual optional modules require manual review.",
        "schema_change_required": False,
        "base_version": 0,
    }


def _binding(item):
    return {name: item[name] for name in ("payload_hash", "object_hash", "scope_hash")}


def register(client, *, apply=False, codes=WEATHER_CODES):
    if codes not in (WEATHER_CODES, (41209,), PHEC5_CODES):
        raise ValueError("UNREVIEWED_CATALOG")
    principal = client.call("/me")
    if "PLATFORM_SUPER_ADMIN" not in principal.get("roles", []) or principal.get("mfa_assurance") is not True:
        raise ValueError("FRESH_AUTHENTICATED_ADMIN_REQUIRED")
    rows = client.call("/metrics?limit=200")
    if not isinstance(rows, list):
        raise ValueError("CATALOG_RESPONSE_INVALID")
    current = {row["code"]: row for row in rows}
    missing = []
    for code in codes:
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
            "existing_preserved": len(codes) - len(missing),
        }
    results = []
    for code in missing:
        payload = metric_payload(code)
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        catalog_prefix = (
            "water-phec5-20261021"
            if code in PHEC5_CODES
            else "water-catalog-20261012"
            if code == 41209
            else "weather-catalog-20261011"
        )
        prefix = f"{catalog_prefix}-{code}-{digest}"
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
    for code in codes:
        expected = metric_payload(code)
        if any(
            observed.get(code, {}).get(field) != expected[field]
            for field in ("unit", "value_type", "registry_status")
        ):
            raise ValueError(f"CATALOG_VERIFY_FAILED:{code}")
    return {"status": "APPLIED", "requests": results, "existing_preserved": len(codes) - len(missing)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--catalog", choices=("weather", "water", "phec5"), default="weather")
    parser.add_argument("--client-helper", type=Path, default=DEFAULT_HELPER)
    args = parser.parse_args()
    if not args.client_helper.is_file() or args.client_helper.is_symlink():
        raise ValueError("TRUSTED_LOCAL_CLIENT_REQUIRED")
    spec = importlib.util.spec_from_file_location("weather_admin_client", args.client_helper)
    provider = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(provider)
    client = provider.Admin()
    try:
        client.login()
        print(
            json.dumps(
                register(
                    client,
                    apply=args.apply,
                    codes=PHEC5_CODES
                    if args.catalog == "phec5"
                    else (41209,)
                    if args.catalog == "water"
                    else WEATHER_CODES,
                ),
                sort_keys=True,
            )
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()
