"""新审计库内真实IAM/RLS验证：索引化查找不改变ID、code或权限语义。"""
# ruff: noqa: F811

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminSession
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def lookup_scene(maps_scene):
    scene = maps_scene
    alias, upper = str(uuid4()), str(uuid4())
    uuid_code = str(uuid4())
    foreign_org, foreign_station = str(uuid4()), str(uuid4())
    with scene.owner() as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'索引查找隔离外公司')",
            (foreign_org,),
        )
        c.execute(
            """INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)
 VALUES(%s,%s,%s,'索引查找外公司合成基地','AQUACULTURE')""",
            (foreign_station, foreign_org, "FOREIGN-" + foreign_station),
        )
        for identifier, code in [(alias, uuid_code), (upper, scene.ids["a"].upper())]:
            c.execute(
                """INSERT INTO iot.stations
 (station_id,organization_id,station_code,name,station_type)
 VALUES(%s,%s,%s,'索引查找合成基地','AQUACULTURE')""",
                (identifier, scene.ids["org"], code),
            )
    scene.ids.update(alias=alias, upper=upper, foreign=foreign_station)
    _, actor, _ = iam_client(scene, role="STATION_OPERATOR", stations=("a", "alias", "upper"))
    gateways = {key: str(uuid4()) for key in ["visible", "hidden", "alias", "upper", "foreign"]}
    gateway_alias = str(uuid4())
    with scene.owner() as c:
        for key, identifier in gateways.items():
            code = (
                gateway_alias
                if key == "alias"
                else gateways["visible"].upper()
                if key == "upper"
                else "LOOKUP-" + identifier
            )
            station = scene.ids["foreign" if key == "foreign" else "b" if key == "hidden" else "a"]
            c.execute(
                """INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id)
 VALUES(%s,%s,%s,%s)""",
                (identifier, station, code, "lookup-" + identifier),
            )
        version = c.execute("SELECT version FROM iam.admin_users WHERE user_id=%s", (actor,)).fetchone()[0]
        station_code = c.execute(
            "SELECT station_code FROM iot.stations WHERE station_id=%s", (scene.ids["a"],)
        ).fetchone()[0]

    def connect():
        c = scene.owner()
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        assert c.execute(
            "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"
        ).fetchone() == (False, False)
        c.commit()
        return c

    metadata = PostgresPhase2Repository(connect_factory=connect)
    now = datetime.now(UTC)
    session = AdminSession(
        session_id=str(uuid4()),
        family_id=str(uuid4()),
        user_id=actor,
        user_version=version,
        token_hash=uuid4().hex * 2,
        csrf_hash=uuid4().hex * 2,
        issued_at=now,
        last_seen_at=now,
        idle_expires_at=now + timedelta(minutes=15),
        absolute_expires_at=now + timedelta(hours=1),
        auth_time=now,
        mfa_assurance=False,
    )
    metadata.create_session(session)
    assert metadata.resolve_session(session.token_hash, now).state.value == "ACTIVE"
    return scene, metadata, session, station_code, uuid_code, gateways, gateway_alias


def test_station_native_id_original_code_and_uuid_shaped_code_alias_are_unchanged(lookup_scene):
    scene, metadata, _, code, uuid_code, _, _ = lookup_scene
    assert metadata.get_station(scene.ids["a"]).station_id == scene.ids["a"]
    assert metadata.get_station(code).station_id == scene.ids["a"]
    assert metadata.get_station(uuid_code).station_id == scene.ids["alias"]
    assert metadata.get_station(scene.ids["a"].upper()).station_id == scene.ids["upper"]
    assert metadata.get_station("{" + scene.ids["a"] + "}") is None
    assert metadata.get_station(str(uuid4())) is None
    assert metadata.get_station(scene.ids["b"]) is None
    assert metadata.get_station(scene.ids["foreign"]) is None
    assert metadata.get_station("FOREIGN-" + scene.ids["foreign"]) is None


def test_gateway_native_id_code_alias_and_station_scope_are_unchanged(lookup_scene):
    scene, metadata, _, _, _, gateways, alias = lookup_scene
    assert metadata.get_gateway(gateways["visible"]).gateway_id == gateways["visible"]
    assert metadata.get_gateway("LOOKUP-" + gateways["visible"]).gateway_id == gateways["visible"]
    assert metadata.get_gateway(alias).gateway_id == gateways["alias"]
    assert metadata.get_gateway(gateways["visible"].upper()).gateway_id == gateways["upper"]
    assert metadata.get_gateway(gateways["hidden"]) is None
    assert metadata.get_gateway("LOOKUP-" + gateways["hidden"]) is None
    assert metadata.get_gateway(gateways["foreign"]) is None
    assert metadata.get_gateway("LOOKUP-" + gateways["foreign"]) is None
    assert metadata.get_gateway(str(uuid4())) is None


def test_direct_login_and_wrong_capability_cannot_bypass_lookup_guard(lookup_scene):
    scene, metadata, _, _, _, _, _ = lookup_scene
    with scene.owner() as c:
        c.execute("SET SESSION AUTHORIZATION huahai_admin_login")
        with pytest.raises(psycopg.Error, match="ADMIN_TRANSACTION_CAPABILITY_REQUIRED"):
            c.execute("SELECT admin_rpc.get_station(%s)", (scene.ids["a"],))
    with pytest.raises(MetadataRepositoryError) as error:
        metadata._protected_rpc("gateway.read", "SELECT admin_rpc.get_station(%s)", (scene.ids["a"],))
    assert error.value.status_code == 403


def test_lookup_migration_keeps_security_and_is_registered_by_permission_glob():
    sql = (ROOT / "sql/postgresql/permissions/007_indexed_resource_lookup.sql").read_text()
    assert sql.count("SECURITY DEFINER") == 2
    assert "require_capability('station.read')" in sql and "require_capability('gateway.read')" in sql
    assert "station_id = identifier_uuid OR station_code = identifier" in sql
    assert "gateway_id = identifier_uuid OR gateway_code = identifier" in sql
    assert not any(word in sql.upper() for word in ["ALTER ROLE", "ALTER POLICY", "DISABLE ROW", "GRANT "])
    assert (
        'files += sorted((base / "permissions").glob("*.sql"))'
        in (ROOT / "scripts/farm/run_local.py").read_text()
    )
