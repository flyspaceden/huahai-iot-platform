"""地块最近一次土壤化验：从在用的检测报告样本（化验单）和直接填写的化验值（soil_nutrient_entries）里
取采样日期最近的一份，给出数值、分级和方向性提示。直接填的没有原件，document_id、asset_id 为空。

公司侧和保险侧共用 latest（结构 B）；公司路由用 read（查权限、确认是地块、带公司侧可见性）。
只读登记的化验数值，不碰探头读数。"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import quality_reports as reports
from . import soil_nutrient_entries, soil_nutrients
from .repository import fail

BEIJING = ZoneInfo("Asia/Shanghai")
CANDIDATES = 50
# 大屏走势最多画最近这么多次化验
TREND_LIMIT = 24
EMPTY = {"available": False, "items": []}

# 采样日期：sample_date；没有取 sampled_at 的北京日期；再没有取 report_date（格式不对的当作没填）
_SAMPLED_ON = r"""COALESCE(
    CASE WHEN s.payload->'sample'->>'sample_date' ~ '^\d{4}-\d{2}-\d{2}$'
        THEN (s.payload->'sample'->>'sample_date')::date END,
    CASE WHEN s.payload->'sample'->>'sampled_at' ~ '^\d{4}-\d{2}-\d{2}T'
        THEN ((s.payload->'sample'->>'sampled_at')::timestamptz AT TIME ZONE 'Asia/Shanghai')::date END,
    CASE WHEN s.payload->'sample'->>'report_date' ~ '^\d{4}-\d{2}-\d{2}$'
        THEN (s.payload->'sample'->>'report_date')::date END)"""


def _year_before(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 2 月 29 日
        return day.replace(year=day.year - 1, day=28)


def _lab_samples(tx, unit_id, *, visibility=None, within=None, as_of: date | None = None):
    """在用化验单里认得出氮磷钾的样本，采样日期新的在前、没日期的在最后。条件见 latest。"""
    where, args = [], []
    if visibility is not None:
        sql, extra = visibility
        where.append(f"({sql})")
        args.extend(extra)
    if within is not None:
        where.append("d.unit_ids <@ %s::uuid[]")
        args.append([str(x) for x in within])
    if as_of is not None:
        where.append("sampled_on <= %s")
        args.append(as_of)
    rows = tx.all(
        f"""SELECT * FROM (SELECT d.organization_id,d.document_id,d.scope_level,d.unit_ids,d.station_ids,
            d.updated_at,v.asset_id,s.sample_id,
            s.payload->'sample'->>'institution' AS institution,s.payload->'results' AS results,
            {_SAMPLED_ON} AS sampled_on
            FROM farm.lab_document_samples s
            JOIN farm.lab_documents d ON d.organization_id=s.organization_id AND d.document_id=s.document_id
            JOIN farm.lab_document_versions v ON v.organization_id=d.organization_id
                AND v.document_id=d.document_id AND v.version=d.current_version
            JOIN farm.media_assets a ON a.organization_id=v.organization_id AND a.asset_id=v.asset_id
                AND a.upload_state='VERIFIED'
            WHERE s.organization_id=%s AND s.active AND s.unit_id=%s AND d.status='ACTIVE'
                AND d.category='LAB_REPORT' AND d.scope_level='UNIT') d
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY sampled_on DESC NULLS LAST,updated_at DESC,document_id,sample_id LIMIT {CANDIDATES}""",
        (tx.org, unit_id, *args),
    )
    for row in rows:
        results = row["results"] if isinstance(row["results"], list) else []
        picked = soil_nutrients.pick(results)
        if picked:
            institution = row["institution"] if isinstance(row["institution"], str) else None
            yield {**row, "institution": institution, "picked": picked}


def latest(
    tx, unit_id, *, visibility=None, within=None, as_of: date | None = None, today: date | None = None
):
    """结构 B。visibility：公司侧可见性 (sql, args)，别名 d；within：保险侧授权单元，资料的 unit_ids
    须全在里面；as_of：只看采样日期不晚于它的（采样日期未填的不算）。"""
    found = next(_lab_samples(tx, unit_id, visibility=visibility, within=within, as_of=as_of), None)
    entry = soil_nutrient_entries.latest_entry(
        tx, unit_id, visibility=visibility, within=within, as_of=as_of
    )
    # 采样日期新的优先；同一天化验单优先；没日期的化验单排在直接填的后面。不拼数。
    if entry and not (found and found["sampled_on"] and found["sampled_on"] >= entry["sampled_on"]):
        found = {**entry, "document_id": None, "asset_id": None}
    if not found:
        return dict(EMPTY, items=[])
    sampled_on = found["sampled_on"]
    today = today or datetime.now(BEIJING).date()
    return {
        "available": True,
        "sampled_on": sampled_on.isoformat() if sampled_on else None,
        "institution": found["institution"],
        "document_id": str(found["document_id"]) if found["document_id"] else None,
        "asset_id": str(found["asset_id"]) if found["asset_id"] else None,
        "stale": bool(sampled_on and sampled_on < _year_before(today)),
        "basis": soil_nutrients.BASIS,
        "items": soil_nutrients.items(found["picked"]),
    }


def trend(tx, unit_id, *, visibility=None) -> list[dict]:
    """历次化验值，采样日期早的在前，最多最近 TREND_LIMIT 次：[{"sampled_on", "picked"}]。
    一天一次，规则同 latest：同一天化验单优先，不拼数；没有采样日期的化验单不算。"""
    days: dict[date, dict] = {}
    for row in soil_nutrient_entries.active_entries(tx, unit_id, visibility=visibility, limit=CANDIDATES):
        days.setdefault(row["sampled_on"], row["picked"])
    labs: dict[date, dict] = {}
    for row in _lab_samples(tx, unit_id, visibility=visibility):
        if row["sampled_on"]:
            labs.setdefault(row["sampled_on"], row["picked"])
    days.update(labs)
    return [{"sampled_on": day, "picked": days[day]} for day in sorted(days)[-TREND_LIMIT:]]


def undated_count(tx, unit_ids, *, visibility=None) -> int:
    """这些地块里没填采样日期（采样日期、采样时刻、报告日期都没有或格式不对）、填上日期后报告就能用上
    （soil_nutrients.pick 认得出至少一项氮磷钾数值）的在用化验样本份数。
    latest 给了 as_of 时这些样本不会被取到，报告据此如实写一句。范围同 latest。
    保存时的 requires_field_sample_date 只看名字，比这里严。"""
    if not unit_ids:
        return 0
    where, args = "", []
    if visibility is not None:
        sql, extra = visibility
        where, args = f" AND ({sql})", list(extra)
    rows = tx.all(
        f"""SELECT s.document_id,s.sample_id,s.payload->'results' AS results
            FROM farm.lab_document_samples s
            JOIN farm.lab_documents d ON d.organization_id=s.organization_id AND d.document_id=s.document_id
            JOIN farm.lab_document_versions v ON v.organization_id=d.organization_id
                AND v.document_id=d.document_id AND v.version=d.current_version
            JOIN farm.media_assets a ON a.organization_id=v.organization_id AND a.asset_id=v.asset_id
                AND a.upload_state='VERIFIED'
            WHERE s.organization_id=%s AND s.active AND s.unit_id=ANY(%s::uuid[]) AND d.status='ACTIVE'
                AND d.category='LAB_REPORT' AND d.scope_level='UNIT' AND {_SAMPLED_ON} IS NULL{where}""",
        (tx.org, [str(x) for x in unit_ids], *args),
    )
    seen = set()
    for row in rows:
        results = row["results"] if isinstance(row["results"], list) else []
        if soil_nutrients.pick(results):
            seen.add((str(row["document_id"]), str(row["sample_id"])))
    return len(seen)


def read(tx, unit_id):
    """公司路由：要能看检测资料（lab.read / lab.edit），能看这块地，且它是地块；只算这个人看得到的资料。"""
    reports.require_any(tx, {reports.LAB_READ, reports.LAB_EDIT})
    reports.unit_scope(tx, [unit_id], read=True)
    unit = tx.one(
        "SELECT unit_type FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
        (tx.org, unit_id),
    )
    if not unit:
        fail()
    if unit["unit_type"] != "FIELD":
        fail("VALIDATION_FAILED", "土壤化验只适用于地块", 422)
    return latest(tx, unit_id, visibility=reports.lab_visibility_sql(tx, "d"))
