"""显式克隆库：真实IAM授权／事务票的A拒绝、B保留及旧无成员兼容。"""

import hashlib
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from member_lifecycle_scene import rejoin_scene as rejoin_scene  # noqa: F401
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401

from huahai_iot_farm.repository import FarmError, PostgresFarmRepository


@pytest.fixture
def access_scene(rejoin_scene):
    ids, owner_file, _, _ = rejoin_scene
    ids.update(
        staff_iam=str(uuid4()),
        legacy_iam=str(uuid4()),
        platform_iam=str(uuid4()),
        other_station=str(uuid4()),
    )
    tokens = {}
    with psycopg.connect(owner_file.read_text().strip()) as c:
        for key, role in (
            ("staff_iam", "VIEWER"),
            ("legacy_iam", "VIEWER"),
            ("platform_iam", "PLATFORM_SUPER_ADMIN"),
        ):
            user = ids[key]
            token = hashlib.sha256(os.urandom(32)).hexdigest()
            tokens[key] = token
            c.execute(
                "INSERT INTO "
                "iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,'隔离权限测试','$argon2id$test-only','ACTIVE','ENROLLED')",
                (user, "member-access-" + user),
            )
            c.execute(
                "INSERT INTO "
                "iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'test-only',now())",
                (user, b"x" * 32),
            )
            c.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                "WHERE role_code=%s",
                (user, role),
            )
            for company in (ids["org"], ids["other_org"]):
                c.execute(
                    "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                    (user, company),
                )
            c.execute(
                "INSERT INTO "
                "iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,iss"
                "ued_at,last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance,"
                "user_version) SELECT %s,%s,user_id,%s,%s,now(),now(),now()+interval '1 "
                "hour',now()+interval '2 hours',now(),'TOTP',version FROM iam.admin_users WHERE "
                "user_id=%s",
                (str(uuid4()), str(uuid4()), token, token, user),
            )
            c.execute(
                "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
                "SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions WHERE "
                "token_hash=%s",
                (token,),
            )
        c.execute(
            "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s",
            (ids["staff_iam"], ids["peer"]),
        )
        platform_user = str(uuid4())
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) "
            "VALUES(%s,'平台合成人员',%s)",
            (platform_user, ids["platform_iam"]),
        )
        c.execute(
            "INSERT INTO "
            "farm.company_memberships(organization_id,user_id,role_code,scope_mode,status) "
            "VALUES(%s,%s,'FARMER','SCOPED','LEFT')",
            (ids["org"], platform_user),
        )
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'其他公司验收基地','AQUACULTURE')",
            (ids["other_station"], ids["other_org"], "member-access-" + ids["other_station"]),
        )
        c.execute(
            "UPDATE iot.stations SET "
            "status='ACTIVE',source_type='TEST_GENERATOR',data_truth='TEST_ONLY' WHERE "
            "station_id=%s",
            (ids["other_station"],),
        )

    def connect():
        return psycopg.connect(owner_file.read_text().strip())

    def authorize(key, org, action="station.read"):
        # 模拟真实数据库登录角色及既有已登记测试会话，不代表真人MFA验收。
        with connect() as c:
            c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
            return str(
                c.execute(
                    "SELECT iam.authorize_request(%s,%s,%s,NULL)", (tokens[key], action, org)
                ).fetchone()[0]
            )

    return ids, tokens, connect, authorize


@pytest.mark.parametrize("action", ["station.read", "surface.backend.access", "surface.screen.access"])
def test_inactive_a_blocks_new_backend_screen_and_data_auth_b_same_session_survives(access_scene, action):
    ids, _, _, authorize = access_scene
    assert authorize("staff_iam", ids["other_org"], action) == ids["staff_iam"]
    with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
        authorize("staff_iam", ids["org"], action)
    assert authorize("staff_iam", ids["other_org"], action) == ids["staff_iam"]


def test_existing_cap_rechecks_company_and_org_null_directory_rows_after_stop(access_scene):
    ids, tokens, connect, _ = access_scene
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE',scope_mode='ALL_COMPANY' "
            "WHERE membership_id=%s", (ids["member"],)
        )
    with connect() as c:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.execute("SELECT iam.authorize_request(%s,'station.read',NULL,NULL)", (tokens["staff_iam"],))
        before = c.execute("SELECT admin_rpc.list_stations()").fetchone()[0]
        assert {ids["a"], ids["b"], ids["other_station"]} <= {row["station_id"] for row in before}
        with connect() as changed:
            changed.execute(
                "UPDATE farm.company_memberships SET status='SUSPENDED' WHERE membership_id=%s",
                (ids["member"],),
            )
        after = c.execute("SELECT admin_rpc.list_stations()").fetchone()[0]
        assert ids["a"] not in {row["station_id"] for row in after}
        assert ids["b"] not in {row["station_id"] for row in after}
        assert ids["other_station"] in {row["station_id"] for row in after}
        assert c.execute("SELECT admin_rpc.get_station(%s)", (ids["a"],)).fetchone()[0] is None
        assert (
            c.execute("SELECT admin_rpc.get_station(%s)", (ids["other_station"],)).fetchone()[0]["station_id"]
            == ids["other_station"]
        )
    with connect() as c:
        assert not c.execute(
            "SELECT iam.function_action_eligible(%s,%s,NULL,'station:read',ARRAY['VIEWER'])",
            (ids["staff_iam"], ids["org"]),
        ).fetchone()[0]
        assert c.execute(
            "SELECT iam.function_action_eligible(%s,%s,NULL,'station:read',ARRAY['VIEWER'])",
            (ids["staff_iam"], ids["other_org"]),
        ).fetchone()[0]


def test_no_farm_relation_keeps_old_iam_and_real_platform_role_keeps_exemption(access_scene):
    ids, _, _, authorize = access_scene
    assert authorize("legacy_iam", ids["org"]) == ids["legacy_iam"]
    assert authorize("platform_iam", ids["org"]) == ids["platform_iam"]


def test_inactive_highest_cannot_synthesize_active_farm_membership(access_scene):
    ids, _, connect, _ = access_scene
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='LEFT' WHERE user_id=%s AND organization_id=%s",
            (ids["user"], ids["org"]),
        )
        assert not c.execute(
            "SELECT iam.company_permission_owner_active(%s,%s)", (ids["boss_iam"], ids["org"])
        ).fetchone()[0]
    runtime = Path(os.environ["HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]).read_text().strip()
    repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))
    with pytest.raises(FarmError) as error:
        repo.run(ids["user"], ids["org"], lambda tx: tx.membership())
    assert error.value.status == 403


def test_inactive_new_function_preset_does_not_enable_access_before_resume(access_scene):
    from psycopg.types.json import Jsonb

    ids, _, connect, authorize = access_scene
    with connect() as c:
        c.execute(
            "INSERT INTO iam.function_permission_sets "
            "(user_id,organization_id,surface_mode,grants,updated_by) "
            "VALUES(%s,%s,'BACKEND_AND_SCREEN',%s,%s)",
            (
                ids["staff_iam"],
                ids["org"],
                Jsonb(
                    [
                        {"permission_code": "sensor:update", "allowed": True},
                        {"permission_code": "surface.backend.access", "allowed": True},
                        {"permission_code": "surface.screen.access", "allowed": True},
                    ]
                ),
                ids["boss_iam"],
            ),
        )
    with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
        authorize("staff_iam", ids["org"], "sensor.update")
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (ids["member"],)
        )
    assert authorize("staff_iam", ids["org"], "sensor.update") == ids["staff_iam"]


def test_auditor_global_read_does_not_bypass_explicit_company_stop(access_scene):
    ids, _, connect, authorize = access_scene
    with connect() as c:
        c.execute(
            "UPDATE iam.user_roles SET valid_until=clock_timestamp() WHERE user_id=%s AND "
            "valid_until IS NULL",
            (ids["staff_iam"],),
        )
        c.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles WHERE "
            "role_code='AUDITOR'",
            (ids["staff_iam"],),
        )
    with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
        authorize("staff_iam", ids["org"])
    assert authorize("staff_iam", ids["other_org"]) == ids["staff_iam"]


def test_internal_gate_does_not_grant_member_table_or_helper_to_login_role(access_scene):
    _, _, connect, _ = access_scene
    with connect() as c:
        assert not c.execute(
            "SELECT has_table_privilege('huahai_admin_login','farm.company_memberships','SELECT')"
        ).fetchone()[0]
        assert not c.execute(
            "SELECT "
            "has_function_privilege('huahai_admin_login','iam.company_member_access_allowed(uuid,"
            "uuid)','EXECUTE')"
        ).fetchone()[0]
        assert c.execute(
            "SELECT relforcerowsecurity FROM pg_class WHERE oid='farm.company_memberships'::regclass"
        ).fetchone()[0]


def test_highest_without_any_farm_membership_keeps_legacy_bridge(access_scene):
    ids, _, connect, _ = access_scene
    user = str(uuid4())
    with connect() as c:
        c.execute(
            "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) "
            "VALUES(%s,'尚未建立农事成员的既有最高人员',%s)",
            (user, ids["legacy_iam"]),
        )
        c.execute(
            "INSERT INTO "
            "iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (ids["org"], ids["legacy_iam"], ids["boss_iam"]),
        )
    runtime = Path(os.environ["HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]).read_text().strip()
    repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))
    result = repo.run(user, ids["org"], lambda tx: tx.membership())
    assert result["role_code"] == "PERMISSION_OWNER" and result["status"] == "ACTIVE"


def test_normal_member_patch_stops_a_but_keeps_b_session(access_scene, rejoin_scene):
    ids, _, connect, authorize = access_scene
    _, _, client, base = rejoin_scene
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (ids["member"],)
        )
    assert authorize("staff_iam", ids["org"]) == ids["staff_iam"]
    result = client.patch(
        base + "/members/" + ids["member"],
        json={"client_command_id": str(uuid4()), "expected_version": 1, "status": "SUSPENDED"},
    )
    assert result.status_code == 200, result.text
    assert result.json()["data"]["status"] == "SUSPENDED"
    with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
        authorize("staff_iam", ids["org"])
    assert authorize("staff_iam", ids["other_org"]) == ids["staff_iam"]
