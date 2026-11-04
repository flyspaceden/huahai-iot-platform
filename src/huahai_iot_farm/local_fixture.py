"""仅供明确授权的隔离本地演练；不在应用启动时自动写数据。"""

LOCAL_IDS = {
    "organization_id": "10000000-0000-4000-8000-000000000001",
    "other_organization_id": "10000000-0000-4000-8000-000000000002",
    "station_id": "20000000-0000-4000-8000-000000000001",
    "other_station_id": "20000000-0000-4000-8000-000000000002",
    "group_id": "30000000-0000-4000-8000-000000000001",
    "unit_a_id": "40000000-0000-4000-8000-000000000001",
    "unit_b_id": "40000000-0000-4000-8000-000000000002",
    "unit_c_id": "40000000-0000-4000-8000-000000000003",
    "species_id": "50000000-0000-4000-8000-000000000001",
    "company_warehouse_id": "60000000-0000-4000-8000-000000000001",
    "base_warehouse_id": "60000000-0000-4000-8000-000000000002",
    "product_id": "70000000-0000-4000-8000-000000000001",
    "lot_id": "80000000-0000-4000-8000-000000000001",
}
LOCAL_PROFILES = {
    "farmer": "90000000-0000-4000-8000-000000000001",
    "reviewer": "90000000-0000-4000-8000-000000000002",
    "admin": "90000000-0000-4000-8000-000000000003",
}


def seed_local_fixture(connection):
    """显式调用；只允许任务专用数据库，拒绝其他实例。"""
    if connection.info.dbname != "huahai_farm_local_20261015":
        raise RuntimeError("local fixture refuses any other database")
    ids = LOCAL_IDS
    connection.execute(
        """INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'本地农事演练公司'),(%s,'隔离测试公司') ON
CONFLICT DO NOTHING""",
        (ids["organization_id"], ids["other_organization_id"]),
    )
    connection.execute(
        """INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)

VALUES(%s,%s,'FARM-LOCAL-01','本地演练基地','AQUACULTURE'),(%s,%s,'FARM-OTHER-01','隔离基地','AQUACULTURE')
 ON CONFLICT DO NOTHING""",
        (ids["station_id"], ids["organization_id"], ids["other_station_id"], ids["other_organization_id"]),
    )
    connection.execute(
        """UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id IN (%s,%s) AND
status='INACTIVE'""",
        (ids["organization_id"], ids["other_organization_id"]),
    )
    connection.execute(
        """UPDATE iot.stations SET status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY'
WHERE station_id IN (%s,%s)""",
        (ids["station_id"], ids["other_station_id"]),
    )
    for profile, user in LOCAL_PROFILES.items():
        connection.execute(
            "INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s) ON CONFLICT DO NOTHING",
            (user, {"farmer": "现场员工", "reviewer": "公司复核负责人", "admin": "公司管理员"}[profile]),
        )
        connection.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (
                ids["organization_id"],
                user,
                "COMPANY_ADMIN" if profile == "admin" else "FARMER",
                "ALL_COMPANY" if profile in {"admin", "reviewer"} else "SCOPED",
            ),
        )
    connection.execute(
        """INSERT INTO
farm.company_directory_settings(organization_id,public_join_enabled,public_summary,updated_by)
 VALUES(%s,true,'隔离本地演练，非真实现场数据',%s),(%s,true,'仅供公司隔离测试',%s) ON CONFLICT DO NOTHING""",
        (
            ids["organization_id"],
            LOCAL_PROFILES["admin"],
            ids["other_organization_id"],
            LOCAL_PROFILES["admin"],
        ),
    )
    connection.execute(
        """INSERT INTO farm.site_settings(station_id,organization_id,business_timezone)
VALUES(%s,%s,'Asia/Shanghai'),(%s,%s,'Asia/Shanghai') ON CONFLICT DO NOTHING""",
        (ids["station_id"], ids["organization_id"], ids["other_station_id"], ids["other_organization_id"]),
    )
    connection.execute(
        """INSERT INTO farm.management_groups(group_id,organization_id,station_id,name)
VALUES(%s,%s,%s,'演练管理组') ON CONFLICT DO NOTHING""",
        (ids["group_id"], ids["organization_id"], ids["station_id"]),
    )
    for key, name in [("unit_a_id", "演练A塘"), ("unit_b_id", "演练B塘"), ("unit_c_id", "演练C塘")]:
        connection.execute(
            """INSERT INTO
farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name)
VALUES(%s,%s,%s,%s,'POND',%s) ON CONFLICT DO NOTHING""",
            (ids[key], ids["organization_id"], ids["station_id"], ids["group_id"], name),
        )
    for key, kind, station, name in [
        ("company_warehouse_id", "COMPANY", None, "公司总仓"),
        ("base_warehouse_id", "BASE", ids["station_id"], "基地仓"),
    ]:
        connection.execute(
            """INSERT INTO farm.warehouses(warehouse_id,organization_id,station_id,warehouse_type,name)
VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (ids[key], ids["organization_id"], station, kind, name),
        )
    connection.execute(
        """INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit)
VALUES(%s,%s,'AQUACULTURE','草鱼','GRASS-CARP','尾') ON CONFLICT DO NOTHING""",
        (ids["species_id"], ids["organization_id"]),
    )
    connection.execute(
        """INSERT INTO farm.feed_products(product_id,organization_id,name,brand)
VALUES(%s,%s,'演练配合饲料','本地测试品牌') ON CONFLICT DO NOTHING""",
        (ids["product_id"], ids["organization_id"]),
    )
    connection.execute(
        """INSERT INTO farm.feed_lots(lot_id,organization_id,product_id,lot_number)
VALUES(%s,%s,%s,'LOCAL-20261015') ON CONFLICT DO NOTHING""",
        (ids["lot_id"], ids["organization_id"], ids["product_id"]),
    )
    member = connection.execute(
        "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
        (ids["organization_id"], LOCAL_PROFILES["farmer"]),
    ).fetchone()[0]
    if not connection.execute(
        "SELECT 1 FROM farm.member_scopes WHERE membership_id=%s", (member,)
    ).fetchone():
        connection.execute(
            """INSERT INTO farm.member_scopes(organization_id,membership_id,station_id,granted_by)
VALUES(%s,%s,%s,%s)""",
            (ids["organization_id"], member, ids["station_id"], LOCAL_PROFILES["admin"]),
        )
    if not connection.execute(
        "SELECT 1 FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s",
        (ids["organization_id"], LOCAL_PROFILES["reviewer"]),
    ).fetchone():
        connection.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["organization_id"], LOCAL_PROFILES["reviewer"], LOCAL_PROFILES["admin"]),
        )
