"""Company-wide static map documents; production authorization remains separate."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from . import models as m
from .pond_map_provider import PROCESSING_VERSION, PondMapExtraction
from .repository import FarmError, fail, items, serializable

MAX_IMAGE_BYTES = m.POND_MAP_MAX_BYTES
DECISIONS = {
    "CREATE": "CREATED",
    "CORRECT_AREA": "CORRECTED",
    "CORRECT_CODE": "CORRECTED",
    "KEEP_EXISTING": "KEPT_EXISTING",
    "IGNORE": "IGNORED",
}


class MapCreate(m.Command):
    station_id: UUID
    asset_id: UUID
    title: str = Field(default="塘图", min_length=1, max_length=200)
    default_group_id: UUID | None = None


class Analyze(m.Command):
    expected_version: int = Field(strict=True, ge=1)


class Resolve(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    decision: str
    group_id: UUID | None = None
    code: str | None = Field(default=None, max_length=64)
    area_value: str | None = None
    area_unit: str | None = Field(default=None, max_length=20)
    expected_unit_version: int | None = Field(default=None, strict=True, ge=1)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("decision")
    @classmethod
    def known_decision(cls, value):
        if value not in DECISIONS:
            raise ValueError("未知核对操作")
        return value

    @model_validator(mode="after")
    def code_correction_contract(self):
        if self.decision == "CORRECT_CODE" and (
            normalized_code(self.code) is None or self.expected_unit_version is None
        ):
            raise ValueError("更正塘号须提供有效编号和所见塘档案版本")
        return self


def member(tx):
    if not tx.one("SELECT farm.pond_map_member() AS allowed")["allowed"]:
        fail("SCOPE_FORBIDDEN", "当前公司成员关系无效", 403)
    tx.membership()
    admin = tx.one("SELECT nullif(current_setting('farm.admin_id',true),'') AS id")["id"]
    if admin:
        current = tx.one("SELECT farm.pond_map_iam_context(%s,%s,%s) AS value", (tx.actor, admin, tx.org))[
            "value"
        ]
        if not current:
            fail("SCOPE_FORBIDDEN", "当前后台身份或使用面已不可用", 403)
        tx.iam_stations = current["iam_stations"]
        tx.pond_map_company_write_allowed = current["company_write_allowed"]
        tx.platform_permission_admin = False
        tx.owner_permission_admin = False
        tx.execute(
            "SELECT set_config('farm.platform_super_admin',%s,true)",
            ("true" if current["platform_super_admin"] else "false",),
        )
    return admin


def can_write(tx, station_id=None):
    if not getattr(tx, "pond_map_company_write_allowed", True):
        return False
    limited = getattr(tx, "iam_stations", None)
    if limited is None:
        return True
    if station_id is not None:
        return str(station_id) in {str(value) for value in limited}
    return bool(
        tx.one(
            "SELECT 1 FROM iot.stations WHERE organization_id=%s AND station_id=ANY(%s::uuid[]) LIMIT 1",
            (tx.org, limited),
        )
    )


def write_member(tx):
    member(tx)
    if not can_write(tx):
        fail("SCOPE_FORBIDDEN", "当前后台公司或基地写范围不可用", 403)


def station(tx, station_id, *, write=False):
    row = tx.one(
        "SELECT station_id,name,status FROM iot.stations WHERE organization_id=%s AND station_id=%s",
        (tx.org, station_id),
    )
    if not row:
        fail()
    if write and not can_write(tx, station_id):
        fail("SCOPE_FORBIDDEN", "不在当前后台基地授权范围", 403)
    return row


def groups(tx, station_id=None):
    if "structure.unit.create" not in tx.permissions() or not can_write(tx, station_id):
        return []
    scope, params = tx.scope_sql("group", "g")
    return tx.all(
        f"""SELECT g.group_id,g.station_id,g.name FROM farm.management_groups g WHERE g.organization_id=%s
        AND ({scope}) AND (%s::uuid IS NULL OR g.station_id=%s)""",
        (tx.org, *params, station_id, station_id),
    )


def options(tx, service):
    member(tx)
    permissions = tx.permissions()
    writable = can_write(tx)
    return {
        "stations": tx.all(
            "SELECT station_id,name FROM iot.stations WHERE organization_id=%s ORDER BY name,station_id",
            (tx.org,),
        ),
        "groups": groups(tx),
        "capabilities": {
            "upload": writable and "pond_maps.upload" in permissions,
            "analyze": writable and "pond_maps.analyze" in permissions,
            "resolve": writable and "pond_maps.resolve" in permissions,
            "correct_code": writable and "pond_maps.correct_code" in permissions,
            "create_unit": writable and "structure.unit.create" in permissions,
            "provider_configured": service.pond_map_provider is not None,
        },
    }


def document(tx, map_id):
    row = tx.one(
        "SELECT * FROM farm.pond_map_documents WHERE organization_id=%s AND map_id=%s", (tx.org, map_id)
    )
    if not row:
        fail()
    return row


def job_view(row):
    if row is None:
        return None
    keys = (
        "job_id",
        "map_id",
        "state",
        "version",
        "created_at",
        "error_code",
        "apply_state",
        "provider_code",
        "model",
        "processing_version",
        "image_sha256",
    )
    label, message = {
        "QUEUED": ("等待识别", "已加入识别队列。"),
        "RUNNING": ("正在识别", "正在读取塘号和面积。"),
        "SUCCEEDED": ("识别完成", "请查看识别结果并核对塘号和面积。"),
        "FAILED_BEFORE_ATTEMPT": ("暂未开始识别", "原图已保存，尚未调用识别服务。"),
        "HELD_PERMISSION": ("等待权限核对", "权限已变化，原图已保存，请由有权限的人员核对。"),
    }.get(row["state"], ("未取得可用识别结果", "原图已保存，本次没有可用结果。"))
    if row["state"] == "UNKNOWN":
        label = {
            "POND_MAP_RESULT_INVALID": "识别输出未通过校验",
            "POND_MAP_PROVIDER_TIMEOUT": "识别超时",
            "POND_MAP_RESPONSE_TOO_LARGE": "识别输出超过处理上限",
            "POND_MAP_RESULT_TOO_LARGE": "识别输出超过处理上限",
        }.get(row["error_code"], label)
    return {
        **{key: row[key] for key in keys},
        "attempt_started": row["attempt_started_at"] is not None,
        "status_label": label,
        "status_message": message,
    }


def map_view(tx, row):
    latest = tx.one(
        """SELECT job_id,state FROM farm.pond_map_jobs WHERE organization_id=%s AND map_id=%s ORDER BY
        created_at DESC,job_id DESC LIMIT 1""",
        (tx.org, row["map_id"]),
    )
    return {
        **{
            key: row[key]
            for key in (
                "map_id",
                "station_id",
                "title",
                "asset_id",
                "image_sha256",
                "version",
                "created_at",
                "default_group_id",
            )
        },
        "latest_job": latest,
    }


def list_maps(tx):
    member(tx)
    rows = tx.page(
        "SELECT * FROM farm.pond_map_documents WHERE organization_id=%s ORDER BY created_at DESC,map_id DESC",
        (tx.org,),
        id_key="map_id",
    )
    value = items(rows)
    value["items"] = [map_view(tx, row) for row in rows]
    return value


def create_map(tx, body):
    member(tx)
    tx.require("pond_maps.upload")
    station(tx, body.station_id, write=True)
    if body.default_group_id:
        tx.require("structure.unit.create")
        group = tx.resource("group", body.default_group_id)
        if str(group["station_id"]) != str(body.station_id):
            fail("VALIDATION_FAILED", "默认管理组不属于选定基地", 422)

    def save():
        asset = tx.one(
            """SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s AND uploaded_by=%s AND
            upload_state='VERIFIED' AND upload_purpose='POND_MAP'""",
            (tx.org, body.asset_id, tx.actor),
        )
        if (
            not asset
            or asset["byte_size"] > MAX_IMAGE_BYTES
            or asset["content_type"] not in {"image/png", "image/jpeg"}
        ):
            fail("VALIDATION_FAILED", "须使用本人已验证的专用JPEG/PNG塘图，最多8MiB", 422)
        return map_view(
            tx,
            tx.insert(
                "pond_map_documents",
                {
                    "organization_id": tx.org,
                    "station_id": body.station_id,
                    "asset_id": body.asset_id,
                    "image_sha256": asset["sha256"],
                    "title": body.title,
                    "default_group_id": body.default_group_id,
                    "created_by": tx.actor,
                },
            ),
        )

    return tx.command("pond-maps", body, save)


def analyze(tx, map_id, body, service):
    admin = member(tx)
    tx.require("pond_maps.analyze")
    source = document(tx, map_id)
    station(tx, source["station_id"], write=True)
    if source["version"] != body.expected_version:
        fail("VERSION_CONFLICT", "图件版本已变化", 409)
    provider = service.pond_map_provider

    def queue():
        if provider is None:
            fail("POND_MAP_PROVIDER_NOT_CONFIGURED", "塘图识别服务未配置；原图已保留", 503)
        profile = provider.cache_profile
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"pond-map-image:{tx.org}:{source['image_sha256']}:{profile}",),
        )
        previous = tx.one(
            """SELECT * FROM farm.pond_map_jobs WHERE organization_id=%s AND image_sha256=%s AND
            provider_profile=%s AND state IN ('QUEUED','RUNNING','UNKNOWN','HELD_PERMISSION') ORDER BY
            created_at DESC LIMIT 1""",
            (tx.org, source["image_sha256"], profile),
        )
        if previous:
            if previous["state"] in {"UNKNOWN", "HELD_PERMISSION"} or (
                previous["state"] == "RUNNING"
                and previous["attempt_started_at"] is not None
                and tx.one("SELECT %s<=clock_timestamp() AS expired", (previous["lease_until"],))["expired"]
            ):
                fail("POND_MAP_ATTEMPT_UNKNOWN", "已有调用结果待核对，不得以新命令重复付费识别", 409)
            if str(previous["map_id"]) != str(map_id):
                fail("POND_MAP_IMAGE_BUSY", "同图已有识别任务，请先核对其结果", 409)
            return job_view(previous)
        return job_view(
            tx.insert(
                "pond_map_jobs",
                {
                    "organization_id": tx.org,
                    "map_id": map_id,
                    "input_asset_id": source["asset_id"],
                    "image_sha256": source["image_sha256"],
                    "input_map_version": source["version"],
                    "created_by": tx.actor,
                    "auth_origin": "IAM" if admin else "BUSINESS",
                    "admin_user_id": admin,
                    "provider_code": provider.provider_code,
                    "model": provider.model,
                    "provider_profile": profile,
                    "processing_version": getattr(provider, "processing_version", PROCESSING_VERSION),
                },
            )
        )

    return tx.command(f"pond-map-analyze:{map_id}", body, queue)


def static_unit(tx, unit_id):
    return (
        tx.one(
            """SELECT unit_id,code,area_value,area_unit,version,unit_type FROM farm.production_units WHERE
            organization_id=%s AND unit_id=%s""",
            (tx.org, unit_id),
        )
        if unit_id
        else None
    )


def unit_projection(row):
    return (
        {key: row[key] for key in ("unit_id", "code", "area_value", "area_unit", "version")} if row else None
    )


def _can_update(tx, unit_id):
    if "structure.unit.update" not in tx.permissions():
        return False
    scope, params = tx.scope_sql("unit", "u")
    return bool(
        tx.one(
            f"""SELECT 1 FROM farm.production_units u
            WHERE u.organization_id=%s AND u.unit_id=%s AND ({scope})""",
            (tx.org, unit_id, *params),
        )
    )


def matched_unit(tx, row):
    if row["matched_unit_id"]:
        return static_unit(tx, row["matched_unit_id"])
    if not row["normalized_code"]:
        return None
    source = document(tx, row["map_id"])
    return tx.one(
        """SELECT unit_id,code,area_value,area_unit,version,unit_type FROM farm.production_units WHERE
        organization_id=%s AND station_id=%s AND code=%s""",
        (tx.org, source["station_id"], row["normalized_code"]),
    )


def item_view(tx, row):
    keys = (
        "item_id",
        "job_id",
        "code_text",
        "area_text",
        "area_value",
        "area_unit",
        "bbox",
        "uncertainties",
        "source_text",
        "state",
        "reason_codes",
        "version",
    )
    actions = []
    permissions = tx.permissions()
    existing = matched_unit(tx, row)
    can_open_unit = False
    if existing and "production.read" in permissions:
        try:
            tx.resource("unit", existing["unit_id"])
            can_open_unit = True
        except FarmError as error:
            if error.status not in {403, 404}:
                raise
    source = document(tx, row["map_id"])
    writable = can_write(tx, source["station_id"])
    if row["state"] == "NEEDS_REVIEW" and "pond_maps.resolve" in permissions and writable:
        actions = ["IGNORE"]
        if groups(tx, source["station_id"]):
            actions.insert(0, "CREATE")
        if existing:
            actions.append("KEEP_EXISTING")
            if existing["unit_type"] == "POND" and _can_update(tx, existing["unit_id"]):
                actions.append("CORRECT_AREA")
    if (
        row["matched_unit_id"]
        and row["state"] != "IGNORED"
        and existing
        and existing["unit_type"] == "POND"
        and "pond_maps.correct_code" in permissions
        and writable
        and _can_update(tx, existing["unit_id"])
    ):
        actions.append("CORRECT_CODE")
    decision = tx.one(
        """SELECT decision FROM farm.pond_map_decisions WHERE organization_id=%s AND item_id=%s
        AND decision=ANY(%s::text[]) ORDER BY (after_value->'item'->>'version')::bigint DESC NULLS LAST,
        created_at DESC,decision_id DESC LIMIT 1""",
        (tx.org, row["item_id"], list(DECISIONS)),
    )
    return {
        **{key: row[key] for key in keys},
        "normalized_code": row.get("normalized_code"),
        "matched_unit": unit_projection(existing),
        "can_open_unit": can_open_unit,
        "allowed_actions": actions,
        "resolved_decision": decision["decision"] if decision else None,
    }


def item_rows(tx, job_id):
    return tx.all(
        "SELECT * FROM farm.pond_map_items WHERE organization_id=%s AND job_id=%s ORDER BY position",
        (tx.org, job_id),
    )


def detail(tx, map_id):
    member(tx)
    source = document(tx, map_id)
    latest = tx.one(
        """SELECT * FROM farm.pond_map_jobs WHERE organization_id=%s AND map_id=%s ORDER BY created_at
        DESC,job_id DESC LIMIT 1""",
        (tx.org, map_id),
    )
    return {
        "map": map_view(tx, source),
        "latest_job": job_view(latest),
        "items": [item_view(tx, row) for row in item_rows(tx, latest["job_id"])] if latest else [],
    }


def job_detail(tx, job_id):
    member(tx)
    row = tx.one("SELECT * FROM farm.pond_map_jobs WHERE organization_id=%s AND job_id=%s", (tx.org, job_id))
    if not row:
        fail()
    return {**job_view(row), "items": [item_view(tx, item) for item in item_rows(tx, job_id)]}


def normalized_code(value):
    if not isinstance(value, str):
        return None
    result = value.strip()
    return (
        result
        if result and len(result) <= 64 and not any(ord(c) < 32 or ord(c) == 127 for c in result)
        else None
    )


def recognition_code(value):
    code = normalized_code(value)
    if code and code[-1] in {"#", "＃"}:
        code = code[:-1].rstrip()
        return normalized_code(code) if code and code[-1] not in {"#", "＃"} else None
    return code


def area(value, unit):
    try:
        number = Decimal(value)
        if (
            not number.is_finite()
            or number <= 0
            or number >= Decimal("1000000000000000")
            or number != number.quantize(Decimal("0.001"))
            or unit not in {"亩", "平方米", "公顷"}
        ):
            raise ValueError
    except (ValueError, InvalidOperation, TypeError):
        fail("VALIDATION_FAILED", "面积须为正数、最多3位小数且单位明确", 422)
    return number, unit


def extraction_items(extraction):
    if not isinstance(extraction, PondMapExtraction):
        fail("POND_MAP_RESULT_INVALID", "识别结果不符合冻结契约", 503)
    counts = Counter(recognition_code(item.code_text) for item in extraction.items)
    box_codes = {}
    for item in extraction.items:
        code = recognition_code(item.code_text)
        if code and item.bbox is not None:
            box_codes.setdefault(item.bbox, set()).add(code)
    result = []
    for position, item in enumerate(extraction.items):
        code = recognition_code(item.code_text)
        reasons = list(extraction.uncertainties) + list(item.uncertainties)
        if not item.readable or code is None:
            reasons.append("UNREADABLE_CODE")
        if code and counts[code] > 1:
            reasons.append("DUPLICATE_CODE_IN_IMAGE")
        if code and item.bbox is not None and len(box_codes[item.bbox]) > 1:
            reasons.append("DUPLICATE_IMAGE_LOCATION")
        if item.area_text and item.area_value is None:
            reasons.append("UNREADABLE_AREA")
        try:
            area(item.area_value, item.area_unit)
        except Exception:
            reasons.append("AREA_REQUIRES_CONFIRMATION")
        result.append(
            {
                **item.model_dump(mode="json"),
                "item_id": str(uuid4()),
                "position": position,
                "normalized_code": code,
                "reason_codes": list(dict.fromkeys(reasons)),
            }
        )
    return result


def _area_history(tx, unit, new, item_id, reason):
    tx.insert(
        "unit_area_revisions",
        {
            "organization_id": tx.org,
            "unit_id": new["unit_id"],
            "item_id": item_id,
            "actor_id": tx.actor,
            "old_area_value": unit.get("area_value"),
            "old_area_unit": unit.get("area_unit"),
            "new_area_value": new["area_value"],
            "new_area_unit": new["area_unit"],
            "previous_unit_version": unit.get("version", 0),
            "unit_version": new["version"],
            "reason": reason,
        },
    )


def _new_unit(tx, source, group_id, code, value, unit):
    tx.require("structure.unit.create")
    group = tx.resource("group", group_id)
    if str(group["station_id"]) != str(source["station_id"]):
        fail("VALIDATION_FAILED", "新塘管理组不属于图件基地", 422)
    created = tx.one(
        """INSERT INTO
        farm.production_units(organization_id,station_id,group_id,unit_type,name,code,area_value,area_unit,created_by)
        VALUES(%s,%s,%s,'POND',%s,%s,%s,%s,%s) ON CONFLICT(station_id,code) DO NOTHING RETURNING *""",
        (tx.org, source["station_id"], group_id, code, code, value, unit, tx.actor),
    )
    if not created:
        fail("VERSION_CONFLICT", "同编码已有档案，请重新核对，不覆盖旧档案", 409)
    return created


def resolve(tx, item_id, body):
    member(tx)
    tx.require("pond_maps.correct_code" if body.decision == "CORRECT_CODE" else "pond_maps.resolve")
    initial = tx.one(
        "SELECT * FROM farm.pond_map_items WHERE organization_id=%s AND item_id=%s", (tx.org, item_id)
    )
    if not initial:
        fail()
    source = document(tx, initial["map_id"])
    station(tx, source["station_id"], write=True)
    if body.decision == "CREATE":
        tx.require("structure.unit.create")
        target = body.group_id or source["default_group_id"]
        if not target or str(tx.resource("group", target)["station_id"]) != str(source["station_id"]):
            fail("VALIDATION_FAILED", "须明确本基地已有管理组", 422)
    elif body.decision in {"CORRECT_AREA", "CORRECT_CODE"}:
        tx.require("structure.unit.update")
        existing = (
            static_unit(tx, initial["matched_unit_id"])
            if body.decision == "CORRECT_CODE"
            else matched_unit(tx, initial)
        )
        if not existing or existing["unit_type"] != "POND":
            fail("VALIDATION_FAILED", "没有可核对的既有塘", 422)
        tx.resource("unit", existing["unit_id"])

    def apply():
        item = tx.one(
            "SELECT * FROM farm.pond_map_items WHERE organization_id=%s AND item_id=%s FOR UPDATE",
            (tx.org, item_id),
        )
        if not item:
            fail()
        valid_state = (
            item["state"] != "IGNORED" if body.decision == "CORRECT_CODE" else item["state"] == "NEEDS_REVIEW"
        )
        if item["version"] != body.expected_version or not valid_state:
            fail("VERSION_CONFLICT", "核对项已有新版本或已处理", 409)
        selected = None
        before_unit = matched_unit(tx, item)
        if body.decision == "CREATE":
            code = (recognition_code(body.code) if body.code is not None
                    else item["normalized_code"] or recognition_code(item["code_text"]))
            group_id = body.group_id or source["default_group_id"]
            if not code or not group_id:
                fail("VALIDATION_FAILED", "须明确编码和已有管理组", 422)
            value, unit = area(
                body.area_value if body.area_value is not None else item["area_value"],
                body.area_unit if body.area_unit is not None else item["area_unit"],
            )
            selected = _new_unit(tx, source, group_id, code, value, unit)
            _area_history(tx, {}, selected, item_id, body.reason)
        elif body.decision in {"CORRECT_AREA", "CORRECT_CODE", "KEEP_EXISTING"}:
            existing = (
                static_unit(tx, item["matched_unit_id"])
                if body.decision == "CORRECT_CODE"
                else matched_unit(tx, item)
            )
            if not existing:
                fail("VALIDATION_FAILED", "没有可核对的既有塘", 422)
            current = (
                tx.resource("unit", existing["unit_id"], True)
                if body.decision in {"CORRECT_AREA", "CORRECT_CODE"}
                else tx.one(
                    """SELECT unit_id,code,area_value,area_unit,version,unit_type FROM farm.production_units
                    WHERE organization_id=%s AND unit_id=%s FOR SHARE""",
                    (tx.org, existing["unit_id"]),
                )
            )
            if body.expected_unit_version != current["version"]:
                fail("VERSION_CONFLICT", "塘档案已有新版本", 409)
            before_unit = current
            selected = current
            if body.decision == "CORRECT_AREA":
                value, unit = area(body.area_value, body.area_unit)
                selected = tx.one(
                    """UPDATE farm.production_units SET area_value=%s,area_unit=%s,
                    version=version+1,updated_at=now()
                    WHERE organization_id=%s AND unit_id=%s AND version=%s RETURNING *""",
                    (value, unit, tx.org, current["unit_id"], body.expected_unit_version),
                )
                if not selected:
                    fail("VERSION_CONFLICT", "塘档案已有新版本", 409)
                _area_history(tx, current, selected, item_id, body.reason)
            elif body.decision == "CORRECT_CODE":
                code = recognition_code(body.code)
                if (
                    not code
                    or current["unit_type"] != "POND"
                    or str(current["station_id"]) != str(source["station_id"])
                ):
                    fail("VALIDATION_FAILED", "须指定原塘有效编号，不能改变档案归属", 422)
                if code == current["code"]:
                    fail("VALIDATION_FAILED", "塘号没有变化", 422)
                tx.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (f"pond-map-code:{tx.org}:{current['station_id']}:{code}",),
                )
                if tx.one(
                    """SELECT unit_id FROM farm.production_units WHERE organization_id=%s AND station_id=%s
                    AND code=%s AND unit_id<>%s""",
                    (tx.org, current["station_id"], code, current["unit_id"]),
                ):
                    fail("VERSION_CONFLICT", "该基地已有此塘号，不会合并档案，请重新核对", 409)
                selected = tx.one(
                    """UPDATE farm.production_units SET code=%s,version=version+1,updated_at=now()
                    WHERE organization_id=%s AND unit_id=%s AND version=%s RETURNING *""",
                    (code, tx.org, current["unit_id"], body.expected_unit_version),
                )
                if not selected:
                    fail("VERSION_CONFLICT", "塘档案已有新版本", 409)
        updated = tx.one(
            """UPDATE farm.pond_map_items SET
            state=%s,matched_unit_id=%s,reason_codes=%s,version=version+1 WHERE organization_id=%s
            AND item_id=%s AND version=%s RETURNING *""",
            (
                item["state"]
                if body.decision == "CORRECT_CODE" and item["state"] == "NEEDS_REVIEW"
                else DECISIONS[body.decision],
                selected["unit_id"] if selected else item["matched_unit_id"],
                Jsonb(item["reason_codes"] if body.decision == "CORRECT_CODE" else []),
                tx.org,
                item_id,
                body.expected_version,
            ),
        )
        if not updated:
            fail("VERSION_CONFLICT", "核对项已有新版本", 409)
        tx.insert(
            "pond_map_decisions",
            {
                "organization_id": tx.org,
                "item_id": item_id,
                "actor_id": tx.actor,
                "decision": body.decision,
                "payload": Jsonb(body.model_dump(mode="json")),
                "before_value": Jsonb(
                    serializable({"item": item, "unit_static": unit_projection(before_unit)})
                ),
                "after_value": Jsonb(
                    serializable(
                        {
                            "item": updated,
                            "unit_static": static_unit(tx, selected["unit_id"]) if selected else None,
                        }
                    )
                ),
            },
        )
        return {
            "item": item_view(tx, updated),
            "unit_static": unit_projection(static_unit(tx, selected["unit_id"])) if selected else None,
        }

    return tx.command(f"pond-map-resolve:{item_id}", body, apply)
