"""逐次作业、待复核、仓库单据三张列表共用的口径：状态怎么算、一行上补哪些看得懂的内容。

补的内容（多少、哪口塘、谁交的、什么料）只在按页码取时才查，按这一页的记录一次查完；
旧的游标读法（老页面、旧版小程序）返回的字段不变。"""

from typing import Literal

EffectStatus = Literal["POSTED", "VOIDED"]

# 别名约定：r 是 farm.record_revisions
REVIEW_STATUS = (
    "coalesce((SELECT v.decision FROM farm.record_reviews v WHERE v.revision_id=r.revision_id"
    " ORDER BY v.reviewed_at DESC LIMIT 1),"
    "CASE r.review_requirement WHEN 'REQUIRED' THEN 'PENDING' ELSE r.review_requirement END)"
)
# 时间列按北京时间算是哪一天
LOCAL_DAY = "({} AT TIME ZONE 'Asia/Shanghai')::date"


def record_status(effect_status, review_status):
    """生效状态、复核状态两条筛选，给 repository.narrow 用；口径同列表里显示的。"""
    return (
        ("(r.operation='VOID')=%s", None if effect_status is None else effect_status == "VOIDED"),
        (REVIEW_STATUS + "=%s", review_status or None),
    )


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


def amounts(tx, rows):
    """逐次作业：尾数、重量、投喂公斤、备注。转塘只算转入的一头；牵涉看不到的塘的记录不给数量。"""
    scope, params = tx.scope_sql("unit", "hu")
    own = "l.direction<>'OBSERVATION' AND NOT (e.event_type='TRANSFER' AND l.direction='OUT')"
    return _fill(
        tx, rows,
        f"""SELECT e.revision_id,e.note,
 (SELECT sum(l.count_value) FROM farm.production_event_lines l WHERE l.revision_id=e.revision_id AND {own}) AS count,
 (SELECT sum(l.weight_kg) FROM farm.production_event_lines l WHERE l.revision_id=e.revision_id AND {own}) AS weight_kg,
 (SELECT sum(x.quantity_kg) FROM (SELECT revision_id,quantity_kg FROM farm.material_uses
   UNION ALL SELECT revision_id,quantity_kg FROM farm.feed_record_lines) x WHERE x.revision_id=e.revision_id) AS feed_kg
 FROM farm.production_events e
 WHERE NOT EXISTS(SELECT 1 FROM farm.production_record_locations hl JOIN farm.production_units hu USING(unit_id)
   WHERE hl.revision_id=e.revision_id AND NOT coalesce(({scope}),false))
 AND e.organization_id=%s AND e.revision_id=ANY(%s::uuid[])""",
        params,
    )


def places(tx, rows):
    """待复核：是哪口塘、谁提交的。能看到这条记录，就能看到它牵涉的全部塘（见 Tx.visible_record_sql）。"""
    return _fill(
        tx, rows,
        """SELECT r.revision_id,u.display_name AS submitted_by_name,
 (SELECT string_agg(DISTINCT pu.name,'、') FROM farm.production_record_locations pl
   JOIN farm.production_units pu USING(unit_id) WHERE pl.revision_id=r.revision_id) AS unit_name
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
