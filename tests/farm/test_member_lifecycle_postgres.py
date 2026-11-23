"""只写独立克隆库中新建公司的成员授权。"""

import hashlib
from uuid import uuid4

import psycopg
import pytest
from member_lifecycle_scene import rejoin_scene as rejoin_scene  # noqa: F401
from psycopg.types.json import Jsonb
from test_company_member_access_gate_postgres import access_scene as access_scene  # noqa: F401
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


def snapshot(c, org, member):
    return c.execute(
        "SELECT permission_code,allowed FROM farm.member_permission_overrides WHERE organization_id=%s "
        "AND membership_id=%s ORDER BY permission_code",
        (org, member),
    ).fetchall()


def test_rejoin_resets_old_allow_deny_reviewers_future_scope_and_replay_preserves_new_grant(rejoin_scene):
    ids, owner_file, client, base = rejoin_scene
    body = {
        "client_command_id": str(uuid4()),
        "expected_version": 1,
        "decision": "APPROVED",
        "role_code": "FARMER",
        "reason": "按本次岗位重新加入",
    }
    path = base + "/join-requests/" + ids["request"] + "/decision"
    result = client.post(path, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["data"]["membership_id"] == ids["member"]
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert snapshot(c, ids["org"], ids["member"]) == []
        assert len(snapshot(c, ids["other_org"], ids["other_member"])) == 2
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s AND "
                "valid_from<=now() AND (valid_until IS NULL OR valid_until>now())",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            == 0
        )
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s AND "
                "valid_until=valid_from",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            == 1
        )
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s AND "
                "valid_until IS NULL",
                (ids["other_org"], ids["peer"]),
            ).fetchone()[0]
            == 1
        )
        audit = c.execute(
            "SELECT previous_grants,new_grants,member_version FROM farm.member_permission_audits WHERE "
            "organization_id=%s AND membership_id=%s ORDER BY created_at DESC LIMIT 1",
            (ids["org"], ids["member"]),
        ).fetchone()
        assert len(audit[0]) == 2 and audit[1] == [] and audit[2] == 2
        assert (
            c.execute(
                "SELECT count(*) FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s "
                "AND valid_until=valid_from",
                (ids["org"], ids["member"]),
            ).fetchone()[0]
            == 1
        )
        c.execute(
            "INSERT INTO "
            "farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) "
            "VALUES(%s,%s,'iot.alert_rules.read',true,%s)",
            (ids["org"], ids["member"], ids["user"]),
        )
        c.execute(
            "INSERT INTO farm.company_reviewers(organization_id,user_id,assigned_by) VALUES(%s,%s,%s)",
            (ids["org"], ids["peer"], ids["user"]),
        )
    replay = client.post(path, json=body)
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True, replay.text
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert len(snapshot(c, ids["org"], ids["member"])) == 1
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s AND "
                "valid_until IS NULL",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            == 1
        )


def change_status(client, path, version, status, **values):
    return client.patch(
        path,
        json={"client_command_id": str(uuid4()), "expected_version": version, "status": status, **values},
    )


def test_restore_preserves_only_post_stop_explicit_presets(rejoin_scene):
    ids, owner_file, client, base = rejoin_scene
    path = base + "/members/" + ids["member"]
    with psycopg.connect(owner_file.read_text().strip()) as c:
        c.execute(
            "UPDATE farm.company_memberships SET "
            "status='ACTIVE',role_code='COMPANY_ADMIN',scope_mode='ALL_COMPANY' WHERE membership_id=%s",
            (ids["member"],),
        )
    stopped = change_status(client, path, 1, "SUSPENDED", role_code="COMPANY_ADMIN", scope_mode="ALL_COMPANY")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["data"]["role_code"] == "FARMER"
    assert stopped.json()["data"]["scope_mode"] == "SCOPED"
    chosen = client.put(
        path + "/scopes",
        json={"client_command_id": str(uuid4()), "expected_version": 2, "scopes": [{"unit_id": ids["ub"]}]},
    )
    assert chosen.status_code == 200, chosen.text
    chosen = client.put(
        path + "/permissions",
        json={
            "client_command_id": str(uuid4()),
            "expected_version": 3,
            "grants": [{"permission_code": "iot.alert_rules.read", "allowed": True}],
        },
    )
    assert chosen.status_code == 200, chosen.text
    repeated_stop = change_status(client, path, 4, "LEFT")
    assert repeated_stop.status_code == 200, repeated_stop.text
    restored = change_status(client, path, 5, "ACTIVE")
    assert restored.status_code == 200, restored.text
    assert restored.json()["data"]["role_code"] == "FARMER"
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert snapshot(c, ids["org"], ids["member"]) == [("iot.alert_rules.read", True)]
        assert len(snapshot(c, ids["other_org"], ids["other_member"])) == 2
        active_units = c.execute(
            "SELECT unit_id::text FROM farm.member_scopes WHERE membership_id=%s AND valid_until IS NULL",
            (ids["member"],),
        ).fetchall()
        assert active_units == [(ids["ub"],)]
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s AND "
                "valid_until IS NULL",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            == 0
        )
    second_stop = change_status(client, path, 6, "SUSPENDED")
    assert second_stop.status_code == 200, second_stop.text
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert snapshot(c, ids["org"], ids["member"]) == []
        assert (
            c.execute(
                "SELECT count(*) FROM farm.member_scopes WHERE membership_id=%s AND valid_until IS NULL",
                (ids["member"],),
            ).fetchone()[0]
            == 0
        )


def test_last_highest_cannot_stop_self_and_failed_command_writes_nothing(rejoin_scene):
    ids, owner_file, client, base = rejoin_scene
    with psycopg.connect(owner_file.read_text().strip()) as c:
        member = c.execute(
            "SELECT membership_id::text FROM farm.company_memberships WHERE organization_id=%s AND "
            "user_id=%s",
            (ids["org"], ids["user"]),
        ).fetchone()[0]
    result = change_status(client, base + "/members/" + member, 1, "SUSPENDED")
    # 停用前先过公司超级管理员统一检查（SQL 011）：本人停用自己先于“最后一位”被拒绝
    assert result.status_code == 403, result.text
    assert "CANNOT_CHANGE_SELF" in result.text
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert c.execute(
            "SELECT status,version,access_reset_at FROM farm.company_memberships WHERE membership_id=%s",
            (member,),
        ).fetchone() == ("ACTIVE", 1, None)
        assert c.execute(
            "SELECT state,version FROM iam.company_permission_owners WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["boss_iam"]),
        ).fetchone() == ("ACTIVE", 1)


def renew_test_session(c, tokens, member):
    # 建旧范围会触发现有全局版本钩子；先生成该时刻真实有效的隔离登录。
    token = hashlib.sha256(uuid4().bytes).hexdigest()
    tokens["staff_iam"] = token
    c.execute(
        "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,token_hash,csrf_hash,issued_at,"
        "last_seen_at,idle_expires_at,absolute_expires_at,auth_time,mfa_assurance,user_version) "
        "SELECT %s,%s,user_id,%s,%s,now(),now(),now()+interval '1 hour',now()+interval '2 hours',"
        "now(),'TOTP',version FROM iam.admin_users WHERE user_id=%s",
        (str(uuid4()), str(uuid4()), token, token, member),
    )
    c.execute(
        "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
        "SELECT token_hash,session_id,csrf_hash,issued_at FROM iam.admin_sessions WHERE token_hash=%s",
        (token,),
    )


def test_reset_linked_highest_revokes_only_company_and_resumption_does_not_reappoint(
    access_scene, rejoin_scene
):
    ids, tokens, connect, authorize = access_scene
    _, _, client, base = rejoin_scene
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (ids["member"],)
        )
        for company in (ids["org"], ids["other_org"]):
            c.execute(
                "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
                "VALUES(%s,%s,'ACTIVE',%s)",
                (company, ids["staff_iam"], ids["boss_iam"]),
            )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until) "
            "VALUES(%s,%s,now()+interval '1 day',now()+interval '2 days')",
            (ids["staff_iam"], ids["a"]),
        )
        # 历史导入的范围行可能存在，但还没有持久标志；关旧范围不能更新该全局用户。
        c.execute(
            "UPDATE iam.admin_users SET station_scope_restricted=false WHERE user_id=%s",
            (ids["staff_iam"],),
        )
        renew_test_session(c, tokens, ids["staff_iam"])
    assert authorize("staff_iam", ids["other_org"]) == ids["staff_iam"]
    path = base + "/members/" + ids["member"]
    stopped = change_status(client, path, 1, "LEFT")
    assert stopped.status_code == 200, stopped.text
    restored = change_status(client, path, 2, "ACTIVE")
    assert restored.status_code == 200, restored.text
    assert authorize("staff_iam", ids["other_org"]) == ids["staff_iam"]
    with connect() as c:
        assert c.execute(
            "SELECT state,version FROM iam.company_permission_owners WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["staff_iam"]),
        ).fetchone() == ("REVOKED", 2)
        assert c.execute(
            "SELECT state,version FROM iam.company_permission_owners WHERE organization_id=%s AND user_id=%s",
            (ids["other_org"], ids["staff_iam"]),
        ).fetchone() == ("ACTIVE", 1)
        assert c.execute(
            "SELECT valid_from=valid_until FROM iam.user_station_scopes WHERE user_id=%s AND station_id=%s",
            (ids["staff_iam"], ids["a"]),
        ).fetchone() == (True,)


def test_stopped_linked_member_is_listed_for_new_grants_and_uses_same_pond_on_restore(
    access_scene, rejoin_scene
):
    ids, tokens, connect, authorize = access_scene
    _, _, client, base = rejoin_scene
    another_pond = str(uuid4())
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (ids["member"],)
        )
        c.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','同基地另一塘')",
            (another_pond, ids["org"], ids["a"], ids["ga"]),
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until) "
            "VALUES(%s,%s,now()-interval '1 day',now()+interval '2 days')",
            (ids["staff_iam"], ids["b"]),
        )
        renew_test_session(c, tokens, ids["staff_iam"])
    path = base + "/members/" + ids["member"]
    stopped = change_status(client, path, 1, "SUSPENDED")
    assert stopped.status_code == 200, stopped.text
    preset = client.put(
        path + "/scopes",
        json={"client_command_id": str(uuid4()), "expected_version": 2, "scopes": [{"unit_id": ids["ua"]}]},
    )
    assert preset.status_code == 200, preset.text
    grants = [
        {"permission_code": code, "allowed": True}
        for code in (
            "surface.backend.access",
            "surface.screen.access",
            "station:read",
            "screen:read",
            "gateway:read",
        )
    ]
    with connect() as c:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.execute(
            "SELECT iam.authorize_request(%s,'function.permissions.manage',%s,NULL)",
            (tokens["platform_iam"], ids["org"]),
        )
        rows = c.execute("SELECT admin_rpc.list_function_users(%s,NULL,100)", (ids["org"],)).fetchone()[0]
        assert any(row["user_id"] == ids["staff_iam"] for row in rows)
        c.execute(
            "SELECT admin_rpc.set_function_permissions(%s,%s,1,%s,'BACKEND_AND_SCREEN',%s,%s)",
            (ids["staff_iam"], ids["org"], Jsonb(grants), "新岗位明确授权", str(uuid4())),
        )
    with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"):
        authorize("staff_iam", ids["org"])
    assert authorize("staff_iam", ids["other_org"]) == ids["staff_iam"]
    restored = change_status(client, path, 3, "ACTIVE")
    assert restored.status_code == 200, restored.text

    with connect() as c:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.execute(
            "SELECT iam.authorize_request(%s,'gateway.read',%s,%s)",
            (tokens["staff_iam"], ids["org"], ids["a"]),
        )
        options = c.execute("SELECT admin_rpc.pond_options(%s,'gateway.read')", (ids["a"],)).fetchone()[0]
        assert [row["unit_id"] for row in options["items"]] == [ids["ua"]]
        with pytest.raises(psycopg.errors.RaiseException, match="FUNCTION_FORBIDDEN"), c.transaction():
            c.execute(
                "SELECT iam.authorize_request(%s,'sensor.read',%s,%s)",
                (tokens["staff_iam"], ids["org"], ids["a"]),
            )
        with pytest.raises(psycopg.errors.RaiseException, match="SCOPE_FORBIDDEN"), c.transaction():
            c.execute(
                "SELECT iam.authorize_request(%s,'gateway.read',%s,%s)",
                (tokens["staff_iam"], ids["org"], ids["b"]),
            )
    with connect() as c:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        c.execute(
            "SELECT iam.authorize_request(%s,'screen.read',%s,%s)",
            (tokens["staff_iam"], ids["org"], ids["a"]),
        )
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"), c.transaction():
            c.execute("SELECT admin_rpc.screen_channels(%s)", (ids["a"],))


def test_serializable_admin_write_cannot_use_pre_stop_membership_snapshot(access_scene, rejoin_scene):
    ids, tokens, connect, _ = access_scene
    _, _, client, base = rejoin_scene
    with connect() as setup:
        setup.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (ids["member"],)
        )
    with connect() as pending:
        pending.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        pending.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        pending.execute(
            "SELECT iam.authorize_request(%s,'station.read',%s,NULL)",
            (tokens["staff_iam"], ids["org"]),
        )
        stopped = change_status(client, base + "/members/" + ids["member"], 1, "SUSPENDED")
        assert stopped.status_code == 200, stopped.text
        with pytest.raises(psycopg.errors.SerializationFailure), pending.transaction():
            pending.execute("SELECT admin_rpc.member_write_fence(%s,'station.read')", (ids["org"],))


def test_rejoin_without_role_uses_post_stop_preset_but_cannot_replay_as_explicit_farmer(rejoin_scene):
    ids, owner_file, client, base = rejoin_scene
    path = base + "/members/" + ids["member"]
    preset = change_status(client, path, 1, "LEFT", role_code="MANAGER")
    assert preset.status_code == 200, preset.text
    request = {
        "client_command_id": str(uuid4()),
        "expected_version": 1,
        "decision": "APPROVED",
        "reason": "恢复新岗位",
    }
    approve_path = base + "/join-requests/" + ids["request"] + "/decision"
    approved = client.post(approve_path, json=request)
    assert approved.status_code == 200, approved.text
    assert client.post(approve_path, json=request).json()["data"]["replayed"] is True
    changed = client.post(approve_path, json={**request, "role_code": "FARMER"})
    assert changed.status_code == 409 and "COMMAND_PAYLOAD_CONFLICT" in changed.text
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert c.execute(
            "SELECT role_code,status FROM farm.company_memberships WHERE membership_id=%s",
            (ids["member"],),
        ).fetchone() == ("MANAGER", "ACTIVE")


def test_only_real_pond_edit_replaces_legacy_ceiling_and_deferred_actions_require_whole_base(
    access_scene, rejoin_scene
):
    ids, tokens, connect, _ = access_scene
    _, _, client, base = rejoin_scene
    warehouse = str(uuid4())
    staff, org, station = ids["staff_iam"], ids["org"], ids["a"]
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s", (ids["member"],)
        )
        c.execute(
            "UPDATE farm.member_scopes SET valid_until=valid_from WHERE membership_id=%s", (ids["member"],)
        )
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) "
            "VALUES(%s,%s,%s,%s)",
            (org, ids["member"], ids["ua"], ids["user"]),
        )
        c.execute(
            "INSERT INTO farm.warehouses(warehouse_id,organization_id,warehouse_type,name) "
            "VALUES(%s,%s,'COMPANY','本地验收仓库')",
            (warehouse, org),
        )
        c.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id) VALUES(%s,%s)",
            (staff, ids["b"]),
        )
        renew_test_session(c, tokens, staff)

    def readings():
        with connect() as c:
            marker = c.execute(
                "SELECT pond_scope_confirmed_at IS NOT NULL FROM farm.company_memberships "
                "WHERE membership_id=%s",
                (ids["member"],),
            ).fetchone()[0]
            base_entry = c.execute(
                "SELECT iam.linked_member_station_scope(%s,%s,%s,false)", (staff, org, station)
            ).fetchone()[0]
            deferred = c.execute(
                "SELECT iam.function_action_eligible(%s,%s,%s,'station:read',ARRAY['VIEWER'])",
                (staff, org, station),
            ).fetchone()[0]
            return marker, base_entry, deferred

    def set_scopes(version, scopes):
        saved = client.put(
            base + "/members/" + ids["member"] + "/scopes",
            json={"client_command_id": str(uuid4()), "expected_version": version, "scopes": scopes},
        )
        assert saved.status_code == 200, saved.text

    assert readings() == (False, False, False)
    pond = {"unit_id": ids["ua"]}
    store = {"warehouse_id": warehouse}
    set_scopes(1, [pond])
    assert readings() == (False, False, False)
    set_scopes(2, [pond, store])
    assert readings() == (False, False, False)
    set_scopes(3, [{**pond, "valid_until": "2090-01-01T00:00:00Z"}, store])
    assert readings() == (True, True, False)

    def station_projection():
        with connect() as c:
            c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
            c.execute(
                "SELECT iam.authorize_request(%s,'station.read',%s,%s)", (tokens["staff_iam"], org, station)
            )
            return (
                c.execute("SELECT admin_rpc.get_station(%s)", (station,)).fetchone()[0],
                c.execute("SELECT admin_rpc.list_stations()").fetchone()[0],
            )

    summary, listed = station_projection()
    assert summary["selection_only"] is True and listed == [summary]
    totals = {"gateway_count", "sensor_count", "batch_count"}
    assert not totals.intersection(summary)
    with connect() as c:
        c.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (org, staff, ids["boss_iam"]),
        )
        assert c.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'station:read',ARRAY['VIEWER'])",
            (staff, org, station),
        ).fetchone()[0]
        assert not c.execute(
            "SELECT iam.company_full_access_active(%s,%s)", (staff, ids["other_org"])
        ).fetchone()[0]
        c.execute(
            "UPDATE iam.company_permission_owners SET state='REVOKED',version=version+1 "
            "WHERE organization_id=%s AND user_id=%s",
            (org, staff),
        )
    assert readings() == (True, True, False)
    set_scopes(4, [{"station_id": station}, store])
    assert readings() == (True, True, True)
    summary, listed = station_projection()
    assert "selection_only" not in summary and listed == [summary]
    assert totals <= summary.keys()
    with connect() as c:
        assert c.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'station:read',ARRAY['PLATFORM_SUPER_ADMIN'])",
            (ids["platform_iam"], org, station),
        ).fetchone()[0]
        assert c.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'station:read',ARRAY['VIEWER'])",
            (ids["legacy_iam"], org, station),
        ).fetchone()[0]


def test_explicit_update_grants_do_not_regain_create_after_access_reset(access_scene):
    ids, tokens, connect, _ = access_scene
    with connect() as c:
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE',scope_mode='ALL_COMPANY' "
            "WHERE membership_id=%s",
            (ids["member"],),
        )
        grants = [
            {"permission_code": code, "allowed": True}
            for code in ("surface.backend.access", "gateway:update", "sensor:update")
        ]
        c.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,version,updated_by,"
            "inherit_role_permissions,grants) VALUES(%s,%s,1,%s,false,%s)",
            (ids["staff_iam"], ids["org"], ids["boss_iam"], Jsonb(grants)),
        )
        assert c.execute(
            "SELECT iam.function_override(%s,%s,'gateway:update'),"
            "iam.function_override(%s,%s,'sensor:update')",
            (ids["staff_iam"], ids["org"], ids["staff_iam"], ids["org"]),
        ).fetchone() == (True, True)
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        for action in ("gateway.create", "sensor.create"):
            with pytest.raises(psycopg.errors.RaiseException, match="FUNCTION_FORBIDDEN"), c.transaction():
                c.execute(
                    "SELECT iam.authorize_request(%s,%s,%s,NULL)", (tokens["staff_iam"], action, ids["org"])
                )
