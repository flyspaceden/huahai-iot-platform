"""AI 拍照识别 Task 3：迁移 091（权限项“AI 识别病虫害”“判断识别结果”）。

前提：本地专用测试库。模块开头用 owner 把 091 执行两次并提交进库（迁移可重复执行）；
其余用例在一个事务里执行、结束回滚（重跑用例自己恢复改动）。只测主要约定。
"""

from pathlib import Path

import psycopg
import pytest
from test_member_adjustments_postgres import DSN_FILE, add_member, as_member
from test_member_adjustments_postgres import database as tx_database

from huahai_iot_farm import permission_items as pi

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/091_kb_recognition_permissions.sql"
CREATE = "kb_recognition.create"
REVIEW = "kb_recognition.review"
EXPECTED_ROLES = {
    "kb_recognition": {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN", "FARMER", "WAREHOUSE", "EQUIPMENT"},
    "kb_recognition_review": {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN"},
}


def _owner():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    c = psycopg.connect(DSN_FILE.read_text().strip(), autocommit=True)
    assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
    return c


@pytest.fixture(scope="module", autouse=True)
def applied():
    with _owner() as c:
        c.execute(UP.read_text())
        c.execute(UP.read_text())


def _roles(c, item_key):
    rows = c.execute(
        "SELECT role_code FROM farm.role_default_items WHERE item_key=%s", (item_key,)
    ).fetchall()
    return {r["role_code"] if isinstance(r, dict) else r[0] for r in rows}


def test_mirror_and_role_defaults():
    with tx_database() as c:
        for key in EXPECTED_ROLES:
            item = pi._BY_KEY[key]
            row = c.execute(
                "SELECT category,label,tier,farm_codes,backend_codes,farm_implied,backend_implied "
                "FROM farm.permission_items WHERE item_key=%s",
                (key,),
            ).fetchone()
            assert row is not None, key
            assert (row["category"], row["label"], row["tier"]) == (item.category, item.label, item.tier)
            assert tuple(row["farm_codes"]) == item.farm_codes and tuple(row["backend_codes"]) == ()
            assert row["farm_implied"] == [] and row["backend_implied"] == []
            assert _roles(c, key) == EXPECTED_ROLES[key]


def test_effective_permissions_by_role():
    with tx_database() as c:
        for role, create, review in (
            ("FARMER", True, False),
            ("TECHNICIAN", True, True),
            ("OBSERVER", False, False),
            ("SCREEN_VIEWER", False, False),
        ):
            user, _ = add_member(c, role)
            granted = as_member(c, user).permissions()
            assert (CREATE in granted, REVIEW in granted) == (create, review), role


def test_runtime_task_actor_denied_both_codes():
    with tx_database() as c:
        body = c.execute(
            "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure('farm.ensure_runtime_task_actor(uuid)')"
        ).fetchone()["prosrc"]
        assert "'kb_recognition.create','kb_recognition.review'] LOOP" in body
        for code in (CREATE, REVIEW):
            missing = c.execute(
                "SELECT count(*) AS n FROM farm.runtime_task_actors t WHERE NOT EXISTS("
                "SELECT 1 FROM farm.member_permission_overrides o WHERE o.membership_id=t.membership_id "
                "AND o.permission_code=%s AND o.allowed=false)",
                (code,),
            ).fetchone()["n"]
            assert missing == 0, code


def test_rerun_does_not_overwrite_platform_edits():
    with _owner() as c:
        c.execute(
            "DELETE FROM farm.role_default_items "
            "WHERE role_code='TECHNICIAN' AND item_key='kb_recognition_review'"
        )
        try:
            c.execute(UP.read_text())
            assert _roles(c, "kb_recognition_review") == {"COMPANY_ADMIN", "MANAGER"}
        finally:
            c.execute(
                "INSERT INTO farm.role_default_items(role_code,item_key) "
                "VALUES('TECHNICIAN','kb_recognition_review') ON CONFLICT DO NOTHING"
            )
