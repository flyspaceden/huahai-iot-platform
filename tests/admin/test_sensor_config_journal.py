"""Real isolated PostgreSQL journal tests, including existing-sensor edits."""

# ruff: noqa: F811 -- imported pytest fixture is intentionally injected by name
import json
from pathlib import Path

import psycopg
import pytest
from test_mqtt_admin_postgres import actor_repo, db  # noqa: F401

from huahai_iot.sensor_configuration import CapabilityProfile, ConfigurationError, GatewayConfiguration
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository


class SinglePortJournal(SensorConfigurationRepository):
    """旧迁移链的快照函数没有 bus_ids（131 才加），这里的盒子都只有一路。"""

    def get(self, identifier, unit_id=None):
        return {**super().get(identifier, unit_id), "bus_ids": ["rs485-1"]}


@pytest.fixture
def journal(db):
    with psycopg.connect(db[0]) as c:
        c.execute(
            (
                Path(__file__).resolve().parents[2]
                / "sql/postgresql/sensor_config/001_configuration_journal.sql"
            ).read_text()
        )
    mqtt, station, gateway = actor_repo(db)
    repo = SinglePortJournal(mqtt.repository, CapabilityProfile())
    node = repo.get(gateway)["node_id"]
    return repo, station, gateway, node


def config(node, interval=10):
    return GatewayConfiguration.model_validate(
        dict(
            node_id=node,
            buses=[dict(bus_id="rs485-1")],
            devices=[
                dict(
                    asset_id="probe-1",
                    point_id="plot-1",
                    bus_id="rs485-1",
                    modbus_address=1,
                    interval_seconds=interval,
                    template=dict(
                        template_id="soil",
                        version=1,
                        source_ref="isolated fixture",
                        blocks=[dict(block_id="both", function=3, start=0, count=2)],
                        outputs=[
                            dict(
                                channel_key="temperature",
                                metric_code=41301,
                                unit="℃",
                                block_id="both",
                                register_offset=0,
                                data_type="u16",
                                byte_order="AB",
                                scale=0.1,
                            )
                        ],
                    ),
                    channels=[dict(channel_id="temperature-1", channel_key="temperature")],
                )
            ],
        )
    )


def test_new_and_edit_preserve_old_versions_without_claiming_applied(db, journal):
    repo, _, gateway, node = journal
    initial = repo.get(gateway)
    assert initial["desired_revision"] == 0
    assert initial["reported_revision"] is None
    first = repo.save(gateway, config(node), 0, "new")
    assert first["revision"] == 1 and first["sync_status"] == "WAITING_DEVICE"
    assert first["reported_revision"] is None
    old_payload = repo.get(gateway)["payload"]
    second = repo.save(gateway, config(node, 20), 1, "edit")
    assert second["revision"] == 2
    assert repo.save(gateway, config(node), 0, "new")["replayed"]
    with psycopg.connect(db[0]) as c:
        rows = c.execute(
            "SELECT revision,canonical_payload FROM iot.sensor_configuration_versions "
            "WHERE gateway_id=%s ORDER BY revision",
            (gateway,),
        ).fetchall()
        assert len(rows) == 2 and rows[0] == (1, old_payload)
        assert json.loads(rows[1][1])["devices"][0]["interval_seconds"] == 20
        assert c.execute("SELECT count(*) FROM iot.mqtt_identities").fetchone()[0] == 0


def test_noop_consumes_idempotency_key_without_creating_revision(db, journal):
    repo, _, gateway, node = journal
    repo.save(gateway, config(node), 0, "new")
    result = repo.save(gateway, config(node), 1, "nochange")
    assert result["noop"] and result["revision"] == 1
    assert repo.save(gateway, config(node), 1, "nochange")["replayed"]
    with pytest.raises(MetadataRepositoryError) as error:
        repo.save(gateway, config(node, 20), 1, "nochange")
    assert error.value.reason_code == "IDEMPOTENCY_CONFLICT"
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.sensor_configuration_versions").fetchone()[0] == 1


def test_stale_edit_does_not_overwrite_new_target(journal):
    repo, _, gateway, node = journal
    repo.save(gateway, config(node), 0, "new")
    repo.save(gateway, config(node, 20), 1, "first-edit")
    with pytest.raises(ConfigurationError, match="CONFIG_VERSION_CONFLICT"):
        repo.save(gateway, config(node, 30), 1, "stale-edit")
    assert repo.get(gateway)["desired_revision"] == 2


def test_wrong_node_cannot_be_saved(db, journal):
    repo, _, gateway, _ = journal
    with pytest.raises(ConfigurationError, match="GATEWAY_NODE_MISMATCH"):
        repo.save(gateway, config("foreign-device"), 0, "wrong-node")
    with psycopg.connect(db[0]) as c:
        assert c.execute("SELECT count(*) FROM iot.sensor_configuration_versions").fetchone()[0] == 0


def test_scope_and_session_still_required(db, journal):
    repo, station, gateway, _ = journal
    with psycopg.connect(db[0]) as c:
        foreign = str(
            c.execute(
                "SELECT gateway_id FROM iot.gateways WHERE station_id<>%s LIMIT 1", (station,)
            ).fetchone()[0]
        )
    with pytest.raises(MetadataRepositoryError):
        repo.get(foreign)
    repo.repository._current_token_hash.set(None)
    with pytest.raises(MetadataRepositoryError) as error:
        repo.get(gateway)
    assert error.value.status_code == 401


def test_login_role_has_no_direct_table_mutation(db, journal):
    with psycopg.connect(db[1]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE iot.sensor_configuration_state SET reported_revision=100,sync_status='APPLIED'")


def test_profile_tightening_still_allows_edit_into_compliance(journal):
    repo, _, gateway, node = journal
    repo.save(gateway, config(node, 10), 0, "old-profile")
    repo.profile = CapabilityProfile(min_interval_seconds=30)
    result = repo.save(gateway, config(node, 30), 1, "new-profile")
    assert result["revision"] == 2


def test_removed_channel_identity_cannot_be_recycled(journal):
    repo, _, gateway, node = journal
    first = config(node)
    repo.save(gateway, first, 0, "new")
    empty = GatewayConfiguration.model_validate({**first.model_dump(mode="json"), "devices": []})
    repo.save(gateway, empty, 1, "remove")
    recycled = first.model_dump(mode="json")
    recycled["devices"][0]["asset_id"] = "different-probe"
    with pytest.raises(MetadataRepositoryError) as error:
        repo.save(gateway, GatewayConfiguration.model_validate(recycled), 2, "recycle")
    assert error.value.reason_code == "CHANNEL_ID_REUSE_FORBIDDEN"
    assert repo.get(gateway)["desired_revision"] == 2


def test_removed_channel_binding_revision_cannot_rewind(journal):
    repo, _, gateway, node = journal
    first = config(node)
    repo.save(gateway, first, 0, "new")
    moved = first.model_dump(mode="json")
    moved["devices"][0]["modbus_address"] = 2
    moved["devices"][0]["channels"][0]["binding_revision"] = 2
    repo.save(gateway, GatewayConfiguration.model_validate(moved), 1, "move")
    empty = GatewayConfiguration.model_validate({**first.model_dump(mode="json"), "devices": []})
    repo.save(gateway, empty, 2, "remove")
    with pytest.raises(MetadataRepositoryError) as error:
        repo.save(gateway, first, 3, "rewind")
    assert error.value.reason_code == "BINDING_REVISION_REQUIRED"
    assert repo.get(gateway)["desired_revision"] == 3


def test_template_version_cannot_be_mutated_after_removal(journal):
    repo, _, gateway, node = journal
    first = config(node)
    repo.save(gateway, first, 0, "new")
    empty = GatewayConfiguration.model_validate({**first.model_dump(mode="json"), "devices": []})
    repo.save(gateway, empty, 1, "remove")
    changed = first.model_dump(mode="json")
    changed["devices"][0]["template"]["outputs"][0]["scale"] = 0.01
    changed["devices"][0]["channels"][0]["binding_revision"] = 2
    with pytest.raises(MetadataRepositoryError) as error:
        repo.save(gateway, GatewayConfiguration.model_validate(changed), 2, "mutate")
    assert error.value.reason_code == "TEMPLATE_VERSION_MUTATED"
    assert repo.get(gateway)["desired_revision"] == 2
