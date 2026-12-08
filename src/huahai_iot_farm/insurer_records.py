"""保险公司查看接口：养殖记录（第 2 期 Task 5）、地块的种植记录（第 4 期）。
经 insurer_api.Ctx 取身份、开查看事务。

GET /insurer/units/{unit_id}/records →
  {available, cycles:[Cycle], daily:[Daily], events:{items:[Event], next_cursor}, planting}
- 塘口：planting 为 null，其余同第 2 期。
- 地块：cycles / daily / events 为空，planting = {items:[InsurerPlanting], next_cursor}
  （翻页参数 planting_cursor，每页 20 条）；不含作废的；不给照片，只给照片数 photo_count
  （照片在“现场照片”那一类里看）。
- 查看事务 widen=True：只为读到转塘对方塘的名字；所有查询都显式带 unit_id = 这口塘。
- 只返回白名单字段：不借用 record_detail（会核仓库范围）、workspace、formulas.load_sources。
- 转塘对方塘：在本事务的 tx.insurer_units 里（这家保险公司此刻能看、且开了“养殖记录”）给塘名，否则给“其他塘”。
"""

from __future__ import annotations

from uuid import UUID

from fastapi import Request

from . import planting_records

DAILY_FIELDS = ("business_date", "event_type", "direction", "count", "weight_kg", "feed_kg")
DAILY_DATES = 30
HIDDEN_UNIT = "其他塘"
PLANTING_LIMIT = 20
PLANTING_FIELDS = (
    "record_id", "type_label", "occurred_at", "note", "material_name", "material_amount", "recorder_name"
)
EMPTY = {"cycles": [], "daily": [], "events": {"items": [], "next_cursor": None}}


def _cycles(tx, unit_id):
    # VOIDED：首次放苗填错且无后续记录时系统作废的塘期（迁移 013），不是真实塘期
    rows = tx.all(
        """SELECT c.cycle_id,c.state,c.opened_at,c.closed_at,
        coalesce((SELECT array_agg(DISTINCT s.name ORDER BY s.name) FROM farm.cycle_batch_links k
            JOIN farm.batch_profiles p ON p.batch_id=k.batch_id AND p.organization_id=k.organization_id
            JOIN farm.species s ON s.species_id=p.species_id
            WHERE k.organization_id=c.organization_id AND k.cycle_id=c.cycle_id),'{}') AS species
        FROM farm.unit_cycles c WHERE c.organization_id=%s AND c.unit_id=%s AND c.state<>'VOIDED'
        ORDER BY c.opened_at DESC NULLS LAST,c.cycle_id DESC""",
        (tx.org, unit_id),
    )
    return [{**row, "species": list(row["species"] or [])} for row in rows]


def _daily(service, tx, unit_id):
    """service.daily 的结果只留六个字段，取最近 30 个有记录的日期（service.daily 已按日期新的在前）。"""
    rows, dates = [], []
    for row in service.daily(tx, unit_id):
        if row["business_date"] not in dates:
            if len(dates) == DAILY_DATES:
                break
            dates.append(row["business_date"])
        rows.append({key: row[key] for key in DAILY_FIELDS})
    return rows


def _events(tx, unit_id):
    # 范围与排序同公司事件列表（api.py events）：当前修订、按 occurred_at 新的在前；只取在本塘有落位行、未作废的记录。
    # 数量 = 当前修订里落在本塘的落位行（同 record_detail 的 production_lines 来源）；
    # 投喂量口径同 service.daily 的 feed_kg（material_uses + feed_record_lines，主塘期在本塘）。
    return tx.page(
        """SELECT b.record_id,e.event_type,r.occurred_at,r.business_date,
        (SELECT w.display_name FROM farm.business_users w WHERE w.user_id=b.original_author_id) AS recorder_name,
        (SELECT CASE WHEN count(DISTINCT l.direction)=1 THEN min(l.direction) END
            FROM farm.production_record_locations l
            WHERE l.organization_id=b.organization_id AND l.revision_id=r.revision_id AND l.unit_id=%s
            AND l.direction IN ('IN','OUT')) AS direction,
        (SELECT CASE WHEN count(l.count_value)=count(*) THEN sum(l.count_value) END
            FROM farm.production_record_locations l
            WHERE l.organization_id=b.organization_id AND l.revision_id=r.revision_id AND l.unit_id=%s
            AND l.direction<>'OBSERVATION') AS count,
        (SELECT CASE WHEN count(l.weight_kg)=count(*) THEN sum(l.weight_kg) END
            FROM farm.production_record_locations l
            WHERE l.organization_id=b.organization_id AND l.revision_id=r.revision_id AND l.unit_id=%s
            AND l.direction<>'OBSERVATION') AS weight_kg,
        CASE WHEN e.event_type='FEED' THEN (SELECT sum(f.quantity_kg) FROM
            (SELECT revision_id,quantity_kg FROM farm.material_uses
             UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) f
            JOIN farm.unit_cycles fc ON fc.cycle_id=e.primary_cycle_id
            WHERE f.revision_id=r.revision_id AND fc.unit_id=%s) END AS feed_kg,
        coalesce((SELECT array_agg(DISTINCT l.unit_id) FROM farm.production_record_locations l
            WHERE l.organization_id=b.organization_id AND l.revision_id=r.revision_id AND l.unit_id<>%s),
            '{}') AS other_unit_ids
        FROM farm.business_records b JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
        JOIN farm.production_events e ON e.revision_id=r.revision_id
        WHERE b.organization_id=%s AND r.operation<>'VOID'
        AND EXISTS(SELECT 1 FROM farm.production_record_locations l
            WHERE l.organization_id=b.organization_id AND l.revision_id=r.revision_id AND l.unit_id=%s)
        ORDER BY r.occurred_at DESC LIMIT 200""",
        (unit_id, unit_id, unit_id, unit_id, unit_id, tx.org, unit_id),
        id_key="record_id",
    )


def _unit_names(tx, unit_ids):
    if not unit_ids:
        return {}
    rows = tx.all(
        "SELECT unit_id,name FROM farm.production_units WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
        (tx.org, sorted(unit_ids)),
    )
    return {str(row["unit_id"]): row["name"] for row in rows}


def _other_units(ids, names):
    """能看的对方塘给塘名；其余（不论几口）合成一项“其他塘”，不透露数量。"""
    shown = sorted({names[i] for i in ids if i in names})
    return shown + ([HIDDEN_UNIT] if any(i not in names for i in ids) else [])


def records(service, tx, unit_id):
    unit_id = str(UUID(str(unit_id)))
    events = _events(tx, unit_id)
    # 以本事务的 tx.insurer_units 为准（已去掉两次事务之间失效的单元），不用 tx.insurer_visible
    allowed = {str(u) for u in tx.insurer_units} - {unit_id}
    others = [[str(i) for i in (row["other_unit_ids"] or [])] for row in events]
    names = _unit_names(tx, {i for ids in others for i in ids} & allowed)
    items = [
        {
            "record_id": row["record_id"],
            "event_type": row["event_type"],
            "occurred_at": row["occurred_at"],
            "business_date": row["business_date"],
            "recorder_name": row["recorder_name"],
            "direction": row["direction"],
            "count": row["count"],
            "weight_kg": row["weight_kg"],
            "feed_kg": row["feed_kg"],
            "other_units": _other_units(ids, names),
        }
        for row, ids in zip(events, others, strict=True)
    ]
    return {
        "available": True,
        "cycles": _cycles(tx, unit_id),
        "daily": _daily(service, tx, unit_id),
        "events": {"items": items, "next_cursor": getattr(events, "next_cursor", None)},
        "planting": None,
    }


def planting(tx, unit_id, cursor=None):
    """地块的种植记录（不含作废的），只留白名单字段，照片只给张数。"""
    got = planting_records.listing(
        tx, str(UUID(str(unit_id))), cursor=cursor, limit=PLANTING_LIMIT, include_voided=False
    )
    items = [
        {**{key: row[key] for key in PLANTING_FIELDS}, "photo_count": len(row["photos"])}
        for row in got["items"]
    ]
    return {"available": True, **EMPTY, "planting": {"items": items, "next_cursor": got["next_cursor"]}}


def install(router, ctx):
    @router.get("/insurer/units/{unit_id}/records")
    def insurer_records(request: Request, unit_id: UUID):
        def get(tx):
            # 塘口有养殖记录、地块有种植记录；其他类型的单元不调读取函数
            if not ctx.supports(tx, "RECORDS"):
                return {"available": False, **EMPTY, "planting": None}
            if tx.insurer_unit.get("unit_type") == "FIELD":
                return planting(tx, unit_id, request.query_params.get("planting_cursor") or None)
            return records(ctx.service, tx, unit_id)

        return ctx.unit(request, unit_id, "RECORDS", get, widen=True, page=ctx.page(request, 30))
