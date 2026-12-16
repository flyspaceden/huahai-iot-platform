"""当前业务塘配置适配器；不从技术基地加载其它资源，不把预览当设备应用。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot.sensor_configuration import CapabilityProfile, ConfigurationError, GatewayConfiguration
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository


def fixture():
    gateway, original, current, organization, unit, point = (str(uuid4()) for _ in range(6))
    identity = dict(
        gateway_id=gateway,
        node_id="local-config-bridge",
        technical_station_id=original,
        station_id=current,
        organization_id=organization,
        unit_id=unit,
        source_type="TEST_GENERATOR",
        point_ids=[point],
    )

    class Repository:
        def __init__(self):
            self.calls = []
            self.identity = identity.copy()
            self.baseline = None
            self.replay = None
            self.snapshot = dict(
                gateway_id=gateway,
                node_id=identity["node_id"],
                desired_revision=0,
                reported_revision=None,
                sync_status="NOT_CONFIGURED",
                payload=None,
                payload_hash=None,
                bus_ids=["rs485"],
                binding_current=True,
            )

        def get_gateway(self, identifier):
            raise AssertionError("不能通过技术基地目录读取当前塘盒子")

        def get_station(self, identifier):
            raise AssertionError("不能要求原基地的查看权限")

        def _protected_rpc(self, action, sql, args, **kwargs):
            self.calls.append((action, sql, args, kwargs))
            if "pond_configuration_context(" in sql:
                assert args == (gateway, unit)
                return self.identity
            assert kwargs["station_id"] == current and kwargs["organization_id"] == organization
            if "sensor_configuration_get_for_pond" in sql:
                return self.snapshot
            if "sensor_app_gateway_baseline_for_pond" in sql:
                return self.baseline
            if "sensor_configuration_metric_preview_for_pond" in sql:
                return True
            if "sensor_configuration_replay_for_pond" in sql:
                return self.replay
            if "sensor_configuration_save_for_pond" in sql:
                assert kwargs["write"] is True and args[:2] == (gateway, unit)
                return dict(
                    gateway_id=gateway, revision=1, sync_status="WAITING_DEVICE", reported_revision=None
                )
            raise AssertionError(sql)

    db = Repository()
    repository = SensorConfigurationRepository(
        db, CapabilityProfile(), require_device_profile=True, require_metric_admission=True
    )
    desired = GatewayConfiguration.model_validate(
        dict(node_id=identity["node_id"], buses=[dict(bus_id="rs485")], devices=[])
    )
    return repository, db, desired, identity


def test_current_pond_get_preview_save_and_replay_do_not_require_technical_base():
    repository, db, desired, identity = fixture()
    assert repository.get(identity["gateway_id"], identity["unit_id"])["desired_revision"] == 0
    plan = repository.preview(identity["gateway_id"], desired, 0, identity["unit_id"])
    assert plan.configuration.revision == 1
    saved = repository.save(identity["gateway_id"], desired, 0, "local-once", unit_id=identity["unit_id"])
    assert saved["sync_status"] == "WAITING_DEVICE" and saved["reported_revision"] is None
    assert any("metric_preview_for_pond" in item[1] for item in db.calls)
    db.replay = dict(saved, replayed=True)
    db.calls.clear()
    assert repository.save(identity["gateway_id"], desired, 0, "local-once", unit_id=identity["unit_id"])[
        "replayed"
    ]
    assert not any("save_for_pond" in item[1] for item in db.calls)


@pytest.mark.parametrize("broken", ["gateway_id", "unit_id", "point_ids", "source_type"])
def test_context_identity_or_shape_mismatch_fails_closed(broken):
    repository, db, _, identity = fixture()
    db.identity[broken] = None if broken in {"point_ids", "source_type"} else str(uuid4())
    with pytest.raises(MetadataRepositoryError, match="当前塘配置资料"):
        repository.get(identity["gateway_id"], identity["unit_id"])
    assert len(db.calls) == 1


def test_device_profile_still_uses_original_hardware_identity_after_move():
    repository, db, desired, identity = fixture()
    db.identity["source_type"] = "DEVICE"
    with pytest.raises(ConfigurationError, match="DEVICE_PROFILE_NOT_VERIFIED"):
        repository.preview(identity["gateway_id"], desired, 0, identity["unit_id"])
    db.baseline = dict(
        node_id=identity["node_id"],
        station_id=identity["technical_station_id"],
        organization_id=identity["organization_id"],
        max_devices=1,
        max_channels=1,
    )
    assert (
        repository.preview(identity["gateway_id"], desired, 0, identity["unit_id"]).configuration.revision
        == 1
    )
    db.baseline["station_id"] = identity["station_id"]
    with pytest.raises(ConfigurationError, match="DEVICE_PROFILE_NOT_VERIFIED"):
        repository.preview(identity["gateway_id"], desired, 0, identity["unit_id"])


def test_standalone_keeps_original_repository_and_sql_contract():
    class Standalone:
        def get_gateway(self, identifier):
            assert identifier == "gateway"
            return SimpleNamespace(gateway_id=identifier, station_id="station", node_id="original")

        def get_station(self, identifier):
            assert identifier == "station"
            return SimpleNamespace(
                station_id=identifier, organization_id="organization", source_type="TEST_GENERATOR"
            )

        def _protected_rpc(self, action, sql, args, **kwargs):
            assert sql == "SELECT admin_rpc.sensor_configuration_get(%s::uuid)"
            assert action == "gateway.read" and args == ("gateway",)
            assert kwargs["station_id"] == "station"
            return {"node_id": "original"}

    repository = SensorConfigurationRepository(Standalone(), CapabilityProfile())
    assert repository.get("gateway") == {"node_id": "original"}
