"""公司负责人能建基地（迁移 133）：三个 admin_rpc.create_station 都认公司负责人，且只限自己公司。
只连本机任务专用测试库，每个用例在事务内造数、最后回滚；调用方式与线上一致。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from test_company_opening_postgres import (
    DSN_FILE,
    call_as,
    new_phone,
    open_company,
    platform_admin,
    tx,
)
from test_role_backend_postgres import sms_login

from huahai_iot_admin.api import API_PREFIX, SESSION_COOKIE, AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import token_hash

ORIGIN = "https://station-create.test"

pytestmark = pytest.mark.skipif(
    not DSN_FILE.exists(), reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）"
)

TRANSITION = "SELECT admin_rpc.transition_station(%s,%s,%s,%s)"


@contextmanager
def station_tx():
    with tx() as c:
        # 测试库没有权限种子：补上“维护基地”这一项（随事务回滚）
        c.execute(
            "INSERT INTO iam.function_permission_catalog(permission_code,label,group_code,platform_only) "
            "VALUES('station:update','维护基地','station',false) ON CONFLICT DO NOTHING"
        )
        c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action) "
            "VALUES('station:update','station','update') ON CONFLICT DO NOTHING"
        )
        c.execute(
            "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
            "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
            "AND p.permission_code='station:update' ON CONFLICT DO NOTHING"
        )
        yield c, platform_admin(c)


def opened(c, platform):
    """开通一家公司，返回（公司, 负责人的后台账号）。"""
    org = open_company(c, platform, new_phone())["organization_id"]
    owner = c.execute(
        "SELECT user_id FROM iam.company_permission_owners WHERE organization_id=%s AND state='ACTIVE'",
        (org,),
    ).fetchone()[0]
    return org, owner


def leave_personal_setting(c, org, user):
    """停用成员时 farm.reset_linked_member_access 留下的个人设置：不继承职责权限，没有任何授权。"""
    c.execute(
        "INSERT INTO iam.function_permission_sets"
        "(organization_id,user_id,updated_by,inherit_role_permissions) VALUES(%s,%s,%s,false) "
        "ON CONFLICT (organization_id,user_id) DO UPDATE SET inherit_role_permissions=false,grants='[]'",
        (org, user, user),
    )
    assert (
        c.execute("SELECT iam.function_override(%s,%s,'station:update')", (user, org)).fetchone()[0] is False
    )


def command(org, route, reason, station=None):
    return Jsonb(
        {
            "route_key": route,
            "idempotency_key_hash": uuid4().hex * 2,
            "request_hash": uuid4().hex * 2,
            "audit_event": {
                "occurred_at": "2026-12-16T00:00:00+00:00",
                "trace_id": str(uuid4()),
                "reason_code": reason,
                "organization_id": str(org),
                "station_id": station,
            },
        }
    )


def create(c, actor, capability_org, org, variant):
    params = [org, "B" + uuid4().hex[:8], "东平基地", "MIXED", None]
    params += ["广东省", "阳江市", "江城区", 21.8, 111.9]
    if variant != "plain":
        params.append("示例路 1 号")
    if variant == "monitoring":
        bbox = [111.89, 21.79, 111.91, 21.81]
        params.append(Jsonb({"enabled": True, "bbox_wgs84": bbox, "ownership_status": "UNCONFIRMED"}))
    params.append(command(org, "station.create", "STATION_CREATED"))
    sql = f"SELECT admin_rpc.create_station({','.join(['%s'] * len(params))})"
    return call_as(c, actor, "station.create", capability_org, sql, params)["value"]


def activate(c, actor, org, station):
    identifier = station["station_id"]
    params = (
        identifier,
        station["version"],
        "ACTIVE",
        command(org, "station.transition", "STATION_STATUS_CHANGED", identifier),
    )
    return call_as(c, actor, "station.transition", org, TRANSITION, params)["value"]


@pytest.mark.parametrize("variant", ["plain", "address", "monitoring"])  # 11 / 12 / 13 个参数
def test_company_owner_creates_and_activates_base(variant):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        made = create(c, owner, org, org, variant)
        assert made["status"] == "INACTIVE" and made["organization_id"] == str(org)
        assert activate(c, owner, org, made)["status"] == "ACTIVE"


@pytest.mark.parametrize("variant", ["plain", "address", "monitoring"])
def test_company_owner_cannot_create_base_for_other_company(variant):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        other, _ = opened(c, platform)
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"):
            create(c, owner, org, other, variant)  # 拿的是自己公司的授权，建到别家


@pytest.mark.parametrize("variant", ["plain", "address", "monitoring"])
def test_owner_with_leftover_personal_settings_still_creates(variant):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        leave_personal_setting(c, org, owner)  # 停用成员时留下的：不继承职责权限、没有任何授权
        assert create(c, owner, org, org, variant)["status"] == "INACTIVE"


class InTransaction:
    """把仓库的每次“新连接”接到本事务的一个保存点上：以 huahai_admin_login 身份执行，出错只退这一段。"""

    def __init__(self, c):
        self.c = c

    def __getattr__(self, name):
        return getattr(self.c, name)

    def __enter__(self):
        self.savepoint = self.c.transaction()
        self.savepoint.__enter__()
        # 操作授权按（进程, 事务, 动作）记，同一事务里的下一次请求先清掉
        self.c.execute("SET LOCAL session_replication_role=replica")
        self.c.execute(
            "DELETE FROM iam.request_capabilities "
            "WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current()"
        )
        self.c.execute("SET LOCAL session_replication_role=origin")
        self.c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        return self

    def __exit__(self, *error):
        if error[0] is None:
            self.c.execute("RESET SESSION AUTHORIZATION")
        return self.savepoint.__exit__(*error)

    def execute(self, sql, params=None):
        if str(sql).startswith("SET TRANSACTION ISOLATION LEVEL"):
            return None  # 外层事务已经开始，改不了隔离级别
        return self.c.execute(sql, params)


def computer(c, admin_user):
    """这个账号登录后的电脑后台：真实的应用、仓库和权限判断。"""
    raw, csrf, session = uuid4().hex, uuid4().hex, uuid4()
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (session, uuid4(), token_hash(raw), token_hash(csrf), admin_user),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token_hash(raw), session, token_hash(csrf)),
    )
    repo = PostgresAdminRepository(connect_factory=lambda: InTransaction(c))

    def clock():
        return datetime.now(UTC)

    app = create_admin_app(
        repository=repo,
        now=clock,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False),
        function_permission_service=FunctionPermissionService(repo, clock=clock, require_mfa=False),
    )
    client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
    client.cookies.set(SESSION_COOKIE, raw)
    return client


def manager(c, org, *, station=None):
    """有“基地设置”的场长；给了 station 就只管这一个基地，否则是全公司范围。返回后台账号。"""
    phone, person = new_phone(), uuid4()
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,phone,status) VALUES(%s,'场长',%s,'ACTIVE')",
        (person, phone),
    )
    membership = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,'MANAGER',%s) RETURNING membership_id",
        (org, person, "SCOPED" if station else "ALL_COMPANY"),
    ).fetchone()[0]
    if station:
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,station_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (org, membership, station, person),
        )
    c.execute(
        "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
        "allowed,updated_by) VALUES(%s,%s,'station:update',true,%s)",
        (org, membership, person),
    )
    return sms_login(c, phone)[0]


def post_base(c, admin_user, org, name, **position):
    body = {"organization_id": str(org), "name": name, "station_type": "MIXED", "province": "广东省",
            "city": "阳江市", "district": "江城区", **position}
    with computer(c, admin_user) as client:
        return client.post(f"{API_PREFIX}/stations", json=body, headers={"Idempotency-Key": uuid4().hex})


def bases_named(c, org, name):
    return c.execute(
        "SELECT count(*) FROM iot.stations WHERE organization_id=%s AND name=%s", (org, name)
    ).fetchone()[0]


@pytest.mark.parametrize("position", [{}, {"latitude": 21.8, "longitude": 111.9}], ids=["无位置", "有位置"])
def test_only_whole_company_people_create_bases(position):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        first = post_base(c, owner, org, "负责人建的", **position)
        assert first.status_code == 201, first.text
        everywhere = post_base(c, manager(c, org), org, "全公司场长建的", **position)
        assert everywhere.status_code == 201, everywhere.text

        one_base = manager(c, org, station=first.json()["data"]["station_id"])
        refused = post_base(c, one_base, org, "一个基地的场长建的", **position)
        assert refused.status_code == 403, refused.text
        error = refused.json()["error"]
        assert (error["reason_code"], error["message"]) == (
            "SCOPE_FORBIDDEN", "你只管部分基地，不能新建基地")
        assert bases_named(c, org, "一个基地的场长建的") == 0
