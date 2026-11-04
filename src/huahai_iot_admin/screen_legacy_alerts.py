"""已确认清单中的旧预警快照；独立于活动事件、通知及声音。"""

from contextlib import nullcontext
from datetime import datetime
from uuid import UUID

import psycopg

from huahai_iot_farm.repository import fail

STATUSES = {"OPEN", "ACKNOWLEDGED", "RESOLVED", "SUPPRESSED"}
SEVERITIES = {"INFO", "WARNING", "LOW", "MEDIUM", "HIGH", "CRITICAL"}
FIELDS = (
    "alert_id",
    "organization_id",
    "station_id",
    "unit_id",
    "alert_type",
    "title",
    "message",
    "metric_code",
    "severity",
    "original_status",
    "triggered_at",
    "original_acknowledged_at",
    "original_resolved_at",
    "original_suppressed_at",
    "source_type",
    "manifest_id",
    "manifest_hash",
    "cutoff_at",
    "archived_at",
    "attribution_basis",
    "historical_only",
    "read_only",
    "control_eligible",
    "notification_eligible",
    "evaluation_state",
)


def _instant(value):
    if not isinstance(value, (str, datetime)):
        return False
    try:
        parsed = (
            value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
        )
        return parsed.tzinfo is not None
    except ValueError:
        return False


def _uuid(value):
    try:
        return str(UUID(str(value))) == str(value)
    except (ValueError, TypeError):
        return False


def _valid(item, tx, unit):
    return (
        isinstance(item, dict)
        and all(field in item for field in FIELDS)
        and str(item["organization_id"]) == str(tx.org)
        and str(item["station_id"]) == str(unit["station_id"])
        and str(item["unit_id"]) == str(unit["unit_id"])
        and _uuid(item["alert_id"])
        and _uuid(item["manifest_id"])
        and isinstance(item["manifest_hash"], str)
        and len(item["manifest_hash"]) == 64
        and all(ch in "0123456789abcdef" for ch in item["manifest_hash"])
        and isinstance(item["original_status"], str)
        and item["original_status"] in STATUSES
        and isinstance(item["severity"], str)
        and item["severity"] in SEVERITIES
        and all(isinstance(item[field], str) for field in ("alert_type", "title", "message"))
        and (item["metric_code"] is None or type(item["metric_code"]) is int)
        and (item["source_type"] is None or isinstance(item["source_type"], str))
        and all(_instant(item[field]) for field in ("triggered_at", "cutoff_at", "archived_at"))
        and all(
            item[field] is None or _instant(item[field])
            for field in ("original_acknowledged_at", "original_resolved_at", "original_suppressed_at")
        )
        and item["attribution_basis"] == "LEGACY_CONFIRMED"
        and item["historical_only"] is True
        and item["read_only"] is True
        and item["control_eligible"] is False
        and item["notification_eligible"] is False
        and item["evaluation_state"] == "PENDING_NEW_OBSERVATION"
    )


def read(tx, unit, config):
    if "alerts" not in config["modules"]:
        return [], "DISABLED"
    if "iot.alerts.read" not in tx.permissions():
        return [], "FORBIDDEN"
    connection = getattr(tx, "connection", None)
    try:
        with connection.transaction() if connection is not None else nullcontext():
            data = tx.one("SELECT farm.screen_pond_legacy_alerts(%s) AS history", (unit["unit_id"],))[
                "history"
            ]
    except psycopg.errors.RaiseException as error:
        if error.diag.message_primary == "HUAI_REASON:RESOURCE_NOT_FOUND":
            fail()
        return [], "UNAVAILABLE"
    except psycopg.Error:
        return [], "UNAVAILABLE"
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("module_status"), str)
        or data.get("module_status") not in {"OK", "NO_DATA", "NEEDS_REVIEW", "UNAVAILABLE"}
        or not isinstance(data.get("items"), list)
        or len(data["items"]) > 5000
    ):
        return [], "UNAVAILABLE"
    if (
        data["module_status"] == "UNAVAILABLE"
        or data["module_status"] == "OK"
        and not data["items"]
        or data["module_status"] == "NO_DATA"
        and data["items"]
    ):
        return [], "UNAVAILABLE"
    values, seen, review = [], set(), data["module_status"] == "NEEDS_REVIEW"
    for item in data["items"]:
        if not _valid(item, tx, unit) or item["alert_id"] in seen:
            review = True
            continue
        seen.add(item["alert_id"])
        values.append({field: item[field] for field in FIELDS})
    return values, "NEEDS_REVIEW" if review else "OK" if values else "NO_DATA"
