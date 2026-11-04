from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier, Thread
from uuid import uuid4

import pytest

from huahai_iot_admin.function_permissions import (
    NON_DELEGABLE,
    PERMISSION_CATALOG,
    PERMISSION_CODES,
    ROLE_DEFAULTS,
    FunctionPermissionService,
    MemoryFunctionPermissionStore,
    PostgresFunctionPermissionStore,
)
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole, UserStatus

NOW = datetime(2026, 10, 15, 12, tzinfo=UTC)


def user(identifier, roles, orgs=("org-a",)):
    return AdminUser(
        identifier,
        identifier,
        identifier,
        "unused",
        frozenset(roles),
        organization_scopes=frozenset(orgs),
        mfa_enabled=True,
    )


class Repo:
    def __init__(self):
        self.users = {
            "owner": user("owner", [SystemRole.ORG_ADMIN]),
            "platform": user("platform", [SystemRole.PLATFORM_SUPER_ADMIN], ()),
            "viewer": user("viewer", [SystemRole.VIEWER]),
            "operator": user("operator", [SystemRole.STATION_OPERATOR]),
            "other": user("other", [SystemRole.VIEWER], ("org-b",)),
            "multi": user("multi", [SystemRole.VIEWER], ("org-a", "org-b")),
        }

    def get_user(self, identifier):
        return self.users.get(identifier)


@pytest.fixture
def setup():
    repo = Repo()
    store = MemoryFunctionPermissionStore(owners={("owner", "org-a")})
    return repo, store, FunctionPermissionService(repo, store, lambda: NOW)


def put(service, target="viewer", org="org-a", actor="owner", version=0, grants=None, **kwargs):
    return service.replace(
        actor,
        target,
        org,
        expected_version=version,
        grants=grants or [],
        surface_mode=kwargs.pop("surface_mode", "BACKEND_AND_SCREEN"),
        reason="按当前岗位分配",
        command_id=kwargs.pop("command_id", str(uuid4())),
        **kwargs,
    )


def test_viewer_can_receive_one_real_action_without_other_write_permissions(setup):
    repo, store, service = setup
    before = service.effective(repo.users["viewer"], "org-a")["effective_permissions"]
    assert "feeding:prepare" not in before
    changed = put(service, grants=[{"permission_code": "feeding:prepare", "allowed": True}])
    assert "feeding:prepare" in changed["effective_permissions"]
    assert "feeding:review" not in changed["effective_permissions"]
    service.require(repo.users["viewer"], "feeding:prepare", "org-a")
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["viewer"], "gateway:update", "org-a")
    assert repo.users["viewer"].roles == frozenset({SystemRole.VIEWER})
    assert len(store.audit) == 1 and store.audit[0]["before"]["version"] == 0


def test_deny_beats_role_baseline_and_company_override_isolated(setup):
    repo, _, service = setup
    put(service, grants=[{"permission_code": "telemetry:read", "allowed": False}])
    with pytest.raises(MetadataRepositoryError) as denied:
        service.require(repo.users["viewer"], "telemetry:read", "org-a")
    assert denied.value.reason_code == "FUNCTION_FORBIDDEN"
    with pytest.raises(MetadataRepositoryError):
        service.effective(repo.users["viewer"], "org-b")
    assert "telemetry:read" in service.effective(repo.users["other"], "org-b")["effective_permissions"]


def test_surface_screen_only_does_not_grant_draft_or_admin_configuration(setup):
    repo, _, service = setup
    put(service, surface_mode="SCREEN_ONLY", grants=[{"permission_code": "gateway:update", "allowed": True}])
    result = service.effective(repo.users["viewer"], "org-a")
    assert set(result["effective_permissions"]) <= {"screen:read", "surface.screen.access"}
    service.require(repo.users["viewer"], "screen:read", "org-a", surface="SCREEN")
    with pytest.raises(MetadataRepositoryError) as denied:
        service.require(repo.users["viewer"], "surface.backend.access", "org-a")
    assert denied.value.reason_code == "SCREEN_ONLY"
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["owner"], "screen:configure", "org-a", surface="SCREEN")


def test_only_current_highest_company_or_platform_can_manage(setup):
    repo, _, service = setup
    for actor in ["operator", "viewer"]:
        with pytest.raises(MetadataRepositoryError):
            put(service, actor=actor)
    with pytest.raises(MetadataRepositoryError):
        put(service, target="other", org="org-b")
    put(service, target="other", org="org-b", actor="platform")
    repo.users["owner"] = replace(repo.users["owner"], organization_scopes=frozenset({"org-a", "org-b"}))
    put(service, target="multi")
    with pytest.raises(MetadataRepositoryError):
        put(service, target="multi", org="org-b")


def test_highest_company_ignores_old_screen_only_and_function_denials(setup):
    repo, _, service = setup
    person = user("highest-viewer", [SystemRole.VIEWER], ("org-a", "org-b"))
    state = {"organization_id": "org-a", "surface_mode": "SCREEN_ONLY",
             "is_company_permission_owner": True,
             "grants": [{"permission_code": "gateway:update", "allowed": False}]}
    result = service._project(person, state)
    expected = {row["code"] for row in PERMISSION_CATALOG if not row["platform_only"]}
    assert expected <= set(result["effective_permissions"])
    assert result["surface_mode"] == "BACKEND_AND_SCREEN"
    assert result["can_manage_permissions"] is True
    other = service._project(person, {**state, "organization_id": "org-b",
                                     "is_company_permission_owner": False})
    assert other["surface_mode"] == "SCREEN_ONLY"
    assert not other["can_manage_permissions"]


def test_legacy_non_delegable_grants_cannot_create_a_company_manager(setup):
    repo, _, service = setup
    state = {"organization_id": "org-a", "surface_mode": "BACKEND_AND_SCREEN",
             "is_company_permission_owner": False,
             "grants": [{"permission_code": code, "allowed": True} for code in NON_DELEGABLE]}
    assert not set(service._project(repo.users["viewer"], state)["effective_permissions"]) & NON_DELEGABLE


def test_platform_admin_keeps_all_functions_despite_legacy_restrictions(setup):
    repo, _, service = setup
    state = {"organization_id": "org-a", "surface_mode": "SCREEN_ONLY",
             "is_company_permission_owner": False,
             "grants": [{"permission_code": code, "allowed": False} for code in PERMISSION_CODES]}
    result = service._project(repo.users["platform"], state)
    assert set(result["effective_permissions"]) == PERMISSION_CODES
    assert result["surface_mode"] == "BACKEND_AND_SCREEN"


def test_company_owner_can_manage_only_its_row_for_multicompany_worker(setup):
    repo, _, service = setup
    put(service, target="multi", grants=[{"permission_code": "sensor:update", "allowed": True}])
    assert "sensor:update" in service.effective(repo.users["multi"], "org-a")["effective_permissions"]
    assert "sensor:update" not in service.effective(repo.users["multi"], "org-b")["effective_permissions"]
    with pytest.raises(MetadataRepositoryError):
        put(service, target="multi", org="org-b", version=0)


def test_role_and_scope_expiry_rechecked_at_each_management_call(setup):
    repo, _, service = setup
    original = repo.users["owner"]
    repo.users["owner"] = replace(
        original, role_valid_until=((SystemRole.ORG_ADMIN, NOW - timedelta(seconds=1)),)
    )
    put(service)  # 显式owner事实不依赖旧ORG_ADMIN角色是否过期。
    repo.users["owner"] = replace(
        original, organization_scope_valid_until=(("org-a", NOW - timedelta(seconds=1)),)
    )
    with pytest.raises(MetadataRepositoryError):
        put(service)
    repo.users["owner"] = replace(original, status=UserStatus.DISABLED)
    with pytest.raises(MetadataRepositoryError):
        put(service)


def test_cas_and_stable_command_replay_are_atomic(setup):
    _, store, service = setup
    command = str(uuid4())
    result = put(service, command_id=command)
    replay = put(service, command_id=command)
    assert result["version"] == replay["version"] == 1 and replay["replayed"]
    assert len(store.audit) == 1
    with pytest.raises(MetadataRepositoryError) as conflict:
        put(service, command_id=command, grants=[{"permission_code": "sensor:update", "allowed": True}])
    assert conflict.value.reason_code == "COMMAND_PAYLOAD_CONFLICT"
    with pytest.raises(MetadataRepositoryError) as stale:
        put(service)
    assert stale.value.reason_code == "VERSION_CONFLICT"
    barrier = Barrier(2)
    results = []

    def racing():
        barrier.wait()
        try:
            results.append(put(service, version=1)["version"])
        except MetadataRepositoryError as exc:
            results.append(exc.reason_code)

    threads = [Thread(target=racing) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(map(str, results)) == ["2", "VERSION_CONFLICT"]


@pytest.mark.parametrize(
    "grants",
    [
        [{"permission_code": "*", "allowed": True}],
        [{"permission_code": "iam:permissions:manage", "allowed": True}],
        [{"permission_code": "sensor:update", "allowed": "true"}],
        [{"permission_code": "sensor:update", "allowed": True, "organization_id": "org-b"}],
        [
            {"permission_code": "sensor:update", "allowed": True},
            {"permission_code": "sensor:update", "allowed": False},
        ],
    ],
)
def test_untrusted_grants_cannot_define_roles_or_overwrite_trusted_fields(setup, grants):
    with pytest.raises(MetadataRepositoryError):
        put(setup[2], grants=grants)


def test_global_metric_change_is_platform_only(setup):
    with pytest.raises(MetadataRepositoryError):
        put(setup[2], grants=[{"permission_code": "metric:change", "allowed": True}])
    put(setup[2], actor="platform", grants=[{"permission_code": "metric:change", "allowed": True}])


def test_multicompany_metadata_aggregates_without_unlocking_screen_only_company(setup):
    repo, _, service = setup
    put(service, target="multi", surface_mode="SCREEN_ONLY")
    assert service.effective(repo.users["multi"])["surface_mode"] == "BACKEND_AND_SCREEN"
    put(service, target="multi", org="org-b", actor="platform", surface_mode="SCREEN_ONLY")
    assert service.effective(repo.users["multi"])["surface_mode"] == "SCREEN_ONLY"
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["multi"], "station:read", "org-a")


def test_auditor_global_scope_is_read_only_and_remains_platform_managed(setup):
    repo, _, service = setup
    repo.users["auditor"] = user("auditor", [SystemRole.AUDITOR], ())
    service.require(repo.users["auditor"], "telemetry:read", "org-b")
    assert "telemetry:read" in service.effective(repo.users["auditor"], "org-b")["effective_permissions"]
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["auditor"], "sensor:update", "org-b")
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["auditor"], "audit:export")
    put(
        service,
        target="auditor",
        org="org-b",
        actor="platform",
        grants=[{"permission_code": "telemetry:read", "allowed": False}],
    )
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["auditor"], "telemetry:read", "org-b")


def test_explicit_surface_deny_blocks_an_otherwise_allowed_function(setup):
    repo, _, service = setup
    put(service, grants=[{"permission_code": "surface.backend.access", "allowed": False}])
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["viewer"], "station:read", "org-a")
    service.require(repo.users["viewer"], "screen:read", "org-a", surface="SCREEN")
    put(service, version=1, grants=[{"permission_code": "surface.screen.access", "allowed": False}])
    with pytest.raises(MetadataRepositoryError):
        service.require(repo.users["viewer"], "screen:read", "org-a", surface="SCREEN")


def test_postgres_self_permissions_uses_identity_only_capability():
    class RPC:
        def _protected_rpc(self, action, statement, params, **kwargs):
            assert action == "function.permissions.self"
            assert params == ("viewer", "org-a") and kwargs["organization_id"] == "org-a"
            return {"version": 0, "grants": [], "surface_mode": "SCREEN_ONLY"}

    result = PostgresFunctionPermissionStore(RPC()).read("viewer", "org-a", actor_id="viewer")
    assert result["surface_mode"] == "SCREEN_ONLY"
    assert "surface.backend.access" in PERMISSION_CODES


def test_postgres_real_grants_scopes_screen_self_and_checker_when_opted_in():
    """真实专用PG RPC演练，所有测试身份/权限/回执都在外层事务中回滚。"""
    import hashlib
    import os
    from pathlib import Path

    import psycopg
    from psycopg.types.json import Jsonb

    if os.environ.get("HUAHAI_FUNCTION_PG_TEST") != "1":
        pytest.skip("set HUAHAI_FUNCTION_PG_TEST=1 for dedicated loopback PostgreSQL")
    root = Path(__file__).resolve().parents[2]
    dsn = (root / ".local/farm-dev/owner-dsn").read_text().strip()
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    assert (
        parsed["host"] == "127.0.0.1"
        and parsed["port"] == "55461"
        and parsed["dbname"] == "huahai_farm_local_20261015"
    )
    with psycopg.connect(dsn) as connection:
        for role, codes in connection.execute(
            "SELECT r.role_code,array_agg(p.permission_code) FROM iam.roles r "
            "JOIN iam.role_permissions rp USING(role_id) JOIN iam.permissions p USING(permission_id) "
            "GROUP BY r.role_code"
        ):
            assert set(codes) <= set(ROLE_DEFAULTS[role]), role
        orgs = [
            row[0]
            for row in connection.execute(
                "SELECT organization_id FROM iot.organizations ORDER BY organization_id LIMIT 2"
            )
        ]
        assert len(orgs) == 2
        station = connection.execute(
            "SELECT station_id FROM iot.stations WHERE organization_id=%s LIMIT 1", (orgs[0],)
        ).fetchone()[0]
        station_b = connection.execute(
            "SELECT station_id FROM iot.stations WHERE organization_id=%s LIMIT 1", (orgs[1],)
        ).fetchone()[0]
        actors = {name: uuid4() for name in ["owner", "platform", "viewer", "maker", "publisher"]}
        tokens = {}
        for name, identifier in actors.items():
            connection.execute(
                "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_has"
                "h,status,mfa_status) "
                "VALUES(%s,%s,%s,'$argon2id$test-only','ACTIVE','ENROLLED')",
                (identifier, "function-test-" + str(identifier), name),
            )
            role = (
                "ORG_ADMIN" if name == "owner" else "PLATFORM_SUPER_ADMIN" if name == "platform" else "VIEWER"
            )
            connection.execute(
                "INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT "
                "%s,role_id,now()-interval '1 minute' FROM iam.roles WHERE role_code=%s",
                (identifier, role),
            )
            if name != "platform":
                for organization in orgs if name == "viewer" else orgs[:1]:
                    connection.execute(
                        "INSERT INTO "
                        "iam.user_organization_scopes(user_id,organization_id,valid_from)"
                        " VALUES(%s,%s,now()-interval '1 minute')",
                        (identifier, organization),
                    )
            connection.execute(
                "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_vers"
                "ion,enrolled_at,confirmed_at) VALUES(%s,%s,'test',now()-interval '1 "
                "minute',now())",
                (identifier, b"x" * 32),
            )
            token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
            tokens[name] = token
            session = uuid4()
            connection.execute(
                "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user"
                "_version,token_hash,csrf_hash,issued_at,last_seen_at,idle_expires_at,abs"
                "olute_expires_at,auth_time,mfa_assurance) "
                "VALUES(%s,%s,%s,1,%s,%s,now(),now(),now()+interval '1 "
                "hour',now()+interval '2 hours',now(),'TOTP')",
                (session, uuid4(), identifier, token, "f" * 64),
            )
            connection.execute(
                "INSERT INTO "
                "iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
                "VALUES(%s,%s,%s,now())",
                (token, session, "f" * 64),
            )

        def request(name, action, organization, run, station_id=None):
            # 每个模拟请求的capability及变更在独立savepoint中回滚，不跨身份复用事务capability。
            with connection.transaction(force_rollback=True):
                connection.execute("SET SESSION AUTHORIZATION huahai_admin_login")
                actor = connection.execute(
                    "SELECT iam.authorize_request(%s,%s,%s,%s)",
                    (tokens[name], action, organization, station_id),
                ).fetchone()[0]
                assert actor == actors[name]
                return run(connection)

        no_mfa_token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
        no_mfa_session = uuid4()
        connection.execute(
            "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,user_version,"
            "token_hash,csrf_hash,issued_at,last_seen_at,idle_expires_at,absolute_expires_at,"
            "auth_time,mfa_assurance) VALUES(%s,%s,%s,1,%s,%s,now(),now(),"
            "now()+interval '1 hour',now()+interval '2 hours',now(),'NONE')",
            (no_mfa_session, uuid4(), actors["viewer"], no_mfa_token, "e" * 64),
        )
        connection.execute(
            "INSERT INTO iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
            "VALUES(%s,%s,%s,now())",
            (no_mfa_token, no_mfa_session, "e" * 64),
        )
        actors["viewer_none"] = actors["viewer"]
        tokens["viewer_none"] = no_mfa_token

        connection.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
            "VALUES(%s,%s,'ACTIVE',%s)",
            (orgs[0], actors["owner"], actors["platform"]),
        )
        command = uuid4()

        def actual_replace(c):
            args = (
                actors["viewer"],
                orgs[0],
                0,
                Jsonb([{"permission_code": "gateway:update", "allowed": True}]),
                "BACKEND_AND_SCREEN",
                "测试明确单项授权",
                command,
            )
            result = c.execute(
                "SELECT admin_rpc.set_function_permissions(%s,%s,%s,%s,%s,%s,%s)", args
            ).fetchone()[0]
            assert result["version"] == 1
            replay = c.execute(
                "SELECT admin_rpc.set_function_permissions(%s,%s,%s,%s,%s,%s,%s)", args
            ).fetchone()[0]
            assert replay["replayed"] is True
            return result

        request("owner", "function.permissions.manage", orgs[0], actual_replace)

        connection.execute(
            "INSERT INTO "
            "iam.function_permission_sets(user_id,organization_id,grants,updated_by) "
            "VALUES(%s,%s,%s,%s)",
            (
                actors["viewer"],
                orgs[0],
                Jsonb(
                    [
                        {"permission_code": "gateway:update", "allowed": True},
                        {"permission_code": "advice:review", "allowed": True},
                        {"permission_code": "feeding:prepare", "allowed": True},
                        {"permission_code": "telemetry:read", "allowed": False},
                    ]
                ),
                actors["owner"],
            ),
        )
        connection.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,surface_mod"
            "e,updated_by) VALUES(%s,%s,'SCREEN_ONLY',%s)",
            (actors["viewer"], orgs[1], actors["platform"]),
        )
        request("viewer", "gateway.update", orgs[0], lambda c: True, station)
        request("viewer", "feeding.command.prepare", orgs[0], lambda c: True, station)
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"):
            request("viewer_none", "feeding.command.prepare", orgs[0], lambda c: True, station)
        with connection.transaction(force_rollback=True):
            connection.execute(
                "INSERT INTO iam.user_station_scopes(user_id,station_id,valid_from,valid_until) "
                "VALUES(%s,%s,now()-interval '2 hours',now()-interval '1 hour')",
                (actors["viewer"], station),
            )
            with pytest.raises(psycopg.Error, match="SCOPE_FORBIDDEN|AUTH_SESSION_INVALID"):
                request("viewer", "gateway.update", orgs[0], lambda c: True, station)
        with connection.transaction(force_rollback=True):
            connection.execute(
                "UPDATE iam.admin_mfa_credentials SET revoked_at=now() WHERE user_id=%s", (actors["viewer"],)
            )
            assert not connection.execute(
                "SELECT iam.function_action_eligible(%s,%s,%s,'advice:review',ARRAY['REVIEWER'])",
                (actors["viewer"], orgs[0], station),
            ).fetchone()[0]
        with pytest.raises(psycopg.Error, match="FUNCTION_FORBIDDEN"):
            request("viewer", "telemetry.read", orgs[0], lambda c: True, station)
        with pytest.raises(psycopg.Error, match="FUNCTION_FORBIDDEN"):
            request("viewer", "station.read", orgs[1], lambda c: True, station_b)
        assert (
            request(
                "viewer",
                "function.permissions.self",
                orgs[1],
                lambda c: c.execute(
                    "SELECT admin_rpc.get_function_permissions(%s,%s)", (actors["viewer"], orgs[1])
                ).fetchone()[0],
            )["surface_mode"]
            == "SCREEN_ONLY"
        )
        with pytest.raises(psycopg.Error, match="SCOPE_FORBIDDEN"):
            request(
                "viewer",
                "function.permissions.self",
                orgs[0],
                lambda c: c.execute(
                    "SELECT admin_rpc.get_function_permissions(%s,%s)", (actors["owner"], orgs[0])
                ).fetchone(),
            )
        with pytest.raises(psycopg.Error, match="permission denied"):
            request(
                "viewer",
                "station.read",
                None,
                lambda c: c.execute("SELECT organization_id FROM iot.stations").fetchall(),
            )
        rows = request(
            "viewer",
            "station.read",
            None,
            lambda c: c.execute("SELECT admin_rpc.list_stations()").fetchone()[0],
        )
        assert all(row["organization_id"] != str(orgs[1]) for row in rows) and any(
            row["organization_id"] == str(orgs[0]) for row in rows
        )
        assert request(
            "viewer",
            "screen.read",
            orgs[1],
            lambda c: c.execute("SELECT admin_rpc.get_station(%s)", (str(station_b),)).fetchone()[0],
            station_b,
        )["station_id"] == str(station_b)
        with pytest.raises(psycopg.Error, match="ADMIN_TRANSACTION_CAPABILITY_REQUIRED"):
            request(
                "viewer",
                "screen.read",
                orgs[1],
                lambda c: c.execute(
                    "SELECT admin_rpc.screen_save('station',%s,0,'{}','save','test')", (station_b,)
                ).fetchone(),
                station_b,
            )
        assert connection.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'advice:review',ARRAY['REVIEWER"
            "','PLATFORM_SUPER_ADMIN'])",
            (actors["viewer"], orgs[0], station),
        ).fetchone()[0]
        checker = connection.execute(
            "SELECT admin_rpc.phase4_select_checker(%s,%s,%s,'advice:review')",
            (actors["maker"], orgs[0], station),
        ).fetchone()[0]
        assert checker != actors["maker"]
        assert connection.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'advice:review',ARRAY['REVIEWER"
            "','PLATFORM_SUPER_ADMIN','CONTROL_OPERATOR'])",
            (checker, orgs[0], station),
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) "
            "VALUES(%s,%s,%s,%s)",
            (
                actors["publisher"],
                orgs[0],
                Jsonb(
                    [
                        {"permission_code": "screen:publish", "allowed": True},
                        {"permission_code": "screen:configure", "allowed": False},
                    ]
                ),
                actors["owner"],
            ),
        )
        with pytest.raises(psycopg.Error, match="FUNCTION_FORBIDDEN"):
            request("publisher", "screen.configure", orgs[0], lambda c: True, station)
        from copy import deepcopy

        from huahai_iot_admin.screens import ScreenConfig

        stored = connection.execute(
            "SELECT version,state FROM iot.screen_configuration_state WHERE kind='station' AND target_id=%s",
            (station,),
        ).fetchone()
        expected = stored[0] if stored else 0
        config = ScreenConfig().model_dump(mode="json")
        state = (
            deepcopy(stored[1])
            if stored
            else {
                "screen": {
                    "station_id": str(station),
                    "organization_id": str(orgs[0]),
                    "slug": str(station),
                    "status": "ACTIVE",
                    "version": 0,
                    "published_revision_id": None,
                },
                "draft": {"version": 0, "config": config},
                "revisions": [],
                "idempotency": {},
            }
        )
        publication = str(uuid4())
        state["revisions"].append(
            {
                "revision_id": publication,
                "revision_no": len(state["revisions"]) + 1,
                "config": deepcopy(state["draft"]["config"]),
                "published_by": str(actors["publisher"]),
                "published_at": NOW.isoformat(),
            }
        )
        state["screen"]["published_revision_id"] = publication
        state["screen"]["version"] += 1
        published = request(
            "publisher",
            "screen.publish",
            orgs[0],
            lambda c: c.execute(
                "SELECT admin_rpc.screen_save('station',%s,%s,%s,'screen.publish','单独授权发布')",
                (station, expected, Jsonb(state)),
            ).fetchone()[0],
            station,
        )
        assert published["screen"]["published_revision_id"] == publication
        with pytest.raises(psycopg.Error, match="SCREEN_PERMISSION_REQUIRED"):
            request(
                "publisher",
                "screen.publish",
                orgs[0],
                lambda c: c.execute(
                    "SELECT admin_rpc.screen_save('organization',%s,0,'{}','screen.template.publish','test')",
                    (orgs[0],),
                ).fetchone(),
            )
        # 明确拒绝覆盖默认或新授权，旧角色/检查器都不能绕过。
        connection.execute(
            "UPDATE iam.function_permission_sets SET grants=%s WHERE user_id=%s AND organization_id=%s",
            (Jsonb([{"permission_code": "advice:review", "allowed": False}]), actors["viewer"], orgs[0]),
        )
        assert not connection.execute(
            "SELECT iam.function_action_eligible(%s,%s,%s,'advice:review',ARRAY['REVIEWER"
            "','PLATFORM_SUPER_ADMIN'])",
            (actors["viewer"], orgs[0], station),
        ).fetchone()[0]
        # 显式VIEWER owner不借旧角色；新公司隔离任命、交接与farm窄桥。
        owner_org = uuid4()
        connection.execute(
            """INSERT INTO iot.organizations(organization_id,name,status)
            VALUES(%s,'owner测试事务','INACTIVE')""",
            (owner_org,),
        )
        connection.execute(
            "UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (owner_org,)
        )
        for subject in ["publisher", "maker"]:
            connection.execute(
                "INSERT INTO "
                "iam.user_organization_scopes(user_id,organization_id,valid_from)"
                " VALUES(%s,%s,now()-interval '1 minute')",
                (actors[subject], owner_org),
            )
        connection.execute(
            "INSERT INTO iam.company_permission_owners(organization_id,user_id,st"
            "ate,appointed_by) VALUES(%s,%s,'ACTIVE',%s)",
            (owner_org, actors["publisher"], actors["platform"]),
        )
        # 新scope可能提高主体版本；签发新的真实会话证据，不改写旧会话。
        token = hashlib.sha256(str(uuid4()).encode()).hexdigest()
        session = uuid4()
        user_version = connection.execute(
            "SELECT version FROM iam.admin_users WHERE user_id=%s", (actors["publisher"],)
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO iam.admin_sessions(session_id,session_family_id,user_id,"
            "user_version,token_hash,csrf_hash,issued_at,last_seen_at,idle_expire"
            "s_at,absolute_expires_at,auth_time,mfa_assurance) "
            "VALUES(%s,%s,%s,%s,%s,%s,now(),now(),now()+interval '1 "
            "hour',now()+interval '2 hours',now(),'TOTP')",
            (session, uuid4(), actors["publisher"], user_version, token, "c" * 64),
        )
        connection.execute(
            "INSERT INTO "
            "iam.admin_session_tokens(token_hash,session_id,csrf_hash,issued_at) "
            "VALUES(%s,%s,%s,now())",
            (token, session, "c" * 64),
        )
        tokens["publisher"] = token

        def owner_actions(c):
            rows = c.execute("SELECT admin_rpc.list_function_users(%s,NULL,51)", (owner_org,)).fetchone()[0]
            assert {row["user_id"] for row in rows} == {str(actors["publisher"]), str(actors["maker"])}
            assert all("organization_scopes" not in row and "station_scopes" not in row for row in rows)
            with pytest.raises(psycopg.Error, match="LAST_COMPANY_PERMISSION_OWNER"), c.transaction():
                c.execute(
                    "SELECT admin_rpc.set_company_permission_owner(%s,%s,1,%s,%s,%s)",
                    (actors["publisher"], owner_org, "REVOKED", "先交接", uuid4()),
                )
            assignment = (actors["maker"], owner_org, 0, "ACTIVE", "指定第二位", uuid4())
            appointed = c.execute(
                "SELECT admin_rpc.set_company_permission_owner(%s,%s,%s,%s,%s,%s)", assignment
            ).fetchone()[0]
            assert appointed["version"] == 1
            assert c.execute(
                "SELECT admin_rpc.set_company_permission_owner(%s,%s,%s,%s,%s,%s)", assignment
            ).fetchone()[0]["replayed"]
            rows = c.execute("SELECT admin_rpc.list_company_permission_owners(%s)", (owner_org,)).fetchone()[
                0
            ]
            assert len(rows) == 2
            assert (
                c.execute(
                    "SELECT admin_rpc.set_company_permission_owner(%s,%s,1,%s,%s,%s)",
                    (actors["maker"], owner_org, "REVOKED", "交接完成", uuid4()),
                ).fetchone()[0]["version"]
                == 2
            )
            return True

        assert request("publisher", "function.permissions.manage", owner_org, owner_actions)
        # 撤销已经失效的旧任命，不应把唯一健康接任者误计成“撤最后一位”。
        for invalidation in ("DISABLED", "EXPIRED", "MFA"):
            with connection.transaction(force_rollback=True):
                former = uuid4()
                connection.execute(
                    "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,"
                    "status,mfa_status) "
                    "VALUES(%s,%s,'失效旧负责人','$argon2id$test-only',%s,%s)",
                    (
                        former,
                        str(former),
                        "DISABLED" if invalidation == "DISABLED" else "ACTIVE",
                        "NOT_ENROLLED" if invalidation == "MFA" else "ENROLLED",
                    ),
                )
                connection.execute(
                    "INSERT INTO iam.admin_mfa_credentials(user_id,secret_ciphertext,key_version,"
                    "enrolled_at,confirmed_at) VALUES(%s,%s,'test',now()-interval '1 day',"
                    "now()-interval '1 day')",
                    (former, b"x" * 32),
                )
                connection.execute(
                    "INSERT INTO iam.user_organization_scopes(user_id,organization_id,"
                    "valid_from,valid_until) "
                    "VALUES(%s,%s,now()-interval '1 day',%s)",
                    (
                        former,
                        owner_org,
                        datetime.now(UTC) - timedelta(hours=1) if invalidation == "EXPIRED" else None,
                    ),
                )
                connection.execute(
                    "INSERT INTO iam.company_permission_owners(organization_id,user_id,state,appointed_by) "
                    "VALUES(%s,%s,'ACTIVE',%s)",
                    (owner_org, former, actors["platform"]),
                )
                result = request(
                    "publisher",
                    "function.permissions.manage",
                    owner_org,
                    lambda c, subject=former: c.execute(
                        "SELECT admin_rpc.set_company_permission_owner("
                        "%s,%s,1,'REVOKED','清理失效旧任命',%s)",
                        (subject, owner_org, uuid4()),
                    ).fetchone()[0],
                )
                assert result["state"] == "REVOKED" and result["version"] == 2
        with pytest.raises(psycopg.Error, match="OWNER_REQUIRES_BACKEND"):
            request(
                "publisher",
                "function.permissions.manage",
                owner_org,
                lambda c: c.execute(
                    "SELECT admin_rpc.set_function_permissions(%s,%s,0,%s,%s,%s,%s)",
                    (actors["publisher"], owner_org, Jsonb([]), "SCREEN_ONLY", "只大屏", uuid4()),
                ).fetchone(),
            )
        with connection.transaction(force_rollback=True):
            connection.execute(
                "UPDATE iam.admin_users SET mfa_status='NOT_ENROLLED' WHERE user_id=%s",
                (actors["maker"],),
            )
            with pytest.raises(psycopg.Error, match="MFA_ENROLLMENT_REQUIRED"):
                request(
                    "publisher",
                    "function.permissions.manage",
                    owner_org,
                    lambda c: c.execute(
                        "SELECT admin_rpc.set_company_permission_owner(%s,%s,0,%s,%s,%s)",
                        (actors["maker"], owner_org, "ACTIVE", "未安全登记", uuid4()),
                    ).fetchone(),
                )
        business = uuid4()
        membership = uuid4()
        other_membership = uuid4()
        connection.execute(
            "INSERT INTO "
            "farm.business_users(user_id,display_name,linked_admin_user_id) "
            "VALUES(%s,'owner桥事务',%s)",
            (business, actors["publisher"]),
        )
        connection.execute(
            "INSERT INTO farm.company_memberships(membership_id,organization_id,u"
            "ser_id,role_code) VALUES(%s,%s,%s,'FARMER'),(%s,%s,%s,'FARMER')",
            (membership, owner_org, business, other_membership, orgs[1], business),
        )
        with connection.transaction(force_rollback=True):
            connection.execute("SET SESSION AUTHORIZATION huahai_farm_runtime")
            connection.execute(
                "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
                (str(business), str(owner_org)),
            )
            assert connection.execute("SELECT farm.current_actor_is_company_permission_owner()").fetchone()[0]
            assert connection.execute(
                "SELECT farm.current_company_member_is_permission_owner(%s)", (membership,)
            ).fetchone()[0]
            assert not connection.execute(
                "SELECT farm.current_company_member_is_permission_owner(%s)", (other_membership,)
            ).fetchone()[0]
        with (
            pytest.raises(psycopg.Error, match="permission denied"),
            connection.transaction(force_rollback=True),
        ):
            connection.execute("SET SESSION AUTHORIZATION huahai_farm_runtime")
            connection.execute("SELECT * FROM iam.company_permission_owners")
        connection.rollback()


def test_explicit_owner_can_have_other_company_read_scope_and_need_not_have_org_role(setup):
    repo, store, service = setup
    repo.users["owner"] = replace(
        repo.users["owner"],
        roles=frozenset({SystemRole.VIEWER}),
        organization_scopes=frozenset({"org-a", "org-b"}),
    )
    service.get("owner", "viewer", "org-a")
    assert service.effective(repo.users["owner"], "org-a")["is_company_permission_owner"]
    assert service.effective(repo.users["owner"], "org-a")["can_manage_permissions"]
    assert not service.effective(repo.users["owner"], "org-b")["is_company_permission_owner"]
    with pytest.raises(MetadataRepositoryError):
        service.get("owner", "other", "org-b")
    store.owners.clear()
    repo.users["owner"] = replace(repo.users["owner"], roles=frozenset({SystemRole.ORG_ADMIN}))
    assert (
        "iam:permissions:manage"
        not in service.effective(repo.users["owner"], "org-a")["effective_permissions"]
    )
    with pytest.raises(MetadataRepositoryError):
        service.get("owner", "viewer", "org-a")


def test_owner_appointment_multiple_replay_cas_and_last_owner_protection(setup):
    repo, store, service = setup
    command = str(uuid4())
    args = dict(expected_version=0, state="ACTIVE", reason="指定另一位负责人", command_id=command)
    result = service.set_company_permission_owner("owner", "viewer", "org-a", **args)
    assert result["version"] == 1
    assert service.set_company_permission_owner("owner", "viewer", "org-a", **args)["replayed"]
    assert len(store.owner_events) == 1
    assert len(service.list_company_permission_owners("owner", "org-a")["items"]) == 2
    with pytest.raises(MetadataRepositoryError):
        service.set_company_permission_owner("operator", "operator", "org-a", **args)
    with pytest.raises(MetadataRepositoryError):
        service.set_company_permission_owner("owner", "other", "org-a", **args)
    service.set_company_permission_owner(
        "owner",
        "viewer",
        "org-a",
        expected_version=1,
        state="REVOKED",
        reason="岗位变更",
        command_id=str(uuid4()),
    )
    with pytest.raises(MetadataRepositoryError) as last:
        service.set_company_permission_owner(
            "owner",
            "owner",
            "org-a",
            expected_version=1,
            state="REVOKED",
            reason="交接",
            command_id=str(uuid4()),
        )
    assert last.value.reason_code == "LAST_COMPANY_PERMISSION_OWNER"
    assert "接任" in last.value.message
    service.set_company_permission_owner(
        "platform",
        "operator",
        "org-a",
        expected_version=0,
        state="ACTIVE",
        reason="平台指定接任者",
        command_id=str(uuid4()),
    )
    barrier = Barrier(2)
    results = []

    def racing(actor, target):
        barrier.wait()
        try:
            results.append(
                service.set_company_permission_owner(
                    actor,
                    target,
                    "org-a",
                    expected_version=1,
                    state="REVOKED",
                    reason="同时交接",
                    command_id=str(uuid4()),
                )["state"]
            )
        except MetadataRepositoryError as exc:
            results.append(exc.reason_code)

    threads = [
        Thread(target=racing, args=("owner", "operator")),
        Thread(target=racing, args=("operator", "owner")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("REVOKED") == 1
    assert sum(row["state"] == "ACTIVE" for row in store.owners.values()) == 1


def test_company_function_user_directory_is_narrow_paged_and_live_authorized(setup):
    repo, store, service = setup
    first = service.list_company_users("owner", "org-a", limit=1)
    assert len(first["items"]) == 1 and first["has_more"]
    second = service.list_company_users("owner", "org-a", limit=1, cursor=first["next_cursor"])
    assert second["items"][0]["user_id"] != first["items"][0]["user_id"]
    assert all(
        "organization_scopes" not in row and "station_scopes" not in row and row["user_id"] != "other"
        for row in first["items"] + second["items"]
    )
    with pytest.raises(MetadataRepositoryError):
        service.list_company_users("platform", "org-b", cursor=first["next_cursor"])
    store.owners.clear()
    with pytest.raises(MetadataRepositoryError):
        service.list_company_users("owner", "org-a")


def test_owner_requires_mfa_and_backend_surface_consistent_with_effective(setup):
    repo, store, service = setup
    repo.users["viewer"] = replace(repo.users["viewer"], mfa_enabled=False)
    with pytest.raises(MetadataRepositoryError) as missing:
        service.set_company_permission_owner(
            "owner",
            "viewer",
            "org-a",
            expected_version=0,
            state="ACTIVE",
            reason="任命",
            command_id=str(uuid4()),
        )
    assert missing.value.reason_code == "MFA_ENROLLMENT_REQUIRED"
    repo.users["viewer"] = replace(repo.users["viewer"], mfa_enabled=True)
    put(service, surface_mode="SCREEN_ONLY")
    with pytest.raises(MetadataRepositoryError) as surface:
        service.set_company_permission_owner(
            "owner",
            "viewer",
            "org-a",
            expected_version=0,
            state="ACTIVE",
            reason="任命",
            command_id=str(uuid4()),
        )
    assert surface.value.reason_code == "OWNER_REQUIRES_BACKEND"
    with pytest.raises(MetadataRepositoryError) as owner_surface:
        put(service, target="owner", surface_mode="SCREEN_ONLY")
    assert owner_surface.value.reason_code == "OWNER_REQUIRES_BACKEND"
    state = service.effective(repo.users["owner"], "org-a")
    assert len(state["organization_permissions"]) == 1
    assert state["organization_permissions"][0]["can_manage_permissions"]


@pytest.mark.parametrize("invalid", ["disabled", "expired", "mfa"])
def test_revoke_invalid_owner_keeps_healthy_successor_without_reading_expired_settings(setup, invalid):
    repo, store, service = setup
    service.set_company_permission_owner(
        "owner",
        "viewer",
        "org-a",
        expected_version=0,
        state="ACTIVE",
        reason="指定健康接任者",
        command_id=str(uuid4()),
    )
    changed = (
        {"status": UserStatus.DISABLED}
        if invalid == "disabled"
        else {"organization_scopes": frozenset()}
        if invalid == "expired"
        else {"mfa_enabled": False}
    )
    repo.users["owner"] = replace(repo.users["owner"], **changed)
    original_read = store.read

    def scoped_read(uid, org, **kwargs):
        if uid == "owner":
            raise AssertionError("撤销失效任命不读取目标业务权限或scope")
        return original_read(uid, org, **kwargs)

    store.read = scoped_read
    result = service.set_company_permission_owner(
        "viewer",
        "owner",
        "org-a",
        expected_version=1,
        state="REVOKED",
        reason="清理失效旧任命",
        command_id=str(uuid4()),
    )
    assert result["state"] == "REVOKED"
    assert service.is_company_permission_owner("viewer", "org-a")


def test_permission_directory_never_decrypts_another_users_totp_credentials():
    class CredentialRepository:
        def get_user(self, identifier):
            raise AssertionError("登录凭据解密不得用于功能人员目录")

        def _rpc(self, query, args):
            assert query.startswith("SELECT admin_rpc.get_user(%s) - ARRAY[")
            return {
                "user_id": args[0],
                "login_name": args[0],
                "display_name": "本公司人员",
                "password_hash": "never-expose-password",
                "roles": ["VIEWER"],
                "organization_scopes": ["org-a"],
                "status": "ACTIVE",
                "version": 1,
                "mfa_status": "ENROLLED",
                "totp_ciphertext_hex": "not-valid-hex",
                "totp_key_version": "UNAVAILABLE-IN-THIS-RUNTIME",
            }

        def _protected_rpc(self, action, query, args, **kwargs):
            if "is_company_permission_owner" in query:
                return True
            if "list_function_users" in query:
                return [
                    {
                        "user_id": "viewer",
                        "organization_id": "org-a",
                        "display_name": "本公司人员",
                        "status": "ACTIVE",
                        "version": 0,
                        "grants": [],
                        "surface_mode": "BACKEND_AND_SCREEN",
                        "is_company_permission_owner": False,
                    }
                ]
            if "list_company_permission_owners" in query:
                return [
                    {
                        "user_id": "viewer",
                        "organization_id": "org-a",
                        "display_name": "本公司人员",
                        "state": "ACTIVE",
                        "version": 1,
                    }
                ]
            raise AssertionError(query)

    service = FunctionPermissionService(CredentialRepository())
    rows = service.list_company_users("owner", "org-a")["items"]
    assert rows[0]["display_name"] == "本公司人员"
    assert "station:read" in rows[0]["effective_permissions"]
    assert service.list_company_permission_owners("owner", "org-a")["items"][0]["state"] == "ACTIVE"
    assert not any("totp" in key or "password" in key for row in rows for key in row)
    subject = service._user("viewer")
    assert subject.mfa_enabled and subject.totp_secret is None and not subject.password_hash


def test_explicit_rehire_maintenance_does_not_grant_device_creation(setup):
    repo, _, service = setup
    state = {
        "organization_id": "org-a", "surface_mode": "BACKEND_AND_SCREEN", "inherit_role_permissions": False,
        "grants": [{"permission_code": code, "allowed": True} for code in (
            "surface.backend.access", "gateway:update", "sensor:update",
        )],
    }
    allowed = service._project(repo.users["operator"], state)["effective_permissions"]
    assert {"gateway:update", "sensor:update"}.issubset(allowed)
    assert not {"gateway:create", "sensor:create"}.intersection(allowed)
    state["grants"].append({"permission_code": "sensor:create", "allowed": True})
    assert "sensor:create" in service._project(repo.users["operator"], state)["effective_permissions"]
