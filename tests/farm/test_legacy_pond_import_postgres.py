"""清单确认迁移演练；事务回滚且仅使用显式审计库中的新合成基地。"""

# ruff: noqa: F811 -- 显式导入受控fixture。

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401
from test_screen_pond_reads_postgres import store

from huahai_iot_admin.security import canonical_json_hash

SPEC = importlib.util.spec_from_file_location(
    "legacy_pond_import_under_test",
    Path(__file__).resolve().parents[2] / "scripts/farm/legacy_pond_import.py",
)
IMPORTER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(IMPORTER)


@pytest.fixture
def import_scene(request):
    guarded_connections()
    scene = request.getfixturevalue("collection_scene")
    scene.sql(
        "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) "
        "SELECT %s,%s,'本地合成历史测点',created_by FROM iot.sensor_configuration_versions "
        "WHERE gateway_id=%s AND revision=1",
        (
            scene.payloads[scene.gateways[0]]["config"]["devices"][0]["point_id"],
            scene.s.ids["a"],
            scene.gateways[0],
        ),
    )
    return scene


def document(connection, scene):
    admin = connection.execute(
        "SELECT created_by FROM iot.sensor_configuration_versions WHERE gateway_id=%s AND revision=1",
        (scene.gateways[0],),
    ).fetchone()[0]
    group = connection.execute(
        "SELECT group_id FROM farm.production_units WHERE unit_id=%s", (scene.s.ids["ua"],)
    ).fetchone()[0]
    return IMPORTER.plan(connection, scene.s.ids["a"], group, admin)


def test_plan_is_read_only_and_requires_exact_review_digest(import_scene):
    with import_scene.s.owner() as connection:
        doc = document(connection, import_scene)
        assert not connection.execute(
            "SELECT 1 FROM farm.production_units WHERE unit_id=%s", (doc["unit_id"],)
        ).fetchone()
        assert sum(item["kind"] == "GATEWAY" for item in doc["items"]) == 2
        with pytest.raises(ValueError, match="摘要"):
            IMPORTER.apply(connection, doc, "0" * 64)
        connection.rollback()


def test_apply_is_atomic_idempotent_and_never_invents_actual_installation(import_scene):
    with import_scene.s.owner() as connection:
        try:
            doc = document(connection, import_scene)
            before = connection.execute("SELECT count(*) FROM farm.collection_changes").fetchone()[0]
            users_before = connection.execute("SELECT count(*) FROM farm.business_users").fetchone()[0]
            result = IMPORTER.apply(connection, doc, canonical_json_hash(doc))
            assert result["unit_id"] == doc["unit_id"] and result["replayed"] is False
            assert IMPORTER.apply(connection, doc, canonical_json_hash(doc))["replayed"] is True
            assert connection.execute("SELECT count(*) FROM farm.collection_changes").fetchone()[0] == before
            assert (
                connection.execute("SELECT count(*) FROM farm.business_users").fetchone()[0] == users_before
            )
            assert (
                connection.execute(
                    "SELECT count(*) FROM farm.gateway_pond_targets "
                    "WHERE unit_id=%s AND basis='LEGACY_CONFIRMED'",
                    (doc["unit_id"],),
                ).fetchone()[0]
                == 2
            )
            assert (
                connection.execute(
                    "SELECT count(*) FROM farm.sensor_config_pond_targets t JOIN farm.gateway_pond_targets g "
                    "USING(target_id) WHERE g.unit_id=%s",
                    (doc["unit_id"],),
                ).fetchone()[0]
                == 1
            )
            assert (
                connection.execute(
                    "SELECT count(*) FROM farm.gateway_deployment_periods WHERE gateway_id=ANY(%s::uuid[])",
                    (import_scene.gateways,),
                ).fetchone()[0]
                == 0
            )
            store(
                SimpleNamespace(
                    s=import_scene.s,
                    gateways=import_scene.gateways,
                    payloads=import_scene.payloads,
                    sql=connection.execute,
                ),
                datetime.now(UTC),
                5.6,
            )
            connection.execute("SELECT set_config('farm.actor_id',%s,true)", (import_scene.s.ids["user"],))
            connection.execute("SET LOCAL ROLE huahai_farm_runtime")
            rows = connection.execute(
                "SELECT farm.screen_pond_telemetry(%s,41206,NULL,NULL,true)",
                (doc["unit_id"],),
            ).fetchone()[0]
            assert [row["original"]["value_text"] for row in rows] == ["5.6"]
            assert rows[0]["collection_provenance"]["basis"] == "REGISTERED_PLAN"
            assert rows[0]["unit_id"] == doc["unit_id"]
            assert rows[0]["original"]["control_eligible"] is False
        finally:
            connection.rollback()


def test_same_name_pond_is_a_conflict_not_implicitly_taken_over(import_scene):
    with import_scene.s.owner() as connection:
        try:
            doc = document(connection, import_scene)
            connection.execute(
                "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,"
                "unit_type,name) "
                "VALUES(%s,%s,%s,%s,'POND','测试1塘')",
                (uuid4(), doc["organization_id"], doc["station_id"], doc["group_id"]),
            )
            with pytest.raises(ValueError, match="同名"):
                IMPORTER.apply(connection, doc, canonical_json_hash(doc))
            assert not connection.execute(
                "SELECT 1 FROM farm.legacy_pond_imports WHERE manifest_id=%s", (doc["manifest_id"],)
            ).fetchone()
        finally:
            connection.rollback()


def test_actor_disabled_after_plan_is_rejected_before_any_import_write(import_scene):
    with import_scene.s.owner() as connection:
        try:
            doc = document(connection, import_scene)
            connection.execute(
                "UPDATE iam.admin_users SET status='DISABLED' WHERE user_id=%s", (doc["actor_id"],)
            )
            with pytest.raises(ValueError, match="有效后台账号"):
                IMPORTER.apply(connection, doc, canonical_json_hash(doc))
            assert not connection.execute(
                "SELECT 1 FROM farm.production_units WHERE unit_id=%s", (doc["unit_id"],)
            ).fetchone()
        finally:
            connection.rollback()


def test_cli_refuses_the_previous_local_audit_database_before_connecting(tmp_path, monkeypatch):
    dsn = tmp_path / "owner-dsn"
    dsn.write_text("host=127.0.0.1 port=55461 dbname=huahai_farm_audit_rulecenter_36cd8b7732 user=fixture")
    dsn.chmod(0o600)
    monkeypatch.setattr(
        "sys.argv",
        ["legacy_pond_import", "--owner-dsn-file", str(dsn), "--manifest", str(tmp_path / "manifest.json")],
    )
    monkeypatch.setattr(IMPORTER.psycopg, "connect", lambda *args, **kwargs: pytest.fail("must not connect"))
    with pytest.raises(ValueError, match="专用本机审计库"):
        IMPORTER.main()
