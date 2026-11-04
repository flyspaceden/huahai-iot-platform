"""只读取清单中精确确认的历史品质／建议；不为基地或新资料补默认塘。"""

from dataclasses import asdict
from datetime import datetime
from types import SimpleNamespace

from huahai_iot.advice import AdviceStatus
from huahai_iot_farm.repository import FarmError, fail, serializable

from .metadata_repository import MetadataRepositoryError
from .security import canonical_json_hash

MAX_RECORDS = 5000


def _batch_identity(batch):
    return (
        None
        if batch is None
        else {
            "batch_id": str(batch.batch_id),
            "station_id": str(batch.station_id),
            "farm_managed": batch.farm_managed,
        }
    )


def inspection_identity(record, batch):
    return {
        "schema_version": 1,
        "kind": "INSPECTION",
        "station_id": str(batch.station_id),
        "batch": _batch_identity(batch),
        "record": serializable(asdict(record)),
    }


def advice_identity(record, batch=None):
    return {
        "schema_version": 1,
        "kind": "ADVICE",
        "station_id": str(record.station_id),
        "batch": _batch_identity(batch),
        "record": serializable(asdict(record)),
    }


def _time(value):
    if value is None:
        return None
    result = (
        value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    )
    if result.tzinfo is None:
        raise ValueError("time zone required")
    return result


def _confirmed(tx, unit, kind, identifier, identity):
    proof = tx.one(
        "SELECT farm.legacy_pond_target(%s,%s,%s) AS proof", (unit["unit_id"], kind, str(identifier))
    )["proof"]
    if proof is None:
        return None, False
    digest = canonical_json_hash(identity)
    expected = {
        "basis": "LEGACY_CONFIRMED",
        "organization_id": str(tx.org),
        "station_id": str(unit["station_id"]),
        "unit_id": str(unit["unit_id"]),
        "kind": kind,
        "resource_id": str(identifier),
        "control_eligible": False,
    }
    if (
        not isinstance(proof, dict)
        or any(proof.get(key) != value for key, value in expected.items())
        or proof.get("original_identity_hash") != digest
        or proof.get("expected_identity_hash") != digest
        or proof.get("original_identity") != identity
    ):
        return None, True
    try:
        cutoff = _time(proof.get("cutoff_at"))
    except (TypeError, ValueError):
        return None, True
    return cutoff, cutoff is None


def _advices(repository):
    if not getattr(repository, "supports_phase4_keyset_pagination", False):
        rows = repository.list_advices()
        if len(rows) > MAX_RECORDS:
            fail("SCREEN_LEGACY_LIMIT", "历史建议目录过大，暂不能完整读取", 503)
        return rows
    rows, seen, after = [], set(), ""
    while True:
        page = repository.page_advices(after=after, limit=200, review_status=AdviceStatus.APPROVED)
        rows.extend(page.items)
        if len(rows) > MAX_RECORDS:
            fail("SCREEN_LEGACY_LIMIT", "历史建议目录过大，暂不能完整读取", 503)
        if not page.next_key:
            return rows
        if page.next_key in seen or not page.items:
            fail("SCREEN_LEGACY_PAGE_INVALID", "历史建议分页未能核实，请重新读取", 503)
        seen.add(page.next_key)
        after = page.next_key


def read(tx, unit, repository, config, now):
    result = {"inspections": [], "advice": [], "module_status": {}}

    def current_batch(kind, identifier, expected_batch):
        value = tx.one(
            "SELECT farm.screen_legacy_batch(%s,%s,%s) AS batch", (unit["unit_id"], kind, str(identifier))
        )["batch"]
        if (
            not isinstance(value, dict)
            or value.get("batch_id") != str(expected_batch)
            or value.get("station_id") != str(unit["station_id"])
            or value.get("farm_managed") is not False
        ):
            return None
        return SimpleNamespace(**value)

    def inspections():
        found, review = [], False
        rows = repository.list_inspections()
        if len(rows) > MAX_RECORDS:
            fail("SCREEN_LEGACY_LIMIT", "历史品质目录过大，暂不能完整读取", 503)
        for row in rows:
            batch = current_batch("INSPECTION", row.inspection_id, row.batch_id)
            if (
                not batch
                or batch.farm_managed
                or str(batch.station_id) != str(unit["station_id"])
                or str(row.status) not in {"PASS", "FAIL", "INCONCLUSIVE"}
                or row.finalized_at is None
                or row.cancelled_at is not None
            ):
                continue
            cutoff, mismatch = _confirmed(
                tx, unit, "INSPECTION", row.inspection_id, inspection_identity(row, batch)
            )
            review |= mismatch
            if cutoff is None:
                continue
            if row.created_at > cutoff or row.finalized_at > cutoff:
                review = True
                continue
            found.append(
                {
                    "inspection_id": str(row.inspection_id),
                    "batch_id": str(row.batch_id),
                    "status": str(row.status),
                    "finalized_at": row.finalized_at,
                    "source_type": row.source_type,
                    "unit_id": str(unit["unit_id"]),
                    "attribution_basis": "LEGACY_CONFIRMED",
                    "historical_only": True,
                    "read_only": True,
                    "control_eligible": False,
                }
            )
        found.sort(key=lambda row: (row["finalized_at"], row["inspection_id"]), reverse=True)
        return found, review

    def advice():
        found, review = [], False
        for row in _advices(repository):
            if (
                str(row.station_id) != str(unit["station_id"])
                or str(row.review_status) != "APPROVED"
                or row.reviewed_at is None
                or row.valid_from > now
                or (row.valid_until is not None and row.valid_until <= now)
            ):
                continue
            batch = current_batch("ADVICE", row.advice_id, row.batch_id) if row.batch_id else None
            if row.batch_id and (
                not batch or batch.farm_managed or str(batch.station_id) != str(unit["station_id"])
            ):
                continue
            cutoff, mismatch = _confirmed(tx, unit, "ADVICE", row.advice_id, advice_identity(row, batch))
            review |= mismatch
            if cutoff is None:
                continue
            if row.generated_at > cutoff or row.reviewed_at > cutoff:
                review = True
                continue
            found.append(
                {
                    "advice_id": str(row.advice_id),
                    "title": row.title,
                    "content": row.content,
                    "severity": str(row.severity),
                    "valid_until": row.valid_until,
                    "unit_id": str(unit["unit_id"]),
                    "attribution_basis": "LEGACY_CONFIRMED",
                    "historical_only": True,
                    "read_only": True,
                    "control_eligible": False,
                }
            )
        return found, review

    for name, loader in (("inspections", inspections), ("advice", advice)):
        if name not in config["modules"]:
            result["module_status"][name] = "DISABLED"
            continue
        if name == "advice" and "iot.advice.read" not in tx.permissions():
            result["module_status"][name] = "FORBIDDEN"
            continue
        if repository is None:
            result["module_status"][name] = "UNAVAILABLE"
            continue
        try:
            values, review = loader()
            result[name] = values
            result["module_status"][name] = "NEEDS_REVIEW" if review else "OK" if values else "NO_DATA"
        except MetadataRepositoryError as error:
            if error.status_code == 401:
                fail("AUTH_REQUIRED", "大屏身份已失效，请重新登录", 401)
            result["module_status"][name] = "FORBIDDEN" if error.status_code in {403, 404} else "UNAVAILABLE"
        except FarmError as error:
            if error.status in {401, 403, 404}:
                raise
            result["module_status"][name] = "UNAVAILABLE"
    return result
