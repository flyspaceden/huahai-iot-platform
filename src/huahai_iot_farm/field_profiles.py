"""地块档案：作物（从平台作物清单 farm.crops 选）、土壤质地、田间持水量（体积含水率 %）。

只有 unit_type='FIELD' 的单元有档案；作物名一律从 farm.crops 连表取，改名后页面显示新名字。
每次保存写一条 field_profile_events，前后值里同时记 crop_code 和当时的 crop_name，改名后历史仍可读。"""

from decimal import Decimal
from typing import Annotated, Literal

from psycopg.types.json import Jsonb
from pydantic import BeforeValidator, Field

from . import models as m
from . import pond_map_service as maps
from .repository import fail, serializable

TEXTURES = {"SAND": "砂土", "LOAM": "壤土", "CLAY": "黏土"}


def _no_float(value):
    # 与其它数量字段一致：不接受浮点 JSON，按文本（如 "32.5"）提交
    if isinstance(value, float):
        raise ValueError("田间持水量请按文本提交")
    return value


CapacityPct = Annotated[
    Decimal, BeforeValidator(_no_float), Field(gt=0, le=100, max_digits=5, decimal_places=2)
]


class FieldProfileSave(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    crop_code: str = Field(min_length=1, max_length=40)
    soil_texture: Literal["SAND", "LOAM", "CLAY"] | None = None
    field_capacity_pct: CapacityPct | None = None


EMPTY = {"crop_code": None, "crop_name": None, "crop_status": None, "soil_texture": None,
         "field_capacity_pct": None, "version": 0}


def _field(tx, unit_id, lock=False):
    unit = tx.resource("unit", unit_id, lock)
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "只有地块才有地块档案", 422)
    return unit


def _current(tx, unit_id, lock=False):
    row = tx.one(
        """SELECT p.crop_code,c.name AS crop_name,c.status AS crop_status,p.soil_texture,
        p.field_capacity_pct,p.version FROM farm.field_profiles p
        JOIN farm.crops c ON c.crop_code=p.crop_code
        WHERE p.organization_id=%s AND p.unit_id=%s"""
        + (" FOR UPDATE OF p" if lock else ""),
        (tx.org, unit_id),
    )
    return {"unit_id": str(unit_id), **(row or EMPTY)}


def crops(tx):
    """作物下拉：只列在用的，按 sort_order、名字排。"""
    maps.member(tx)
    tx.require("structure.unit.read")
    return {
        "items": tx.all(
            "SELECT crop_code AS code,name FROM farm.crops WHERE status='ACTIVE' "
            "ORDER BY sort_order,name,crop_code"
        )
    }


def read(tx, unit_id):
    maps.member(tx)
    tx.require("structure.unit.read")
    _field(tx, unit_id)
    return _current(tx, unit_id)


def crop_of(tx, unit_id):
    """给保险侧用：这块地当前的作物 {code, name}，没填过返回 None。调用方先核对单元可见。"""
    row = tx.one(
        """SELECT p.crop_code AS code,c.name FROM farm.field_profiles p
        JOIN farm.crops c ON c.crop_code=p.crop_code WHERE p.organization_id=%s AND p.unit_id=%s""",
        (tx.org, unit_id),
    )
    return dict(row) if row else None


def _snapshot(value):
    return {key: value[key] for key in ("crop_code", "crop_name", "soil_texture", "field_capacity_pct")}


def save(tx, unit_id, body: FieldProfileSave):
    maps.write_member(tx)
    tx.require("structure.unit.update")
    # 回执重放之前也检查当前资源范围，撤权后不能借旧回执读取档案。
    unit = _field(tx, unit_id)
    maps.station(tx, unit["station_id"], write=True)

    def apply():
        _field(tx, unit_id, True)
        before = _current(tx, unit_id, True)
        if before["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "地块档案已有新版本，请重新读取后核对", 409)
        crop = tx.one("SELECT name,status FROM farm.crops WHERE crop_code=%s", (body.crop_code,))
        if not crop:
            fail("VALIDATION_FAILED", "没有这个作物", 422)
        if crop["status"] != "ACTIVE" and body.crop_code != before["crop_code"]:
            fail("VALIDATION_FAILED", "这个作物已停用", 422)
        values = (body.crop_code, body.soil_texture, body.field_capacity_pct, tx.actor)
        if before["version"] == 0:
            tx.execute(
                """INSERT INTO farm.field_profiles(organization_id,unit_id,crop_code,soil_texture,
                field_capacity_pct,updated_by) VALUES(%s,%s,%s,%s,%s,%s)""",
                (tx.org, unit_id, *values),
            )
        else:
            tx.execute(
                """UPDATE farm.field_profiles SET crop_code=%s,soil_texture=%s,field_capacity_pct=%s,
                updated_by=%s,updated_at=clock_timestamp(),version=version+1
                WHERE organization_id=%s AND unit_id=%s""",
                (*values, tx.org, unit_id),
            )
        after = _current(tx, unit_id)
        tx.insert(
            "field_profile_events",
            {
                "organization_id": tx.org,
                "unit_id": unit_id,
                "version": after["version"],
                "before_value": Jsonb(serializable(_snapshot(before))) if before["version"] else None,
                "after_value": Jsonb(serializable(_snapshot(after))),
                "actor": tx.actor,
            },
        )
        return after

    response = tx.command(f"field-profile:{unit_id}", body, apply)
    return {key: response[key] for key in ("unit_id", *EMPTY)}
