"""公开申请初始化/CAS/最高权限；仅显式一次性audit库，绝不seed或回填日常公司。"""

from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_stock_summary_rehearsal_postgres import rehearsal_dsns

from huahai_iot_farm import create_farm_app
from huahai_iot_farm.api import PREFIX


def command(**values):
    return {"client_command_id": str(uuid4()), **values}


def data(response, expected=200):
    assert response.status_code == expected
    return response.json()["data"]


@pytest.fixture
def directory_scene(request, tmp_path):
    owner_dsn, runtime_dsn = rehearsal_dsns()  # 必须在动态取scene前；无audit环境直接skip。
    ids, _, _, local, base, _, _ = request.getfixturevalue("isolated_scene")

    def owner():
        return psycopg.connect(owner_dsn)

    def runtime():
        return psycopg.connect(runtime_dsn)

    actors = {name: str(uuid4()) for name in ["owner", "platform"]}
    other = str(uuid4())
    with owner() as connection:
        connection.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'公开设置隔离边界公司')", (other,)
        )
        for name, actor in actors.items():
            connection.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,"
                "status,mfa_status) "
                "VALUES(%s,%s,%s,'$argon2id$synthetic-directory-only','ACTIVE','ENROLLED')",
                (actor, "directory-" + actor, "公开设置隔离" + name),
            )
            connection.execute(
                "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,confirmed_at) "
                "VALUES(%s,%s,'synthetic-directory-only',now())",
                (actor, b"x" * 32),
            )
            connection.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                "WHERE role_code=%s",
                (actor, "PLATFORM_SUPER_ADMIN" if name == "platform" else "VIEWER"),
            )
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (actors["owner"], ids["org"]),
        )
        connection.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (ids["org"], actors["owner"], actors["platform"]),
        )
        members = {}
        for name, user in [("admin", ids["user"]), ("reader", ids["peer"])]:
            member = connection.execute(
                "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (ids["org"], user),
            ).fetchone()[0]
            members[name] = str(member)
            connection.execute(
                "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,"
                "permission_code,allowed,updated_by) "
                "VALUES(%s,%s,%s,true,%s)",
                (
                    ids["org"],
                    member,
                    "company.directory.update" if name == "admin" else "company.directory.read",
                    ids["user"],
                ),
            )

    # 与现有独立IAM-owner测试相同的可信认证注入；最高资格由真实PG的MFA/公司绑定确认。
    def iam(request, write):
        name = request.headers["X-Directory-Actor"]
        return {
            "admin_user_id": actors[name],
            "platform_super_admin": name == "platform",
            "organization_ids": None if name == "platform" else [ids["org"]],
            "station_ids": None,
        }

    app = create_farm_app(runtime, private_storage_root=tmp_path / "iam", iam_authenticator=iam)
    clients = {name: TestClient(app, headers={"X-Directory-Actor": name}) for name in actors}

    def count(organization=ids["org"]):
        with owner() as connection:
            return connection.execute(
                "SELECT count(*) FROM farm.company_directory_settings WHERE organization_id=%s",
                (organization,),
            ).fetchone()[0]

    def memberships(name, organization):
        with owner() as connection:
            return connection.execute(
                "SELECT count(*) FROM farm.company_memberships m JOIN farm.business_users b USING(user_id) "
                "WHERE m.organization_id=%s AND b.linked_admin_user_id=%s",
                (organization, actors[name]),
            ).fetchone()[0]

    return SimpleNamespace(
        ids=ids,
        other=other,
        owner=owner,
        clients=clients,
        local=local,
        base=base,
        count=count,
        memberships=memberships,
        members=members,
        actors=actors,
    )


def test_owner_lazy_directory_initialization_is_read_only_until_first_cas_and_replay_is_stable(
    directory_scene,
):
    scene = directory_scene
    owner, path = scene.clients["owner"], scene.base + "/directory-settings"
    bootstrap = data(owner.get(scene.base + "/bootstrap"))
    assert bootstrap["member"]["is_company_permission_owner"] is True
    assert bootstrap["member"]["role_code"] == "PERMISSION_OWNER"
    assert scene.memberships("owner", scene.ids["org"]) == 0
    assert scene.count() == 0
    assert data(owner.get(path)) == {
        "organization_id": scene.ids["org"],
        "public_join_enabled": False,
        "public_summary": None,
        "version": 1,
    }
    assert scene.count() == 0, "读取默认设置不得偷偷初始化或打开公司申请"
    body = command(expected_version=1, public_join_enabled=True, public_summary="仅隔离公司公开申请验收")
    first = data(owner.patch(path, json=body))
    assert first["version"] == 2 and first["public_join_enabled"] is True and scene.count() == 1
    replay = data(owner.patch(path, json=body))
    assert replay["replayed"] and replay["receipt_id"] == first["receipt_id"] and replay["version"] == 2
    stale = owner.patch(
        path, json=command(expected_version=1, public_join_enabled=False, public_summary="过期版本")
    )
    assert stale.status_code == 409 and stale.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    current = data(owner.get(path))
    assert (
        current["version"] == 2
        and current["public_join_enabled"]
        and current["public_summary"] == body["public_summary"]
    )
    updated = data(
        owner.patch(
            path,
            json=command(expected_version=2, public_join_enabled=True, public_summary="保留已有行并更新简介"),
        )
    )
    assert updated["version"] == 3 and updated["public_join_enabled"] is True and scene.count() == 1
    assert current["updated_by"] == updated["updated_by"], "默认INSERT不能改写已有设置的操作者或版本"
    assert scene.memberships("owner", scene.ids["org"]) == 0


def test_only_real_company_owner_or_trusted_platform_can_write_and_ordinary_read_remains_independent(
    directory_scene,
):
    scene, ordinary = directory_scene, directory_scene.local[0]
    path = scene.base + "/directory-settings"
    bootstrap = data(ordinary.get(scene.base + "/bootstrap"))
    assert bootstrap["member"]["role_code"] == "COMPANY_ADMIN"
    assert not bootstrap["member"]["is_company_permission_owner"]
    assert "company.directory.update" not in bootstrap["member"]["permissions"]
    assert (
        next(row for row in bootstrap["permission_catalog"] if row["code"] == "company.directory.update")[
            "delegable"
        ]
        is False
    )
    assert data(ordinary.get(path))["version"] == 1
    assert data(scene.local[1].get(path))["public_join_enabled"] is False, "独立读取授权仍可生效"
    rejected = ordinary.patch(path, json=command(expected_version=1, public_join_enabled=True))
    assert rejected.status_code == 403 and scene.count() == 0
    foreign = PREFIX + "/organizations/" + scene.other + "/directory-settings"
    assert ordinary.get(foreign).status_code == 403
    assert (
        ordinary.patch(foreign, json=command(expected_version=1, public_join_enabled=True)).status_code == 403
    )
    assert (
        scene.clients["owner"]
        .patch(foreign, json=command(expected_version=1, public_join_enabled=True))
        .status_code
        == 403
    )
    assert scene.count(scene.other) == 0
    platform = scene.clients["platform"]
    assert scene.memberships("platform", scene.other) == 0
    assert data(platform.get(foreign))["version"] == 1 and scene.count(scene.other) == 0
    saved = data(
        platform.patch(
            foreign,
            json=command(
                expected_version=1, public_join_enabled=True, public_summary="平台仅操作本例隔离公司"
            ),
        )
    )
    assert saved["version"] == 2 and saved["public_join_enabled"] is True and scene.count(scene.other) == 1
    assert scene.count() == 0, "其它公司的保存不能初始化当前公司的设置"
    assert scene.memberships("platform", scene.other) == 0, "最高权限管理入口不能偷偷建立公司会员"


def test_owner_revoked_after_context_authorization_cannot_fall_back_to_company_admin_membership(
    directory_scene, monkeypatch
):
    scene = directory_scene
    client = scene.clients["owner"]
    actor = data(client.get(scene.base + "/bootstrap"))["member"]["user_id"]
    with scene.owner() as connection:
        # 留有另一位有效最高负责人，撤销当前资格不破坏“最后一位负责人”业务前提。
        connection.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (scene.actors["platform"], scene.ids["org"]),
        )
        connection.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (scene.ids["org"], scene.actors["platform"], scene.actors["owner"]),
        )
        connection.execute(
            "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
            "VALUES(%s,%s,'COMPANY_ADMIN','ALL_COMPANY')",
            (scene.ids["org"], actor),
        )
    assert scene.count() == 0
    service = client.app.state.farm_service
    original_context = service.context
    revoked = []

    def context(request, organization_id=None, write=False):
        authenticated = original_context(request, organization_id, write)
        if write and request.url.path.endswith("/directory-settings"):
            assert str(authenticated["user_id"]) == actor
            with scene.owner() as connection:
                connection.execute(
                    "UPDATE iam.company_permission_owners SET state='REVOKED',version=version+1 "
                    "WHERE organization_id=%s AND user_id=%s AND state='ACTIVE'",
                    (scene.ids["org"], scene.actors["owner"]),
                )
            revoked.append(True)
        return authenticated

    monkeypatch.setattr(service, "context", context)
    body = command(expected_version=1, public_join_enabled=True, public_summary="撤权后不得保存")
    denied = client.patch(scene.base + "/directory-settings", json=body)
    assert revoked == [True], "先通过真实最高授权，再在正式写事务前撤销资格"
    assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "SCOPE_FORBIDDEN"
    assert scene.count() == 0
    with scene.owner() as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM farm.command_receipts WHERE organization_id=%s AND actor_id=%s "
                "AND client_command_id=%s",
                (scene.ids["org"], actor, body["client_command_id"]),
            ).fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT status FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
                (scene.ids["org"], actor),
            ).fetchone()[0]
            == "ACTIVE"
        ), "拒绝来自实时最高资格复核，而不是顺手禁用普通会员"
