"""仅显式指定一次性本地库，演练最高权限、真实受限角色和撤权。"""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository
from huahai_iot_farm.permissions import OWNER_ONLY, PERMISSION_CODES


@pytest.fixture
def scene():
    path = os.environ.get("HUAI_HIGHEST_PG_CONFIG")
    if not path:
        pytest.skip("未指定一次性最高权限演练库")
    cfg = json.loads(Path(path).read_text())
    assert cfg["database"].startswith("highest_policy_20261031_")
    ids = {key: str(uuid4()) for key in ["org", "other", "boss", "staff", "root", "boss_iam", "staff_iam", "root_iam", "a", "b", "ua", "ub", "ga", "gb"]}
    def connect(role="postgres"):
        return psycopg.connect(host="127.0.0.1", port=cfg["port"], dbname=cfg["database"], user=role,
                               password=cfg["owner_password"] if role == "postgres" else cfg["roles"][role])
    token = hashlib.sha256(os.urandom(32)).hexdigest()
    with connect() as c:
        for key in ["org", "other"]:
            c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'最高权限隔离验收公司')", (ids[key],))
            c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (ids[key],))
        for key in ["boss", "staff", "root"]:
            uid = ids[key + "_iam"]
            c.execute("INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) VALUES(%s,%s,'本地合成权限人员','$argon2id$synthetic-only','ACTIVE','ENROLLED')", (uid, "最高验收-" + uid))
            c.execute("INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) VALUES(%s,%s,'synthetic-only',now())", (uid, b"s" * 32))
            c.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE role_code=%s", (uid, "PLATFORM_SUPER_ADMIN" if key == "root" else "VIEWER"))
            c.execute("INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,'本地合成权限人员',%s)", (ids[key], uid))
            for org in [ids["org"], ids["other"]]:
                c.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)", (uid, org))
        c.execute("INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) VALUES(%s,%s,'ACTIVE',%s)", (ids["org"], ids["boss_iam"], ids["root_iam"]))
        for key in ["boss", "staff"]:
            ids[key + "_member"] = str(c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,%s,'SCOPED') RETURNING membership_id", (ids["org"], ids[key], "FARMER" if key == "boss" else "COMPANY_ADMIN")).fetchone()[0])
            for code in OWNER_ONLY:
                c.execute("INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,%s,true,%s)", (ids["org"], ids[key + "_member"], code, ids["boss"]))
        c.execute("INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) VALUES(%s,%s,'FARMER','ALL_COMPANY')", (ids["other"], ids["boss"]))
        for base, group, unit in [("a", "ga", "ua"), ("b", "gb", "ub")]:
            c.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,status,source_type,data_truth,truth_label,field_telemetry_verified) VALUES(%s,%s,%s,'权限验收基地','AQUACULTURE','INACTIVE','TEST_ONLY','TEST_ONLY','仅本地权限测试',false)", (ids[base], ids["org"], base + ids[base][:8]))
            c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (ids[base],))
            c.execute("INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,'管理组')", (ids[group], ids["org"], ids[base]))
            c.execute("INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name,code,created_by) VALUES(%s,%s,%s,%s,'POND','1号塘','1',%s)", (ids[unit], ids["org"], ids[base], ids[group], ids["boss"]))
        for key in ["boss", "staff"]:
            c.execute("INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)", (ids["org"], ids[key + "_member"], ids["ua"], ids["boss"]))
            c.execute("INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)", (ids[key + "_iam"], ids["a"]))
        c.execute("INSERT INTO iam.function_permission_sets(user_id,organization_id,surface_mode,grants,updated_by) VALUES(%s,%s,'SCREEN_ONLY',%s,%s)", (ids["boss_iam"], ids["org"], Jsonb([{"permission_code": "surface.backend.access", "allowed": False}, {"permission_code": "sensor:update", "allowed": False}]), ids["root_iam"]))
        c.execute("INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance,user_version) SELECT %s,%s,user_id,%s,%s,now(),now(),now()+interval '1 hour',now()+interval '2 hours',now(),'TOTP',version FROM iam.admin_users WHERE user_id=%s", (str(uuid4()), str(uuid4()), token, token, ids["boss_iam"]))
        c.execute("INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions WHERE token_hash=%s", (token,))

    class Scene:
        repository = PostgresFarmRepository(lambda: connect("huahai_farm_api"))
        def run(self, key, operation, org=None):
            return self.repository.run(ids[key], org or ids["org"], operation, iam_stations=[ids["a"]])
        def iam(self, action, org, station=None, read_station=False):
            # 这是数据库登录角色模拟，不代表真实后台登录或MFA绑定验收。
            with connect() as c:
                c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
                actor = c.execute("SELECT iam.authorize_request(%s,%s,%s,%s)", (token, action, org, station)).fetchone()[0]
                return c.execute("SELECT admin_rpc.get_station(%s)", (station,)).fetchone()[0] if read_station else str(actor)
        def owner(self):
            return connect()
    result = Scene()
    result.ids = ids
    return result


def test_highest_all_functions_and_company_scope_without_cross_company_management(scene):
    ids = scene.ids
    assert set(scene.run("boss", lambda tx: sorted(tx.permissions()))) == PERMISSION_CODES
    assert scene.run("boss", lambda tx: tx.resource("unit", ids["ub"]))["unit_id"] == ids["ub"]
    assert not set(scene.run("boss", lambda tx: sorted(tx.permissions()), ids["other"])) & OWNER_ONLY
    assert not set(scene.run("staff", lambda tx: sorted(tx.permissions()))) & OWNER_ONLY
    with pytest.raises(FarmError):
        scene.run("staff", lambda tx: tx.resource("unit", ids["ub"]))


def test_highest_without_active_farm_membership_can_read_domain_rpcs(scene):
    ids = scene.ids
    with scene.owner() as c:
        c.execute("UPDATE farm.company_memberships SET status='LEFT' WHERE membership_id=%s", (ids["boss_member"],))
    def read(tx):
        assert tx.membership()["role_code"] == "PERMISSION_OWNER"
        recipients = {str(row["user_id"]) for row in tx.all("SELECT user_id FROM farm.alert_notification_candidates()")}
        assert {ids["boss"], ids["staff"], ids["root"]} <= recipients
        assert tx.one("SELECT farm.current_company_member_is_permission_owner(%s) AS ok", (ids["boss_member"],))["ok"]
        assert tx.one("SELECT farm.can_read_unit(%s) AS ok", (ids["ub"],))["ok"]
        assert tx.one("SELECT farm.alert_weather_point_options(%s) AS value", (ids["b"],))["value"] is not None
        assert tx.one("SELECT farm.environment_source_point_options(%s) AS value", (ids["b"],))["value"] == []
        assert tx.one("SELECT farm.overview_iot('{}'::uuid[],%s::uuid[],'{}'::integer[]) AS value", ([ids["b"]],))["value"] is not None
        return True
    assert scene.run("boss", read)
    with scene.owner() as c:
        c.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)", (ids["boss"], ids["org"]))
        c.execute("SET LOCAL ROLE huahai_farm_iot_read_owner")
        assert c.execute("SELECT farm.collection_can_read_station(%s)", (ids["b"],)).fetchone()[0]
        c.execute("SET LOCAL ROLE huahai_farm_water_read_owner")
        assert c.execute("SELECT farm.can_read_unit(%s)", (ids["ub"],)).fetchone()[0]


def test_iam_sql_and_rls_match_projection_but_do_not_grant_platform_or_other_company_actions(scene):
    ids = scene.ids
    assert scene.iam("sensor.update", ids["org"], ids["b"]) == ids["boss_iam"]
    assert scene.iam("station.read", ids["org"], ids["b"], read_station=True)["station_id"] == ids["b"]
    for action, org in [("sensor.update", ids["other"]), ("metric.change", ids["org"])]:
        with pytest.raises(psycopg.errors.RaiseException):
            scene.iam(action, org)


def test_revoking_highest_restores_original_scope_and_business_limits(scene):
    ids = scene.ids
    with scene.owner() as c:
        c.execute("UPDATE iam.company_permission_owners SET state='REVOKED' WHERE organization_id=%s AND user_id=%s", (ids["org"], ids["boss_iam"]))
    assert not set(scene.run("boss", lambda tx: sorted(tx.permissions()))) & OWNER_ONLY
    with pytest.raises(FarmError):
        scene.run("boss", lambda tx: tx.resource("unit", ids["ub"]))
    with pytest.raises(psycopg.errors.RaiseException):
        scene.iam("sensor.update", ids["org"], ids["b"])
