"""保险公司查看用例共用场景（第 2 期起各数据接口测试共用）。

在 people_scene 的 scene（一家新养殖公司，东平 / 西平两个基地各两口塘，真实 HTTP + huahai_farm_runtime）上：
- 一家保险公司和它的一个人（身份级会话的 TestClient：ins.client），起始没有任何授权；
- ins.farm：这家养殖公司超管（公司负责人）的小程序公司会话 TestClient；
- ins.org / ins.station：养殖公司编号、东平基地编号；ins.pond_a / ins.pond_b：东平基地的两口塘。
保险公司、人员、授权都用 070 的平台函数造（提交进库，名称和手机号每次随机）。
前提：本地专用测试库（已执行 070–074）。"""

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from people_scene import OWNER_DSN, RUNTIME_DSN, _session, new_phone, scene  # noqa: F401
from test_insurers_070_postgres import _act_as, _add_member, _cmd, _create, _save_grant

ALL = ["PROFILE", "READINGS", "DEVICES", "ALERTS", "AI", "RECORDS", "PHOTOS", "DOCUMENTS", "WEATHER"]


def platform():
    """070 的辅助函数按元组取第一列，这里用不带 dict_row 的属主连接（退出时提交）。"""
    return psycopg.connect(OWNER_DSN.read_text().strip())


def leave_admin(c):
    """清掉本事务的后台操作授权，回到属主身份（避免把 request_capabilities 行提交进库）。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL session_replication_role=replica")
    c.execute("DELETE FROM iam.request_capabilities WHERE backend_pid=pg_backend_pid() "
              "AND transaction_id=txid_current()")
    c.execute("SET LOCAL session_replication_role=origin")


def as_platform(ins, sql, params=()):
    """以 scene 的平台超管身份执行一条 admin_rpc 调用并提交，返回第一列。"""
    with platform() as c:
        _act_as(c, ins.admin, ins.admin_session)
        value = c.execute(sql, params).fetchone()[0]
        leave_admin(c)
    return value


def repository():
    from huahai_iot_farm.repository import PostgresFarmRepository

    return PostgresFarmRepository(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip()))


def _insurer(s, admin, session, label):
    with platform() as c:
        _act_as(c, admin, session)
        insurer = _create(c, label + uuid4().hex[:8])
        member = _add_member(c, insurer["insurer_id"], new_phone(), "查勘员")
        leave_admin(c)
    person = str(member["user_id"])
    client = TestClient(s.app, headers={"Authorization": "Bearer " + _session(person, None)})
    return insurer, member, person, client


@pytest.fixture
def ins(scene):  # noqa: F811
    s = scene
    a, b = s.ids.units["east"]
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    admin, session = s.ids.platform_admin, s.ids.platform_session  # scene 已建好的平台超管与电脑会话
    insurer, member, person, client = _insurer(s, admin, session, "保险查看")
    return SimpleNamespace(
        s=s, app=s.app, admin=admin, admin_session=session,
        insurer=insurer, member=member, person=person, client=client,
        farm=s.client("超管"), org=str(s.ids.org), station=s.ids.east, pond_a=a, pond_b=b,
        repository=repository,
    )


def grant(ins, units, categories, *, mode="UNITS", valid_from=None, valid_until=None, insured=None):
    """给 ins 的保险公司加一条授权（mode=STATIONS 时 units 是基地编号），返回 grant_id。
    insured=(起, 止)：保险期（date 或 YYYY-MM-DD，两头都含），
    用 094 的 admin_rpc.insurer_grant_set_insured 改；不传时保持 094 触发器按有效期填的默认值。"""
    today = date.today()
    body = {
        "organization_id": ins.org,
        "scope": {"mode": mode, "unit_ids": list(units) if mode == "UNITS" else [],
                  "station_ids": list(units) if mode == "STATIONS" else []},
        "categories": list(categories),
        "valid_from": valid_from or (today - timedelta(days=1)).isoformat(),
        "valid_until": valid_until or (today + timedelta(days=30)).isoformat(),
        "note": "保单 P-1",
    }
    with platform() as c:
        _act_as(c, ins.admin, ins.admin_session)
        saved = _save_grant(c, ins.insurer["insurer_id"], body)
        if insured is not None:
            set_insured_in(c, saved["grant_id"], *insured)
        leave_admin(c)
    return saved["grant_id"]


def set_insured_in(c, grant_id, insured_from, insured_until):
    """在已 _act_as 平台超管的连接里改一条授权的保险期。"""
    c.execute("SELECT admin_rpc.insurer_grant_set_insured(%s::uuid,%s::date,%s::date,%s::jsonb)",
              (grant_id, str(insured_from), str(insured_until), _cmd()))


def revoke(ins, grant_id):
    with platform() as c:
        version = c.execute(
            "SELECT version FROM farm.insurer_grants WHERE grant_id=%s", (grant_id,)
        ).fetchone()[0]
        _act_as(c, ins.admin, ins.admin_session)
        c.execute("SELECT admin_rpc.insurer_grant_revoke(%s,%s,%s::jsonb)", (grant_id, version, _cmd()))
        leave_admin(c)


def second_insurer_client(ins):
    """另一家保险公司的人（身份级会话），什么授权都没有。"""
    return _insurer(ins.s, ins.admin, ins.admin_session, "别家保险")[3]
