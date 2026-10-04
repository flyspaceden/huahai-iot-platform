"""Business category never blocks registered sensor collection."""

# ruff: noqa: F401,F811 -- imported pytest fixtures
import json
from pathlib import Path

import psycopg
import pytest
from test_sensor_config_journal import config, db, journal

from huahai_iot.sensor_configuration import GatewayConfiguration, canonical_spec, encoded
from huahai_iot_admin.metadata_repository import MetadataRepositoryError

SQL = (
    Path(__file__).resolve().parents[2]
    / "sql/postgresql/sensor_config/019_configuration_metric_preflight.sql"
)


@pytest.fixture
def checked(db, journal):
    with psycopg.connect(db[0]) as c:
        c.execute(SQL.read_text())
        c.execute((SQL.parent / "020_category_independent_collection.sql").read_text())
    repo, station, gateway, node = journal
    repo.require_metric_admission = True
    return repo, station, gateway, node


def site_type(db, station, kind):
    with psycopg.connect(db[0]) as c:
        c.execute("UPDATE iot.stations SET station_type=%s WHERE station_id=%s", (kind, station))


def assert_reason(reason, call):
    with pytest.raises(MetadataRepositoryError) as error:
        call()
    assert error.value.reason_code == reason
    if reason.startswith("CONFIG_METRIC_"):
        assert error.value.status_code == 422


@pytest.mark.parametrize("kind", ["AQUACULTURE", "CROP", "LIVESTOCK", "POULTRY", "LAB", "MIXED"])
def test_all_business_categories_can_publish_soil_without_reclassification(db, checked, kind):
    repo, station, gateway, node = checked
    site_type(db, station, kind)
    assert repo.preview(gateway, config(node), 0).state == "PENDING_PERSISTENCE"
    repo.require_metric_admission = False  # old API has no preview check
    assert repo.save(gateway, config(node), 0, "all-sites")["revision"] == 1
    with psycopg.connect(db[0]) as c:
        assert (
            c.execute("SELECT station_type FROM iot.stations WHERE station_id=%s", (station,)).fetchone()[0]
            == kind
        )
        assert c.execute("SELECT count(*) FROM iot.sensor_configuration_versions").fetchone()[0] == 1


def test_category_change_between_preview_and_save_does_not_block_collecting(db, checked):
    repo, station, gateway, node = checked
    site_type(db, station, "MIXED")
    assert repo.preview(gateway, config(node), 0).state == "PENDING_PERSISTENCE"
    site_type(db, station, "AQUACULTURE")
    assert repo.save(gateway, config(node), 0, "site-changed")["revision"] == 1
    assert repo.get(gateway)["desired_revision"] == 1


def test_disabled_channels_allow_cleanup_without_reclassifying_base_or_old_history(db, checked):
    repo, station, gateway, node = checked
    site_type(db, station, "MIXED")
    repo.save(gateway, config(node), 0, "initial")
    old = repo.get(gateway)["payload"]
    site_type(db, station, "AQUACULTURE")
    # Exact request replay preserves its historical outcome, not a new publish.
    assert repo.save(gateway, config(node), 0, "initial")["replayed"] is True
    desired = config(node).model_dump(mode="json")
    desired["devices"][0]["channels"][0]["enabled"] = False
    result = repo.save(gateway, GatewayConfiguration.model_validate(desired), 1, "cleanup")
    assert result["revision"] == 2
    with psycopg.connect(db[0]) as c:
        assert (
            c.execute("SELECT station_type FROM iot.stations WHERE station_id=%s", (station,)).fetchone()[0]
            == "AQUACULTURE"
        )
        assert (
            c.execute(
                "SELECT canonical_payload FROM iot.sensor_configuration_versions "
                "WHERE gateway_id=%s AND revision=1",
                (gateway,),
            ).fetchone()[0]
            == old
        )


def test_only_enabled_selected_outputs_are_checked(db, checked):
    repo, station, gateway, node = checked
    site_type(db, station, "AQUACULTURE")
    desired = config(node).model_dump(mode="json")
    desired["devices"][0]["enabled"] = False
    assert (
        repo.save(gateway, GatewayConfiguration.model_validate(desired), 0, "disabled-device")["revision"]
        == 1
    )


def test_category_migration_works_before_optional_preflight_and_preserves_legacy_uniqueness(db, journal):
    _repo, station, _gateway, _node = journal
    with psycopg.connect(db[0]) as c:
        c.execute((SQL.parent / "020_category_independent_collection.sql").read_text())
        c.execute("UPDATE iot.stations SET station_type='AQUACULTURE' WHERE station_id=%s", (station,))
        sensor = c.execute(
            "SELECT sensor_id FROM iot.sensors WHERE status='ACTIVE' AND metric_code=41301 "
            "AND gateway_id IN (SELECT gateway_id FROM iot.gateways WHERE station_id=%s)",
            (station,),
        ).fetchone()
        assert sensor is not None
        # Exercise the real category guard on an already admitted sensor.
        # A new registration must still start INACTIVE and undergo calibration.
        c.execute("UPDATE iot.sensors SET metric_code=metric_code WHERE sensor_id=%s", (sensor[0],))
    with psycopg.connect(db[0]) as c:
        functions = c.execute(
            "SELECT pg_get_functiondef(p.oid) FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='admin_rpc' "
            "AND p.proname IN ('assert_calibration_request','create_calibration_change_request')"
        ).fetchall()
        assert len(functions) == 2
        assert all("station_type=ANY" not in row[0] for row in functions)
        assert all("metric.registry_status='ACTIVE'" in row[0] for row in functions)
        guard = c.execute(
            "SELECT pg_get_functiondef('iot.enforce_single_active_sensor_per_station_metric()'::regprocedure)"
        ).fetchone()[0]
        assert "MVP permits only one ACTIVE sensor per station and metric" in guard
        assert "pg_advisory_xact_lock" in guard


def test_scoped_preview_rejects_unit_drift_and_login_has_no_private_function_access(db, checked):
    repo, station, gateway, node = checked
    site_type(db, station, "MIXED")
    desired = canonical_spec(config(node))
    desired["devices"][0]["template"]["outputs"][0]["unit"] = "unreviewed-unit"
    from psycopg.types.json import Jsonb

    g, s = repo._context(gateway)
    assert_reason(
        "CONFIG_METRIC_UNIT_MISMATCH",
        lambda: repo._call(
            g,
            s,
            "gateway.read",
            "SELECT admin_rpc.sensor_configuration_metric_preview(%s::uuid,%s::jsonb)",
            (gateway, Jsonb(desired)),
        ),
    )
    with psycopg.connect(db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(
            "SELECT iot.sensor_configuration_metric_check(%s,%s::jsonb)", (gateway, json.dumps(desired))
        )


def test_unverified_device_ec_pilot_is_not_widened_to_other_pending_metrics(db, checked):
    repo, station, gateway, node = checked
    with psycopg.connect(db[0]) as c:
        c.execute(
            "UPDATE iot.stations SET station_type='MIXED',source_type='DEVICE',"
            "data_truth='FIELD_UNVERIFIED',field_telemetry_verified=false WHERE station_id=%s",
            (station,),
        )
    desired = config(node).model_dump(mode="json")
    output = desired["devices"][0]["template"]["outputs"][0]
    output.update(metric_code=41204, unit="μS/cm")
    assert (
        repo.preview(gateway, GatewayConfiguration.model_validate(desired), 0).state == "PENDING_PERSISTENCE"
    )
    # Use an actually pending code; do not bypass immutable protocol governance.
    with psycopg.connect(db[0]) as c:
        assert (
            c.execute("SELECT registry_status FROM iot.metric_definitions WHERE code=42201").fetchone()[0]
            == "PENDING_CONFIRMATION"
        )
    output.update(metric_code=42201, unit="kg")
    assert_reason(
        "CONFIG_METRIC_UNAVAILABLE",
        lambda: repo.preview(gateway, GatewayConfiguration.model_validate(desired), 0),
    )


def test_preview_cannot_bypass_gateway_scope(db, checked):
    repo, _, _, node = checked
    from uuid import uuid4

    from psycopg.types.json import Jsonb

    gateway, site = repo._context(checked[2])
    assert_reason(
        "RESOURCE_NOT_FOUND",
        lambda: repo._call(
            gateway,
            site,
            "gateway.read",
            "SELECT admin_rpc.sensor_configuration_metric_preview(%s::uuid,%s::jsonb)",
            (str(uuid4()), Jsonb(canonical_spec(config(node)))),
        ),
    )
