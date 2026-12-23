"""养殖重做：面向任务的塘卡片、塘详情与待核销投喂读模型。

只读、不改账本；数量按账本精确值优先，缺量纲时用规格（尾/斤）估算并明确标注。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from .koi_board import _natural_key
from .overview import _my_ids, visible_units
from .record_lists import seen_whole
from .repository import day_range, fail, items, narrow

LOCAL = ZoneInfo("Asia/Shanghai")
JIN_PER_KG = Decimal(2)


def _today():
    return datetime.now(UTC).astimezone(LOCAL).date()


def estimate(row):
    """返回 {count, weight_kg, basis}；basis: EXACT / ESTIMATED / UNKNOWN。"""
    size = row.get("fish_per_jin")
    count = row["count"] if row.get("count_is_complete") else None
    weight = row["weight_kg"] if row.get("weight_is_complete") else None
    estimated = bool(row.get("has_estimated_basis"))
    if size:
        if count is None and weight is not None:
            count, estimated = weight * JIN_PER_KG * size, True
        elif weight is None and count is not None:
            weight, estimated = count / (JIN_PER_KG * size), True
    if count is None and row.get("known_count") is not None:
        count, estimated = row["known_count"], True
    if weight is None and row.get("known_weight_kg") is not None:
        weight, estimated = row["known_weight_kg"], True
    basis = "UNKNOWN" if count is None and weight is None else "ESTIMATED" if estimated else "EXACT"

    def text(value, places):
        return None if value is None else str(max(value, Decimal(0)).quantize(Decimal(places)))

    return {"count": text(count, "1"), "weight_kg": text(weight, "0.1"), "basis": basis}


CYCLE_FACTS = """
WITH cyc AS (
  SELECT DISTINCT ON (c.unit_id) c.unit_id,c.cycle_id,c.opened_at,c.state
  FROM farm.unit_cycles c WHERE c.organization_id=%(org)s AND c.unit_id=ANY(%(units)s::uuid[])
  AND c.state IN ('OPEN','CONFLICT') ORDER BY c.unit_id,c.opened_at DESC
), live AS (
  SELECT l.*,r.business_date,e.event_type,e.opening_balance,e.fish_per_jin
  FROM farm.production_event_lines l
  JOIN farm.record_revisions r ON r.revision_id=l.revision_id
  JOIN farm.business_records b ON b.current_revision_id=r.revision_id
  JOIN farm.production_events e ON e.revision_id=r.revision_id
  WHERE l.organization_id=%(org)s AND l.cycle_id IN (SELECT cycle_id FROM cyc) AND r.operation<>'VOID'
), qty AS (
  SELECT cycle_id,sum(count_delta) count,sum(weight_delta_kg) weight_kg
  FROM farm.unit_quantity_entries WHERE organization_id=%(org)s AND cycle_id IN (SELECT cycle_id FROM cyc)
  GROUP BY cycle_id
)
SELECT cyc.unit_id,cyc.cycle_id,cyc.opened_at,cyc.state,
  q.count AS known_count,q.weight_kg AS known_weight_kg,
  CASE WHEN NOT EXISTS(SELECT 1 FROM live WHERE live.cycle_id=cyc.cycle_id AND live.direction<>'OBSERVATION'
    AND live.count_value IS NULL) THEN q.count END AS count,
  CASE WHEN NOT EXISTS(SELECT 1 FROM live WHERE live.cycle_id=cyc.cycle_id AND live.direction<>'OBSERVATION'
    AND live.weight_kg IS NULL) THEN q.weight_kg END AS weight_kg,
  q.count IS NOT NULL AND NOT EXISTS(SELECT 1 FROM live WHERE live.cycle_id=cyc.cycle_id
    AND live.direction<>'OBSERVATION' AND live.count_value IS NULL) AS count_is_complete,
  q.weight_kg IS NOT NULL AND NOT EXISTS(SELECT 1 FROM live WHERE live.cycle_id=cyc.cycle_id
    AND live.direction<>'OBSERVATION' AND live.weight_kg IS NULL) AS weight_is_complete,
  EXISTS(SELECT 1 FROM live WHERE live.cycle_id=cyc.cycle_id
    AND (live.measurement_basis='ESTIMATED' OR live.opening_balance)) AS has_estimated_basis,
  EXISTS(SELECT 1 FROM live WHERE live.cycle_id=cyc.cycle_id AND live.opening_balance) AS opening_balance,
  (SELECT live.fish_per_jin FROM live WHERE live.cycle_id=cyc.cycle_id AND live.fish_per_jin IS NOT NULL
    ORDER BY live.business_date DESC LIMIT 1) AS fish_per_jin,
  (SELECT string_agg(DISTINCT s.name,'、') FROM farm.cycle_batch_links k
    JOIN farm.batch_intakes i ON i.batch_id=k.batch_id JOIN farm.species s ON s.species_id=i.species_id
    WHERE k.cycle_id=cyc.cycle_id AND k.valid_until IS NULL) AS species
FROM cyc LEFT JOIN qty q ON q.cycle_id=cyc.cycle_id
"""

DAY_FACTS = """
SELECT l.unit_id,
  (SELECT sum(x.quantity_kg) FROM (
     SELECT u.revision_id,u.quantity_kg FROM farm.material_uses u
     UNION ALL SELECT f.revision_id,f.quantity_kg FROM farm.feed_record_lines f) x
   JOIN farm.production_events fe ON fe.revision_id=x.revision_id
   JOIN farm.unit_cycles fc ON fc.cycle_id=fe.primary_cycle_id
   JOIN farm.record_revisions fr ON fr.revision_id=x.revision_id
   JOIN farm.business_records fb ON fb.current_revision_id=fr.revision_id
   WHERE fc.unit_id=l.unit_id AND fr.business_date=%(day)s AND fr.operation<>'VOID') AS feed_kg,
  sum(CASE WHEN e.event_type='MORTALITY' THEN l.count_value END) AS mortality_count,
  count(DISTINCT r.record_id) AS record_count
FROM farm.production_record_locations l
JOIN farm.record_revisions r ON r.revision_id=l.revision_id
JOIN farm.business_records b ON b.current_revision_id=r.revision_id
JOIN farm.production_events e ON e.revision_id=r.revision_id
WHERE l.organization_id=%(org)s AND l.unit_id=ANY(%(units)s::uuid[]) AND r.business_date=%(day)s
  AND r.operation<>'VOID'
GROUP BY l.unit_id
"""


def _require_read(tx):
    if "production.read" not in tx.permissions():
        fail("FORBIDDEN", "没有查看养殖记录的权限", 403)


def cards(tx, *, station_id=None, group_id=None, mine=False, day=None):
    _require_read(tx)
    day = day or _today()
    units = visible_units(tx)
    if station_id:
        tx.resource("station", station_id)
        units = [u for u in units if str(u["station_id"]) == str(station_id)]
    if group_id:
        tx.resource("group", group_id)
        units = [u for u in units if str(u["group_id"]) == str(group_id)]
    responsible = _my_ids(tx, "member_responsibilities")
    if mine:
        units = [u for u in units if str(u["unit_id"]) in responsible]
    ids = [u["unit_id"] for u in units]
    params = {"org": tx.org, "units": ids, "day": day}
    cycles = {str(r["unit_id"]): r for r in tx.all(CYCLE_FACTS, params)} if ids else {}
    days = {str(r["unit_id"]): r for r in tx.all(DAY_FACTS, params)} if ids else {}
    unreconciled = _unreconciled_counts(tx, [c["cycle_id"] for c in cycles.values()])
    items = []
    for unit in units:
        key = str(unit["unit_id"])
        cycle, today = cycles.get(key), days.get(key, {})
        items.append(
            {
                "unit_id": unit["unit_id"],
                "station_id": unit["station_id"],
                "group_id": unit["group_id"],
                "name": unit["name"],
                "code": unit["code"],
                "unit_type": unit["unit_type"],
                "responsible": key in responsible,
                "status": "STOCKED" if cycle else "EMPTY",
                "cycle": None
                if not cycle
                else {
                    "cycle_id": cycle["cycle_id"],
                    "species": cycle["species"],
                    "opened_at": cycle["opened_at"],
                    "days": (day - cycle["opened_at"].astimezone(LOCAL).date()).days + 1,
                    "opening_balance": cycle["opening_balance"],
                    "fish_per_jin": None if cycle["fish_per_jin"] is None else str(cycle["fish_per_jin"]),
                    "conflict": cycle["state"] == "CONFLICT",
                    "stock": estimate(cycle),
                    "unreconciled_feeds": unreconciled.get(str(cycle["cycle_id"]), 0),
                },
                "today": {
                    "date": day.isoformat(),
                    "feed_kg": None if today.get("feed_kg") is None else str(today["feed_kg"]),
                    "mortality_count": None
                    if today.get("mortality_count") is None
                    else str(today["mortality_count"].quantize(Decimal("1"))),
                    "record_count": today.get("record_count", 0),
                },
            }
        )
    items.sort(key=lambda i: (not i["responsible"], i["status"] != "STOCKED", _natural_key(i["name"]), i["name"] or ""))
    return {"date": day.isoformat(), "items": items}


def _unreconciled_counts(tx, cycle_ids):
    if not cycle_ids:
        return {}
    rows = tx.all(
        """SELECT e.primary_cycle_id cycle_id,count(DISTINCT e.revision_id) n FROM farm.feed_record_lines f
        JOIN farm.production_events e ON e.revision_id=f.revision_id
        JOIN farm.business_records b ON b.current_revision_id=e.revision_id
        JOIN farm.record_revisions r ON r.revision_id=e.revision_id
        WHERE f.organization_id=%s AND e.primary_cycle_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
        GROUP BY e.primary_cycle_id""",
        (tx.org, cycle_ids),
    )
    return {str(r["cycle_id"]): r["n"] for r in rows}


TOTALS = """
SELECT
  sum(l.count_value) FILTER (WHERE e.event_type IN ('STOCK','SUPPLEMENT') OR (e.event_type='TRANSFER' AND l.direction='IN')) stocked_count,
  sum(l.weight_kg) FILTER (WHERE e.event_type IN ('STOCK','SUPPLEMENT') OR (e.event_type='TRANSFER' AND l.direction='IN')) stocked_kg,
  sum(l.count_value) FILTER (WHERE e.event_type='MORTALITY') mortality_count,
  sum(l.weight_kg) FILTER (WHERE e.event_type='MORTALITY') mortality_kg,
  sum(l.count_value) FILTER (WHERE e.event_type='HARVEST') harvest_count,
  sum(l.weight_kg) FILTER (WHERE e.event_type='HARVEST') harvest_kg,
  sum(l.count_value) FILTER (WHERE e.event_type='TRANSFER' AND l.direction='OUT') transfer_out_count,
  (SELECT sum(x.quantity_kg) FROM (
     SELECT u.revision_id,u.quantity_kg FROM farm.material_uses u
     UNION ALL SELECT f.revision_id,f.quantity_kg FROM farm.feed_record_lines f) x
   JOIN farm.production_events fe ON fe.revision_id=x.revision_id
   JOIN farm.business_records fb ON fb.current_revision_id=fe.revision_id
   JOIN farm.record_revisions fr ON fr.revision_id=fe.revision_id
   WHERE fe.primary_cycle_id=%(cycle)s AND fr.operation<>'VOID') feed_kg
FROM farm.production_event_lines l
JOIN farm.record_revisions r ON r.revision_id=l.revision_id
JOIN farm.business_records b ON b.current_revision_id=r.revision_id
JOIN farm.production_events e ON e.revision_id=r.revision_id
WHERE l.organization_id=%(org)s AND l.cycle_id=%(cycle)s AND r.operation<>'VOID'
"""

# {whole}：这条记录牵涉的塘是不是全都看得到（record_lists.seen_whole），看不全的不给数量和备注
TIMELINE = """
SELECT {whole} whole,b.record_id,b.record_kind,r.revision_id,r.revision_no,r.occurred_at,r.business_date,r.review_requirement,
  e.note,e.opening_balance,
  (SELECT sum(l.count_value) FROM farm.production_event_lines l WHERE l.revision_id=r.revision_id
     AND l.direction<>'OBSERVATION' AND NOT (e.event_type='TRANSFER' AND l.direction='OUT')) count,
  (SELECT sum(l.weight_kg) FROM farm.production_event_lines l WHERE l.revision_id=r.revision_id
     AND l.direction<>'OBSERVATION' AND NOT (e.event_type='TRANSFER' AND l.direction='OUT')) weight_kg,
  (SELECT sum(x.quantity_kg) FROM (SELECT revision_id,quantity_kg FROM farm.material_uses
     UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) x WHERE x.revision_id=r.revision_id) feed_kg,
  EXISTS(SELECT 1 FROM farm.feed_record_lines f WHERE f.revision_id=r.revision_id) unreconciled,
  EXISTS(SELECT 1 FROM farm.record_media_links m WHERE m.revision_id=r.revision_id) has_photo,
  EXISTS(SELECT 1 FROM farm.record_reviews v WHERE v.revision_id=r.revision_id) reviewed
FROM farm.production_record_locations pl
JOIN farm.record_revisions r ON r.revision_id=pl.revision_id
JOIN farm.business_records b ON b.current_revision_id=r.revision_id
JOIN farm.production_events e ON e.revision_id=r.revision_id
WHERE pl.organization_id=%s AND pl.unit_id=%s AND r.operation<>'VOID'
GROUP BY b.record_id,b.record_kind,r.revision_id,r.revision_no,r.occurred_at,r.business_date,r.review_requirement,
  e.note,e.opening_balance,e.event_type
ORDER BY r.occurred_at DESC
"""


def _timeline(tx):
    whole, params = seen_whole(tx, "r")
    return TIMELINE.format(whole=whole), params


def _entry(row):
    if not row["whole"]:
        row = {**row, **dict.fromkeys(("note", "count", "weight_kg", "feed_kg"))}
    return {
        **{k: row[k] for k in ("record_id", "record_kind", "revision_no", "occurred_at", "business_date",
                               "note", "opening_balance", "unreconciled", "has_photo")},
        "review_required": row["review_requirement"] == "REQUIRED" and not row["reviewed"],
        **{k: (None if row[k] is None else str(row[k])) for k in ("count", "weight_kg", "feed_kg")},
    }


def timeline(tx, unit_id, *, record_kind=None, date_from=None, date_to=None, todo=None):
    """这口塘的记录按页取。todo：reconcile 还没核销的喂料，review 还没确认的。"""
    _require_read(tx)
    tx.resource("unit", unit_id)
    extra, chosen = narrow(
        ("t.record_kind=%s", record_kind), *day_range("t.business_date", date_from, date_to),
        ("(CASE WHEN t.unreconciled THEN 'reconcile' END=%s"
         " OR CASE WHEN t.review_requirement='REQUIRED' AND NOT t.reviewed THEN 'review' END=%s)",
         *([todo] * 2)),
    )
    sql, params = _timeline(tx)
    rows = tx.listing(
        f"SELECT * FROM ({sql}) t WHERE TRUE{extra} ORDER BY t.occurred_at DESC",
        (*params, tx.org, unit_id, *chosen), id_key="record_id", default="-occurred_at",
        sorts={"occurred_at": "occurred_at"},
    )
    return {**items(rows), "items": [_entry(row) for row in rows]}


def detail(tx, unit_id, *, limit=60):
    _require_read(tx)
    unit = tx.resource("unit", unit_id)
    board = cards(tx, station_id=unit["station_id"])
    card = next((c for c in board["items"] if str(c["unit_id"]) == str(unit_id)), None)
    if card is None:
        fail()
    totals = None
    if card["cycle"]:
        row = tx.one(TOTALS, {"org": tx.org, "cycle": card["cycle"]["cycle_id"]}) or {}
        totals = {k: (None if v is None else str(v)) for k, v in row.items()}
    sql, params = _timeline(tx)
    recent = tx.all(sql + " LIMIT %s", (*params, tx.org, unit_id, max(1, min(int(limit), 200))))
    return {**card, "area_value": unit.get("area_value"), "area_unit": unit.get("area_unit"),
            "totals": totals, "timeline": [_entry(row) for row in recent]}


def unreconciled_feeds(tx, *, station_id=None, limit=2000):
    """还没核销的现场喂料，早的在前。超过 limit 行时 has_more 为真，只给完整的记录，不把一笔拆开。"""
    _require_read(tx)
    units = visible_units(tx)
    if station_id:
        tx.resource("station", station_id)
        units = [u for u in units if str(u["station_id"]) == str(station_id)]
    names = {str(u["unit_id"]): u["name"] for u in units}
    if not names:
        return {"items": [], "has_more": False}
    rows = tx.all(
        """SELECT b.record_id,b.current_version,r.occurred_at,r.business_date,c.unit_id,f.line_no,f.product_id,
        f.feed_name,f.quantity_kg FROM farm.feed_record_lines f
        JOIN farm.production_events e ON e.revision_id=f.revision_id
        JOIN farm.business_records b ON b.current_revision_id=e.revision_id
        JOIN farm.record_revisions r ON r.revision_id=e.revision_id
        JOIN farm.unit_cycles c ON c.cycle_id=e.primary_cycle_id
        WHERE f.organization_id=%s AND c.unit_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
        ORDER BY r.occurred_at,b.record_id,f.line_no LIMIT %s""",
        (tx.org, list(names), limit + 1),
    )
    has_more = len(rows) > limit
    if has_more:
        rows = [row for row in rows if row["record_id"] != rows[limit]["record_id"]]
    return {
        "has_more": has_more,
        "items": [
            {**row, "unit_name": names.get(str(row["unit_id"])), "quantity_kg": str(row["quantity_kg"])}
            for row in rows
        ]
    }


# ---- 按塘×天确认与异常提醒（只提醒不拦截；参数可按现场反馈调整）----
FEED_MULTIPLIER = Decimal(2)  # 当天喂料超过近 N 天日均的倍数
FEED_LOOKBACK_DAYS = 7
MORTALITY_RATIO = Decimal("0.01")  # 单日死鱼超过估算存量的比例
LATE_DAYS = 2  # 补录晚于发生时间的天数

PENDING = """
SELECT b.record_id,b.record_kind,b.current_version,r.revision_id,r.occurred_at,r.received_at,r.business_date,
  r.submitted_by,c.unit_id,e.primary_cycle_id cycle_id,e.note,
  (SELECT sum(l.count_value) FROM farm.production_event_lines l WHERE l.revision_id=r.revision_id
     AND l.direction<>'OBSERVATION' AND NOT (e.event_type='TRANSFER' AND l.direction='OUT')) count,
  (SELECT sum(l.weight_kg) FROM farm.production_event_lines l WHERE l.revision_id=r.revision_id
     AND l.direction<>'OBSERVATION' AND NOT (e.event_type='TRANSFER' AND l.direction='OUT')) weight_kg,
  (SELECT sum(x.quantity_kg) FROM (SELECT revision_id,quantity_kg FROM farm.material_uses
     UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) x WHERE x.revision_id=r.revision_id) feed_kg
FROM farm.business_records b
JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
JOIN farm.production_events e ON e.revision_id=r.revision_id
JOIN farm.unit_cycles c ON c.cycle_id=e.primary_cycle_id
WHERE b.organization_id=%(org)s AND c.unit_id=ANY(%(units)s::uuid[]) AND r.operation<>'VOID'
  AND r.review_requirement='REQUIRED' AND r.business_date BETWEEN %(since)s AND %(until)s
  AND NOT EXISTS(SELECT 1 FROM farm.record_reviews v WHERE v.revision_id=r.revision_id)
ORDER BY c.unit_id,r.business_date,r.occurred_at
"""

FEED_HISTORY = """
SELECT avg(day_kg) avg_kg FROM (
  SELECT fr.business_date,sum(x.quantity_kg) day_kg FROM (
    SELECT revision_id,quantity_kg FROM farm.material_uses
    UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) x
  JOIN farm.production_events fe ON fe.revision_id=x.revision_id
  JOIN farm.business_records fb ON fb.current_revision_id=fe.revision_id
  JOIN farm.record_revisions fr ON fr.revision_id=fe.revision_id
  JOIN farm.unit_cycles fc ON fc.cycle_id=fe.primary_cycle_id
  WHERE fe.organization_id=%(org)s AND fc.unit_id=%(unit)s AND fr.operation<>'VOID'
    AND fr.business_date >= %(day)s::date - %(lookback)s AND fr.business_date < %(day)s
  GROUP BY fr.business_date) d
"""


def _flags(tx, row, stock_by_cycle, feed_avg_cache):
    flags = []
    if row["received_at"] - row["occurred_at"] > timedelta(days=LATE_DAYS):
        flags.append({"code": "LATE_ENTRY", "message": f"补录时间比发生时间晚{LATE_DAYS}天以上"})
    if row["record_kind"] == "FEED" and row["feed_kg"]:
        key = (str(row["unit_id"]), row["business_date"])
        if key not in feed_avg_cache:
            hist = tx.one(FEED_HISTORY, {"org": tx.org, "unit": row["unit_id"], "day": row["business_date"],
                                         "lookback": FEED_LOOKBACK_DAYS})
            feed_avg_cache[key] = hist["avg_kg"] if hist else None
        avg = feed_avg_cache[key]
        if avg and row["feed_kg"] > avg * FEED_MULTIPLIER:
            flags.append({"code": "FEED_SPIKE",
                          "message": f"喂料量超过近{FEED_LOOKBACK_DAYS}天日均（{avg.quantize(Decimal('0.1'))}公斤）的{FEED_MULTIPLIER}倍"})
    if row["record_kind"] == "MORTALITY" and row["count"]:
        stock = stock_by_cycle.get(str(row["cycle_id"]))
        if stock and stock["count"] and Decimal(stock["count"]) > 0:
            if row["count"] > (Decimal(stock["count"]) + row["count"]) * MORTALITY_RATIO:
                flags.append({"code": "MORTALITY_SPIKE",
                              "message": f"死鱼数超过估算存量的{(MORTALITY_RATIO * 100).normalize()}%"})
    return flags


def _pending(tx, units, since, until):
    ids = [u["unit_id"] for u in units]
    if not ids:
        return []
    rows = tx.all(PENDING, {"org": tx.org, "units": ids, "since": since, "until": until})
    cycles = {str(r["cycle_id"]) for r in rows}
    stock_by_cycle = {}
    if cycles:
        for c in tx.all(CYCLE_FACTS, {"org": tx.org, "units": list({r["unit_id"] for r in rows})}):
            if str(c["cycle_id"]) in cycles:
                stock_by_cycle[str(c["cycle_id"])] = estimate(c)
    cache = {}
    for row in rows:
        row["flags"] = _flags(tx, row, stock_by_cycle, cache)
    return rows


def review_days(tx, *, station_id=None, days=7, until=None):
    """待确认：按塘×天分组，异常记录单独标出。只给有“每日确认”权限的人看，不再要求是指定复核负责人。"""
    tx.require("records.review")
    units = visible_units(tx)
    if station_id:
        tx.resource("station", station_id)
        units = [u for u in units if str(u["station_id"]) == str(station_id)]
    names = {str(u["unit_id"]): u["name"] for u in units}
    until = until or _today()
    since = until - timedelta(days=max(1, min(int(days), 62)) - 1)
    groups = {}
    for row in _pending(tx, units, since, until):
        key = (str(row["unit_id"]), row["business_date"])
        group = groups.setdefault(key, {"unit_id": row["unit_id"], "unit_name": names.get(key[0]),
                                        "date": row["business_date"].isoformat(), "records": []})
        group["records"].append({
            "record_id": row["record_id"], "record_kind": row["record_kind"], "revision_id": row["revision_id"],
            "revision": row["current_version"], "occurred_at": row["occurred_at"], "note": row["note"],
            **{k: (None if row[k] is None else str(row[k])) for k in ("count", "weight_kg", "feed_kg")},
            "flags": row["flags"],
        })
    items = sorted(groups.values(), key=lambda g: (g["date"], g["unit_name"] or ""), reverse=True)
    for g in items:
        g["flagged_count"] = sum(1 for r in g["records"] if r["flags"])
    return {"since": since.isoformat(), "until": until.isoformat(), "items": items}


def confirm_day(tx, unit_id, day, body):
    """确认用户看到的修订；被改动或已确认的跳过并回报，不会把新内容顺带确认。"""
    from .permissions import business_permission

    def apply():
        tx.require("records.review")
        tx.resource("unit", unit_id)
        rows = tx.all(PENDING, {"org": tx.org, "units": [unit_id], "since": day, "until": day})
        current = {str(r["revision_id"]): r for r in rows}
        confirmed, changed = [], []
        for revision_id in dict.fromkeys(str(r) for r in body.revision_ids):
            row = current.get(revision_id)
            if not row:
                changed.append(revision_id)
                continue
            tx.require(business_permission(row["record_kind"]))
            tx.record(row["record_id"], True)
            tx.insert("record_reviews", {"organization_id": tx.org, "revision_id": row["revision_id"],
                                         "reviewer_id": tx.actor, "decision": "VERIFIED",
                                         "note": body.note or "按塘按天确认"})
            confirmed.append(row["record_id"])
        return {"unit_id": unit_id, "date": day.isoformat(), "confirmed": len(confirmed),
                "confirmed_record_ids": confirmed, "skipped_revision_ids": changed}

    return tx.command(f"pond-day-confirm:{unit_id}:{day.isoformat()}", body, apply)
