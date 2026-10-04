"""Publication admission follows the same registry/base rules as V2 ingestion."""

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


def test_aquaculture_cannot_publish_soil_even_with_an_older_api_binary(db, checked):
    repo, station, gateway, node = checked
    site_type(db, station, "AQUACULTURE")
    assert_reason("CONFIG_METRIC_STATION_MISMATCH", lambda: repo.preview(gateway, config(node), 0))
    repo.require_metric_admission = False  # old API has no preview check
    assert_reason("CONFIG_METRIC_STATION_MISMATCH", lambda: repo.save(gateway, config(node), 0, "wrong-site"))
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.sensor_configuration_versions").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM iot.sensor_configuration_state").fetchone()[0] == 0


def test_mixed_base_can_publish_soil_and_station_drift_is_rechecked_on_save(db, checked):
    repo, station, gateway, node = checked
    site_type(db, station, "MIXED")
    assert repo.preview(gateway, config(node), 0).state == "PENDING_PERSISTENCE"
    site_type(db, station, "AQUACULTURE")
    assert_reason(
        "CONFIG_METRIC_STATION_MISMATCH", lambda: repo.save(gateway, config(node), 0, "site-changed")
    )
    assert repo.get(gateway)["desired_revision"] == 0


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
