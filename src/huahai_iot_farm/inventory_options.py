"""库存动作的必要选项，不返回库存余额或单据历史。"""

from .repository import fail, items

OPERATIONS = {
    "PURCHASE": ("inventory.purchase", {"warehouses", "lots", "products", "stations"}),
    "TRANSFER": ("inventory.transfer", {"warehouses", "lots"}),
    "ISSUE": ("inventory.issue", {"warehouses", "lots", "groups", "units"}),
    "RETURN": ("inventory.return", {"warehouses", "sources"}),
    "ALLOCATE": ("allocations.create", {"sources", "units"}),
}
SOURCE_FIELDS = {
    "source_kind",
    "source_id",
    "issue_line_id",
    "source_binding_revision_id",
    "allocation_id",
    "allocation_revision_id",
    "lot_id",
    "feed_name",
    "brand",
    "lot_number",
    "source_quantity_kg",
    "occurred_at",
    "recipient_unit_id",
    "recipient_unit_name",
    "recipient_group_id",
    "recipient_group_name",
    "station_id",
    "station_name",
    "business_timezone",
    "from_warehouse_id",
    "from_warehouse_name",
}


def options(tx, operation, kind):
    tx.membership()
    if operation not in OPERATIONS or kind not in OPERATIONS[operation][1]:
        fail("VALIDATION_FAILED", "此操作不需要该类选项", 422)
    tx.require(OPERATIONS[operation][0])
    key, cursor, limit, filters = tx.pagination
    tx.pagination = (key, cursor, limit or 200, filters)
    rows = source_options(tx, operation) if kind == "sources" else catalog_options(tx, operation, kind)
    return {"operation": operation, "kind": kind, **items(rows)}


def catalog_options(tx, operation, kind):
    if kind == "lots":
        return tx.page(
            """SELECT l.lot_id,l.lot_number,l.product_id,p.name AS feed_name,p.brand
            FROM farm.feed_lots l JOIN farm.feed_products p
              ON p.product_id=l.product_id AND p.organization_id=l.organization_id
            WHERE l.organization_id=%s ORDER BY l.lot_id""",
            (tx.org,),
            id_key="lot_id",
        )
    if kind == "products":
        return tx.page(
            "SELECT product_id,name,brand FROM farm.feed_products "
            "WHERE organization_id=%s ORDER BY product_id",
            (tx.org,),
            id_key="product_id",
        )
    alias = {"warehouses": "w", "groups": "g", "units": "u", "stations": "s"}[kind]
    resource = {"warehouses": "warehouse", "groups": "group", "units": "unit", "stations": "station"}[kind]
    scope, params = tx.scope_sql(resource, alias)
    extra, extra_params = "", []
    if kind == "warehouses":
        select = (
            "w.warehouse_id,w.name,w.warehouse_type,w.station_id,s.name AS station_name,t.business_timezone"
        )
        table = (
            "farm.warehouses w LEFT JOIN iot.stations s ON s.station_id=w.station_id "
            "AND s.organization_id=w.organization_id"
        )
        if operation == "ISSUE":
            extra = " AND w.warehouse_type='BASE'"
    elif kind == "groups":
        select = "g.group_id,g.name,g.station_id,s.name AS station_name,t.business_timezone"
        table = (
            "farm.management_groups g JOIN iot.stations s ON s.station_id=g.station_id "
            "AND s.organization_id=g.organization_id"
        )
    elif kind == "units":
        select = (
            "u.unit_id,u.name,u.unit_type,u.group_id,g.name AS group_name,u.station_id,"
            "s.name AS station_name,t.business_timezone"
        )
        table = (
            "farm.production_units u JOIN farm.management_groups g ON g.group_id=u.group_id "
            "AND g.organization_id=u.organization_id JOIN iot.stations s ON s.station_id=u.station_id "
            "AND s.organization_id=u.organization_id"
        )
        if operation == "ALLOCATE":
            group_scope, extra_params = tx.scope_sql("group", "source_g")
            extra = f""" AND EXISTS(SELECT 1 FROM farm.inventory_line_versions l
                JOIN farm.inventory_documents d USING(revision_id)
                JOIN farm.business_records b ON b.current_revision_id=l.revision_id
                JOIN farm.record_revisions r ON r.revision_id=l.revision_id
                JOIN farm.management_groups source_g ON source_g.group_id=l.recipient_group_id
                  AND source_g.organization_id=l.organization_id
                WHERE l.organization_id=u.organization_id AND l.recipient_group_id=u.group_id
                  AND d.document_type='ISSUE' AND r.operation<>'VOID' AND ({group_scope}))"""
    else:
        select, table = "s.station_id,s.name,t.business_timezone", "iot.stations s"
    identity = {
        "warehouses": "warehouse_id",
        "groups": "group_id",
        "units": "unit_id",
        "stations": "station_id",
    }[kind]
    query = f"""SELECT {select} FROM {table}
        LEFT JOIN farm.site_settings t ON t.station_id={alias}.station_id
          AND t.organization_id={alias}.organization_id
        WHERE {alias}.organization_id=%s AND ({scope}){extra} ORDER BY {alias}.{identity}"""
    return tx.page(query, (tx.org, *params, *extra_params), id_key=identity)


def source_options(tx, operation):
    unit_scope, unit_params = tx.scope_sql("unit", "u")
    group_scope, group_params = tx.scope_sql("group", "g")
    warehouse_scope, warehouse_params = tx.scope_sql("warehouse", "w")
    visible_warehouse, visible_params = tx.scope_sql("warehouse", "visible_w")
    warehouse_join = (
        "JOIN farm.warehouses w ON w.warehouse_id=l.from_warehouse_id AND w.organization_id=l.organization_id"
        if operation == "RETURN"
        else (
            f"LEFT JOIN farm.warehouses visible_w ON visible_w.warehouse_id=l.from_warehouse_id "
            f"AND visible_w.organization_id=l.organization_id AND ({visible_warehouse})"
        )
    )
    warehouse_alias = "w" if operation == "RETURN" else "visible_w"
    predicate = (
        (
            f"((u.unit_id IS NOT NULL AND ({unit_scope})) OR (g.group_id IS NOT NULL AND ({group_scope}))) "
            f"AND ({warehouse_scope})"
        )
        if operation == "RETURN"
        else f"g.group_id IS NOT NULL AND ({group_scope})"
    )
    direct = f"""SELECT 'ISSUE'::text AS source_kind,l.line_id AS source_id,l.line_id AS issue_line_id,
        l.revision_id AS source_binding_revision_id,NULL::uuid AS allocation_id,
        NULL::uuid AS allocation_revision_id,l.lot_id,l.quantity_kg AS source_quantity_kg,r.occurred_at,
        l.recipient_unit_id,u.name AS recipient_unit_name,l.recipient_group_id,g.name AS recipient_group_name,
        coalesce(u.station_id,g.station_id) AS station_id,{warehouse_alias}.warehouse_id AS from_warehouse_id,
        {warehouse_alias}.name AS from_warehouse_name
        FROM farm.inventory_line_versions l JOIN farm.inventory_documents d USING(revision_id)
        JOIN farm.business_records b ON b.current_revision_id=l.revision_id
        JOIN farm.record_revisions r ON r.revision_id=l.revision_id
        LEFT JOIN farm.production_units u ON u.unit_id=l.recipient_unit_id
          AND u.organization_id=l.organization_id
        LEFT JOIN farm.management_groups g ON g.group_id=l.recipient_group_id
          AND g.organization_id=l.organization_id
        {warehouse_join}
        WHERE l.organization_id=%s AND d.document_type='ISSUE' AND r.operation<>'VOID' AND ({predicate})"""
    params = (
        [tx.org, *unit_params, *group_params, *warehouse_params]
        if operation == "RETURN"
        else [*visible_params, tx.org, *group_params]
    )
    if operation == "RETURN":
        direct += f""" UNION ALL
        SELECT 'ALLOCATION',a.allocation_id,a.source_issue_line_id,a.source_binding_revision_id,
            a.allocation_id,a.revision_id,a.lot_id,a.quantity_kg,r.occurred_at,
            a.to_unit_id,u.name,l.recipient_group_id,g.name,u.station_id,w.warehouse_id,w.name
        FROM farm.material_allocations a
        JOIN farm.business_records b ON b.current_revision_id=a.revision_id
        JOIN farm.record_revisions r ON r.revision_id=a.revision_id
        JOIN farm.inventory_line_versions l ON l.line_id=a.source_issue_line_id
            AND l.revision_id=a.source_binding_revision_id AND l.organization_id=a.organization_id
        JOIN farm.inventory_documents d ON d.revision_id=l.revision_id
        JOIN farm.record_revisions sr ON sr.revision_id=l.revision_id
        JOIN farm.production_units u ON u.unit_id=a.to_unit_id AND u.organization_id=a.organization_id
        JOIN farm.management_groups g ON g.group_id=l.recipient_group_id
          AND g.organization_id=a.organization_id
        JOIN farm.warehouses w ON w.warehouse_id=l.from_warehouse_id AND w.organization_id=a.organization_id
        WHERE a.organization_id=%s AND d.document_type='ISSUE' AND r.operation<>'VOID'
            AND sr.operation<>'VOID' AND l.lot_id=a.lot_id AND ({unit_scope}) AND ({warehouse_scope})"""
        params += [tx.org, *unit_params, *warehouse_params]
    query = f"""WITH sources AS ({direct})
        SELECT q.*,p.name AS feed_name,p.brand,f.lot_number,s.name AS station_name,t.business_timezone
        FROM sources q JOIN farm.feed_lots f ON f.lot_id=q.lot_id AND f.organization_id=%s
        JOIN farm.feed_products p ON p.product_id=f.product_id AND p.organization_id=f.organization_id
        JOIN iot.stations s ON s.station_id=q.station_id AND s.organization_id=f.organization_id
        LEFT JOIN farm.site_settings t ON t.station_id=q.station_id AND t.organization_id=f.organization_id"""
    params += [tx.org]
    key, limit, binding, after = tx.pagination_state(query, params)
    keys = [("occurred_at", "timestamptz"), ("source_kind", "text"), ("source_id", "uuid")]
    values = after.get("values") if after else None
    if after and (not isinstance(values, list) or len(values) != 3):
        fail("CURSOR_INVALID", "来源游标无效，请重新读取", 409)
    predicate = (
        " WHERE (z.occurred_at,z.source_kind,z.source_id)<(%s::timestamptz,%s::text,%s::uuid)"
        if after
        else ""
    )
    rows = tx.all(
        "SELECT * FROM ("
        + query
        + ") z"
        + predicate
        + " ORDER BY z.occurred_at DESC,z.source_kind DESC,z.source_id DESC LIMIT %s",
        [*params, *(values or []), limit + 1],
    )
    if any(set(row) != SOURCE_FIELDS for row in rows):
        fail("RESPONSE_INVALID", "领退料来源未完整读取，请重试", 503)
    return tx.finish_page(rows, keys, key, limit, binding)
