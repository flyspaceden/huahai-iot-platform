"""逐次作业、待复核、仓库单据三张列表共用的口径：状态怎么算、一行上补哪些看得懂的内容。

补的内容（多少、哪口塘、谁交的、什么料）只在按页码取时才查，按这一页的记录一次查完；
旧的游标读法（老页面、旧版小程序）返回的字段不变。"""

# 别名约定：r 是 farm.record_revisions
REVIEW_STATUS = (
    "coalesce((SELECT v.decision FROM farm.record_reviews v WHERE v.revision_id=r.revision_id"
    " ORDER BY v.reviewed_at DESC LIMIT 1),"
    "CASE r.review_requirement WHEN 'REQUIRED' THEN 'PENDING' ELSE r.review_requirement END)"
)
# 一条记录牵涉哪些塘：作业的塘、领料和分料给的塘、照片现在归的塘。撤销的记录按撤销前那一版算
_FACTS = (
    "(CASE r.operation WHEN 'VOID' THEN (SELECT o.revision_id FROM farm.record_revisions o"
    " WHERE o.record_id=r.record_id AND o.operation<>'VOID' ORDER BY o.revision_no DESC LIMIT 1) ELSE r.revision_id END)"
)
RECORD_UNITS = (
    f"(SELECT pl.unit_id FROM farm.production_record_locations pl WHERE pl.revision_id={_FACTS}"
    f" UNION SELECT il.recipient_unit_id FROM farm.inventory_line_versions il WHERE il.revision_id={_FACTS}"
    f" UNION SELECT ma.to_unit_id FROM farm.material_allocations ma WHERE ma.revision_id={_FACTS}"
    " UNION SELECT pa.unit_id FROM farm.photo_records pr JOIN farm.photo_assignment_revisions pa"
    " ON pa.assignment_id=pr.current_assignment_id WHERE pr.record_id=r.record_id)"
)
# 时间列按北京时间算是哪一天
LOCAL_DAY = "({} AT TIME ZONE 'Asia/Shanghai')::date"


def _fill(tx, rows, sql, params):
    """把按 revision_id 查到的内容补到这一页的行上；没查到的补 None，前端不用分两种情况。"""
    if getattr(rows, "total", None) is None or not rows:
        return rows
    found = {
        str(more.pop("revision_id")): more
        for more in map(dict, tx.all(sql, (*params, tx.org, [row["current_revision_id"] for row in rows])))
    }
    empty = dict.fromkeys(next(iter(found.values()), {}))
    for row in rows:
        row.update(found.get(str(row["current_revision_id"]), empty))
    return rows


def seen_whole(tx, alias):
    """这条记录牵涉的塘是不是全都看得到，返回 (SQL 条件, 参数)；alias 是带 revision_id 的表。
    从看不到的塘转来的，列得出来，但数量和备注不给，也不能拿备注里的字去搜。"""
    scope, params = tx.scope_sql("unit", "hu")
    return (
        "NOT EXISTS(SELECT 1 FROM farm.production_record_locations hl JOIN farm.production_units hu USING(unit_id)"
        f" WHERE hl.revision_id={alias}.revision_id AND NOT coalesce(({scope}),false))",
        params,
    )


def amounts(tx, rows):
    """逐次作业：尾数、重量、投喂公斤、备注。转塘只算转入的一头；牵涉看不到的塘的记录不给。"""
    whole, params = seen_whole(tx, "e")
    own = "l.direction<>'OBSERVATION' AND NOT (e.event_type='TRANSFER' AND l.direction='OUT')"
    return _fill(
        tx, rows,
        f"""SELECT e.revision_id,e.note,
 (SELECT sum(l.count_value) FROM farm.production_event_lines l WHERE l.revision_id=e.revision_id AND {own}) AS count,
 (SELECT sum(l.weight_kg) FROM farm.production_event_lines l WHERE l.revision_id=e.revision_id AND {own}) AS weight_kg,
 (SELECT sum(x.quantity_kg) FROM (SELECT revision_id,quantity_kg FROM farm.material_uses
   UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) x WHERE x.revision_id=e.revision_id) AS feed_kg
 FROM farm.production_events e
 WHERE {whole} AND e.organization_id=%s AND e.revision_id=ANY(%s::uuid[])""",
        params,
    )


def places(tx, rows):
    """待复核：是哪口塘、谁提交的。能看到作业和单据，就能看到它牵涉的全部塘（见 Tx.visible_record_sql）；
    照片在公司内共享，照片列表里本来就写着塘名。"""
    return _fill(
        tx, rows,
        f"""SELECT r.revision_id,u.display_name AS submitted_by_name,
 (SELECT string_agg(DISTINCT pu.name,'、') FROM farm.production_units pu WHERE pu.unit_id IN {RECORD_UNITS}) AS unit_name
 FROM farm.record_revisions r LEFT JOIN farm.business_users u ON u.user_id=r.submitted_by
 WHERE r.organization_id=%s AND r.revision_id=ANY(%s::uuid[])""",
        (),
    )


def feeds(tx, rows):
    """仓库单据：一共多少公斤、什么料、哪个仓库；只算看得到的仓库那几行。"""
    scope, params = tx.scope_sql("warehouse", "w")
    return _fill(
        tx, rows,
        f"""SELECT l.revision_id,sum(l.quantity_kg) AS quantity_kg,string_agg(DISTINCT p.name,'、') AS feed_name,
 string_agg(DISTINCT w.name,'、') AS warehouse_name
 FROM farm.inventory_line_versions l
 JOIN farm.warehouses w ON w.warehouse_id=coalesce(l.from_warehouse_id,l.to_warehouse_id)
 JOIN farm.feed_lots f ON f.lot_id=l.lot_id JOIN farm.feed_products p ON p.product_id=f.product_id
 WHERE ({scope}) AND l.organization_id=%s AND l.revision_id=ANY(%s::uuid[]) GROUP BY l.revision_id""",
        params,
    )
