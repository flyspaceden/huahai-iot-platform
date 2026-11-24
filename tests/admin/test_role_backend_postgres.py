"""电脑后台权限按职责派生 + 所有在用成员可用手机号登录（SQL 015 + Python 两层）。只测主流程：
设备员第一次短信登录（不需要管理员操作）→ 能加盒子
（Python FunctionPermissionService 与 SQL authorize_request / 加盒子函数都放行）；只看 → 403；
设备员被个人收回“加盒子” → 403；成员停用 → 进不来；
平台超管与公司超级管理员抽 3 个接口，结果与改动前（同一事务里回退 015）一致。
只连本机任务专用测试库（.local/farm-dev/owner-dsn），每个用例在事务内造数、最后回滚。"""

import hashlib
import re
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import (
    PERMISSION_CATALOG,
    ROLE_DEFAULTS,
    FunctionPermissionService,
    PostgresFunctionPermissionStore,
)
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.phone_auth import MemoryPhoneStore, PhoneAuthService
from huahai_iot_admin.phone_iam import MemoryPhoneIdentityStore, PhoneIamService
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_farm.local_fixture import LOCAL_IDS, seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/015_role_backend.sql"
DOWN = ROOT / "sql/baseline/next/rollback/015_role_backend_down.sql"
UP_016 = ROOT / "sql/baseline/next/016_role_settings.sql"
DOWN_016 = ROOT / "sql/baseline/next/rollback/016_role_settings_down.sql"
ORG, STATION, UNIT = LOCAL_IDS["organization_id"], LOCAL_IDS["station_id"], LOCAL_IDS["unit_a_id"]
PASSWORD_HASH = "$argon2id$test-only"
ADD_BOX = "SELECT admin_rpc.gateway_onboarding_create_for_pond(%s,%s,'一号盒子','塘边',%s,%s,%s)"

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
            # 线上结构测试库只有表结构；本事务内补上系统角色、权限目录与角色映射（回滚即消失）。
            c.execute(
                "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
                "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
            )
            for item in PERMISSION_CATALOG:
                resource, _, action = item["code"].partition(":")
                c.execute(
                    "INSERT INTO iam.permissions(permission_code,resource,action,risk_level,"
                    "maker_checker_required) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (item["code"], resource, action or "access", item["risk_level"],
                     item["maker_checker_required"]),
                )
                c.execute(
                    "INSERT INTO iam.function_permission_catalog(permission_code,label,group_code,"
                    "platform_only) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (item["code"], item["label"], item["group"], item["platform_only"]),
                )
            for role in ("PLATFORM_SUPER_ADMIN", "VIEWER"):
                c.execute(
                    "INSERT INTO iam.role_permissions(role_id,permission_id) "
                    "SELECT r.role_id,p.permission_id FROM iam.roles r,iam.permissions p "
                    "WHERE r.role_code=%s AND p.permission_code=ANY(%s) "
                    "ON CONFLICT DO NOTHING",
                    (role, list(ROLE_DEFAULTS[role])),
                )
            c.execute(
                "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
                "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
                "AND p.permission_code='organization:update' ON CONFLICT DO NOTHING"
            )
            yield c
        finally:
            c.rollback()


def new_phone():
    return "+86139" + "".join(secrets.choice("0123456789") for _ in range(8))


def phone_hash(phone):
    return hashlib.sha256((phone + "test-only").encode()).hexdigest()


def member(c, role, *, phone=None):
    """小程序里已加入公司的成员（还没有电脑账号）。"""
    phone = phone or new_phone()
    person = uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,phone,status) "
        "VALUES(%s,'职责测试成员',%s,'ACTIVE')",
        (person, phone),
    )
    membership = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,%s,'ALL_COMPANY') RETURNING membership_id",
        (ORG, person, role),
    ).fetchone()[0]
    return phone, person, membership


def as_login(c, sql, params=()):
    c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
    try:
        return c.execute(sql, params).fetchone()[0]
    finally:
        c.execute("RESET SESSION AUTHORIZATION")


def session(c, admin_user):
    """与关掉验证器开关时短信 / 密码登录发的会话一致（mfa_assurance 记为 TOTP）。"""
    token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    sid = uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (sid, uuid4(), token, "f" * 64, admin_user),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token, sid, "f" * 64),
    )
    return token


def sms_login(c, phone):
    """短信登录在数据库里的路径：手机号还没有短信账号 → ensure_member_shadow_account；
    再走真实的 phone_identity begin / status（不需要任何管理员操作）。返回（账号, 会话令牌）。"""
    hashed = phone_hash(phone)
    admin_user = as_login(c, "SELECT admin_rpc.ensure_member_shadow_account(%s,%s,%s)",
                          (phone, hashed, PASSWORD_HASH))
    assert admin_user is not None
    proof, token = uuid4(), uuid4().hex * 2
    c.execute(
        "INSERT INTO iam.phone_proofs(proof_id,phone_hash,purpose,browser_hash) "
        "VALUES(%s,%s,'LOGIN','browser')",
        (proof, hashed),
    )
    credential = {"token_hash": token, "browser_hash": "browser"}
    begun = as_login(c, "SELECT admin_rpc.phone_identity('begin',%s)",
                     (Jsonb({**credential, "phone_hash": hashed, "proof_id": str(proof)}),))
    assert begun["user_id"] == str(admin_user), begun
    status = as_login(c, "SELECT admin_rpc.phone_identity('status',%s)", (Jsonb(credential),))
    assert "error" not in status and status["authorized"], status
    return admin_user, session(c, admin_user)


def sql_allows(c, token, action, org=ORG, station=None, then=None):
    """SQL 层：iam.authorize_request（+ 可选的业务函数）；放行返回 True，否则返回 HUAI_REASON。"""
    try:
        with c.transaction(force_rollback=True):
            c.execute("SELECT set_config('farm.request_unit_id',%s,true)", (str(UNIT),))
            c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
            c.execute("SELECT iam.authorize_request(%s,%s,%s,%s)", (token, action, org, station))
            if then:
                then(c)
            c.execute("RESET SESSION AUTHORIZATION")
        return True
    except psycopg.errors.RaiseException as error:
        c.execute("RESET SESSION AUTHORIZATION")
        return str(error).split("HUAI_REASON:", 1)[-1].split(":")[0].splitlines()[0].strip()


def add_box(c):
    c.execute(ADD_BOX, (STATION, UNIT, "SN-" + uuid4().hex[:10], uuid4().hex * 2, uuid4())).fetchone()


class TxRepository:
    """把 Python 后台功能权限计算接到本事务（每次读用本人会话拿 capability，读完回滚）。"""

    def __init__(self, c, token):
        self.c, self.token = c, token

    def _protected_rpc(self, action, statement, params=(), *, organization_id=None, **_):
        try:
            with self.c.transaction(force_rollback=True):
                self.c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
                self.c.execute("SELECT iam.authorize_request(%s,%s,%s,NULL)",
                               (self.token, action, organization_id))
                value = self.c.execute(statement, params).fetchone()[0]
                self.c.execute("RESET SESSION AUTHORIZATION")
                return value
        except psycopg.errors.RaiseException as error:
            self.c.execute("RESET SESSION AUTHORIZATION")
            reason = str(error).split("HUAI_REASON:", 1)[-1].split(":")[0].splitlines()[0].strip()
            raise MetadataRepositoryError(403, reason, reason) from error


def python_user(c, admin_user):
    roles = [row[0] for row in c.execute(
        "SELECT r.role_code FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=%s "
        "AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())", (admin_user,))]
    orgs = [str(row[0]) for row in c.execute(
        "SELECT organization_id FROM iam.user_organization_scopes WHERE user_id=%s "
        "AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())", (admin_user,))]
    login, version = c.execute("SELECT login_name,version FROM iam.admin_users WHERE user_id=%s",
                               (admin_user,)).fetchone()
    return AdminUser(str(admin_user), login, "测试", "", frozenset(SystemRole(r) for r in roles),
                     organization_scopes=frozenset(orgs), version=version)


def python_allows(c, token, admin_user, code, org=ORG):
    service = FunctionPermissionService(object(), PostgresFunctionPermissionStore(TxRepository(c, token)),
                                        lambda: datetime.now(UTC), require_mfa=False)
    try:
        service.require(python_user(c, admin_user), code, str(org) if org else None)
        return True
    except MetadataRepositoryError as error:
        return error.reason_code


def both_layers(c, token, admin_user, *, then=add_box):
    assert route_permission("/api/iot/admin/v1/gateway-onboardings", "POST", body={}).code == "gateway:create"
    return (python_allows(c, token, admin_user, "gateway:create"),
            sql_allows(c, token, "gateway.create", ORG, STATION, then=then))


def test_equipment_member_sms_login_adds_box_without_admin_action():
    with tx() as c:
        phone, _, _ = member(c, "EQUIPMENT")
        account, token = sms_login(c, phone)
        login = c.execute("SELECT login_name FROM iam.admin_users WHERE user_id=%s", (account,)).fetchone()[0]
        assert login == "sms_" + phone_hash(phone)
        assert both_layers(c, token, account) == (True, True)
        # 设备员默认没有网关运维：两层都拒绝
        assert python_allows(c, token, account, "gateway:credential:rotate") == "FUNCTION_FORBIDDEN"
        assert sql_allows(c, token, "gateway.credential.register_hash", ORG, STATION) == "FUNCTION_FORBIDDEN"


def test_observer_cannot_add_box_even_though_viewer_role_reads():
    with tx() as c:
        phone, _, _ = member(c, "OBSERVER")
        account, token = sms_login(c, phone)
        assert both_layers(c, token, account) == ("FUNCTION_FORBIDDEN", "FUNCTION_FORBIDDEN")
        # 查看设备照常；VIEWER 角色自带、但“只看”职责没有的读（系统安全事件 alert:read）两层都被职责结果压住
        assert python_allows(c, token, account, "gateway:read") is True
        assert sql_allows(c, token, "gateway.read", ORG) is True
        assert python_allows(c, token, account, "alert:read") == "FUNCTION_FORBIDDEN"
        assert sql_allows(c, token, "alert.read", ORG) == "FUNCTION_FORBIDDEN"


def test_screen_viewer_member_sms_login_only_reaches_screens_of_own_station():
    """第六期：只看大屏的人短信登录电脑 → 没有进后台的权限，后台接口两层都拒绝（个人调整也不算）；
    大屏只能看范围内的基地。"""
    with tx() as c:
        phone, person, membership = member(c, "SCREEN_VIEWER")
        other = uuid4()
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'范围外基地','AQUACULTURE')",
            (other, ORG, "P6-" + other.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (other,))
        c.execute("UPDATE farm.company_memberships SET scope_mode='SCOPED' WHERE membership_id=%s",
                  (membership,))
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,station_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (ORG, membership, STATION, person),
        )
        # 表里留着的个人调整（如改职责前的）读的时候不算
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'station:read',true,%s),"
            "(%s,%s,'surface.backend.access',true,%s)",
            (ORG, membership, person, ORG, membership, person),
        )
        account, token = sms_login(c, phone)
        service = FunctionPermissionService(object(), PostgresFunctionPermissionStore(TxRepository(c, token)),
                                            lambda: datetime.now(UTC), require_mfa=False)
        user = python_user(c, account)
        state = service.effective(user, str(ORG))
        assert "surface.backend.access" not in state["effective_permissions"]
        assert set(state["effective_permissions"]) == {"screen:read", "surface.screen.access"}
        assert state["pond_station_ids"] == [str(STATION)]
        service.require(user, "screen:read", str(ORG), surface="SCREEN")
        # 后台接口：GET /stations（station:read）、GET /gateway-onboardings（gateway:read）两层都拒绝
        assert route_permission("/api/iot/admin/v1/stations", "GET").code == "station:read"
        assert route_permission("/api/iot/admin/v1/gateway-onboardings", "GET").code == "gateway:read"
        for code, action in (("station:read", "station.read"), ("gateway:read", "gateway.read"),
                             ("surface.backend.access", "surface.backend.access")):
            assert python_allows(c, token, account, code) == "FUNCTION_FORBIDDEN", code
            assert sql_allows(c, token, action, ORG) == "FUNCTION_FORBIDDEN", action
        # 大屏：本基地可以，范围外的基地不行
        assert sql_allows(c, token, "screen.read", ORG, STATION) is True
        assert sql_allows(c, token, "screen.read", ORG, other) == "SCOPE_FORBIDDEN"


def test_equipment_member_with_add_box_personally_revoked_is_denied():
    with tx() as c:
        phone, person, membership = member(c, "EQUIPMENT")
        account, token = sms_login(c, phone)
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'gateway:create',false,%s)",
            (ORG, membership, person),
        )
        assert both_layers(c, token, account) == ("FUNCTION_FORBIDDEN", "FUNCTION_FORBIDDEN")


def test_stopped_member_is_rejected_and_company_scope_ends():
    with tx() as c:
        phone, person, _ = member(c, "EQUIPMENT")
        account, token = sms_login(c, phone)
        c.execute("UPDATE farm.company_memberships SET status='LEFT' WHERE organization_id=%s AND user_id=%s",
                  (ORG, person))
        assert c.execute(
            "SELECT count(*) FROM iam.user_organization_scopes WHERE user_id=%s AND organization_id=%s "
            "AND (valid_until IS NULL OR valid_until>now())", (account, ORG)).fetchone()[0] == 0
        python, sql = both_layers(c, token, account)
        # 018：停用当下电脑会话已作废（只有这一家公司），SQL 层先拒会话
        assert python == "SCOPE_FORBIDDEN" and sql == "AUTH_SESSION_INVALID"
        # 停用的人不再按需开通，也不会被再次补上公司范围
        assert as_login(c, "SELECT admin_rpc.ensure_member_shadow_account(%s,%s,%s)",
                        (phone, phone_hash(phone), PASSWORD_HASH)) is None


def test_non_member_phone_is_not_provisioned():
    with tx() as c:
        phone = new_phone()
        c.execute("INSERT INTO farm.business_users(display_name,phone) VALUES('不是成员',%s)", (phone,))
        assert as_login(c, "SELECT admin_rpc.ensure_member_shadow_account(%s,%s,%s)",
                        (phone, phone_hash(phone), PASSWORD_HASH)) is None
        assert c.execute("SELECT count(*) FROM iam.phone_identities WHERE phone_hash=%s",
                         (phone_hash(phone),)).fetchone()[0] == 0


def platform_admin(c):
    uid = uuid4()
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
        "VALUES(%s,%s,'职责测试平台超管',%s,'ACTIVE','ENROLLED')",
        (uid, "role-backend-" + str(uid), PASSWORD_HASH),
    )
    c.execute(
        "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,enrolled_at,"
        "confirmed_at) VALUES(%s,%s,'test',now()-interval '1 minute',now())",
        (uid, b"x" * 32),
    )
    c.execute(
        "INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
        "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'",
        (uid,),
    )
    return uid


def company_super_admin(c, platform):
    """011 开通的公司超级管理员（影子账号 + 在任任命）。"""
    phone = new_phone()
    token = session(c, platform)
    c.execute("SELECT set_config('farm.request_unit_id','',true)")
    c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
    c.execute("SELECT iam.authorize_request(%s,'organization.create',NULL,NULL)", (token,))
    opened = c.execute(
        "SELECT admin_rpc.open_company(%s,'张开通',%s,%s,%s,%s)",
        ("职责测试公司-" + uuid4().hex[:8], phone, phone_hash(phone), PASSWORD_HASH, uuid4()),
    ).fetchone()[0]
    c.execute("RESET SESSION AUTHORIZATION")
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid()")
    c.execute("SET LOCAL session_replication_role=origin")
    shadow = c.execute("SELECT linked_admin_user_id FROM farm.business_users WHERE user_id=%s",
                       (opened["super_admin"]["user_id"],)).fetchone()[0]
    return shadow, opened["organization_id"]


def test_platform_admin_and_company_super_admin_unchanged():
    with tx() as c:
        platform = platform_admin(c)
        owner, owner_org = company_super_admin(c, platform)
        platform_token, owner_token = session(c, platform), session(c, owner)

        def snapshot():
            return (
                [sql_allows(c, platform_token, action, ORG, STATION)
                 for action in ("gateway.create", "station.update", "telemetry.read")],
                [python_allows(c, platform_token, platform, code)
                 for code in ("gateway:create", "station:update", "audit:read")],
                [sql_allows(c, owner_token, action, owner_org)
                 for action in ("gateway.create", "station.update", "telemetry.read")],
                [python_allows(c, owner_token, owner, code, owner_org)
                 for code in ("gateway:create", "station:update", "audit:read")],
            )

        after = snapshot()
        c.execute(strip(DOWN.read_text()))
        before = snapshot()
        c.execute(strip(UP.read_text()))
        assert after == before
        assert after[0] == [True] * 3 and after[1] == [True] * 3
        assert after[2] == [True] * 3 and after[3] == [True, True, "FUNCTION_FORBIDDEN"]


def test_sms_verify_with_phone_provisions_member_account_over_http():
    """Python 接线：页面带上同一手机号 → 先按需开通再走原来的开通 / 登录；不带手机号的旧调用照旧拒绝。"""
    clock = lambda: datetime.now(UTC)  # noqa: E731

    class Sender:
        def send(self, **kwargs):
            self.code = kwargs["code"]

    sender = Sender()
    otp = PhoneAuthService(MemoryPhoneStore(), sender, b"test-only-key-not-production-00000")
    repo = InMemoryAdminRepository(users=[])
    store = MemoryPhoneIdentityStore(repo, clock)
    calls = []

    def ensure(phone, hashed, password_hash):
        calls.append(phone)
        user = AdminUser("member-1", "sms_" + hashed, "成员", password_hash, frozenset({SystemRole.VIEWER}),
                         organization_scopes=frozenset({"company"}))
        repo._users[user.user_id] = user
        store.identities[hashed] = user.user_id
        store.password_enabled_identities.add(user.user_id)
        return user.user_id

    store.ensure_member_shadow_account = ensure
    service = PhoneIamService(repo, store, otp, clock)
    app = create_admin_app(repository=repo, phone_service=service, now=clock,
                           settings=AdminSettings(allowed_origins=frozenset({"https://phone.test"}),
                                                  require_login_mfa=False))
    client = TestClient(app, base_url="https://phone.test", headers={"Origin": "https://phone.test"})

    def verify(number, **extra):
        challenge = client.post("/api/iot/admin/v1/auth/sms/challenges", json={"phone": number})
        assert challenge.status_code == 200, challenge.text
        return client.post("/api/iot/admin/v1/auth/sms/verify", json={
            "challenge_id": challenge.json()["data"]["challenge_id"], "code": sender.code, **extra})

    assert verify("13800138003").json()["error"]["reason_code"] == "PHONE_NOT_AUTHORIZED" and calls == []
    response = verify("13800138004", phone="+8613900000000")  # 与验证码不是同一个号：不开通
    assert response.status_code == 403 and calls == []
    response = verify("13800138001", phone="+8613800138001")
    assert response.status_code == 200, response.text
    # 账号已开通、手机号身份已建，进入原来的开通 / 登录流程
    # （真实库里此时即可进入，见上面 sms_login 的 status 断言）
    assert response.json()["data"]["status"] in {"AUTHENTICATED", "ONBOARDING_REQUIRED"}
    assert calls == ["+8613800138001"]
    # 手机号 + 密码登录只认已有账号：没有账号的成员照常 401 凭据无效，也不会因此开通账号
    response = client.post("/api/iot/admin/v1/auth/login",
                           json={"login_name": "138 0013 8002", "password": "some-password-123"})
    assert response.status_code == 401
    assert response.json()["error"]["reason_code"] == "AUTH_INVALID_CREDENTIALS"
    assert calls == ["+8613800138001"] and otp.phone_hash("13800138002") not in store.identities


def farm_adjust(c, boss, membership, adjust, version=1):
    """经农事侧个人调整（Task 4，存成 farm.member_permission_overrides 里的码）保存，再切回 owner 连接。"""
    from psycopg.rows import dict_row, tuple_row

    from huahai_iot_farm import member_adjustments
    from huahai_iot_farm.repository import Tx

    c.row_factory = dict_row
    try:
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true),"
            "set_config('farm.platform_super_admin','false',true)",
            (str(boss), str(ORG)),
        )
        farm_tx = Tx(c, boss, str(ORG))
        body = member_adjustments.AdjustmentsSet(expected_version=version, adjust=adjust)
        member_adjustments.require_manager(farm_tx)
        return member_adjustments.replace(farm_tx, membership, body)
    finally:
        c.execute("RESET ROLE")
        c.execute("SELECT set_config('farm.actor_id','',true),set_config('farm.organization_id','',true)")
        c.row_factory = tuple_row


def test_personal_adjustment_saved_on_farm_side_drives_backend_add_box():
    """接缝：农事侧“个人调整”保存的覆盖码被 015 的 iam.farm_member_permission 采用——
    设备员关掉“加盒子”→ 后台加盒子被拒；养殖员打开“加盒子”→ 后台加盒子放行（两层一致）。"""
    with tx() as c:
        _, boss, boss_membership = member(c, "COMPANY_ADMIN")
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-seam-test',%s)",
            (boss, str(boss)),
        )
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (ORG, boss, boss_membership, boss),
        )
        equipment_phone, _, equipment = member(c, "EQUIPMENT")
        farmer_phone, _, farmer = member(c, "FARMER")
        equipment_account, equipment_token = sms_login(c, equipment_phone)
        farmer_account, farmer_token = sms_login(c, farmer_phone)
        assert both_layers(c, equipment_token, equipment_account) == (True, True)
        denied = ("FUNCTION_FORBIDDEN", "FUNCTION_FORBIDDEN")
        assert both_layers(c, farmer_token, farmer_account) == denied

        off = farm_adjust(c, boss, equipment, {"add_box": False})
        assert next(i for i in off["items"] if i["key"] == "add_box")["on"] is False
        on = farm_adjust(c, boss, farmer, {"add_box": True})
        assert next(i for i in on["items"] if i["key"] == "add_box")["on"] is True

        permission = "SELECT iam.farm_member_permission(%s,%s,'gateway:create')"
        assert c.execute(permission, (equipment_account, ORG)).fetchone()[0] is False
        assert c.execute(permission, (farmer_account, ORG)).fetchone()[0] is True
        assert both_layers(c, equipment_token, equipment_account) == denied
        assert both_layers(c, farmer_token, farmer_account) == (True, True)


def _role_events_as_platform(c, platform):
    """平台超管真实会话 → authorize_request 拿本事务 capability → 以 huahai_admin_login 调修改记录。"""
    token = session(c, platform)
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid()")
    c.execute("SET LOCAL session_replication_role=origin")
    c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
    try:
        c.execute("SELECT iam.authorize_request(%s,'surface.backend.access',NULL,NULL)", (token,))
        return c.execute("SELECT admin_rpc.list_role_default_events('FARMER',20)").fetchone()[0]
    finally:
        c.execute("RESET SESSION AUTHORIZATION")


def test_rolling_back_only_015_or_only_016_keeps_the_other_working():
    """015 与 016 都给定义者属主授了 farm.permission_items 的读权限：只回退其中一个，另一个照常可用；
    015 回退也不能连带收走 179 已有的个人调整列级读权限。两个都回退后不留 015 / 016 的授权。"""
    rpc_owner_reads = (
        "SELECT has_table_privilege('huahai_admin_rpc_owner','farm.permission_items','SELECT'),"
        "has_column_privilege('huahai_admin_rpc_owner','farm.member_permission_overrides',"
        "'permission_code','SELECT')"
    )
    with tx() as c:
        phone, _, _ = member(c, "EQUIPMENT")
        account, _ = sms_login(c, phone)
        platform = platform_admin(c)
        c.execute(
            "INSERT INTO farm.role_default_events(role_code,version,added,removed,actor) "
            "VALUES('FARMER',1,ARRAY['add_box'],ARRAY['feed'],%s)",
            (platform,),
        )
        permission = "SELECT iam.farm_member_permission(%s,%s,'gateway:create')"

        # 只回退 016：成员影子账号的后台判定（015）照常
        c.execute("SAVEPOINT only_016")
        c.execute(strip(DOWN_016.read_text()))
        assert c.execute(permission, (account, ORG)).fetchone()[0] is True
        c.execute(strip(UP_016.read_text()))
        c.execute("RELEASE SAVEPOINT only_016")

        # 只回退 015：职责修改记录（016）照常，个人调整的列级读权限（179）还在
        c.execute("SAVEPOINT only_015")
        c.execute(strip(DOWN.read_text()))
        events = _role_events_as_platform(c, platform)
        assert [e["added"] for e in events["items"]][:1] == [["加盒子"]], events
        assert c.execute(rpc_owner_reads).fetchone() == (True, True)
        c.execute(strip(UP.read_text()))
        c.execute("RELEASE SAVEPOINT only_015")
        assert c.execute(permission, (account, ORG)).fetchone()[0] is True

        # 按顺序都回退（016 → 015）：permission_items 读权限收回，179 的列级读权限保留
        c.execute(strip(DOWN_016.read_text()))
        c.execute(strip(DOWN.read_text()))
        assert c.execute(rpc_owner_reads).fetchone() == (False, True)
