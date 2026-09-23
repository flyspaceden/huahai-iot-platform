"""公司大屏接入前必须通过的共享 IAM 边界回归。"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from huahai_iot_admin.iam_management import IamManagementMemoryMixin, effective_user
from huahai_iot_admin.metadata_repository import MetadataRepositoryError, WriteCommand
from huahai_iot_admin.models import AdminSession, AdminUser, SecurityAuditEvent, SystemRole
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import hash_admin_password, token_hash

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime.now(UTC)


def person(role=SystemRole.VIEWER, **changes):
    return replace(
        AdminUser(
            "person",
            "person",
            "人员",
            "unused",
            frozenset({role}),
            organization_scopes=frozenset({"company-a"}),
        ),
        **changes,
    )


def test_expired_station_scope_remains_restricted_across_repeated_resolution():
    user = person(
        station_scopes=frozenset({"base-a"}),
        station_scope_valid_until=(("base-a", NOW - timedelta(seconds=1)),),
    )
    current = effective_user(user, NOW)
    assert not current.station_scopes
    assert current.has_station_scope_limit
    assert effective_user(current, NOW).has_station_scope_limit
    assert not person().has_station_scope_limit


@pytest.mark.parametrize(
    "role", [SystemRole.AUDITOR, SystemRole.PLATFORM_SUPER_ADMIN, SystemRole.ORG_ADMIN, SystemRole.REVIEWER]
)
def test_company_admin_cannot_delegate_global_or_elevated_roles(role):
    actor = person(SystemRole.ORG_ADMIN)
    assert not IamManagementMemoryMixin._can_delegate(actor, role, frozenset({"company-a"}))


def test_company_admin_cannot_manage_cross_company_identity_or_scope_larger_than_theirs():
    actor = person(SystemRole.ORG_ADMIN, station_scopes=frozenset({"base-a"}))
    assert not IamManagementMemoryMixin._can_manage(actor, person())
    assert not IamManagementMemoryMixin._can_manage(
        actor, person(organization_scopes=frozenset({"company-a", "company-b"}))
    )
    assert not IamManagementMemoryMixin._can_manage(actor, person(SystemRole.AUDITOR))
    assert IamManagementMemoryMixin._can_manage(actor, person(station_scopes=frozenset({"base-a"})))


def test_isolation_migration_against_real_postgres():
    dsn = os.getenv("HUAI_SCREEN_IAM_TEST_DSN")
    if not dsn:
        pytest.skip("set HUAI_SCREEN_IAM_TEST_DSN to a fresh isolated huahai_screen_iam_test_ database")
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    assert conninfo_to_dict(dsn).get("dbname", "").startswith("huahai_screen_iam_test_")

    def clean(sql):
        return "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("\\"))

    with psycopg.connect(dsn, autocommit=True) as db:
        assert db.execute("SELECT to_regnamespace('iot')").fetchone()[0] is None
        db.execute(clean((ROOT / "sql/postgresql/001_schema.sql").read_text()))
        for prefix in range(4, 16):
            files = [
                p
                for p in (ROOT / "sql/postgresql/migrations").glob(f"{prefix:03d}_*.sql")
                if not p.name.endswith("_rollback.sql")
            ]
            assert len(files) == 1
            db.execute(clean(files[0].read_text()))
        migration = (ROOT / "sql/postgresql/screens/000_iam_isolation.sql").read_text()
        db.execute(migration)
        db.execute(migration)  # 同一迁移重复执行必须保留边界。
        organization, station, user_id, manager = [str(uuid4()) for _ in range(4)]
        db.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'test company')", (organization,)
        )
        db.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,'test_base','test base','CROP')",
            (station, organization),
        )
        for identifier, role in [(user_id, "VIEWER"), (manager, "ORG_ADMIN")]:
            db.execute(
                "INSERT INTO iam.admin_users"
                "(user_id,login_name,display_name,password_hash,status,mfa_status) "
                "VALUES(%s,%s,'test',%s,'ACTIVE','ENROLLED')",
                (identifier, identifier, hash_admin_password("isolated test password only!")),
            )
            db.execute(
                "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
                "WHERE role_code=%s",
                (identifier, role),
            )
            db.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                (identifier, organization),
            )
        db.execute(
            "INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until) "
            "VALUES(%s,%s,now()-interval '2 days',now()-interval '1 day')",
            (user_id, station),
        )
        assert not db.execute(
            "SELECT iam.iam_actor_can_delegate(%s,'AUDITOR',%s::uuid[],'{}',NULL,now())",
            (manager, [organization]),
        ).fetchone()[0]
        assert db.execute(
            "SELECT iam.iam_actor_can_delegate(%s,'VIEWER',%s::uuid[],'{}',NULL,now())",
            (manager, [organization]),
        ).fetchone()[0]
        app_dsn = make_conninfo(dsn, user="huahai_admin_login")
        repo = PostgresAdminRepository(connect_factory=lambda: psycopg.connect(app_dsn))
        at = datetime.now(UTC)
        version = repo.get_user(user_id).version
        session = AdminSession(
            str(uuid4()),
            str(uuid4()),
            user_id,
            version,
            token_hash("scope-test"),
            token_hash("csrf"),
            at,
            at,
            at + timedelta(minutes=10),
            at + timedelta(hours=1),
            at,
            False,
        )
        repo.create_session(session)
        resolved = repo.resolve_session(session.token_hash, at)
        assert resolved.user.has_station_scope_limit and not resolved.user.station_scopes
        assert repo.list_stations() == []
        with pytest.raises(psycopg.Error, match="retained history"):
            db.execute("DELETE FROM iam.user_station_scopes WHERE user_id=%s", (user_id,))
        repo.resolve_session(session.token_hash, at)
        assert repo.list_stations() == []
        # 同公司授权续期保留多条历史行，不能误判为多个公司。
        for identifier in (user_id, manager):
            db.execute(
                "INSERT INTO iam.user_organization_scopes(user_id,organization_id,valid_from,valid_until) "
                "VALUES(%s,%s,now()-interval '2 days',now()-interval '1 day')",
                (identifier, organization),
            )
        assert db.execute("SELECT iam.iam_actor_can_manage(%s,%s,now())", (manager, user_id)).fetchone()[0]
        # 原有固定角色不可停用；过期全局绑定不能借有效 VIEWER 权限扩大范围。
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute("UPDATE iam.roles SET status='INACTIVE' WHERE role_code='AUDITOR'")
        db.execute(
            "INSERT INTO iam.user_roles(user_id,role_id,valid_from,valid_until) "
            "SELECT %s,role_id,now()-interval '2 days',now()-interval '1 day' FROM iam.roles "
            "WHERE role_code='AUDITOR'",
            (user_id,),
        )
        resolved = repo.resolve_session(session.token_hash, at)
        assert SystemRole.AUDITOR not in resolved.user.roles
        assert repo.list_stations() == []
        with psycopg.connect(app_dsn) as app_db, pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_db.execute("SELECT * FROM iam.admin_users")
        # 审计员与公司管理员组合：全局可读，但不可借审计范围跨公司写。
        other_org, other_station = str(uuid4()), str(uuid4())
        db.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'other')", (other_org,))
        db.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,'other_base','other','CROP')",
            (other_station, other_org),
        )
        db.execute(
            "INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles "
            "WHERE role_code='AUDITOR'",
            (manager,),
        )
        manager_session = replace(
            session,
            session_id=str(uuid4()),
            family_id=str(uuid4()),
            user_id=manager,
            user_version=repo.get_user(manager).version,
            token_hash=token_hash("manager-test"),
            mfa_assurance=True,
        )
        repo.create_session(manager_session)
        repo.resolve_session(manager_session.token_hash, at)
        assert other_station in {s.station_id for s in repo.list_stations()}
        with pytest.raises(MetadataRepositoryError) as forbidden:
            repo._protected_rpc(
                "station.update",
                "SELECT true",
                organization_id=other_org,
                station_id=other_station,
                write=True,
            )
        assert forbidden.value.reason_code == "SCOPE_FORBIDDEN"
        command = WriteCommand(
            manager,
            "test.update",
            "a" * 64,
            SecurityAuditEvent(
                str(uuid4()), str(uuid4()), manager, "test.update", other_station, "SUCCESS", "TEST", at
            ),
        )
        with pytest.raises(MetadataRepositoryError):
            repo.update_station(
                other_station, expected_version=1, changes={"name": "forbidden"}, command=command
            )
        assert (
            db.execute("SELECT name FROM iot.stations WHERE station_id=%s", (other_station,)).fetchone()[0]
            == "other"
        )
