from types import SimpleNamespace

import pytest

from huahai_iot.sensor_configuration import (
    CapabilityProfile,
    ConfigurationError,
    GatewayConfiguration,
    compile_configuration,
)
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository


class Repository:
    def __init__(self, baseline):
        self.baseline = baseline
        self.source = "DEVICE"

    def get_gateway(self, _):
        return SimpleNamespace(gateway_id="gateway", node_id="node", station_id="station")

    def get_station(self, _):
        return SimpleNamespace(station_id="station", organization_id="org", source_type=self.source)

    def _protected_rpc(self, *_args, **_kwargs):
        return self.baseline


def test_device_configuration_uses_lower_operator_verified_capacity():
    core = Repository(
        dict(node_id="node", station_id="station", organization_id="org", max_devices=2, max_channels=4)
    )
    repo = SensorConfigurationRepository(core, CapabilityProfile(max_buses=1), require_device_profile=True)
    profile = repo._effective_profile("gateway")
    assert (profile.max_buses, profile.max_devices, profile.max_channels) == (1, 2, 4)
    core.baseline["max_devices"] = 100
    assert repo._effective_profile("gateway").max_devices == 16
    core.baseline["node_id"] = "foreign"
    with pytest.raises(ConfigurationError, match="DEVICE_PROFILE_NOT_VERIFIED"):
        repo._effective_profile("gateway")


def test_uncommissioned_device_fails_but_explicit_test_source_keeps_simulator_path():
    core = Repository(None)
    repo = SensorConfigurationRepository(core, CapabilityProfile(max_buses=1), require_device_profile=True)
    with pytest.raises(ConfigurationError, match="DEVICE_PROFILE_NOT_VERIFIED"):
        repo._effective_profile("gateway")
    core.source = "TEST_GENERATOR"
    assert repo._effective_profile("gateway").max_devices == 16


def test_ed1_one_bus_limit_does_not_change_generic_multibus_contract():
    spec = GatewayConfiguration.model_validate(
        {"node_id": "node", "buses": [{"bus_id": "a"}, {"bus_id": "b"}], "devices": []}
    )
    assert compile_configuration(spec, 1, CapabilityProfile()).revision == 1
    with pytest.raises(ConfigurationError, match="BUS_COUNT_UNSUPPORTED"):
        compile_configuration(spec, 1, CapabilityProfile(max_buses=1))
