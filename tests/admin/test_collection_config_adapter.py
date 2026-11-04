"""只用假 RPC/权限服务检验计划适配器；无连接工厂、环境 DSN 或网络。"""

import hashlib
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from huahai_iot.sensor_configuration import (
    Bus,
    CapabilityProfile,
    ConfigurationError,
    GatewayConfiguration,
    canonical_spec,
    compile_configuration,
    encoded,
)
from huahai_iot_admin.collection_config_adapter import CollectionConfigurationAdapter
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.postgres_repository import PostgresPhase2Repository
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository


@pytest.mark.parametrize(
    ("reason", "status"),
    [("FUNCTION_FORBIDDEN", 403), ("COLLECTION_CONFIGURATION_PLAN_MISMATCH", 409)],
)
def test_database_function_deny_is_forbidden_while_plan_conflict_remains_conflict(reason, status):
    original = psycopg.errors.RaiseException("HUAI_REASON:" + reason)
    with pytest.raises(MetadataRepositoryError) as rejected:
        PostgresPhase2Repository._raise_database_error(original)
    assert rejected.value.reason_code == reason and rejected.value.status_code == status
    assert rejected.value.__cause__ is original


@pytest.fixture
def adapter_scene():
    gateway = SimpleNamespace(gateway_id=str(uuid4()), station_id=str(uuid4()), node_id="synthetic-node")
    station = SimpleNamespace(station_id=gateway.station_id, organization_id=str(uuid4()))
    unit = str(uuid4())
    calls, functions = [], []
    switches = {"deny": set(), "cached": None, "validation": True, "profile_error": False}

    class Repository:
        def get_gateway(self, identifier):
            pytest.fail("设备配置不能回到原技术网关目录")

        def get_station(self, identifier):
            pytest.fail("设备配置不能读取原技术基地")

        def _protected_rpc(self, action, sql, values=(), **scope):
            calls.append((action, sql, values, scope))
            if "collection_configuration_pond" in sql:
                return {"organization_id": station.organization_id, "unit_id": unit}
            if "pond_configuration_context" in sql:
                assert values == (gateway.gateway_id, unit)
                return {
                    "organization_id": station.organization_id, "unit_id": unit,
                    "gateway_id": gateway.gateway_id, "station_id": station.station_id,
                    "node_id": gateway.node_id, "source_type": "DEVICE",
                    "technical_station_id": str(uuid4()), "point_ids": [],
                }
            if "configuration_target_authorize" in sql:
                return True
            if "configuration_replay" in sql:
                return switches["cached"]
            return {"state": "PENDING", "device_applied": False}

    class Functions:
        def require(self, user, code, org, *, surface):
            functions.append((user, code, org, surface))
            if code in switches["deny"]:
                raise MetadataRepositoryError(403, "FUNCTION_FORBIDDEN", "synthetic deny")

    class Configurations(SensorConfigurationRepository):
        def preview(self, identifier, desired, expected, unit_id):
            assert unit_id == unit
            if switches["profile_error"]:
                raise ConfigurationError("DEVICE_PROFILE_NOT_VERIFIED")
            return SimpleNamespace(configuration=compile_configuration(desired, expected + 1, self.profile))

    repository = Repository()
    configurations = Configurations(
        repository, CapabilityProfile(), require_device_profile=True, require_metric_admission=True
    )
    user = object()
    adapter = CollectionConfigurationAdapter(
        repository,
        configurations,
        lambda desired, identifier, unit_id: switches["validation"] if unit_id == unit else False,
        function_permission_service=Functions(),
        current_principal=lambda: user,
    )
    desired = GatewayConfiguration(node_id=gateway.node_id, buses=(Bus(bus_id="main"),), devices=())
    return SimpleNamespace(
        adapter=adapter,
        gateway=gateway,
        station=station,
        calls=calls,
        functions=functions,
        switches=switches,
        desired=desired,
        configurations=configurations,
        user=user,
        change_id=str(uuid4()),
        command_id=str(uuid4()),
    )


def save(scene, **overrides):
    arguments = dict(change_id=scene.change_id, side="SOURCE", command_payload_hash="a" * 64)
    arguments.update(overrides)
    return scene.adapter.save(scene.gateway.gateway_id, scene.desired, 1, scene.command_id, **arguments)


@pytest.mark.parametrize("method", ["get", "save", "point"])
def test_function_deny_wins_before_actual_rpc_even_with_gateway_role(adapter_scene, method):
    scene = adapter_scene
    scene.switches["deny"].add("gateway:update")
    with pytest.raises(MetadataRepositoryError, match="synthetic deny"):
        if method == "get":
            scene.adapter.get(scene.gateway.gateway_id)
        elif method == "point":
            scene.adapter.ensure_point(scene.change_id, scene.gateway.gateway_id, uuid4(), uuid4(), "reason")
        else:
            save(scene)
    assert all('collection_configuration_pond' in call[1] for call in scene.calls)


def test_target_creation_and_target_replay_require_fresh_sensor_function(adapter_scene):
    scene = adapter_scene
    scene.switches["deny"].add("sensor:update")
    with pytest.raises(MetadataRepositoryError, match="synthetic deny"):
        scene.adapter.ensure_point(scene.change_id, scene.gateway.gateway_id, uuid4(), uuid4(), "reason")
    scene.switches["cached"] = {"replayed": True}
    with pytest.raises(MetadataRepositoryError, match="synthetic deny"):
        save(scene, side="TARGET")
    assert not any("configuration_replay" in sql or "point_create" in sql for _, sql, _, _ in scene.calls)


def test_original_save_hashes_and_preview_are_kept_but_plan_sql_is_bound_per_call(adapter_scene):
    scene = adapter_scene
    original_call = scene.configurations._call
    assert save(scene)["device_applied"] is False
    replay = next(call for call in scene.calls if "configuration_replay" in call[1])
    write = next(call for call in scene.calls if "configuration_save" in call[1])
    assert "collection_plan_configuration_replay" in replay[1]
    assert "collection_plan_configuration_save" in write[1]
    assert replay[2][:3] == (scene.change_id, "SOURCE", scene.gateway.gateway_id)
    assert write[2][:4] == (scene.change_id, "SOURCE", scene.gateway.gateway_id, 1)
    original = hashlib.sha256(encoded({
        "expected_revision": 1, "desired": canonical_spec(scene.desired),
    })).hexdigest()
    expected = hashlib.sha256(
        f"collection-plan-v1:{scene.change_id}:SOURCE:{'a' * 64}:{original}".encode()
    ).hexdigest()
    assert replay[2][-1] == write[2][-2] == expected
    assert scene.configurations._call == original_call and "_call" not in scene.configurations.__dict__
    assert scene.configurations.require_device_profile and scene.configurations.require_metric_admission
    assert all(
        org == scene.station.organization_id and surface == "BACKEND"
        for _, _, org, surface in scene.functions
    )


def test_changed_business_body_does_not_reuse_the_same_normal_cache_digest(adapter_scene):
    scene = adapter_scene
    save(scene)
    old = next(call[2][-1] for call in scene.calls if "configuration_replay" in call[1])
    scene.calls.clear()
    save(scene, command_payload_hash="b" * 64)
    changed = next(call[2][-1] for call in scene.calls if "configuration_replay" in call[1])
    assert changed != old


def test_plan_replay_runs_before_preview_but_after_fresh_function_authorization(adapter_scene):
    scene = adapter_scene
    scene.switches.update(cached={"replayed": True}, profile_error=True)
    assert save(scene) == {"replayed": True}
    assert scene.functions and not any("configuration_save" in sql for _, sql, _, _ in scene.calls)
    scene.calls.clear()
    scene.switches["deny"].add("gateway:update")
    with pytest.raises(MetadataRepositoryError):
        save(scene)
    assert all('collection_configuration_pond' in call[1] for call in scene.calls)


def test_profile_rejection_and_untrusted_published_template_do_not_save(adapter_scene):
    scene = adapter_scene
    scene.switches["profile_error"] = True
    with pytest.raises(ConfigurationError, match="DEVICE_PROFILE_NOT_VERIFIED"):
        save(scene)
    assert not any("configuration_save" in sql for _, sql, _, _ in scene.calls)
    scene.switches.update(profile_error=False, validation=1)
    with pytest.raises(MetadataRepositoryError):
        save(scene)
    assert not any("configuration_save" in sql for _, sql, _, _ in scene.calls)


def test_missing_function_service_has_no_role_only_fallback(adapter_scene):
    scene = adapter_scene
    scene.adapter.function_permission_service = None
    with pytest.raises(MetadataRepositoryError):
        save(scene)
    assert all('collection_configuration_pond' in call[1] for call in scene.calls)
