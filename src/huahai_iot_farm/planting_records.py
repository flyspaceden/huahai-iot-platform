"""地块种植记录（四期 Task 5，表 farm.planting_records，迁移 101）：公司侧记、看、作废。

- 只有地块（unit_type='FIELD'）能记；记录不能改，只能作废后重记（作废只写 voided_at / voided_by 两列）。
- 记：要“生产观察”（production.observation）且能看这块地；同一个 client_command_id 再发一次返回同一条
  （内容不同报 409）。时间不晚于现在 + 5 分钟、不早于 30 天前；照片必须是本公司的、当前归在这块地、
  没有撤回归属（RETRACTED）也没有作废。
- 看：要 production.read 且能看这块地；按发生时间新的在前，默认不含作废的。
- 作废：本人或公司管理员（tx.is_company_permission_owner()），还要有记录权限；已作废的再作废原样返回，
  不改写作废人和时间。
- period_items 给报告（Task 10）用：调用方已核对单元可见，这里只按单元和期间取、不含作废的。"""

import base64
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from . import models as m
from .record_lists import LOCAL_DAY
from .repository import day_range, fail

TYPE_LABELS = {
    "FERTILIZE": "施肥",
    "IRRIGATE": "灌溉",
    "SPRAY": "打药",
    "PRUNE": "修剪",
    "HARVEST": "采收",
    "PATROL": "巡园",
}
FUTURE_SKEW = timedelta(minutes=5)
BACKFILL = timedelta(days=30)
DEFAULT_LIMIT, MAX_LIMIT = 20, 50

_SELECT = """SELECT p.record_id,p.unit_id,p.record_type,p.occurred_at,p.note,p.material_name,
    p.material_amount,p.photo_ids,p.client_command_id,p.created_by,p.created_at,p.voided_at,
    w.display_name AS recorder_name
    FROM farm.planting_records p LEFT JOIN farm.business_users w ON w.user_id=p.created_by"""


def _void_rights(tx):
    """(有记录权限, 是公司管理员)：页面据此决定每条记录显示不显示“作废”（与 void 的判断一致）。"""
    return "production.observation" in tx.permissions(), tx.is_company_permission_owner()


def _view(row, rights=(False, False), actor=None):
    can_record, owner = rights
    mine = actor is not None and str(row["created_by"]) == str(actor)
    return {
        "record_id": str(row["record_id"]),
        "unit_id": str(row["unit_id"]),
        "record_type": row["record_type"],
        "type_label": TYPE_LABELS[row["record_type"]],
        "occurred_at": row["occurred_at"],
        "note": row["note"],
        "material_name": row["material_name"],
        "material_amount": row["material_amount"],
        "photos": [{"photo_id": str(photo)} for photo in row["photo_ids"] or []],
        "recorder_name": row["recorder_name"],
        "created_at": row["created_at"],
        "voided": row["voided_at"] is not None,
        # 本人或公司管理员、且有记录权限、还没作废：可以作废（保险侧白名单不含这个字段）
        "can_void": row["voided_at"] is None and can_record and (mine or owner),
    }


def _field(tx, unit_id):
    unit = tx.resource("unit", unit_id)  # 看不到这块地一律 404
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "只有地块才能记种植记录", 422)
    return unit


def _record(tx, unit_id, record_id):
    row = tx.one(
        _SELECT + " WHERE p.organization_id=%s AND p.unit_id=%s AND p.record_id=%s",
        (tx.org, unit_id, record_id),
    )
    if not row:
        fail()
    return row


def _check_photos(tx, unit_id, photo_ids):
    if not photo_ids:
        return
    rows = tx.all(
        """SELECT p.photo_id FROM farm.photo_records p
        JOIN farm.business_records b ON b.record_id=p.record_id
        JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
        JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
        WHERE p.organization_id=%s AND p.photo_id=ANY(%s::uuid[]) AND a.unit_id=%s
        AND a.state<>'RETRACTED' AND r.operation<>'VOID'""",
        (tx.org, [str(photo) for photo in photo_ids], unit_id),
    )
    if len(rows) != len(photo_ids):
        fail("PHOTO_INVALID", "照片不存在、已作废或不是这块地的照片", 422)


def _same_command(row, unit_id, actor, body):
    return (
        str(row["unit_id"]) == str(unit_id)
        and str(row["created_by"]) == str(actor)
        and row["record_type"] == body.record_type
        and row["occurred_at"] == body.occurred_at
        and row["note"] == body.note
        and row["material_name"] == body.material_name
        and row["material_amount"] == body.material_amount
        and [str(p) for p in row["photo_ids"] or []] == [str(p) for p in body.photo_ids]
    )


def create(tx, unit_id: str, body: m.PlantingRecordCreate) -> dict:
    tx.membership()
    tx.require("production.observation")
    unit = _field(tx, unit_id)
    # 同一命令编号：内容一致返回原记录（重放时不按当前时间再判断），不一致拒绝
    existing = tx.one(
        _SELECT + " WHERE p.organization_id=%s AND p.client_command_id=%s",
        (tx.org, body.client_command_id),
    )
    if existing:
        if not _same_command(existing, unit_id, tx.actor, body):
            fail("COMMAND_PAYLOAD_CONFLICT", "相同命令编号包含不同内容", 409)
        return _view(existing, _void_rights(tx), tx.actor)
    now = datetime.now(UTC)
    if body.occurred_at > now + FUTURE_SKEW:
        fail("VALIDATION_FAILED", "发生时间不能晚于当前时间", 422)
    if body.occurred_at < now - BACKFILL:
        fail("VALIDATION_FAILED", "只能补记最近 30 天内的种植记录", 422)
    _check_photos(tx, unit_id, body.photo_ids)
    row = tx.one(
        """INSERT INTO farm.planting_records(organization_id,station_id,unit_id,record_type,occurred_at,
        note,material_name,material_amount,photo_ids,client_command_id,created_by)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s::uuid[],%s,%s) RETURNING record_id""",
        (tx.org, unit["station_id"], unit_id, body.record_type, body.occurred_at, body.note,
         body.material_name, body.material_amount, [str(p) for p in body.photo_ids],
         body.client_command_id, tx.actor),
    )
    return _view(_record(tx, unit_id, row["record_id"]), _void_rights(tx), tx.actor)


def _decode_cursor(cursor):
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        at, record_id = json.loads(raw)
        return datetime.fromisoformat(at), str(UUID(record_id))
    except (ValueError, TypeError, AttributeError):  # 篡改的游标（如编号不是字符串）一律 422，不报 500
        fail("VALIDATION_FAILED", "翻页位置无效，请刷新", 422)


def _encode_cursor(row):
    raw = json.dumps([row["occurred_at"].isoformat(), str(row["record_id"])]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def listing(tx, unit_id: str, *, cursor: str | None, limit: int, include_voided: bool, offset: int | None = None,
            record_type: str | None = None, date_from=None, date_to=None) -> dict:
    """offset 给了就从第几条往后取，附总数；不给照旧按游标。"""
    tx.membership()
    tx.require("production.read")
    _field(tx, unit_id)
    if not 1 <= limit <= MAX_LIMIT:
        fail("VALIDATION_FAILED", f"每页条数须在 1 到 {MAX_LIMIT} 之间", 422)
    where, params = ["p.organization_id=%s", "p.unit_id=%s"], [tx.org, unit_id]
    if not include_voided:
        where.append("p.voided_at IS NULL")
    for sql, value in (("p.record_type=%s", record_type),
                       *day_range(LOCAL_DAY.format("p.occurred_at"), date_from, date_to)):
        if value is not None:
            where.append(sql)
            params.append(value)
    if cursor and offset is not None:
        fail("VALIDATION_FAILED", "页码无效", 422)
    total = None if offset is None else tx.one(
        "SELECT count(*) AS n FROM farm.planting_records p WHERE " + " AND ".join(where), params)["n"]
    if cursor:
        at, record_id = _decode_cursor(cursor)
        where.append("(p.occurred_at,p.record_id)<(%s,%s::uuid)")
        params += [at, record_id]
    rows = tx.all(
        _SELECT + " WHERE " + " AND ".join(where)
        + " ORDER BY p.occurred_at DESC,p.record_id DESC LIMIT %s OFFSET %s",
        (*params, limit + 1, offset or 0),
    )
    more = len(rows) > limit
    rows = rows[:limit]
    rights = _void_rights(tx)
    return {
        "items": [_view(row, rights, tx.actor) for row in rows],
        "next_cursor": _encode_cursor(rows[-1]) if more and offset is None else None,
        **({} if total is None else {"total": total}),
    }


def void(tx, unit_id: str, record_id: str) -> dict:
    tx.membership()
    tx.require("production.observation")
    _field(tx, unit_id)
    row = _record(tx, unit_id, record_id)
    if str(row["created_by"]) != str(tx.actor) and not tx.is_company_permission_owner():
        fail("SCOPE_FORBIDDEN", "只有记录人本人或公司管理员可以作废这条种植记录", 403)
    if row["voided_at"] is None:
        # 只在尚未作废时写；没命中（并发已作废）就按库里现状原样返回，不改写作废人和时间
        tx.one(
            """UPDATE farm.planting_records SET voided_at=clock_timestamp(),voided_by=%s
            WHERE organization_id=%s AND unit_id=%s AND record_id=%s AND voided_at IS NULL
            RETURNING record_id""",
            (tx.actor, tx.org, unit_id, record_id),
        )
        row = _record(tx, unit_id, record_id)
    return _view(row, _void_rights(tx), tx.actor)


def period_items(tx, unit_ids: list[str], left: datetime, right: datetime) -> list[dict]:
    """期间 [left, right) 内、不含作废的种植记录（新的在前），给报告用；调用方已核对单元可见。"""
    if not unit_ids:
        return []
    return [
        {**row, "unit_id": str(row["unit_id"])}
        for row in tx.all(
            """SELECT unit_id,record_type,occurred_at,note,material_name,material_amount
            FROM farm.planting_records
            WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]) AND voided_at IS NULL
            AND occurred_at>=%s AND occurred_at<%s
            ORDER BY occurred_at DESC,record_id DESC""",
            (tx.org, [str(u) for u in unit_ids], left, right),
        )
    ]
