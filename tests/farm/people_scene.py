"""第四期人员用例共用场景：一家新公司（东平 / 西平两个基地，各 1 个塘组 2 口塘）与几类人，
通过真实 HTTP（TestClient + huahai_farm_runtime 连接）调用。
只连本机任务专用测试库；每次新建公司，互不干扰。"""

import hashlib
import secrets
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
OWNER_DSN = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN = ROOT / ".local/farm-dev/runtime-dsn"
PREFIX = "/api/iot/farm/v1"


def owner():
    dsn = OWNER_DSN.read_text().strip()
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    assert info["host"] == "127.0.0.1" and info["dbname"] == "huahai_farm_local_20261015"
    return psycopg.connect(dsn, row_factory=dict_row)


def new_phone():
    return "+86139" + "".join(secrets.choice("0123456789") for _ in range(8))


def command(**values):
    return {"client_command_id": str(uuid4()), **values}


def data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def error(response, status):
    assert response.status_code == status, response.text
    return response.json()["error"]["reason_code"]


@pytest.fixture
def scene(tmp_path):
    if not OWNER_DSN.exists() or not RUNTIME_DSN.exists():
        pytest.skip("未起本机专用测试库（scripts/dev/live_test_db.sh up）")
    from huahai_iot_farm import create_farm_app

    ids = SimpleNamespace(org=uuid4(), people={}, members={}, units={})
    with owner() as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
            (ids.org, "第四期人员" + ids.org.hex[:6]),
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids.org,))
        c.execute(
            "INSERT INTO farm.company_directory_settings(organization_id,public_join_enabled) "
            "VALUES(%s,true)",
            (ids.org,),
        )
        for key, name in (("east", "东平基地"), ("west", "西平基地")):
            station = uuid4()
            c.execute(
                "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,%s,%s,'AQUACULTURE')",
                (station, ids.org, "P4H-" + station.hex[:12], name),
            )
            c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
            setattr(ids, key, str(station))
            group = c.execute(
                "INSERT INTO farm.management_groups(organization_id,station_id,name) "
                "VALUES(%s,%s,%s) RETURNING group_id",
                (ids.org, station, name + "一组"),
            ).fetchone()
            ids.units[key] = [
                str(
                    c.execute(
                        "INSERT INTO farm.production_units"
                        "(organization_id,station_id,group_id,unit_type,name) "
                        "VALUES(%s,%s,%s,'POND',%s) RETURNING unit_id",
                        (ids.org, station, group["group_id"], f"{name}{n}号塘"),
                    ).fetchone()["unit_id"]
                )
                for n in (1, 2)
            ]
        c.execute(
            "INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员') "
            "ON CONFLICT (role_code) DO NOTHING"
        )
        # 平台超级管理员（后台账号 + 有效电脑会话，进入公司代为操作）
        platform = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'平台超管','$argon2id$test','ACTIVE') RETURNING user_id",
            ("p4-platform-" + uuid4().hex,),
        ).fetchone()["user_id"]
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
            "WHERE role_code='PLATFORM_SUPER_ADMIN'",
            (platform,),
        )
        sid = c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,user_version,token_hash,csrf_hash,"
            "idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) SELECT %s,user_id,version,%s,%s,"
            "now()+interval '1 hour',now()+interval '2 hours',now(),'TOTP' "
            "FROM iam.admin_users WHERE user_id=%s "
            "RETURNING session_id",
            (uuid4(), hashlib.sha256(uuid4().bytes).hexdigest(), "f" * 64, platform),
        ).fetchone()["session_id"]
        ids.platform_admin, ids.platform_session = str(platform), str(sid)

    def iam(request, write):
        if request.headers.get("X-Test-Admin") != "platform":
            return None
        return {
            "admin_user_id": ids.platform_admin,
            "admin_session_id": ids.platform_session,
            "platform_super_admin": True,
            "organization_ids": None,
            "station_ids": None,
        }

    def runtime():
        connection = psycopg.connect(RUNTIME_DSN.read_text().strip())
        assert connection.info.user == "huahai_farm_runtime"
        return connection

    app = create_farm_app(runtime, private_storage_root=tmp_path, local_test_mode=True, iam_authenticator=iam)

    def person(
        name,
        role=None,
        *,
        phone=None,
        scopes=(),
        scope_mode="SCOPED",
        status="ACTIVE",
        wechat=True,
        owner_of=False,
    ):
        user = uuid4()
        with owner() as c:
            c.execute(
                "INSERT INTO farm.business_users(user_id,display_name,phone,phone_verified_at) "
                "VALUES(%s,%s,%s,CASE WHEN %s::text IS NULL THEN NULL ELSE now() END)",
                (user, name, phone, phone),
            )
            if wechat:
                c.execute(
                    "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-p4-http',%s)",
                    (user, "openid-" + user.hex),
                )
            if role:
                member = c.execute(
                    "INSERT INTO farm.company_memberships"
                    "(organization_id,user_id,role_code,scope_mode,status) "
                    "VALUES(%s,%s,%s,%s,%s) RETURNING membership_id",
                    (ids.org, user, role, scope_mode, status),
                ).fetchone()["membership_id"]
                for kind, value in scopes:
                    c.execute(
                        f"INSERT INTO farm.member_scopes(organization_id,membership_id,{kind}_id,granted_by) "
                        "VALUES(%s,%s,%s,%s)",
                        (ids.org, member, value, user),
                    )
                if owner_of:
                    c.execute(
                        "INSERT INTO farm.company_permission_owners"
                        "(organization_id,user_id,membership_id,state,"
                        "version,appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
                        (ids.org, user, member, user),
                    )
                ids.members[name] = str(member)
        ids.people[name] = str(user)
        return str(user)

    def client(name):
        """name 为 'platform' 时是进入公司的平台超管（电脑后台），否则是这个人的小程序公司会话。"""
        if name == "platform":
            return TestClient(app, headers={"X-Test-Admin": "platform"})
        token = _session(ids.people[name], ids.org if name in ids.members else None)
        return TestClient(app, headers={"Authorization": "Bearer " + token})

    def version(name):
        with owner() as c:
            return c.execute(
                "SELECT version FROM farm.company_memberships WHERE membership_id=%s", (ids.members[name],)
            ).fetchone()["version"]

    def org_path(path):
        return f"{PREFIX}/organizations/{ids.org}{path}"

    yield SimpleNamespace(ids=ids, app=app, person=person, client=client, version=version, path=org_path)
    # 共用测试库里其他用例（013 回退演练）要求没有人用新职责：用完把本公司的新职责改回养殖员
    with owner() as c:
        c.execute(
            "UPDATE farm.company_memberships SET role_code='FARMER' WHERE organization_id=%s "
            "AND role_code IN ('TECHNICIAN','WAREHOUSE','EQUIPMENT','OBSERVER','SCREEN_VIEWER')",
            (ids.org,),
        )


def _session(user_id, org):
    from huahai_iot_farm.repository import PostgresFarmRepository

    def runtime():
        return psycopg.connect(RUNTIME_DSN.read_text().strip())

    return PostgresFarmRepository(runtime).session(user_id, org)["access_token"]


def standard_people(s):
    """§5.6 矩阵里的人：公司超管、东平场长（2 位）、西平场长、东平养殖员、跨基地技术员、西平养殖员。"""
    ids = s.ids
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    s.person("东平场长", "MANAGER", phone=new_phone(), scopes=[("station", ids.east)])
    s.person("东平场长二", "MANAGER", phone=new_phone(), scopes=[("station", ids.east)])
    s.person("西平场长", "MANAGER", phone=new_phone(), scopes=[("station", ids.west)])
    s.person("东平养殖员", "FARMER", phone=new_phone(), scopes=[("unit", ids.units["east"][0])])
    s.person(
        "跨基地技术员",
        "TECHNICIAN",
        phone=new_phone(),
        scopes=[("unit", ids.units["east"][1]), ("unit", ids.units["west"][0])],
    )
    s.person("西平养殖员", "FARMER", phone=new_phone(), scopes=[("station", ids.west)])
