"""真实静态档案API/SQL回归；仅父任务一次性审计库，无长期库回退。"""

from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from test_pond_maps_postgres import (
    cmd,
    data,
    expire_scope,
    guarded_connections,
    iam_client,
    isolated_scene,  # noqa: F401
    maps_scene,  # noqa: F401
)

from huahai_iot_farm import models as m
from huahai_iot_farm import unit_profiles as profiles
from huahai_iot_farm.repository import Tx, digest


@pytest.fixture
def profile_scene(request):
    guarded_connections()  # 必须在任何旧fixture的日常库fallback之前。
    return request.getfixturevalue("maps_scene")


def url(s, unit=None):
    return s.base + "/units/" + (unit or s.ids["ua"])


def get(s, unit=None, http=None):
    return data((http or s.admin).get(url(s, unit)))


def history(s, unit=None):
    with s.owner() as connection:
        connection.row_factory = dict_row
        return connection.execute(
            "SELECT * FROM farm.unit_profile_revisions WHERE organization_id=%s AND unit_id=%s "
            "ORDER BY unit_version",
            (s.ids["org"], unit or s.ids["ua"]),
        ).fetchall()


def receipt_count(s, command):
    with s.owner() as connection:
        return connection.execute(
            "SELECT count(*) FROM farm.command_receipts WHERE organization_id=%s AND actor_id=%s "
            "AND client_command_id=%s",
            (s.ids["org"], s.ids["user"], command["client_command_id"]),
        ).fetchone()[0]


def scope(s, user, *, unit=None, group=None):
    assert (unit is None) != (group is None)
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,group_id,granted_by) "
            "SELECT %s,membership_id,%s,%s,%s FROM farm.company_memberships "
            "WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], unit, group, s.ids["user"], s.ids["org"], user),
        )


def foreign_profile(s):
    """真正存在的另一随机公司档案及真实新API历史，非随机不存在ID。"""
    org, base, group, unit = [str(uuid4()) for _ in range(4)]
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.organizations(organization_id,name,status,source_type,data_truth) "
            "VALUES(%s,'隔离静态档案公司','INACTIVE','TEST_GENERATOR','TEST_ONLY')",
            (org,),
        )
        connection.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        connection.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,status,"
            "source_type,data_truth) VALUES(%s,%s,%s,'隔离静态基地','AQUACULTURE','INACTIVE',"
            "'TEST_GENERATOR','TEST_ONLY')",
            (base, org, "PROFILE-" + base),
        )
        connection.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (base,))
        connection.execute(
            "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) "
            "VALUES(%s,%s,%s,'隔离静态组')",
            (group, org, base),
        )
        connection.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','隔离静态塘')",
            (unit, org, base, group),
        )
        connection.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')",
            (org, s.ids["user"]),
        )
    with s.client(organization=org) as http:
        endpoint = s.base.replace(s.ids["org"], org) + "/units/" + unit
        data(http.patch(endpoint, json=cmd(expected_version=1, name="另一公司已改名")))
        assert len(data(http.get(endpoint + "/profile-history"))["items"]) == 1
    return org, unit


def test_static_correction_is_whitelisted_cas_atomic_and_one_receipt_history(profile_scene):
    s = profile_scene
    before = get(s)
    assert set(before) == set(profiles.STATIC_FIELDS) | {"code_aliases"}
    assert (
        not {"quantity", "cycles", "current_cycle", "source_batches", "daily_totals", "telemetry"}
        & before.keys()
    )
    command = cmd(
        expected_version=before["version"],
        code="0008",
        area_value="3.125",
        area_unit="公顷",
        reason="人工实测编号与面积",
    )
    changed = data(s.admin.patch(url(s), json=command))
    assert changed["code"] == "0008" and changed["area_value"] == "3.125"
    assert changed["area_unit"] == "公顷" and changed["unit_id"] == before["unit_id"]
    assert changed["version"] == before["version"] + 1 and changed["updated_at"] > before["updated_at"]
    rows = history(s)
    assert len(rows) == receipt_count(s, command) == 1
    row = rows[0]
    assert row["actor_id"] == UUID(s.ids["user"]) and row["client_command_id"] == UUID(
        command["client_command_id"]
    )
    assert row["previous_unit_version"] == before["version"] and row["unit_version"] == changed["version"]
    assert row["before_value"] == {key: before[key] for key in profiles.STATIC_FIELDS}
    assert row["after_value"] == {key: changed[key] for key in profiles.STATIC_FIELDS}
    assert row["reason"] == command["reason"]
    replay = data(s.admin.patch(url(s), json=command))
    assert replay == {**changed, "replayed": True} and len(history(s)) == 1
    stale = cmd(expected_version=before["version"], name="不能覆盖当前档案")
    assert s.admin.patch(url(s), json=stale).status_code == 409 and receipt_count(s, stale) == 0
    paged = data(s.admin.get(url(s) + "/profile-history", params={"limit": 1}))
    assert paged["items"][0]["revision_id"] == str(row["revision_id"]) and paged["has_more"] is False


def test_company_unit_scope_and_revoked_action_replay_are_enforced(profile_scene):
    s = profile_scene
    body = cmd(expected_version=1, name="范围内人工改名")
    s.grant(s.ids["peer"], "structure.unit.update", True)
    assert s.peer.get(url(s)).status_code == s.peer.patch(url(s), json=body).status_code == 404
    scope(s, s.ids["peer"], unit=s.ids["ua"])
    assert data(s.peer.get(url(s)))["unit_id"] == s.ids["ua"]
    changed = data(s.peer.patch(url(s), json=body))
    assert changed["version"] == 2
    assert s.peer.get(url(s, s.ids["ub"])).status_code == 404
    s.grant(s.ids["peer"], "structure.unit.update", False)
    assert s.peer.patch(url(s), json=body).status_code == 403 and len(history(s)) == 1
    s.grant(s.ids["peer"], "structure.unit.read", False)
    assert s.peer.get(url(s)).status_code == s.peer.get(url(s) + "/profile-history").status_code == 403
    _, foreign = foreign_profile(s)
    assert s.admin.get(url(s, foreign)).status_code == 404
    assert s.admin.get(url(s, foreign) + "/profile-history").status_code == 404
    assert s.admin.patch(url(s, foreign), json=cmd(expected_version=2, name="越界")).status_code == 404
    assert (
        s.service.repository.run(
            s.ids["user"],
            s.ids["org"],
            lambda tx: tx.all(
                "SELECT revision_id FROM farm.unit_profile_revisions WHERE unit_id=%s", (foreign,)
            ),
        )
        == []
    )


def test_invalid_area_pairs_zero_and_nonpond_extensions_never_change_rows(profile_scene):
    s = profile_scene
    before = get(s)
    for changes in (
        {"area_value": "0", "area_unit": "亩"},
        {"area_value": "1"},
        {"area_unit": "亩"},
        {"area_value": None, "area_unit": None},
    ):
        command = cmd(expected_version=1, reason="拒绝不完整面积", **changes)
        assert s.admin.patch(url(s), json=command).status_code == 422
        assert receipt_count(s, command) == 0
    assert get(s) == before and history(s) == []
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.production_units SET unit_type='COOP' WHERE unit_id=%s", (s.ids["ua"],)
        )
    before = get(s)
    for changes in ({"code": "009"}, {"area_value": "3", "area_unit": "亩"}):
        command = cmd(expected_version=1, reason="塘字段不得改其他类型", **changes)
        assert s.admin.patch(url(s), json=command).status_code == 422 and receipt_count(s, command) == 0
    assert get(s) == before and history(s) == []
    assert (
        data(s.admin.patch(url(s), json=cmd(expected_version=1, name="鸡舍原有改名功能")))["unit_type"]
        == "COOP"
    )


def linked_digest(s):
    with s.owner() as connection:
        values = {}
        for table in ("unit_cycles", "unit_point_bindings", "unit_geometry_versions"):
            values[table] = connection.execute(
                f"SELECT to_jsonb(t) FROM farm.{table} t WHERE unit_id=%s ORDER BY to_jsonb(t)::text",
                (s.ids["ua"],),
            ).fetchall()
        for table in ("production_event_lines", "unit_quantity_entries", "cycle_batch_links"):
            values[table] = connection.execute(
                f"SELECT to_jsonb(t) FROM farm.{table} t JOIN farm.unit_cycles c USING(cycle_id) "
                "WHERE c.unit_id=%s ORDER BY to_jsonb(t)::text",
                (s.ids["ua"],),
            ).fetchall()
        assert values["unit_cycles"] and values["unit_point_bindings"] and values["unit_quantity_entries"]
    return digest(values)


def test_soft_stop_restore_keeps_same_id_code_occupied_and_production_point_facts(profile_scene):
    s = profile_scene
    _, operator, _ = iam_client(s)
    point = str(uuid4())
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, s.ids["a"], "隔离静态测点", operator),
        )
    data(
        s.admin.post(url(s) + "/point-bindings", json=cmd(point_id=point, valid_from="2026-01-01T00:00:00Z"))
    )
    initial = data(
        s.admin.patch(
            url(s),
            json=cmd(expected_version=1, code="001", area_value="2.5", area_unit="亩", reason="初次核对"),
        )
    )
    other = data(
        s.admin.post(
            s.base + "/units",
            json=cmd(
                group_id=s.ids["ga"],
                unit_type="POND",
                name="另一口塘",
                code="002",
                area_value="2",
                area_unit="亩",
            ),
        ),
        201,
    )
    before = linked_digest(s)
    stopped = data(
        s.admin.patch(
            url(s), json=cmd(expected_version=initial["version"], status="INACTIVE", reason="暂时停用")
        )
    )
    assert (
        stopped["unit_id"] == initial["unit_id"]
        and stopped["code"] == "001"
        and stopped["status"] == "INACTIVE"
    )
    collision = cmd(expected_version=1, code="001", reason="停用编号仍占用")
    assert s.admin.patch(url(s, other["unit_id"]), json=collision).status_code == 409
    assert history(s, other["unit_id"]) == [] and receipt_count(s, collision) == 0
    assert get(s, other["unit_id"])["code"] == "002" and get(s, other["unit_id"])["version"] == 1
    restored = data(
        s.admin.patch(
            url(s), json=cmd(expected_version=stopped["version"], status="ACTIVE", reason="恢复使用")
        )
    )
    assert (
        restored["unit_id"] == initial["unit_id"]
        and restored["code"] == "001"
        and restored["status"] == "ACTIVE"
    )
    assert linked_digest(s) == before and len(history(s)) == 3


def test_real_history_check_failure_rolls_back_unit_and_command_receipt(profile_scene, monkeypatch):
    s = profile_scene
    before, original = get(s), Tx.insert

    def invalid_history(tx, table, values):
        if table == "unit_profile_revisions":
            # 在真实UPDATE之后触发真实SQL CHECK失败，验证同连接的完整事务回滚。
            values = {**values, "unit_version": values["unit_version"] + 1}
        return original(tx, table, values)

    monkeypatch.setattr(Tx, "insert", invalid_history)
    command = cmd(expected_version=1, code="009", reason="隔离SQL故障注入")
    response = s.admin.patch(url(s), json=command)
    assert response.status_code == 422 and response.json()["error"]["reason_code"] == "VALIDATION_FAILED"
    assert get(s) == before and history(s) == [] and receipt_count(s, command) == 0


def test_profile_history_is_immutable_to_runtime_and_owner(profile_scene):
    s = profile_scene
    data(s.admin.patch(url(s), json=cmd(expected_version=1, name="已留历史的新名")))
    before = history(s)
    for sql in (
        "UPDATE farm.unit_profile_revisions SET reason='rewrite' WHERE unit_id=%s",
        "DELETE FROM farm.unit_profile_revisions WHERE unit_id=%s",
    ):
        with pytest.raises(psycopg.Error):
            s.service.repository.run(
                s.ids["user"], s.ids["org"], lambda tx, query=sql: tx.execute(query, (s.ids["ua"],))
            )
        with pytest.raises(psycopg.Error), s.owner() as connection:
            connection.execute(sql, (s.ids["ua"],))
    assert history(s) == before


def test_actual_legacy_metadata_receipt_replays_through_new_handler_without_history(profile_scene):
    s = profile_scene
    body = m.MetadataPatch(
        client_command_id=uuid4(), expected_version=1, name="旧客户端已保存", status="INACTIVE"
    )

    def legacy(tx):
        tx.resource("unit", s.ids["ua"])
        return tx.command(
            f"patch:production_units:{s.ids['ua']}",
            body,
            lambda: tx.one(
                "UPDATE farm.production_units SET name=coalesce(%s,name),status=coalesce(%s,status),"
                "version=version+1 "
                "WHERE organization_id=%s AND unit_id=%s AND version=%s RETURNING *",
                (body.name, body.status, tx.org, s.ids["ua"], body.expected_version),
            ),
        )

    saved = s.service.repository.run(s.ids["user"], s.ids["org"], legacy)
    assert history(s) == []
    result = data(s.admin.patch(url(s), json=body.model_dump(mode="json")))
    assert result["receipt_id"] == saved["receipt_id"] and result["replayed"] is True
    assert result["version"] == 2 and result["name"] == body.name and result["status"] == "INACTIVE"
    assert set(result) == set(profiles.STATIC_FIELDS) | {"receipt_id", "replayed"}
    assert history(s) == [] and get(s)["version"] == 2


def test_iam_auditor_needs_company_base_actions_and_parent_scope_for_profile_and_create(profile_scene):
    s = profile_scene
    http, admin, user = iam_client(s, role="AUDITOR", company=False, stations=("a",))
    with s.owner() as connection:
        connection.execute(
            "UPDATE farm.company_memberships SET role_code='FARMER',scope_mode='SCOPED',version=version+1 "
            "WHERE organization_id=%s AND user_id=%s",
            (s.ids["org"], user),
        )
    for permission in ("structure.unit.update", "structure.unit.create"):
        s.grant(user, permission, True)
    scope(s, user, unit=s.ids["ua"])
    scope(s, user, group=s.ids["ga"])
    command = cmd(
        expected_version=1, code="009", area_value="3", area_unit="亩", reason="独立功能授权且明确塘范围"
    )
    creation = cmd(
        group_id=s.ids["ga"], unit_type="POND", name="人工创建塘", code="008", area_value="2", area_unit="亩"
    )
    assert get(s, http=http)["unit_id"] == s.ids["ua"]
    assert (
        http.patch(url(s), json=command).status_code
        == http.post(s.base + "/units", json=creation).status_code
        == 403
    )
    with s.owner() as connection:
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (admin, s.ids["org"]),
        )
    changed = data(http.patch(url(s), json=command))
    assert changed["code"] == "009" and changed["version"] == 2
    assert data(http.post(s.base + "/units", json=creation), 201)["code"] == "008"
    scope(s, user, unit=s.ids["ub"])
    scope(s, user, group=s.ids["gb"])
    assert http.patch(url(s, s.ids["ub"]), json=cmd(expected_version=1, name="越基地")).status_code in {
        403,
        404,
    }
    assert http.post(
        s.base + "/units", json=cmd(group_id=s.ids["gb"], name="越基地建塘", code="007")
    ).status_code in {403, 404}
    s.grant(user, "structure.unit.update", False)
    assert http.patch(url(s), json=command).status_code == 403
    s.grant(user, "structure.unit.update", True)
    expire_scope(s, "user_organization_scopes", admin)
    assert http.patch(url(s), json=command).status_code == 403
