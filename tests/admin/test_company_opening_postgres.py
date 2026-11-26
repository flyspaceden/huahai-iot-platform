"""一步开通公司与公司超级管理员（SQL 011）：admin_rpc.open_company / add_company_super_admin /
list_company_super_admins 与成员表触发器 farm.guard_super_admin_membership。
只连本机任务专用测试库（.local/farm-dev/owner-dsn），每个用例在事务内造数、最后回滚。
调用方式与线上一致：平台超管 / 公司超管走真实会话 + iam.authorize_request 拿到本事务 capability，
再以 huahai_admin_login 身份调用 admin_rpc 函数。"""

import hashlib
import re
import secrets
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/011_company_opening.sql"
DOWN = ROOT / "sql/baseline/next/rollback/011_company_opening_down.sql"
# 040 给 open_company 换了签名：回退 011 前先按倒序回退 040，验完再重新执行
UP_040 = ROOT / "sql/baseline/next/040_org_business_type.sql"
DOWN_040 = ROOT / "sql/baseline/next/rollback/040_org_business_type_down.sql"
# 040 的回退在 042 还在时拒绝执行（042 的函数依赖公司类型）：先回退 042，验完再重新执行
UP_042 = ROOT / "sql/baseline/next/042_koi_alert_defaults_and_summary.sql"
DOWN_042 = ROOT / "sql/baseline/next/rollback/042_koi_alert_defaults_and_summary_down.sql"
ORG = LOCAL_IDS["organization_id"]
PASSWORD_HASH = "$argon2id$test-only"
OPEN = "SELECT admin_rpc.open_company(%s,%s,%s,%s,%s,%s)"
ADD = "SELECT admin_rpc.add_company_super_admin(%s,%s,%s,%s,%s,%s)"
LIST = "SELECT admin_rpc.list_company_super_admins(%s)"

pytestmark = pytest.mark.skipif(
    not DSN_FILE.exists(), reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）"
)

strip = lambda text: re.sub(r"^(BEGIN|COMMIT);\s*$", "", text, flags=re.M)  # noqa: E731


@contextmanager
def tx():
    dsn = DSN_FILE.read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert parsed["host"] == "127.0.0.1" and parsed["dbname"] == "huahai_farm_local_20261015"
    with psycopg.connect(dsn) as c:
        try:
            seed_local_fixture(c)
            # 线上结构测试库只有表结构；本事务内补上用到的系统角色与“建公司”权限映射（回滚即消失）。
            c.execute(
                "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
                "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
            )
            c.execute(
                "INSERT INTO iam.permissions(permission_code,resource,action) "
                "VALUES('organization:update','organization','update') ON CONFLICT DO NOTHING"
            )
            c.execute(
                "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
                "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
                "AND p.permission_code='organization:update' ON CONFLICT DO NOTHING"
            )
            yield c
        finally:
            c.rollback()


def platform_admin(c):
    uid = uuid4()
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status) "
        "VALUES(%s,%s,'开通测试平台超管',%s,'ACTIVE')",
        (uid, "open-company-" + str(uid), PASSWORD_HASH),
    )
    c.execute(
        "INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
        "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
        (uid,),
    )
    return uid


def new_phone():
    return "+86139" + "".join(secrets.choice("0123456789") for _ in range(8))


def phone_hash(phone):
    return hashlib.sha256((phone + str(uuid4())).encode()).hexdigest()


def masked(phone):
    return phone[:6] + "****" + phone[-4:]


def call_as(c, admin_user, action, org, sql, params):
    """以 admin_user 的真实会话拿本事务 capability，再以 huahai_admin_login 调用 sql。
    capability 主键是（进程, 事务, 动作），同一事务内换人前先清掉（仅测试用：临时停触发器）。"""
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute(
        "DELETE FROM iam.request_capabilities "
        "WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current()"
    )
    c.execute("SET LOCAL session_replication_role=origin")
    token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    session = uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (session, uuid4(), token, "f" * 64, admin_user),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token, session, "f" * 64),
    )
    c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
    actor = c.execute("SELECT iam.authorize_request(%s,%s,%s,NULL)", (token, action, org)).fetchone()[0]
    assert str(actor) == str(admin_user)
    value = c.execute(sql, params).fetchone()[0]
    c.execute("RESET SESSION AUTHORIZATION")
    return value


def open_company(c, actor, phone, *, name=None, display="张开通", command=None, hashed=None):
    name = name or "开通测试公司-" + uuid4().hex[:8]
    params = (name, display, phone, hashed or phone_hash(phone), PASSWORD_HASH, command or uuid4())
    return call_as(c, actor, "organization.create", None, OPEN, params)


def add_admin(c, actor, org, phone, *, display="李加入", capability_org=None):
    params = (org, display, phone, phone_hash(phone), PASSWORD_HASH, uuid4())
    return call_as(c, actor, "function.permissions.manage", capability_org or org, ADD, params)


def shadow_of(c, person):
    return c.execute(
        "SELECT linked_admin_user_id FROM farm.business_users WHERE user_id=%s", (person,)
    ).fetchone()[0]


def is_owner(c, person, org):
    return c.execute(
        "SELECT farm.business_user_is_company_permission_owner(%s,%s)", (person, org)
    ).fetchone()[0]


def farm_person(c, phone, *, status="ACTIVE", org=ORG, role="FARMER"):
    uid = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,phone,status) VALUES(%s,'已有成员',%s,%s)",
        (uid, phone, status),
    )
    membership = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code) VALUES(%s,%s,%s) "
        "RETURNING membership_id",
        (org, uid, role),
    ).fetchone()[0]
    return uid, membership


def set_membership(c, org, person, **changes):
    sets = ",".join(f"{k}=%s" for k in changes)
    c.execute(
        f"UPDATE farm.company_memberships SET {sets} WHERE organization_id=%s AND user_id=%s",
        (*changes.values(), org, person),
    )


def test_open_company_creates_active_company_and_super_admin():
    with tx() as c:
        platform = platform_admin(c)
        phone = new_phone()
        hashed = phone_hash(phone)
        result = open_company(c, platform, phone, name="一步开通公司", hashed=hashed)
        org, admin = result["organization_id"], result["super_admin"]
        assert result["name"] == "一步开通公司" and result["status"] == "ACTIVE"
        assert admin["reused"] is False and admin["display_name"] == "张开通"
        assert admin["phone_masked"] == masked(phone)
        person = admin["user_id"]
        assert is_owner(c, person, org) is True
        assert c.execute(
            "SELECT role_code,scope_mode,status FROM farm.company_memberships WHERE organization_id=%s",
            (org,),
        ).fetchall() == [("COMPANY_ADMIN", "ALL_COMPANY", "ACTIVE")]
        shadow = shadow_of(c, person)
        assert c.execute(
            "SELECT login_name,status FROM iam.admin_users WHERE user_id=%s", (shadow,)
        ).fetchone() == ("sms_" + hashed, "ACTIVE")
        assert c.execute(
            "SELECT r.role_code FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=%s",
            (shadow,),
        ).fetchall() == [("VIEWER",)]
        assert c.execute(
            "SELECT phone_hash,password_disabled FROM iam.phone_identities WHERE user_id=%s", (shadow,)
        ).fetchone() == (hashed, False)
        assert c.execute(
            "SELECT o.status,d.public_join_enabled FROM iot.organizations o "
            "JOIN farm.company_directory_settings d USING(organization_id) WHERE o.organization_id=%s",
            (org,),
        ).fetchone() == ("ACTIVE", True)
        assert c.execute(
            "SELECT actor_id,object_type FROM iot.audit_logs "
            "WHERE action='organization.open' AND object_id=%s",
            (org,),
        ).fetchall() == [(str(platform), "organization")]
        listed = call_as(c, platform, "function.permissions.manage", org, LIST, (org,))
        assert listed == {
            "items": [
                {
                    "user_id": person,
                    "display_name": "张开通",
                    "phone_masked": masked(phone),
                    "wechat_bound": False,
                    "status": "ACTIVE",
                }
            ]
        }


def test_open_company_is_idempotent():
    with tx() as c:
        platform = platform_admin(c)
        phone, command = new_phone(), uuid4()
        hashed = phone_hash(phone)
        name = "幂等开通-" + uuid4().hex[:8]
        first = open_company(c, platform, phone, name=name, command=command, hashed=hashed)
        again = open_company(c, platform, phone, name=name, command=command, hashed=hashed)
        assert again == first
        assert c.execute("SELECT count(*) FROM iot.organizations WHERE name=%s", (name,)).fetchone()[0] == 1
        with pytest.raises(psycopg.errors.RaiseException, match="IDEMPOTENCY_KEY_REUSED"), c.transaction():
            open_company(c, platform, phone, name=name + "-改", command=command, hashed=hashed)


def test_open_company_reuses_person_of_other_company():
    with tx() as c:
        platform = platform_admin(c)
        phone = new_phone()
        existing, _ = farm_person(c, phone)
        result = open_company(c, platform, phone)
        assert result["super_admin"]["reused"] is True
        assert result["super_admin"]["user_id"] == str(existing)
        assert result["super_admin"]["display_name"] == "已有成员"
        assert (
            c.execute("SELECT count(*) FROM farm.business_users WHERE phone=%s", (phone,)).fetchone()[0] == 1
        )
        assert c.execute(
            "SELECT role_code,status FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ORG, existing),
        ).fetchone() == ("FARMER", "ACTIVE")
        assert is_owner(c, existing, result["organization_id"]) is True


def test_open_company_reuses_wechat_owner_of_other_company():
    with tx() as c:
        platform = platform_admin(c)
        phone = new_phone()
        person, membership = farm_person(c, phone, role="COMPANY_ADMIN")
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-test',%s)",
            (person, "openid-" + uuid4().hex),
        )
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (ORG, person, membership, person),
        )
        assert shadow_of(c, person) is None and is_owner(c, person, ORG) is True
        result = open_company(c, platform, phone)
        assert result["super_admin"]["reused"] is True
        assert shadow_of(c, person) is not None
        assert is_owner(c, person, ORG) is True
        assert is_owner(c, person, result["organization_id"]) is True
        listed = call_as(c, platform, "function.permissions.manage", ORG, LIST, (ORG,))
        mine = [item for item in listed["items"] if item["user_id"] == str(person)]
        assert mine and mine[0]["wechat_bound"] is True


def test_open_company_rejects_disabled_phone():
    with tx() as c:
        platform = platform_admin(c)
        phone = new_phone()
        farm_person(c, phone, status="DISABLED")
        name = "停用号码-" + uuid4().hex[:8]
        with pytest.raises(psycopg.errors.RaiseException, match="PHONE_BELONGS_TO_DISABLED"), c.transaction():
            open_company(c, platform, phone, name=name)
        assert c.execute("SELECT count(*) FROM iot.organizations WHERE name=%s", (name,)).fetchone()[0] == 0


def test_add_super_admin_by_owner_and_platform():
    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org = company["organization_id"]
        owner_shadow = shadow_of(c, company["super_admin"]["user_id"])
        by_platform = add_admin(c, platform, org, new_phone(), display="平台加的")
        assert by_platform["reused"] is False and is_owner(c, by_platform["user_id"], org) is True
        by_owner = add_admin(c, owner_shadow, org, new_phone(), display="超管加的")
        assert is_owner(c, by_owner["user_id"], org) is True
        listed = call_as(c, owner_shadow, "function.permissions.manage", org, LIST, (org,))
        assert {item["display_name"] for item in listed["items"]} == {"张开通", "平台加的", "超管加的"}

        other = open_company(c, platform, new_phone())
        other_shadow = shadow_of(c, other["super_admin"]["user_id"])
        # 别家公司的超级管理员：拿自己公司的 capability 来调本公司 → 函数内拒绝
        with pytest.raises(psycopg.errors.RaiseException, match="ROLE_FORBIDDEN"), c.transaction():
            add_admin(c, other_shadow, org, new_phone(), capability_org=other["organization_id"])
        with pytest.raises(psycopg.errors.RaiseException, match="ROLE_FORBIDDEN"), c.transaction():
            call_as(c, other_shadow, "function.permissions.manage", other["organization_id"], LIST, (org,))
        # 直接为本公司申请 capability 也在鉴权处被拒
        with pytest.raises(psycopg.errors.RaiseException, match="ROLE_FORBIDDEN"), c.transaction():
            add_admin(c, other_shadow, org, new_phone())


def test_last_super_admin_cannot_be_suspended():
    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, person = company["organization_id"], company["super_admin"]["user_id"]
        with pytest.raises(psycopg.errors.RaiseException, match="LAST_SUPER_ADMIN"), c.transaction():
            set_membership(c, org, person, status="SUSPENDED")
        with pytest.raises(psycopg.errors.RaiseException, match="LAST_SUPER_ADMIN"), c.transaction():
            set_membership(c, org, person, role_code="MANAGER")
        assert is_owner(c, person, org) is True


def test_demote_super_admin_when_two():
    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, first = company["organization_id"], company["super_admin"]["user_id"]
        second = add_admin(c, platform, org, new_phone())["user_id"]
        set_membership(c, org, second, role_code="MANAGER")
        assert is_owner(c, second, org) is False and is_owner(c, first, org) is True
        assert c.execute(
            "SELECT role_code,scope_mode,status FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (org, second),
        ).fetchone() == ("MANAGER", "ALL_COMPANY", "ACTIVE")
        shadow = shadow_of(c, second)
        assert c.execute(
            "SELECT state FROM iam.company_permission_owners WHERE organization_id=%s AND user_id=%s",
            (org, shadow),
        ).fetchone() == ("REVOKED",)
        assert (
            c.execute(
                "SELECT count(*) FROM iam.company_permission_owner_events "
                "WHERE organization_id=%s AND user_id=%s AND after_value->>'state'='REVOKED'",
                (org, shadow),
            ).fetchone()[0]
            == 1
        )
        # 降级后只剩一位，剩下这位不能再被停用
        with pytest.raises(psycopg.errors.RaiseException, match="LAST_SUPER_ADMIN"), c.transaction():
            set_membership(c, org, first, status="SUSPENDED")


def test_super_admin_cannot_change_self():
    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, me = company["organization_id"], company["super_admin"]["user_id"]
        add_admin(c, platform, org, new_phone())
        c.execute("SELECT set_config('farm.actor_id',%s,true)", (me,))
        with pytest.raises(psycopg.errors.RaiseException, match="CANNOT_CHANGE_SELF"), c.transaction():
            set_membership(c, org, me, role_code="MANAGER")
        with pytest.raises(psycopg.errors.RaiseException, match="CANNOT_CHANGE_SELF"), c.transaction():
            set_membership(c, org, me, status="SUSPENDED")
        assert is_owner(c, me, org) is True


def test_runtime_role_update_goes_through_guard():
    """小程序运行角色（行级策略生效）改成员状态，同样经过守卫。"""
    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, first = company["organization_id"], company["super_admin"]["user_id"]
        second = add_admin(c, platform, org, new_phone())["user_id"]
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (first, org),
        )
        c.execute("SET ROLE huahai_farm_runtime")
        set_membership(c, org, second, status="SUSPENDED")
        with pytest.raises(psycopg.errors.RaiseException, match="CANNOT_CHANGE_SELF"), c.transaction():
            set_membership(c, org, first, role_code="MANAGER")
        c.execute("RESET ROLE")
        assert is_owner(c, second, org) is False and is_owner(c, first, org) is True


def test_user_id_only_update_passes_guard():
    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, person = company["organization_id"], company["super_admin"]["user_id"]
        target = uuid4()
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,phone) VALUES(%s,'合并目标',%s)",
            (target, new_phone()),
        )
        c.execute("SELECT set_config('farm.actor_id',%s,true)", (person,))
        set_membership(c, org, person, user_id=target)  # 只改 user_id：唯一一位、本人操作也不拦
        assert c.execute(
            "SELECT user_id,role_code,status FROM farm.company_memberships WHERE organization_id=%s", (org,)
        ).fetchone() == (target, "COMPANY_ADMIN", "ACTIVE")


# ── 经过真实的停用成员路径（huahai_iot_farm.member_lifecycle.patch，小程序运行角色 + 行级策略） ─────────


class _DictConnection:
    """把测试事务的连接包装成农事 Tx 需要的 dict 行。"""

    def __init__(self, c):
        self.c = c

    def execute(self, sql, params=()):
        from psycopg.rows import dict_row

        return self.c.cursor(row_factory=dict_row).execute(sql, params)


def membership_of(c, org, person):
    return c.execute(
        "SELECT membership_id,version FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
        (org, person),
    ).fetchone()


def admin_session(c, admin_user):
    """后台代办时的当前会话（与 reset_linked_member_access 的要求一致：在用、版本一致、已过安全验证）。"""
    session = uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (session, uuid4(), hashlib.sha256(str(uuid4()).encode()).hexdigest(), "f" * 64, admin_user),
    )
    return session


def linked_person(c, admin_user):
    person = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,'平台代办',%s)",
        (person, admin_user),
    )
    return person


def farm_patch(c, actor, org, target, *, status=None, role=None, admin_user=None, admin_session_id=None):
    """以小程序运行角色走 member_lifecycle.patch（停用 / 改职责的真实代码路径），失败时整段回滚。"""
    from huahai_iot_farm import member_lifecycle
    from huahai_iot_farm import models as farm_models
    from huahai_iot_farm.repository import Tx

    membership, version = membership_of(c, org, target)
    with c.transaction():
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
            "set_config('farm.admin_id',%s,true)",
            (str(actor), str(org), str(admin_user) if admin_user else ""),
        )
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        farm_tx = Tx(_DictConnection(c), actor, org)
        farm_tx.member_admin_session_id = admin_session_id
        body = farm_models.MemberPatch(
            client_command_id=uuid4(), expected_version=version, status=status, role_code=role
        )
        # 失败时由保存点回滚撤销 SET LOCAL；成功时切回测试身份并清掉本次的农事上下文
        result = member_lifecycle.patch(farm_tx, membership, body)
        c.execute("RESET ROLE")
        c.execute(
            "SELECT set_config('farm.actor_id','',true),set_config('farm.organization_id','',true),"
            "set_config('farm.admin_id','',true)"
        )
        return result


def iam_owner_state(c, org, person):
    return c.execute(
        "SELECT o.state FROM iam.company_permission_owners o JOIN farm.business_users b "
        "ON b.linked_admin_user_id=o.user_id WHERE o.organization_id=%s AND b.user_id=%s",
        (org, person),
    ).fetchone()[0]


def test_patch_super_admin_cannot_stop_self():
    """真实停用路径：超管 A 在还有另一位超管时停用自己 → CANNOT_CHANGE_SELF，什么都不改。"""
    from huahai_iot_farm.repository import FarmError

    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, me = company["organization_id"], company["super_admin"]["user_id"]
        add_admin(c, platform, org, new_phone())
        before = membership_of(c, org, me)
        with pytest.raises(FarmError) as error:
            farm_patch(c, me, org, me, status="SUSPENDED")
        assert (error.value.code, error.value.status) == ("CANNOT_CHANGE_SELF", 403)
        assert "自己" in error.value.message
        assert membership_of(c, org, me) == before
        assert iam_owner_state(c, org, me) == "ACTIVE" and is_owner(c, me, org) is True


def test_patch_platform_cannot_stop_last_super_admin():
    """平台超管后台代办停用一家公司唯一的超管 → LAST_SUPER_ADMIN（平台操作也不跳过）。"""
    from huahai_iot_farm.repository import FarmError

    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, only = company["organization_id"], company["super_admin"]["user_id"]
        acting = linked_person(c, platform)
        session = admin_session(c, platform)
        before = membership_of(c, org, only)
        for status in ("SUSPENDED", "LEFT"):
            with pytest.raises(FarmError) as error:
                farm_patch(c, acting, org, only, status=status, admin_user=platform, admin_session_id=session)
            assert (error.value.code, error.value.status) == ("LAST_SUPER_ADMIN", 409)
        assert membership_of(c, org, only) == before
        assert iam_owner_state(c, org, only) == "ACTIVE" and is_owner(c, only, org) is True


def test_patch_super_admin_stops_other_of_two():
    """两位超管：A 停用 B 允许；B 的负责人身份撤销，A 不受影响；之后 A 成为唯一一位。"""
    from huahai_iot_farm.repository import FarmError

    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, first = company["organization_id"], company["super_admin"]["user_id"]
        second = add_admin(c, platform, org, new_phone())["user_id"]
        stopped = farm_patch(c, first, org, second, status="SUSPENDED")
        # 停用不改职责（第三期裁定）；没有在任任命的 COMPANY_ADMIN 按场长算
        assert stopped["status"] == "SUSPENDED" and stopped["role_code"] == "MANAGER"
        assert iam_owner_state(c, org, second) == "REVOKED" and is_owner(c, second, org) is False
        assert is_owner(c, first, org) is True
        acting = linked_person(c, platform)
        session = admin_session(c, platform)
        with pytest.raises(FarmError) as error:
            farm_patch(c, acting, org, first, status="LEFT", admin_user=platform, admin_session_id=session)
        assert error.value.code == "LAST_SUPER_ADMIN"


def test_patch_role_edit_of_legacy_owner_keeps_ownership():
    """旧负责人成员职责是 MANAGER：改成别的非管理员职责不撤销负责人身份；停用仍经过守卫。"""
    from huahai_iot_farm.repository import FarmError

    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, first = company["organization_id"], company["super_admin"]["user_id"]
        legacy = add_admin(c, platform, org, new_phone())["user_id"]
        c.execute("ALTER TABLE farm.company_memberships DISABLE TRIGGER guard_super_admin_membership")
        # 旧数据：负责人行在任、成员职责不是 COMPANY_ADMIN
        set_membership(c, org, legacy, role_code="MANAGER")
        c.execute("ALTER TABLE farm.company_memberships ENABLE TRIGGER guard_super_admin_membership")
        edited = farm_patch(c, first, org, legacy, role="FARMER")
        assert edited["role_code"] == "FARMER" and edited["status"] == "ACTIVE"
        assert iam_owner_state(c, org, legacy) == "ACTIVE"
        # 停用一律经过守卫：另一位还在 → 允许并撤销；剩下的唯一一位停不掉
        farm_patch(c, first, org, legacy, status="SUSPENDED")
        assert iam_owner_state(c, org, legacy) == "REVOKED"
        acting = linked_person(c, platform)
        session = admin_session(c, platform)
        with pytest.raises(FarmError) as error:
            farm_patch(c, acting, org, first, status="SUSPENDED", admin_user=platform,
                       admin_session_id=session)
        assert error.value.code == "LAST_SUPER_ADMIN"


def test_patch_demote_company_admin_role_still_guarded():
    """原职责是 COMPANY_ADMIN 的改职责仍经过守卫：本人改自己 → CANNOT_CHANGE_SELF；另一位改 → 撤销。"""
    from huahai_iot_farm.repository import FarmError

    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org, first = company["organization_id"], company["super_admin"]["user_id"]
        second = add_admin(c, platform, org, new_phone())["user_id"]
        with pytest.raises(FarmError) as error:
            farm_patch(c, first, org, first, role="MANAGER")
        assert error.value.code == "CANNOT_CHANGE_SELF"
        farm_patch(c, first, org, second, role="MANAGER")
        assert iam_owner_state(c, org, second) == "REVOKED" and is_owner(c, first, org) is True


def test_provision_rejects_disabled_or_locked_admin_account():
    """要复用的后台账号已停用 / 锁定：不复用，报 ADMIN_ACCOUNT_UNAVAILABLE（已关联与按手机号找到两种）。"""
    def unavailable():
        return pytest.raises(psycopg.errors.RaiseException, match="ADMIN_ACCOUNT_UNAVAILABLE")

    with tx() as c:
        platform = platform_admin(c)
        company = open_company(c, platform, new_phone())
        org = company["organization_id"]
        for status in ("DISABLED", "LOCKED"):
            # 已关联：人已有影子账号，但账号不可用
            phone = new_phone()
            person = add_admin(c, platform, org, phone)["user_id"]
            c.execute("UPDATE iam.admin_users SET status=%s WHERE user_id=%s", (status, shadow_of(c, person)))
            with unavailable(), c.transaction():
                add_admin(c, platform, open_company(c, platform, new_phone())["organization_id"], phone)
            # 按手机号摘要找到的短信账号不可用
            hashed = hashlib.sha256(uuid4().bytes).hexdigest()
            account = c.execute(
                "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                "VALUES(%s,'停用账号',%s,%s) RETURNING user_id",
                ("sms_" + hashed, PASSWORD_HASH, status),
            ).fetchone()[0]
            c.execute(
                "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
                (hashed, account),
            )
            params = (org, "新超管", new_phone(), hashed, PASSWORD_HASH, uuid4())
            with unavailable(), c.transaction():
                call_as(c, platform, "function.permissions.manage", org, ADD, params)


def test_find_user_by_phone_hash_follows_phone_change():
    """手机号 + 密码登录按 iam.phone_identities 找短信账号：
    换号后新号对应、旧号不再对应；非短信账号不返回。"""
    with tx() as c:
        platform = platform_admin(c)
        old_hash = phone_hash(new_phone())
        company = open_company(c, platform, new_phone(), hashed=old_hash)
        shadow = shadow_of(c, company["super_admin"]["user_id"])
        lookup = "SELECT admin_rpc.find_user_by_phone_hash(%s)"
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        assert c.execute(lookup, (old_hash,)).fetchone()[0]["user_id"] == str(shadow)
        c.execute("RESET SESSION AUTHORIZATION")
        new_hash = hashlib.sha256(uuid4().bytes).hexdigest()
        c.execute("UPDATE iam.phone_identities SET phone_hash=%s WHERE user_id=%s", (new_hash, shadow))
        legacy = hashlib.sha256(uuid4().bytes).hexdigest()
        c.execute(
            "INSERT INTO iam.phone_identities(phone_hash,user_id,password_disabled) VALUES(%s,%s,false)",
            (legacy, platform),
        )
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        assert c.execute(lookup, (new_hash,)).fetchone()[0]["user_id"] == str(shadow)
        assert c.execute(lookup, (old_hash,)).fetchone()[0] is None
        assert c.execute(lookup, (legacy,)).fetchone()[0] is None  # 登录名不是短信账号
        assert c.execute(lookup, ("not-a-hash",)).fetchone()[0] is None
        c.execute("RESET SESSION AUTHORIZATION")
        with pytest.raises(psycopg.errors.RaiseException, match="AUTH_DATABASE_CALLER_FORBIDDEN"), \
                c.transaction():
            c.execute(lookup, (new_hash,))


class _Savepoint:
    """应用每次“新连接”= 测试事务里的一个保存点，并以 huahai_admin_login 身份执行（最后整体回滚）。
    capability 主键是（进程, 事务, 动作），每次进入先清掉上一次请求留下的（仅测试用：临时停触发器）。"""

    def __init__(self, c):
        self.c = c

    def __enter__(self):
        self.tx = self.c.transaction()
        self.tx.__enter__()
        self.c.execute("SET LOCAL session_replication_role=replica")
        self.c.execute(
            "DELETE FROM iam.request_capabilities "
            "WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current()"
        )
        self.c.execute("SET LOCAL session_replication_role=origin")
        self.c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            self.c.execute("RESET SESSION AUTHORIZATION")
        return self.tx.__exit__(*exc)

    def execute(self, statement, params=()):
        if statement.startswith("SET TRANSACTION ISOLATION"):
            return None  # 外层测试事务已开始，隔离级别不能再改
        return self.c.execute(statement, params)

    def transaction(self):
        return nullcontext()

    def cursor(self):
        savepoint = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, statement, params=()):
                self.result = savepoint.execute(statement, params)

            def fetchone(self):
                return self.result.fetchone()

        return Cursor()


def test_open_company_then_sms_and_password_login():
    """端到端（真库）：平台超管经 HTTP 开通 → 新超管短信登录 READY 且是本公司负责人、能看名单
    → 不输旧密码设置登录密码 → 用手机号 + 新密码登录成功；直接输 sms_ 登录名仍被拒。"""
    from fastapi.testclient import TestClient

    from huahai_iot_admin.api import AdminSettings, create_admin_app
    from huahai_iot_admin.function_permissions import FunctionPermissionService
    from huahai_iot_admin.phone_auth import PhoneAuthService, PostgresPhoneStore
    from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository
    from huahai_iot_admin.security import hash_admin_password

    origin, prefix = "https://company-opening-e2e.test", "/api/iot/admin/v1"
    secret = secrets.token_bytes(32)

    class Sender:
        def send(self, **kwargs):
            self.code = kwargs["code"]

    with tx() as c:
        assert c.execute("SELECT iam.mfa_required()").fetchone()[0] is False
        platform = platform_admin(c)
        platform_password = "local-e2e-platform-" + uuid4().hex
        c.execute("UPDATE iam.admin_users SET password_hash=%s WHERE user_id=%s",
                  (hash_admin_password(platform_password), platform))
        login_name = c.execute(
            "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (platform,)
        ).fetchone()[0]

        def connect():
            return _Savepoint(c)

        def clock():
            return datetime.now(UTC)

        repo = PostgresAdminRepository(connect_factory=connect)
        sender = Sender()
        otp = PhoneAuthService(PostgresPhoneStore(connect), sender, secret)
        phone_service = PhoneIamService(repo, PostgresPhoneIdentityStore(connect, None, repo), otp, clock,
                                        require_mfa=False)
        settings = AdminSettings(allowed_origins=frozenset({origin}), require_login_mfa=False)
        # 与线上一致：带功能权限服务（新路由先过路由层功能权限，再由数据库函数判定）
        functions = FunctionPermissionService(repo, clock=clock, require_mfa=False)
        app = create_admin_app(repository=repo, phone_service=phone_service, now=clock, settings=settings,
                               function_permission_service=functions)

        def client():
            return TestClient(app, base_url=origin, headers={"Origin": origin})

        phone = new_phone()
        local = phone[3:]
        with client() as admin:
            logged = admin.post(prefix + "/auth/login",
                                json={"login_name": login_name, "password": platform_password})
            assert logged.status_code == 200, logged.text
            csrf = logged.json()["data"]["csrf_token"]
            body = {"name": "端到端开通-" + uuid4().hex[:8], "super_admin_name": "端到端超管",
                    "super_admin_phone": local}
            headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "e2e-" + uuid4().hex}
            opened = admin.post(prefix + "/organizations/open", json=body, headers=headers)
            assert opened.status_code == 200, opened.text
            result = opened.json()["data"]
            # 结果不明时同一个 Idempotency-Key 重试：重放第一次结果，不会开通第二家
            again = admin.post(prefix + "/organizations/open",
                               json=dict(body, super_admin_phone="+86 " + local), headers=headers)
            assert again.status_code == 200, again.text
            assert again.json()["data"] == result
        org, person = result["organization_id"], result["super_admin"]["user_id"]
        assert result["status"] == "ACTIVE" and result["super_admin"]["phone_masked"] == masked(phone)
        assert c.execute(
            "SELECT count(*) FROM iot.organizations WHERE name=%s", (body["name"],)
        ).fetchone()[0] == 1
        shadow = shadow_of(c, person)
        assert c.execute(
            "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (shadow,)
        ).fetchone()[0] == "sms_" + otp.phone_hash(phone)

        with client() as owner:
            challenge = owner.post(prefix + "/auth/sms/challenges", json={"phone": local})
            assert challenge.status_code == 200, challenge.text
            verified = owner.post(prefix + "/auth/sms/verify", json={
                "challenge_id": challenge.json()["data"]["challenge_id"], "code": sender.code})
            assert verified.status_code == 200, verified.text
            data = verified.json()["data"]
            assert data["status"] == "AUTHENTICATED" and data["user"]["user_id"] == str(shadow)
            assert c.execute("SELECT iam.company_permission_owner_active(%s,%s)", (shadow, org)).fetchone()[0]
            listed = owner.get(prefix + f"/organizations/{org}/super-admins")
            assert listed.status_code == 200, listed.text
            assert [item["user_id"] for item in listed.json()["data"]["items"]] == [person]
            me = owner.get(prefix + "/me").json()["data"]
            assert me["password_settable"] is True
            new_password = "e2e-" + uuid4().hex
            set_password = owner.post(prefix + "/auth/password/set", json={"new_password": new_password},
                                      headers={"X-CSRF-Token": data["csrf_token"],
                                               "Idempotency-Key": "e2e-" + uuid4().hex})
            assert set_password.status_code == 200, set_password.text
            assert set_password.json()["data"]["status"] == "PASSWORD_SET"
            # 设置后本次登录继续有效
            assert owner.get(prefix + "/me").status_code == 200

        with client() as again_client:
            raw_name = "sms_" + otp.phone_hash(phone)
            raw = again_client.post(prefix + "/auth/login",
                                    json={"login_name": raw_name, "password": new_password})
            assert raw.status_code == 401
            by_phone = again_client.post(prefix + "/auth/login",
                                         json={"login_name": "+86 " + local, "password": new_password})
            assert by_phone.status_code == 200, by_phone.text
            assert by_phone.json()["data"]["user"]["user_id"] == str(shadow)

        # 换过手机号（iam.phone_identities 改为新号摘要）后：新号 + 密码能登录，旧号不能
        changed = new_phone()
        c.execute("UPDATE iam.phone_identities SET phone_hash=%s WHERE user_id=%s",
                  (otp.phone_hash(changed), shadow))
        with client() as after_change:
            by_new = after_change.post(prefix + "/auth/login",
                                       json={"login_name": changed[3:], "password": new_password})
            assert by_new.status_code == 200, by_new.text
            assert by_new.json()["data"]["user"]["user_id"] == str(shadow)
        with client() as old_phone:
            by_old = old_phone.post(prefix + "/auth/login",
                                    json={"login_name": local, "password": new_password})
            assert by_old.status_code == 401, by_old.text
        assert c.execute(
            "SELECT count(*) FROM iam.security_audit_events "
            "WHERE action='auth.password.set' AND actor_hint=%s",
            (str(shadow),),
        ).fetchone()[0] == 1


def test_set_own_password_without_old_only_for_sms_account():
    with tx() as c:
        platform = platform_admin(c)
        forbidden = pytest.raises(psycopg.errors.RaiseException, match="AUTH_PASSWORD_SET_FORBIDDEN")
        with forbidden, c.transaction():
            call_as(c, platform, "function.permissions.self", None,
                    "SELECT admin_rpc.set_own_password_without_old(%s)", ("$argon2id$v=19$new",))
        company = open_company(c, platform, new_phone())
        shadow = shadow_of(c, company["super_admin"]["user_id"])
        with pytest.raises(psycopg.errors.RaiseException, match="REQUEST_INVALID"), c.transaction():
            call_as(c, shadow, "function.permissions.self", None,
                    "SELECT admin_rpc.set_own_password_without_old(%s)", ("plain-text",))
        # 没有本事务 capability 不能调用
        with pytest.raises(psycopg.errors.RaiseException, match="ADMIN_TRANSACTION_CAPABILITY_REQUIRED"), \
                c.transaction():
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
                      "AND transaction_id=txid_current()")
            c.execute("SET LOCAL session_replication_role=origin")
            c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
            c.execute("SELECT admin_rpc.set_own_password_without_old(%s)", ("$argon2id$v=19$new",))
        # 登录名只是以 sms_ 开头（如 sms_ops）不算短信账号
        ops = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'运维',%s,'ACTIVE') RETURNING user_id",
            ("sms_ops_" + uuid4().hex[:6], PASSWORD_HASH),
        ).fetchone()[0]
        with forbidden, c.transaction():
            call_as(c, ops, "function.permissions.self", None,
                    "SELECT admin_rpc.set_own_password_without_old(%s)", ("$argon2id$v=19$new",))
        other_session = admin_session(c, shadow)  # 另一台电脑上的登录
        result = call_as(c, shadow, "function.permissions.self", None,
                         "SELECT admin_rpc.set_own_password_without_old(%s)", ("$argon2id$v=19$new",))
        assert result["user_id"] == str(shadow) and result["revoked_sessions"] == 1
        assert c.execute(
            "SELECT password_hash FROM iam.admin_users WHERE user_id=%s", (shadow,)
        ).fetchone()[0] == "$argon2id$v=19$new"
        # 本次登录保留（会话版本跟上账号新版本）；其他电脑上的登录退出
        live = c.execute(
            "SELECT s.session_id,s.user_version=u.version FROM iam.admin_sessions s JOIN iam.admin_users u "
            "USING(user_id) WHERE s.user_id=%s AND s.revoked_at IS NULL",
            (shadow,),
        ).fetchall()
        assert len(live) == 1 and live[0][0] != other_session and live[0][1] is True
        assert c.execute(
            "SELECT revoked_at IS NOT NULL FROM iam.admin_sessions WHERE session_id=%s", (other_session,)
        ).fetchone() == (True,)


PUBLIC_RPCS = [
    "admin_rpc.open_company(text,text,text,text,text,uuid)",
    "admin_rpc.add_company_super_admin(uuid,text,text,text,text,uuid)",
    "admin_rpc.list_company_super_admins(uuid)",
    "admin_rpc.set_own_password_without_old(text)",
    "admin_rpc.find_user_by_phone_hash(text)",
]
INTERNAL = [
    "admin_rpc.provision_company_super_admin(uuid,text,text,text,text,uuid)",
    "admin_rpc.guard_super_admin_membership_change(uuid,uuid,text,text,uuid)",
    "farm.guard_super_admin_membership()",
    "admin_rpc.assert_super_admin_change_allowed(uuid,uuid,text,text)",
]
FARM_ENTRY = "farm.assert_super_admin_change_allowed(uuid,uuid,text,text)"
RESET = "farm.reset_linked_member_access(uuid,bigint,uuid,uuid)"
# 011 之前的原函数体（md5）与 search_path；回退必须逐字恢复
RESET_ORIGINAL = ("5dec68605e62299dbe6610e768ed9c32", ["search_path=pg_catalog, pg_temp"])


def reset_function(c):
    return c.execute(
        "SELECT md5(prosrc),proconfig,pg_get_userbyid(proowner),proacl::text[] FROM pg_proc "
        "WHERE oid=%s::regprocedure",
        (RESET,),
    ).fetchone()


def contract(c):
    rows = c.execute(
        "SELECT n.sig,pg_get_userbyid(p.proowner),p.prosecdef,p.proconfig,"
        "has_function_privilege('public',p.oid,'EXECUTE'),"
        "has_function_privilege('huahai_admin_login',p.oid,'EXECUTE'),"
        "has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE') "
        "FROM unnest(%s::text[]) n(sig) LEFT JOIN pg_proc p ON p.oid=to_regprocedure(n.sig) ORDER BY 1",
        (PUBLIC_RPCS + INTERNAL + [FARM_ENTRY],),
    ).fetchall()
    trigger = c.execute(
        "SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t "
        "WHERE t.tgrelid='farm.company_memberships'::regclass "
        "AND t.tgname='guard_super_admin_membership'"
    ).fetchall()
    return rows, trigger


def test_contract_rollback_and_reapply():
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        c.execute(strip(DOWN_042.read_text()))
        c.execute(strip(DOWN_040.read_text()))
        rows, trigger = contract(c)
        by_sig = {row[0]: row[1:] for row in rows}
        for sig in PUBLIC_RPCS:
            assert by_sig[sig] == (
                "huahai_admin_rpc_owner",
                True,
                ["search_path=pg_catalog"],
                False,
                True,
                False,
            )
        for sig in INTERNAL[:2] + INTERNAL[3:]:
            assert by_sig[sig] == (
                "huahai_admin_rpc_owner",
                True,
                ["search_path=pg_catalog"],
                False,
                False,
                False,
            )
        assert by_sig[INTERNAL[2]] == ("huahai_owner", True, ["search_path=pg_catalog"], False, False, False)
        assert by_sig[FARM_ENTRY] == ("huahai_owner", True, ["search_path=pg_catalog"], False, False, True)
        for sig in (INTERNAL[1], INTERNAL[3]):
            assert (
                c.execute(
                    "SELECT has_function_privilege('huahai_owner',%s::regprocedure,'EXECUTE')", (sig,)
                ).fetchone()[0]
                is True
            )
        # 改过的已有函数：属主 / 授权不变，search_path 只留 pg_catalog，口径已改
        changed_reset = reset_function(c)
        assert changed_reset[1] == ["search_path=pg_catalog"] and changed_reset[0] != RESET_ORIGINAL[0]
        assert changed_reset[2] == "huahai_admin_rpc_owner"
        # 只在 role_code / status 变化时触发（只改 user_id 的更新不经过守卫）
        definition = trigger[0][0].lower() if len(trigger) == 1 else ""
        assert "before update on farm.company_memberships" in definition
        assert "old.role_code is distinct from new.role_code" in definition
        assert "old.status is distinct from new.status" in definition
        assert (
            c.execute(
                "SELECT count(*) FROM pg_roles "
                "WHERE rolbypassrls AND rolname NOT IN ('postgres','huahai_owner')"
            ).fetchone()[0]
            == 0
        )
        before = (rows, trigger)

        c.execute(strip(DOWN.read_text()))
        gone_rows, gone_trigger = contract(c)
        assert all(row[1] is None for row in gone_rows) and gone_trigger == []
        restored = reset_function(c)
        assert (restored[0], restored[1]) == RESET_ORIGINAL
        assert restored[2:] == changed_reset[2:]
        assert c.execute(
            "SELECT has_table_privilege('huahai_admin_rpc_owner','iam.idempotency_requests','INSERT'),"
            "has_column_privilege('huahai_admin_rpc_owner','farm.business_users','linked_admin_user_id','UPDATE'),"
            "has_column_privilege('huahai_admin_rpc_owner','farm.business_users','display_name','UPDATE')"
        ).fetchone() == (False, False, True)

        c.execute(strip(UP.read_text()))
        c.execute(strip(UP.read_text()))  # 可重复执行
        assert contract(c) == before
        c.execute(strip(UP_040.read_text()))
        c.execute(strip(UP_042.read_text()))
        c.rollback()
