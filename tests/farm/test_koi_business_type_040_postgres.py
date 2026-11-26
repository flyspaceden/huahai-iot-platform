"""公司类型（SQL 040，锦鲤通道第 1 步）：iot.organizations.business_type（AQUACULTURE / KOI）。
已有公司默认水产养殖、行为不变；平台超管开通公司可选类型（幂等摘要算类型）、可改类型；
公司列表、小程序公司列表与 bootstrap 带出类型；farm.company_business_type() 返回当前公司类型。
前提：本地专用测试库已执行 next/040；后台用例在一个事务内造数、结束回滚。"""

import secrets
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_farm_postgres import ORG_PATH, PREFIX, I, clients, database  # noqa: F401

from huahai_iot_farm.local_fixture import seed_local_fixture

ROOT = Path(__file__).resolve().parents[2]
DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
UP = ROOT / "sql/baseline/next/040_org_business_type.sql"
DOWN = ROOT / "sql/baseline/next/rollback/040_org_business_type_down.sql"
# 040 回退前必须先回退 042、041（042 的函数依赖公司类型）
LATER = [
    (ROOT / "sql/baseline/next/041_koi_manual_readings.sql",
     ROOT / "sql/baseline/next/rollback/041_koi_manual_readings_down.sql"),
    (ROOT / "sql/baseline/next/042_koi_alert_defaults_and_summary.sql",
     ROOT / "sql/baseline/next/rollback/042_koi_alert_defaults_and_summary_down.sql"),
]
ADMIN_PREFIX = "/api/iot/admin/v1"
ORIGIN = "https://koi-business-type.test"
NEW_OPEN = "admin_rpc.open_company(text,text,text,text,text,uuid,text)"
OLD_OPEN = "admin_rpc.open_company(text,text,text,text,text,uuid)"


def _strip(text):
    return "\n".join(line for line in text.splitlines() if line.strip() not in {"BEGIN;", "COMMIT;"})


def _new_phone():
    return "139" + "".join(secrets.choice("0123456789") for _ in range(8))


def valid_body(**changes):
    return {"name": "测试锦鲤场-" + uuid4().hex[:8], "super_admin_name": "张三",
            "super_admin_phone": _new_phone(), **changes}


class _Savepoint:
    """把后台仓库的每次连接变成外层测试事务里的一个保存点（同 test_company_opening_postgres）。"""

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
            return None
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


class _AdminClient:
    """已登录的平台超管 HTTP 客户端（真库），写请求自动带 CSRF 与 Idempotency-Key。"""

    def __init__(self, client, csrf, c):
        self.client, self.csrf, self.c = client, csrf, c

    def _headers(self, key):
        return {"X-CSRF-Token": self.csrf, "Idempotency-Key": key or "koi-" + uuid4().hex}

    def post(self, path, *, json, key=None):
        return self.client.post(ADMIN_PREFIX + path, json=json, headers=self._headers(key))

    def patch(self, path, *, json, key=None):
        return self.client.patch(ADMIN_PREFIX + path, json=json, headers=self._headers(key))

    def get(self, path, **kwargs):
        return self.client.get(ADMIN_PREFIX + path, **kwargs)


@contextmanager
def _owner_tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            yield c
        finally:
            c.rollback()


@pytest.fixture
def admin_client():
    from huahai_iot_admin.api import AdminSettings, create_admin_app
    from huahai_iot_admin.function_permissions import FunctionPermissionService
    from huahai_iot_admin.phone_auth import PhoneAuthService, PostgresPhoneStore
    from huahai_iot_admin.phone_iam import PhoneIamService, PostgresPhoneIdentityStore
    from huahai_iot_admin.postgres_repository import PostgresAdminRepository
    from huahai_iot_admin.security import hash_admin_password

    class Sender:
        def send(self, **kwargs):
            self.code = kwargs["code"]

    with _owner_tx() as c:
        seed_local_fixture(c)
        # 线上结构测试库只有表结构：本事务内补系统角色与平台超管的组织权限映射（回滚即消失）
        c.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员'),"
            "('ORG_ADMIN','组织管理员'),('VIEWER','只读用户') ON CONFLICT (role_code) DO NOTHING"
        )
        for code, resource, action in [("organization:update", "organization", "update"),
                                        ("organization:read", "organization", "read")]:
            c.execute(
                "INSERT INTO iam.permissions(permission_code,resource,action) VALUES(%s,%s,%s) "
                "ON CONFLICT DO NOTHING", (code, resource, action)
            )
            c.execute(
                "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
                "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
                "AND p.permission_code=%s ON CONFLICT DO NOTHING", (code,)
            )
        password = "local-koi-platform-" + uuid4().hex
        platform = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'锦鲤测试平台超管',%s,'ACTIVE') RETURNING user_id",
            ("koi-platform-" + uuid4().hex[:8], hash_admin_password(password)),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id,valid_from) "
            "SELECT %s,role_id,now()-interval '1 minute' FROM iam.roles "
            "WHERE role_code='PLATFORM_SUPER_ADMIN'",
            (platform,),
        )
        login_name = c.execute(
            "SELECT login_name FROM iam.admin_users WHERE user_id=%s", (platform,)
        ).fetchone()[0]

        def connect():
            return _Savepoint(c)

        def clock():
            return datetime.now(UTC)

        repo = PostgresAdminRepository(connect_factory=connect)
        otp = PhoneAuthService(PostgresPhoneStore(connect), Sender(), secrets.token_bytes(32))
        phone_service = PhoneIamService(repo, PostgresPhoneIdentityStore(connect, None, repo), otp, clock,
                                        require_mfa=False)
        app = create_admin_app(
            repository=repo, phone_service=phone_service, now=clock,
            settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
            function_permission_service=FunctionPermissionService(repo, clock=clock, require_mfa=False),
        )
        with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
            logged = client.post(ADMIN_PREFIX + "/auth/login",
                                 json={"login_name": login_name, "password": password})
            assert logged.status_code == 200, logged.text
            yield _AdminClient(client, logged.json()["data"]["csrf_token"], c)


@pytest.fixture
def org_id(admin_client):
    opened = admin_client.post("/organizations/open", json=valid_body())
    assert opened.status_code == 200, opened.text
    return opened.json()["data"]["organization_id"]


def version_fields(admin_client, organization_id):
    version = admin_client.c.execute(
        "SELECT version FROM iot.organizations WHERE organization_id=%s", (organization_id,)
    ).fetchone()[0]
    return {"version": version}


def stored_type(c, organization_id):
    return c.execute(
        "SELECT business_type FROM iot.organizations WHERE organization_id=%s", (organization_id,)
    ).fetchone()[0]


def test_existing_company_defaults_to_aquaculture(database, clients):  # noqa: F811
    rows = clients["farmer"].get(f"{PREFIX}/me/companies").json()["data"]["items"]
    assert rows and {r["business_type"] for r in rows} == {"AQUACULTURE"}
    boot = clients["farmer"].get(f"{ORG_PATH}/bootstrap").json()["data"]
    assert boot["organization"]["business_type"] == "AQUACULTURE"


def test_column_default_and_check():
    with _owner_tx() as c:
        column = c.execute(
            "SELECT data_type,is_nullable,column_default FROM information_schema.columns "
            "WHERE table_schema='iot' AND table_name='organizations' AND column_name='business_type'"
        ).fetchone()
        assert column == ("text", "NO", "'AQUACULTURE'::text")
        # 不断言整库：本机库里可能有锦鲤预览公司等后来改成 KOI 的公司。只看 040 之前就有的两家演练公司
        # 被迁移默认成 AQUACULTURE，以及新建公司不填类型时默认 AQUACULTURE（本事务内建、结束回滚）。
        drill_ids = [str(I["organization_id"]), str(I["other_organization_id"])]
        drill = c.execute(
            "SELECT organization_id::text,business_type FROM iot.organizations "
            "WHERE organization_id = ANY(%s::uuid[])",
            (drill_ids,),
        ).fetchall()
        assert sorted(drill) == sorted((o, "AQUACULTURE") for o in drill_ids)
        fresh = uuid4()
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
            (fresh, "040默认类型-" + fresh.hex[:6]),
        )
        assert c.execute(
            "SELECT business_type FROM iot.organizations WHERE organization_id=%s", (fresh,)
        ).fetchone()[0] == "AQUACULTURE"
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("UPDATE iot.organizations SET business_type='PIG' WHERE organization_id=%s",
                      (I["organization_id"],))


def test_company_business_type_function_for_runtime():
    with _owner_tx() as c:
        meta = c.execute(
            "SELECT p.provolatile,has_function_privilege('huahai_farm_runtime',p.oid,'EXECUTE'),"
            "has_function_privilege('public',p.oid,'EXECUTE') FROM pg_proc p "
            "WHERE p.oid=to_regprocedure('farm.company_business_type()')"
        ).fetchone()
        assert meta == ("s", True, False)
        c.execute("UPDATE iot.organizations SET business_type='KOI' WHERE organization_id=%s",
                  (I["other_organization_id"],))
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        assert c.execute("SELECT farm.company_business_type()").fetchone()[0] is None  # 没有公司上下文
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (I["organization_id"],))
        assert c.execute("SELECT farm.company_business_type()").fetchone()[0] == "AQUACULTURE"
        c.execute("SELECT set_config('farm.organization_id',%s,true)", (I["other_organization_id"],))
        assert c.execute("SELECT farm.company_business_type()").fetchone()[0] == "KOI"


def test_open_koi_company(admin_client):
    body = valid_body(business_type="KOI")
    key = "koi-open-" + uuid4().hex
    first = admin_client.post("/organizations/open", json=body, key=key)
    assert first.status_code == 200, first.text
    created = first.json()["data"]
    assert created["business_type"] == "KOI"
    again = admin_client.post("/organizations/open", json=body, key=key)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["organization_id"] == created["organization_id"]  # 幂等
    assert stored_type(admin_client.c, created["organization_id"]) == "KOI"
    # 同一请求编号换了类型：不是重试，按幂等键复用拒绝（类型算进幂等摘要）
    reused = admin_client.post("/organizations/open", json=dict(body, business_type="AQUACULTURE"), key=key)
    assert reused.status_code == 409, reused.text


def test_open_without_type_stays_aquaculture(admin_client):
    opened = admin_client.post("/organizations/open", json=valid_body())
    assert opened.status_code == 200, opened.text
    assert opened.json()["data"]["business_type"] == "AQUACULTURE"
    assert stored_type(admin_client.c, opened.json()["data"]["organization_id"]) == "AQUACULTURE"


def test_reject_unknown_business_type(admin_client):
    r = admin_client.post("/organizations/open", json={**valid_body(), "business_type": "PIG"})
    assert r.status_code == 422


def test_platform_admin_can_change_type(admin_client, org_id):
    r = admin_client.patch(f"/organizations/{org_id}",
                           json={"business_type": "KOI", **version_fields(admin_client, org_id)})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["business_type"] == "KOI"
    assert stored_type(admin_client.c, org_id) == "KOI"
    bad = admin_client.patch(f"/organizations/{org_id}",
                             json={"business_type": None, **version_fields(admin_client, org_id)})
    assert bad.status_code == 422, bad.text
    listed = admin_client.get("/organizations", params={"management_summary": "true", "q": org_id})
    assert listed.status_code == 200, listed.text
    assert [(row["organization_id"], row["business_type"]) for row in listed.json()["data"]["items"]] == [
        (org_id, "KOI")
    ]


def test_rollback_and_reapply_keep_history_contract():
    with _owner_tx() as c:
        contract_before = c.execute("SELECT farm._history_contract_ok()").fetchone()[0]
        assert c.execute("SELECT to_regprocedure(%s) IS NOT NULL, to_regprocedure(%s) IS NULL",
                         (NEW_OPEN, OLD_OPEN)).fetchone() == (True, True)
        for _, down in reversed(LATER):
            c.execute(_strip(down.read_text()))
        c.execute(_strip(DOWN.read_text()))
        c.execute(_strip(DOWN.read_text()))  # 可重复执行
        assert c.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema='iot' "
            "AND table_name='organizations' AND column_name='business_type'"
        ).fetchone()[0] == 0
        assert c.execute(
            "SELECT to_regprocedure(%s) IS NULL, to_regprocedure(%s) IS NOT NULL,"
            "to_regprocedure('farm.company_business_type()') IS NULL,"
            "has_function_privilege('huahai_admin_login',to_regprocedure(%s),'EXECUTE')",
            (NEW_OPEN, OLD_OPEN, OLD_OPEN),
        ).fetchone() == (True, True, True, True)
        c.execute(_strip(UP.read_text()))
        c.execute(_strip(UP.read_text()))  # 可重复执行
        assert c.execute(
            "SELECT to_regprocedure(%s) IS NOT NULL, to_regprocedure(%s) IS NULL,"
            "has_function_privilege('huahai_admin_login',to_regprocedure(%s),'EXECUTE'),"
            "has_function_privilege('public',to_regprocedure(%s),'EXECUTE')",
            (NEW_OPEN, OLD_OPEN, NEW_OPEN, NEW_OPEN),
        ).fetchone() == (True, True, True, False)
        for up, _ in LATER:
            c.execute(_strip(up.read_text()))
        assert c.execute("SELECT farm._history_contract_ok()").fetchone()[0] == contract_before


def test_rollback_refused_while_042_applied():
    """042 还在时回退 040 会让所有公司的默认阈值补齐与例行任务报错：直接拒绝，提示先回退 042。"""
    with _owner_tx() as c:
        with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="先回退 042"), c.transaction():
            c.execute(_strip(DOWN.read_text()))
        # 什么都没删：公司类型函数和列都还在
        assert c.execute(
            "SELECT to_regprocedure('farm.company_business_type()') IS NOT NULL, count(*) = 1 "
            "FROM information_schema.columns WHERE table_schema='iot' AND table_name='organizations' "
            "AND column_name='business_type'"
        ).fetchone() == (True, True)
        # 先回退 042 后，仍在的 041 不挡 040 回退
        c.execute(_strip(LATER[1][1].read_text()))
        c.execute(_strip(DOWN.read_text()))
        assert c.execute("SELECT to_regprocedure('farm.company_business_type()') IS NULL").fetchone()[0]
