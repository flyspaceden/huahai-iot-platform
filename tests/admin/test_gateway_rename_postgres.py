"""改盒子名称（迁移 136）：真实路由、仓库和受限数据库账号。
只连本机任务专用测试库，每个用例在事务内造数、最后回滚。"""

from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_company_opening_postgres import DSN_FILE
from test_station_create_owner_postgres import InTransaction, activate, create, manager, opened, station_tx

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.phase2 import API_PREFIX, install_phase2_routes
from huahai_iot_admin.pond_request_context import current_pond_request, parse_pond_request
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import token_hash

pytestmark = pytest.mark.skipif(
    not DSN_FILE.exists(), reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）"
)


def new_base(c, org, owner):
    made = create(c, owner, org, org, "plain")
    return activate(c, owner, org, made)


def new_pond(c, org, station):
    group = c.execute(
        "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,%s) "
        "RETURNING group_id",
        (org, station, "分组" + uuid4().hex[:6]),
    ).fetchone()[0]
    return c.execute(
        "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
        "VALUES(%s,%s,%s,'POND',%s) RETURNING unit_id",
        (org, station, group, "塘" + uuid4().hex[:6]),
    ).fetchone()[0]


def new_box(c, org, station, owner, pond=None):
    """没给 pond 就是没装；给了就是登记在这口塘、还没上线。"""
    tag = uuid4().hex
    box = c.execute(
        "INSERT INTO iot.gateways(station_id,gateway_code,node_id,auth_status) "
        "VALUES(%s,%s,%s,'PENDING') RETURNING gateway_id",
        (station, "BOX-" + tag, "node-" + tag),
    ).fetchone()[0]
    if pond:
        c.execute(
            "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by)"
            " VALUES(%s,%s,%s,%s,%s)",
            (org, station, pond, box, owner),
        )
    return box


@contextmanager
def scene():
    with station_tx() as (c, platform):
        # 测试库没有权限种子：补上“网关与采集配置”这一项（随事务回滚）
        c.execute(
            "INSERT INTO iam.function_permission_catalog(permission_code,label,group_code,platform_only) "
            "VALUES('gateway:update','网关与采集配置','gateway',false) ON CONFLICT DO NOTHING"
        )
        c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action) "
            "VALUES('gateway:update','gateway','update') ON CONFLICT DO NOTHING"
        )
        org, owner = opened(c, platform)
        base = new_base(c, org, owner)["station_id"]
        pond, other = new_pond(c, org, base), new_pond(c, org, base)
        yield SimpleNamespace(
            c=c, platform=platform, org=org, owner=owner, base=base, pond=pond, other=other,
            installed=new_box(c, org, base, owner, pond), spare=new_box(c, org, base, owner),
        )


def rename(s, box, name, *, unit=None, version=None, actor=None):
    """这个账号登录后发一次改名请求，返回（状态码, 回应）。"""
    actor, raw, session = actor or s.owner, uuid4().hex, uuid4()
    s.c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,token_hash,"
        "csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) "
        "SELECT %s,%s,user_id,version,%s,%s,now(),now(),now()+interval '1 hour',"
        "now()+interval '2 hours',now(),'TOTP' FROM iam.admin_users WHERE user_id=%s",
        (session, uuid4(), token_hash(raw), "f" * 64, actor),
    )
    s.c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "VALUES(%s,%s,%s,now())",
        (token_hash(raw), session, "f" * 64),
    )
    repo = PostgresAdminRepository(connect_factory=lambda: InTransaction(s.c))
    app = FastAPI()

    async def principal(request: Request):
        request.state.pond_request_context = pond = parse_pond_request(request, actor)
        repo.bind_session_context(token_hash(raw))
        marker = current_pond_request.set(pond)
        try:
            yield SimpleNamespace(user=SimpleNamespace(user_id=str(actor)))
        finally:
            current_pond_request.reset(marker)

    @app.exception_handler(MetadataRepositoryError)
    async def refused(_request, error):
        return JSONResponse(error.reason_code, status_code=error.status_code)

    install_phase2_routes(
        app,
        repo=repo,
        clock=lambda: datetime.now(UTC),
        authenticated_dependency=Depends(principal),
        write_dependency=Depends(principal),
        success=lambda _request, data, status_code: JSONResponse(data, status_code=status_code),
        api_error=MetadataRepositoryError,
        record_event=lambda *args, **kwargs: None,
        can_access_organization=lambda *args: False,
        can_access_station=lambda *args: False,
        require_pond_context=True,
    )
    body = {"display_name": name, "version": version or saved(s, box)[1]}
    with TestClient(app) as client:
        response = client.patch(
            f"{API_PREFIX}/gateways/{box}/name", params={"unit_id": str(unit)} if unit else {}, json=body
        )
    return response.status_code, response.json()


def saved(s, box):
    return s.c.execute("SELECT display_name,version FROM iot.gateways WHERE gateway_id=%s", (box,)).fetchone()


def test_rename_installed_box_trims_and_checks_length_and_version():
    with scene() as s:
        status, body = rename(s, s.installed, "  一号塘盒子 ", unit=s.pond)
        assert status == 200, body
        assert (body["display_name"], body["version"]) == ("一号塘盒子", 2)
        assert saved(s, s.installed) == ("一号塘盒子", 2)
        assert rename(s, s.installed, "旧页面", unit=s.pond, version=1) == (409, "VERSION_CONFLICT")
        assert rename(s, s.installed, "   ", unit=s.pond)[0] == 422
        assert rename(s, s.installed, "长" * 121, unit=s.pond)[0] == 422
        assert saved(s, s.installed) == ("一号塘盒子", 2)
        assert rename(s, s.installed, "长" * 120, unit=s.pond)[0] == 200
        audits = s.c.execute(
            "SELECT context->>'organization_id',context->>'station_id' FROM iot.audit_logs "
            "WHERE object_id=%s AND action LIKE 'gateway.rename|%%'",
            (str(s.installed),),
        ).fetchall()
        assert audits == [(str(s.org), str(s.base))] * 2


def test_installed_box_needs_its_own_pond_and_spare_box_needs_none():
    with scene() as s:
        assert rename(s, s.installed, "没带塘") == (422, "POND_REQUIRED")
        assert rename(s, s.installed, "带错塘", unit=s.other) == (404, "RESOURCE_NOT_FOUND")
        status, body = rename(s, s.spare, "备用盒子")
        assert status == 200 and body["display_name"] == "备用盒子", body


def allow(s, person, allowed):
    s.c.execute(
        "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
        "allowed,updated_by) SELECT m.organization_id,m.membership_id,'gateway:update',%s,m.user_id "
        "FROM farm.company_memberships m JOIN farm.business_users b USING(user_id) "
        "WHERE b.linked_admin_user_id=%s",
        (allowed, person),
    )


def test_rename_requires_gateway_update():
    with scene() as s:
        person = manager(s.c, s.org)
        allow(s, person, False)
        assert rename(s, s.installed, "无权", unit=s.pond, actor=person)[0] == 403
        assert rename(s, s.spare, "无权", actor=person)[0] == 403
        assert s.c.execute(
            "SELECT has_function_privilege('huahai_admin_login',"
            "'iot.set_gateway_display_name(uuid,text)','EXECUTE')"
        ).fetchone() == (False,)


def test_people_only_rename_boxes_they_can_see():
    with scene() as s:
        person = manager(s.c, s.org, station=s.base)  # 先按基地建，再收窄到一口塘
        allow(s, person, True)
        s.c.execute(
            "UPDATE farm.member_scopes m SET station_id=NULL,unit_id=%s FROM farm.company_memberships c "
            "JOIN farm.business_users b USING(user_id) "
            "WHERE m.membership_id=c.membership_id AND b.linked_admin_user_id=%s",
            (s.pond, person),
        )
        status, body = rename(s, s.installed, "自己塘的", unit=s.pond, actor=person)
        assert status == 200, body
        assert rename(s, s.spare, "没装的看不到", actor=person) == (404, "RESOURCE_NOT_FOUND")
        _, stranger = opened(s.c, s.platform)
        assert rename(s, s.spare, "别家公司", actor=stranger) == (404, "RESOURCE_NOT_FOUND")
