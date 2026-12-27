#!/usr/bin/env python3
"""给 scripts/dev/live_test_db.sh 建好的本机库补上能登录使用的最少数据；可重复执行。

补的是：角色和权限目录、两家测试公司、三口塘、五个测试账号。只认本机 55461 端口的专用测试库。
用法：.venv/bin/python scripts/dev/seed_local_backend.py
"""
import json
import sys
from pathlib import Path

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts" / "farm")]

from local_admin_fixture import prepare_local_admin  # noqa: E402
from run_local import PRIVATE, local_dsn  # noqa: E402

from huahai_iot_admin.function_permissions import PERMISSION_CATALOG, ROLE_DEFAULTS  # noqa: E402
from huahai_iot_farm.local_fixture import seed_local_fixture  # noqa: E402


def seed_permission_catalog(connection) -> None:
    """线上库里本来就有的角色和权限目录；sql/baseline 只有结构，本机库要自己补。"""
    for item in PERMISSION_CATALOG:
        resource, _, action = item["code"].partition(":")
        connection.execute(
            """INSERT INTO iam.permissions(permission_code,resource,action,risk_level,maker_checker_required)
               VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (item["code"], resource, action or "access", item["risk_level"], item["maker_checker_required"]))
        connection.execute(
            """INSERT INTO iam.function_permission_catalog(
                 permission_code,label,group_code,platform_only,delegable)
               VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (item["code"], item["label"], item["group"], item["platform_only"], item.get("delegable", True)))
    for role, name, codes in [
        ("PLATFORM_SUPER_ADMIN", "平台超级管理员", [item["code"] for item in PERMISSION_CATALOG]),
        ("ORG_ADMIN", "组织管理员", list(ROLE_DEFAULTS["ORG_ADMIN"])),
        ("VIEWER", "只读用户", list(ROLE_DEFAULTS["VIEWER"])),
    ]:
        connection.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES(%s,%s) ON CONFLICT DO NOTHING", (role, name))
        connection.execute(
            """INSERT INTO iam.role_permissions(role_id,permission_id)
               SELECT r.role_id,p.permission_id FROM iam.roles r,iam.permissions p
               WHERE r.role_code=%s AND p.permission_code=ANY(%s) ON CONFLICT DO NOTHING""", (role, codes))
    # 和 farm/092、next/143 两个迁移一样：能改网关、探头的角色，也能新增和换盒。
    connection.execute(
        """INSERT INTO iam.role_permissions(role_id,permission_id)
           SELECT rp.role_id,n.permission_id FROM iam.role_permissions rp
           JOIN iam.permissions old ON old.permission_id=rp.permission_id
           JOIN iam.permissions n ON (old.permission_code,n.permission_code) IN (
             ('gateway:update','gateway:create'),('sensor:update','sensor:create'),('gateway:update','sensor:move'))
           ON CONFLICT DO NOTHING""")


def keep_test_password(connection) -> None:
    """prepare_local_admin 会给登录角色换随机口令；换回建库时的那个，同一个库才能接着跑数据库测试。"""
    password = (PRIVATE / "test-pg-password").read_text().strip()
    connection.execute(sql.SQL("ALTER ROLE huahai_admin_login PASSWORD {}").format(sql.Literal(password)))
    accounts, dsn = PRIVATE / "local-admin.json", PRIVATE / "admin-dsn"
    settings = json.loads(accounts.read_text())
    settings["database_password"] = password
    accounts.write_text(json.dumps(settings, ensure_ascii=False, indent=2))
    dsn.write_text(psycopg.conninfo.make_conninfo(dsn.read_text(), password=password))


def main() -> None:
    with psycopg.connect(local_dsn("owner")) as connection:
        seed_permission_catalog(connection)
        seed_local_fixture(connection)
        prepare_local_admin(connection, PRIVATE)
        keep_test_password(connection)
    print("本机测试数据就绪。")


if __name__ == "__main__":
    main()
