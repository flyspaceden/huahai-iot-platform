"""纯首次追加计划；沿用原编译器，不接受客户端的整盒目标或旧探头对象。"""

from __future__ import annotations

import json
from collections.abc import Mapping

from huahai_iot.sensor_configuration import (
    Bus,
    CapabilityProfile,
    Channel,
    CompiledConfiguration,
    ConfigurationError,
    GatewayConfiguration,
    PhysicalSensor,
    Template,
    encoded,
    plan_configuration,
)

from .metadata_repository import MetadataRepositoryError
from .sensor_initial_models import SensorInitializationConfiguration


def assert_only_initial_probe_changed(previous: dict | None, candidate: dict, asset_id: str):
    """顺应规范排序，剔除唯一新资产后，旧配置必须原样保留（包括JSON类型）。"""
    devices = candidate.get("devices")
    if not isinstance(devices, list) or len([d for d in devices if d.get("asset_id") == asset_id]) != 1:
        raise ConfigurationError("SENSOR_INITIAL_APPEND_ONLY")
    remaining = [d for d in devices if d.get("asset_id") != asset_id]
    if previous is None:
        if remaining:
            raise ConfigurationError("SENSOR_INITIAL_APPEND_ONLY")
        return
    previous_devices = previous.get("devices", [])
    if len([d for d in previous_devices if d.get("asset_id") == asset_id]) > 1:
        raise ConfigurationError("SENSOR_INITIAL_APPEND_ONLY")
    previous_others = [d for d in previous_devices if d.get("asset_id") != asset_id]
    if encoded(remaining) != encoded(previous_others):
        raise ConfigurationError("SENSOR_INITIAL_APPEND_ONLY")
    before = {key: value for key, value in previous.items() if key not in {"devices", "revision"}}
    after = {key: value for key, value in candidate.items() if key not in {"devices", "revision"}}
    if encoded(before) != encoded(after):
        raise ConfigurationError("SENSOR_INITIAL_APPEND_ONLY")


def build_initial_probe_plan(
    previous: CompiledConfiguration | None,
    *,
    node_id: str,
    job: Mapping,
    settings: SensorInitializationConfiguration,
    profile: CapabilityProfile,
    initial_buses: tuple[Bus, ...] | None = None,
):
    """job与initial_buses只来自已授权服务器事实；first-bus策略由服务端决定。"""
    if str(settings.unit_id) != str(job.get("unit_id")):
        raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "任务不属于当前塘口或地块。")
    if job.get("can_edit") is not True:
        raise MetadataRepositoryError(409, "SENSOR_INITIAL_CLOSED", "本次首次配置已结束。")
    if type(job.get("version")) is not int or job["version"] != settings.expected_task_version:
        raise MetadataRepositoryError(409, "SENSOR_INITIAL_VERSION_CONFLICT", "任务已变化，请重新读取。")
    template = Template.model_validate(job["template"])
    channel_ids = job.get("channel_ids")
    keys = {output.channel_key for output in template.outputs}
    enabled = set(settings.enabled_channel_keys)
    if not enabled <= keys:
        raise ConfigurationError("INVALID_CHANNEL_SELECTION")
    if not isinstance(channel_ids, Mapping) or set(channel_ids) != keys:
        raise MetadataRepositoryError(503, "SENSOR_INITIAL_CONTEXT_INVALID", "新探头身份暂不可确认。")
    if previous is None:
        if not initial_buses:
            raise ConfigurationError("SENSOR_INITIAL_BASE_NOT_READY")
        buses, devices = initial_buses, ()
    else:
        buses, devices = previous.spec.buses, previous.spec.devices
    existing = next((device for device in devices if device.asset_id == job["asset_id"]), None)
    if job.get("target_revision") is not None and existing is None:
        raise ConfigurationError("SENSOR_INITIAL_CONTEXT_CHANGED")
    if existing is not None:
        from .sensor_catalog import canonical_template

        if (
            job.get("target_revision") is None
            or existing.point_id != job["point_id"]
            or encoded(canonical_template(existing.template)) != encoded(canonical_template(template))
            or {channel.channel_key: channel.channel_id for channel in existing.channels} != dict(channel_ids)
        ):
            raise ConfigurationError("SENSOR_INITIAL_CONTEXT_CHANGED")
    prior_channels = {channel.channel_key: channel for channel in existing.channels} if existing else {}
    semantic_changed = existing is not None and (
        existing.bus_id != settings.bus_id or existing.modbus_address != settings.modbus_address
    )
    new_device = PhysicalSensor(
        asset_id=job["asset_id"],
        point_id=job["point_id"],
        bus_id=settings.bus_id,
        modbus_address=settings.modbus_address,
        interval_seconds=settings.interval_seconds,
        enabled=True,
        template=template,
        channels=tuple(
            Channel(
                channel_id=channel_ids[key],
                channel_key=key,
                binding_revision=(prior_channels[key].binding_revision + int(semantic_changed))
                if key in prior_channels
                else 1,
                enabled=key in enabled,
            )
            for key in sorted(keys)
        ),
    )
    other_devices = tuple(device for device in devices if device.asset_id != job["asset_id"])
    desired = GatewayConfiguration(node_id=node_id, buses=buses, devices=(*other_devices, new_device))
    plan = plan_configuration(previous, desired, settings.expected_revision, profile)
    assert_only_initial_probe_changed(
        json.loads(previous.payload) if previous else None,
        json.loads(plan.configuration.payload),
        job["asset_id"],
    )
    return plan
