"""静态单元档案更正；生产事实、设备关联与原塘图证据均不改写。"""

from decimal import Decimal
from typing import Literal
from unicodedata import category

from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from . import models as m
from . import place_boxes
from . import pond_map_service as maps
from .repository import PageRows, fail, items, serializable

STATIC_FIELDS = (
    "unit_id",
    "organization_id",
    "station_id",
    "group_id",
    "unit_type",
    "name",
    "code",
    "area_value",
    "area_unit",
    "status",
    "version",
    "created_at",
    "updated_at",
)
POND_FIELDS = {"code", "area_value", "area_unit"}
AREA_FIELDS = {"area_value", "area_unit"}
AREA_UNIT_TYPES = {"POND", "FIELD"}  # 面积塘和地块都能改；编号仍只给塘


class UnitPatch(m.Command):
    expected_version: int = Field(strict=True, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["ACTIVE", "INACTIVE"] | None = None
    code: str | None = Field(default=None, min_length=1, max_length=64)
    area_value: m.Quantity | None = None
    area_unit: Literal["亩", "平方米", "公顷"] | None = None
    reason: str | None = Field(default=None, min_length=1, max_length=2000)

    @field_validator("code", mode="before")
    @classmethod
    def code_is_literal_text(cls, value):
        if isinstance(value, str) and any(category(char) == "Cc" for char in value):
            raise ValueError("塘号不能含控制字符")
        return value

    @model_validator(mode="after")
    def correction_contract(self):
        supplied = self.model_fields_set
        for key in POND_FIELDS & supplied:
            if getattr(self, key) is None:
                raise ValueError("塘号及面积不能清空")
        if ("area_value" in supplied) != ("area_unit" in supplied):
            raise ValueError("面积和面积单位须成对填写")
        if self.area_value is not None and Decimal(self.area_value) <= 0:
            raise ValueError("面积须大于零")
        if POND_FIELDS & supplied and not self.reason:
            raise ValueError("更正塘号或面积须填写原因")
        return self


def static_value(row):
    return {key: row[key] for key in STATIC_FIELDS}


def with_code_aliases(tx, rows):
    """只投影已经获准读取的塘；旧号来自既有更正历史，不回填档案。"""
    ponds = {str(row["unit_id"]): row for row in rows if row["unit_type"] == "POND"}
    if not ponds:
        return rows
    aliases = {identity: set() for identity in ponds}
    for history in tx.all(
        """SELECT unit_id::text AS unit_id,before_value->>'code' AS code
        FROM farm.unit_profile_revisions WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])
        UNION
        SELECT before_value->'unit_static'->>'unit_id',before_value->'unit_static'->>'code'
        FROM farm.pond_map_decisions WHERE organization_id=%s AND decision='CORRECT_CODE'
        AND before_value->'unit_static'->>'unit_id'=ANY(%s::text[])""",
        (tx.org, [row["unit_id"] for row in ponds.values()], tx.org, list(ponds)),
    ):
        identity, code = str(history["unit_id"]), history["code"]
        if identity in ponds and isinstance(code, str) and code.strip() and code != ponds[identity]["code"]:
            aliases[identity].add(code)
    projected = [
        {**row, "code_aliases": sorted(aliases[str(row["unit_id"])])}
        if str(row["unit_id"]) in aliases else row
        for row in rows
    ]
    return PageRows(projected, rows.next_cursor, rows.has_more) if isinstance(rows, PageRows) else projected


def detail(tx, unit_id):
    maps.member(tx)
    tx.require("structure.unit.read")
    return with_code_aliases(tx, [static_value(tx.resource("unit", unit_id))])[0]


def history(tx, unit_id):
    maps.member(tx)
    tx.require("structure.unit.read")
    tx.resource("unit", unit_id)
    return items(
        tx.page(
            """SELECT revision_id,unit_id,actor_id,client_command_id,reason,previous_unit_version,
            unit_version,before_value,after_value,created_at FROM farm.unit_profile_revisions
            WHERE organization_id=%s AND unit_id=%s ORDER BY created_at DESC,revision_id DESC""",
            (tx.org, unit_id),
            id_key="revision_id",
        )
    )


def patch(tx, unit_id, body: UnitPatch):
    maps.write_member(tx)
    tx.require("structure.unit.update")
    # 回执重放之前也检查当前资源范围，撤权后不能借旧回执读取档案。
    current = tx.resource("unit", unit_id)
    maps.station(tx, current["station_id"], write=True)

    def apply():
        before = tx.resource("unit", unit_id, True)
        if before["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "单元档案已有新版本，请重新读取后核对", 409)
        if "code" in body.model_fields_set and before["unit_type"] != "POND":
            fail("VALIDATION_FAILED", "编号更正仅适用于塘档案", 422)
        if AREA_FIELDS & body.model_fields_set and before["unit_type"] not in AREA_UNIT_TYPES:
            fail("VALIDATION_FAILED", "面积更正仅适用于塘和地块档案", 422)
        changes = {
            key: getattr(body, key)
            for key in ("name", "status", "code", "area_value", "area_unit")
            if getattr(body, key) is not None
        }
        if "code" in changes:
            changes["code"] = maps.recognition_code(changes["code"])
            if not changes["code"]:
                fail("VALIDATION_FAILED", "请填写有效塘号，#仅表示号", 422)
        if (
            before["status"] == "ACTIVE"
            and changes.get("status") == "INACTIVE"
            and place_boxes.in_unit(tx, unit_id)
        ):
            fail("UNIT_BOX_INSTALLED", "这里还装着盒子，请先拆回或换到别的地方", 409)
        assignments = [key + "=%s" for key in changes]
        assignments.extend(["version=version+1", "updated_at=now()"])
        updated = tx.one(
            "UPDATE farm.production_units SET "
            + ",".join(assignments)
            + " WHERE organization_id=%s AND unit_id=%s AND version=%s RETURNING "
            + ",".join(STATIC_FIELDS),
            (*changes.values(), tx.org, unit_id, body.expected_version),
        )
        if not updated:
            fail("VERSION_CONFLICT", "单元档案已有新版本，请重新读取后核对", 409)
        after = static_value(updated)
        tx.insert(
            "unit_profile_revisions",
            {
                "organization_id": tx.org,
                "unit_id": unit_id,
                "actor_id": tx.actor,
                "client_command_id": body.client_command_id,
                "reason": body.reason,
                "previous_unit_version": before["version"],
                "unit_version": after["version"],
                "before_value": Jsonb(serializable(static_value(before))),
                "after_value": Jsonb(serializable(after)),
            },
        )
        return after

    # 旧 name/status 回执的哈希不能因新增可选字段而改变。
    command_body = body
    if not POND_FIELDS & body.model_fields_set and body.reason is None:
        command_body = m.MetadataPatch(
            client_command_id=body.client_command_id,
            expected_version=body.expected_version,
            name=body.name,
            status=body.status,
        )
    response = tx.command(f"patch:production_units:{unit_id}", command_body, apply)
    return {
        **static_value(response),
        "receipt_id": response["receipt_id"],
        "replayed": response["replayed"],
    }
