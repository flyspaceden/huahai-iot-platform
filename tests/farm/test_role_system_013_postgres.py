"""职责体系入库（SQL 013）：职责表 / 清单镜像 / 判定函数 / 旧职责数据迁移 / 回退重放。
只连本机任务专用测试库（.local/farm-dev/owner-dsn），事务内执行、结束回滚。"""

import re
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_admin.function_permissions import PERMISSION_CODES as BACKEND_CODES
from huahai_iot_farm import permission_items as pi
from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture
from huahai_iot_farm.permissions import PERMISSION_CODES as FARM_CODES

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
NEXT = ROOT / "sql/baseline/next"
UP = NEXT / "013_role_system.sql"
DOWN = NEXT / "rollback/013_role_system_down.sql"
DOWN_021 = NEXT / "rollback/021_screen_viewer_role_down.sql"
ORG = LOCAL_IDS["organization_id"]
NEW_CODES = ("iot.alerts.handle", "repairs.report", "inventory.reconcile")
PLATFORM_ONLY = ("audit:read", "audit:export", "admin_job:read", "admin_job:create")

pytestmark = pytest.mark.skipif(not DSN_FILE.exists(), reason="未起本机专用测试库")

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


@contextmanager
def tx():
    dsn = DSN_FILE.read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed["host"] == "127.0.0.1" and parsed["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn) as c:
        try:
            yield c
        finally:
            c.rollback()


def test_role_definitions_items_and_role_checks():
    with tx() as c:
        rows = c.execute("SELECT role_code,editable FROM farm.role_definitions ORDER BY sort").fetchall()
        assert [r[0] for r in rows] == list(pi.ROLE_CODES)
        assert dict(rows)["COMPANY_ADMIN"] is False
        q = "SELECT farm.role_allows_farm(%s,%s)"
        assert c.execute(q, ("FARMER", "iot.alerts.handle")).fetchone()[0] is True
        assert c.execute(q, ("OBSERVER", "repairs.report")).fetchone()[0] is False
        assert c.execute(q, ("FARMER", "production.stock")).fetchone()[0] is False
        assert c.execute(q, ("FARMER", "production.read")).fetchone()[0] is True  # 隐含读码
        qb = "SELECT farm.role_allows_backend(%s,%s)"
        assert c.execute(qb, ("EQUIPMENT", "gateway:create")).fetchone()[0] is True
        assert c.execute(qb, ("OBSERVER", "gateway:create")).fetchone()[0] is False
        flags = dict(
            c.execute(
                "SELECT permission_code,platform_only FROM iam.function_permission_catalog "
                "WHERE permission_code = ANY(%s)",
                (list(PLATFORM_ONLY),),
            ).fetchall()
        )
        assert flags == dict.fromkeys(PLATFORM_ONLY, True)


def _assert_mirror_equals_python(c):
    rows = c.execute(
        "SELECT item_key,category,label,tier,farm_codes,backend_codes,farm_implied,backend_implied "
        "FROM farm.permission_items"
    ).fetchall()
    mirror = {r[0]: r[1:] for r in rows}
    expected = {}
    for item in pi.ITEMS:
        farm, backend = pi.expand({item.key})
        expected[item.key] = (
            item.category,
            item.label,
            item.tier,
            list(item.farm_codes),
            list(item.backend_codes),
            sorted(farm - set(item.farm_codes)),
            sorted(backend - set(item.backend_codes)),
        )
    assert {
        k: (v[0], v[1], v[2], v[3], v[4], sorted(v[5]), sorted(v[6])) for k, v in mirror.items()
    } == expected



def test_sql_mirror_and_role_functions_equal_python():
    with tx() as c:
        _assert_mirror_equals_python(c)
        defaults = {}
        for role, key in c.execute("SELECT role_code,item_key FROM farm.role_default_items").fetchall():
            defaults.setdefault(role, set()).add(key)
        assert defaults == {r: set(v) for r, v in pi.ROLE_DEFAULT_ITEMS.items()}
        # 每个职责 × 每个码：SQL 判定与 Python 展开一致
        farm_codes, backend_codes = sorted(FARM_CODES), sorted(BACKEND_CODES)
        for role in pi.ROLE_CODES:
            farm, backend = pi.role_codes(role)
            got_farm = c.execute(
                "SELECT array_agg(x ORDER BY x) FILTER (WHERE farm.role_allows_farm(%s,x)) "
                "FROM unnest(%s::text[]) x",
                (role, farm_codes),
            ).fetchone()[0]
            got_backend = c.execute(
                "SELECT array_agg(x ORDER BY x) FILTER (WHERE farm.role_allows_backend(%s,x)) "
                "FROM unnest(%s::text[]) x",
                (role, backend_codes),
            ).fetchone()[0]
            assert set(got_farm) == farm, role
            assert set(got_backend) == backend, role


def _person(c, name, *, linked):
    admin = None
    if linked:
        admin = uuid4()
        c.execute(
            "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) "
            "VALUES(%s,%s,%s,'$argon2id$test-only','ACTIVE')",
            (admin, "r013-" + str(admin), name),
        )
    user = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,%s,%s)",
        (user, name, admin),
    )
    return user, admin


def _member(c, user, role):
    return c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,%s,'SCOPED') RETURNING membership_id",
        (ORG, user, role),
    ).fetchone()[0]


def _role(c, membership):
    return c.execute(
        "SELECT role_code,scope_mode FROM farm.company_memberships WHERE membership_id=%s", (membership,)
    ).fetchone()


def test_old_roles_migrate_and_rollback_reapply():
    with tx() as c:
        seed_local_fixture(c)
        # 同库里别的用例（人员页场景）留下的新职责成员会挡住回退；本事务最后整体回滚，只在这里临时改成旧职责
        c.execute(
            "UPDATE farm.company_memberships SET role_code='FARMER' "
            "WHERE role_code = ANY (ARRAY['TECHNICIAN','WAREHOUSE','EQUIPMENT','OBSERVER','SCREEN_VIEWER'])"
        )
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (ORG,))
        c.execute(strip(DOWN_021.read_text()))  # 逆序：先回退 021 再回退 013
        c.execute(strip(DOWN.read_text()))
        assert c.execute("SELECT to_regclass('farm.role_definitions')").fetchone()[0] is None
        photo = _member(c, _person(c, "照片管理员", linked=False)[0], "PHOTO_MANAGER")
        boss, boss_admin = _person(c, "后台任命超管", linked=True)
        boss_m = _member(c, boss, "COMPANY_ADMIN")
        c.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (ORG, boss_admin, boss_admin),
        )
        wx, _ = _person(c, "微信任命超管", linked=False)
        wx_m = _member(c, wx, "COMPANY_ADMIN")
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (ORG, wx, wx_m, wx),
        )
        plain = _member(c, _person(c, "无任命管理员", linked=False)[0], "COMPANY_ADMIN")
        plain_linked = _member(c, _person(c, "无任命后台管理员", linked=True)[0], "COMPANY_ADMIN")
        c.execute("SELECT set_config('farm.organization_id','',true)")

        c.execute(strip(UP.read_text()))
        assert _role(c, photo) == ("FARMER", "SCOPED")
        assert _role(c, boss_m) == ("COMPANY_ADMIN", "SCOPED")
        assert _role(c, wx_m) == ("COMPANY_ADMIN", "SCOPED")
        assert _role(c, plain) == ("MANAGER", "ALL_COMPANY")
        assert _role(c, plain_linked) == ("MANAGER", "ALL_COMPANY")
        c.execute(
            "UPDATE farm.company_memberships SET role_code='TECHNICIAN' WHERE membership_id=%s", (photo,)
        )

        # 有新职责的人时回退会拒绝（不悄悄改人）；改回后回退、再执行两次都成功
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.RaiseException, match="ROLE_SYSTEM_ROLLBACK_BLOCKED"):
            c.execute(strip(DOWN.read_text()))
        c.execute("ROLLBACK TO SAVEPOINT s")
        c.execute("UPDATE farm.company_memberships SET role_code='FARMER' WHERE membership_id=%s", (photo,))
        c.execute(strip(DOWN.read_text()))
        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))
        assert c.execute("SELECT count(*) FROM farm.role_definitions").fetchone()[0] == 7
        assert c.execute("SELECT farm.role_allows_farm('FARMER','iot.alerts.handle')").fetchone()[0] is True


def test_runtime_task_actor_denies_new_codes():
    with tx() as c:
        body = c.execute(
            "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure('farm.ensure_runtime_task_actor(uuid)')"
        ).fetchone()[0]
        for code in NEW_CODES:
            assert "'" + code + "'" in body


def test_mirror_equals_python_after_013_to_016_and_after_rerunning_013():
    """清单镜像与 permission_items.py 一致：按 013→014→015→016 执行后一致，之后再单独重跑 013 也不倒退。"""
    with tx() as c:
        for name in ("013_role_system", "014_role_farm", "015_role_backend", "016_role_settings"):
            c.execute(strip((NEXT / f"{name}.sql").read_text()))
        _assert_mirror_equals_python(c)
        c.execute(strip(UP.read_text()))
        _assert_mirror_equals_python(c)
