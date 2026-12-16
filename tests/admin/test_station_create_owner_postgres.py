"""公司负责人能建基地（迁移 133）：三个 admin_rpc.create_station 都认公司负责人，且只限自己公司。
只连本机任务专用测试库，每个用例在事务内造数、最后回滚；调用方式与线上一致。"""

from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_company_opening_postgres import (
    DSN_FILE,
    call_as,
    new_phone,
    open_company,
    platform_admin,
    tx,
)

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
