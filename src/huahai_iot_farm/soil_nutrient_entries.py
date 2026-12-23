"""直接填写的土壤化验值（farm.soil_nutrient_entries，迁移 152）：没有化验单原件时，直接填一块地的
碱解氮、有效磷、速效钾和采样日期。设计稿 docs/plans/MANUAL_SOIL_NUTRIENTS_DESIGN_20261221.md。

- 看：同 soil_nutrient_reads.read（检测资料共享阅读 + 看得到这块地），带修改记录。
- 填、改、停用、恢复：lab.edit，且这块地在自己的管理范围内、是在用的地块；不能删除。
- 每次写入都在 soil_nutrient_entry_events 记一行改前、改后。"""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb
from pydantic import BeforeValidator, Field, field_validator
from pydantic_core import PydanticCustomError

from . import models as m
from . import quality_reports as reports
from . import soil_nutrients
from .repository import fail

BEIJING = ZoneInfo("Asia/Shanghai")
EARLIEST = date(2000, 1, 1)
MAX_VALUE = Decimal(10000)
LIST_LIMIT = 100
# 人员表的行级策略只放行本人和本公司成员（含已停用的）：读不到名字的就是平台管理员填的
PLATFORM_ADMIN = "平台管理员"
VALUE_KEYS = ("n_value", "p_value", "k_value")
VALUE_NAMES = {"n_value": "碱解氮", "p_value": "有效磷", "k_value": "速效钾"}
FIELDS = ("sampled_on", *VALUE_KEYS, "institution", "status")
_PLAIN_NUMBER = re.compile(r"-?[0-9]{1,12}(\.[0-9]{1,12})?")


def _plain_number(value):
    """只收普通十进制写法（文本或整数）；NaN、Infinity、科学计数、浮点 JSON 都不收，空白当没填。"""
    if value is None:
        return None
    text = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
    if isinstance(text, str):
        text = text.strip()
        if not text:
            return None
        if _PLAIN_NUMBER.fullmatch(text):
            return text
    raise PydanticCustomError("soil_value", "化验值请填普通数字，如 18.5")


SoilValue = Annotated[Decimal | None, BeforeValidator(_plain_number)]


class _Entry(m.Command):
    @field_validator("institution", check_fields=False)
    @classmethod
    def blank_is_none(cls, value):
        return value or None


class EntryCreate(_Entry):
    sampled_on: date
    n_value: SoilValue = None
    p_value: SoilValue = None
    k_value: SoilValue = None
    institution: str | None = Field(default=None, max_length=80)


class EntryUpdate(_Entry):
    """整条给全：没有默认值，漏传一项报 422，不会被当成清空。"""

    expected_version: int = Field(strict=True, ge=1)
    sampled_on: date
    n_value: SoilValue
    p_value: SoilValue
    k_value: SoilValue
    institution: str | None = Field(max_length=80)
    status: Literal["ACTIVE", "INACTIVE"]


def _text(value: Decimal | None) -> str | None:
    """去掉尾零的十进制文本：1000 不写成 1E+3。"""
    return None if value is None else format(value.normalize(), "f")


def _snapshot(row) -> dict:
    return {
        "sampled_on": row["sampled_on"].isoformat(),
        **{key: _text(row[key]) for key in VALUE_KEYS},
        "institution": row["institution"],
        "status": row["status"],
    }


def _views(tx, unit_id, entry_id=None) -> list[dict]:
    rows = tx.all(
        """SELECT e.*,c.display_name AS created_by_name,w.display_name AS updated_by_name
        FROM farm.soil_nutrient_entries e
        LEFT JOIN farm.business_users c ON c.user_id=e.created_by
        LEFT JOIN farm.business_users w ON w.user_id=e.updated_by
        WHERE e.organization_id=%s AND e.unit_id=%s AND (%s::uuid IS NULL OR e.entry_id=%s)
        ORDER BY e.sampled_on DESC,e.created_at DESC,e.entry_id LIMIT %s""",
        (tx.org, unit_id, entry_id, entry_id, LIST_LIMIT),
    )
    history = {row["entry_id"]: [] for row in rows}
    for event in tx.all(
        """SELECT v.entry_id,v.version,v.occurred_at,v.before_value,v.after_value,
        a.display_name AS actor_name FROM farm.soil_nutrient_entry_events v
        LEFT JOIN farm.business_users a ON a.user_id=v.actor
        WHERE v.organization_id=%s AND v.entry_id=ANY(%s::uuid[]) ORDER BY v.entry_id,v.version DESC""",
        (tx.org, list(history)),
    ):
        history[event["entry_id"]].append(
            {
                "version": event["version"],
                "at": event["occurred_at"],
                "actor_name": event["actor_name"] or PLATFORM_ADMIN,
                "before": event["before_value"],
                "after": event["after_value"],
            }
        )
    return [
        {
            "entry_id": str(row["entry_id"]),
            "unit_id": str(row["unit_id"]),
            "version": row["version"],
            **_snapshot(row),
            "created_at": row["created_at"],
            "created_by_name": row["created_by_name"] or PLATFORM_ADMIN,
            "updated_at": row["updated_at"],
            "updated_by_name": row["updated_by_name"] or PLATFORM_ADMIN,
            "history": history[row["entry_id"]],
        }
        for row in rows
    ]


def listing(tx, unit_id) -> dict:
    reports.require_any(tx, {reports.LAB_READ, reports.LAB_EDIT})
    reports.unit_scope(tx, [unit_id], read=True)
    unit = tx.one(
        "SELECT unit_type,status FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
        (tx.org, unit_id),
    )
    if not unit:
        fail()
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "土壤化验只适用于地块", 422)
    return {
        "items": _views(tx, unit_id),
        "can_edit": unit["status"] == "ACTIVE" and reports.permissions(tx, [unit_id])["can_edit_lab"],
    }


def latest_entry(tx, unit_id, *, visibility=None, within=None, as_of: date | None = None) -> dict | None:
    """给 soil_nutrient_reads.latest 用：这块地在用的、采样日期最近的一条。条件见 active_entries。"""
    rows = active_entries(tx, unit_id, visibility=visibility, within=within, as_of=as_of, limit=1)
    return rows[0] if rows else None


def active_entries(
    tx, unit_id, *, visibility=None, within=None, as_of: date | None = None, limit: int
) -> list[dict]:
    """这块地在用的化验值，采样日期新的在前（sampled_on、institution、picked）。
    visibility / within 与化验单同一份条件（别名 d）：把这一条当成只归属本地块的塘级资料来判，
    看不到这块地化验单的人也看不到直接填的。"""
    where, args = [], []
    if visibility is not None:
        sql, extra = visibility
        where.append(f"({sql})")
        args.extend(extra)
    if within is not None:
        where.append("d.unit_ids <@ %s::uuid[]")
        args.append([str(x) for x in within])
    if as_of is not None:
        where.append("d.sampled_on <= %s")
        args.append(as_of)
    rows = tx.all(
        f"""SELECT * FROM (SELECT e.*,'UNIT'::text AS scope_level,ARRAY[e.unit_id] AS unit_ids,
            '{{}}'::uuid[] AS station_ids FROM farm.soil_nutrient_entries e
            WHERE e.organization_id=%s AND e.unit_id=%s AND e.status='ACTIVE') d
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY d.sampled_on DESC,d.created_at DESC,d.entry_id LIMIT %s""",
        (tx.org, unit_id, *args, limit),
    )
    return [
        {
            "sampled_on": row["sampled_on"],
            "institution": row["institution"],
            "picked": {
                code: {"name": VALUE_NAMES[key], "value": row[key]}
                for code, key in zip(soil_nutrients.CODES, VALUE_KEYS, strict=True)
                if row[key] is not None
            },
        }
        for row in rows
    ]


def _writable(tx, unit_id):
    """在 tx.command 之前核对：撤权后不能借旧回执读到数据。"""
    tx.membership()
    tx.require(reports.LAB_EDIT)
    unit = tx.resource("unit", unit_id)
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "土壤化验只适用于地块", 422)
    if unit["status"] != "ACTIVE":
        fail("VALIDATION_FAILED", "这块地已停用，不能填写化验值", 422)


def _check(body):
    if body.sampled_on > datetime.now(BEIJING).date():
        fail("VALIDATION_FAILED", "采样日期不能晚于今天", 422)
    if body.sampled_on < EARLIEST:
        fail("VALIDATION_FAILED", "采样日期不能早于 2000 年 1 月 1 日", 422)
    if all(getattr(body, key) is None for key in VALUE_KEYS):
        fail("VALIDATION_FAILED", "碱解氮、有效磷、速效钾至少填一项", 422)
    for key in VALUE_KEYS:
        value, name = getattr(body, key), VALUE_NAMES[key]
        if value is None:
            continue
        if value <= 0:
            fail("VALIDATION_FAILED", f"{name}要大于 0；没有检出就留空", 422)
        if value > MAX_VALUE:
            fail("VALIDATION_FAILED", f"{name}不能超过 10000", 422)
        if value != round(value, 2):
            fail("VALIDATION_FAILED", f"{name}最多两位小数", 422)


def _record(tx, entry_id, version, before, after):
    tx.insert(
        "soil_nutrient_entry_events",
        {
            "entry_id": entry_id,
            "version": version,
            "organization_id": tx.org,
            "before_value": Jsonb(before) if before is not None else None,
            "after_value": Jsonb(after),
            "actor": tx.actor,
        },
    )


def _public(response) -> dict:
    return {key: value for key, value in response.items() if key not in {"receipt_id", "replayed"}}


def create(tx, unit_id, body: EntryCreate) -> dict:
    _writable(tx, unit_id)

    def apply():
        _check(body)
        row = tx.insert(
            "soil_nutrient_entries",
            {
                "organization_id": tx.org,
                "unit_id": unit_id,
                **{key: getattr(body, key) for key in ("sampled_on", *VALUE_KEYS, "institution")},
                "created_by": tx.actor,
                "updated_by": tx.actor,
            },
        )
        _record(tx, row["entry_id"], row["version"], None, _snapshot(row))
        return _views(tx, unit_id, row["entry_id"])[0]

    return _public(tx.command(f"soil-nutrient-entry-create:{unit_id}", body, apply))


def update(tx, unit_id, entry_id, body: EntryUpdate) -> dict:
    """改内容、停用、恢复都走这里。"""
    _writable(tx, unit_id)

    def apply():
        current = tx.one(
            """SELECT * FROM farm.soil_nutrient_entries
            WHERE organization_id=%s AND unit_id=%s AND entry_id=%s FOR UPDATE""",
            (tx.org, unit_id, entry_id),
        )
        if not current:
            fail()
        if current["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "这条化验值已被改过，请重新读取后核对", 409)
        _check(body)
        if all(current[key] == getattr(body, key) for key in FIELDS):
            fail("VALIDATION_FAILED", "内容没有变化", 422)
        row = tx.one(
            """UPDATE farm.soil_nutrient_entries SET sampled_on=%s,n_value=%s,p_value=%s,k_value=%s,
            institution=%s,status=%s,version=version+1,updated_by=%s,updated_at=clock_timestamp()
            WHERE organization_id=%s AND entry_id=%s RETURNING *""",
            (*(getattr(body, key) for key in FIELDS), tx.actor, tx.org, entry_id),
        )
        _record(tx, entry_id, row["version"], _snapshot(current), _snapshot(row))
        return _views(tx, unit_id, entry_id)[0]

    return _public(tx.command(f"soil-nutrient-entry-update:{unit_id}:{entry_id}", body, apply))
