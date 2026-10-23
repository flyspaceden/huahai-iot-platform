"""Internal configuration journal adapter. Not yet installed as an HTTP route.

Templates supplied here must be resolved from the published-template service
before public editing is wired. Journal storage is not device application.
"""

from __future__ import annotations

import hashlib
import json
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from huahai_iot.sensor_configuration import (
    CapabilityProfile,
    CompiledConfiguration,
    ConfigurationError,
    GatewayConfiguration,
    canonical_spec,
    encoded,
    plan_configuration,
)

from .metadata_repository import MetadataRepositoryError


class SensorConfigurationRepository:
    def __init__(
        self,
        repository,
        profile: CapabilityProfile,
        *,
        require_device_profile=False,
        require_metric_admission=False,
    ):
        self.repository = repository
        self.profile = profile
        self.require_device_profile = require_device_profile
        self.require_metric_admission = require_metric_admission

    def _effective_profile(self, identifier):
        gateway, station = self._context(identifier)
        if not self.require_device_profile or station.source_type != "DEVICE":
            return self.profile
        baseline = self._call(
            gateway,
            station,
            "gateway.read",
            "SELECT admin_rpc.sensor_app_gateway_baseline_get(%s::uuid)",
            (gateway.gateway_id,),
        )
        if (
            not baseline
            or baseline.get("node_id") != gateway.node_id
            or baseline.get("station_id") != station.station_id
            or baseline.get("organization_id") != station.organization_id
        ):
            raise ConfigurationError("DEVICE_PROFILE_NOT_VERIFIED")
        if any(
            type(baseline.get(key)) is not int or baseline[key] < 1 for key in ("max_devices", "max_channels")
        ):
            raise ConfigurationError("DEVICE_PROFILE_NOT_VERIFIED")
        return self.profile.model_copy(
            update={
                "max_devices": min(self.profile.max_devices, baseline["max_devices"]),
                "max_channels": min(self.profile.max_channels, baseline["max_channels"]),
            }
        )

    def _context(self, identifier):
        gateway = self.repository.get_gateway(identifier)
        if gateway is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到网关。")
        station = self.repository.get_station(gateway.station_id)
        if station is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "未找到基地。")
        return gateway, station

    def _call(self, gateway, station, action, statement, values, write=False):
        return self.repository._protected_rpc(
            action,
            statement,
            values,
            organization_id=station.organization_id,
            station_id=station.station_id,
            write=write,
        )

    def get(self, identifier):
        gateway, station = self._context(identifier)
        return self._call(
            gateway,
            station,
            "gateway.read",
            "SELECT admin_rpc.sensor_configuration_get(%s::uuid)",
            (gateway.gateway_id,),
        )

    def _previous(self, snapshot):
        if not snapshot["binding_current"]:
            raise ConfigurationError("GATEWAY_MOVE_REQUIRES_MIGRATION")
        if snapshot["desired_revision"] == 0:
            return None
        payload = snapshot["payload"]
        body = json.loads(payload)
        if body.pop("schema") != "HH-CONFIG-v1":
            raise ConfigurationError("STORED_CONFIG_INVALID")
        revision = body.pop("revision")
        spec = GatewayConfiguration.model_validate(body, context={"catalog_archive": True})
        # A tightened capability profile must not prevent reading an older
        # target in order to edit it into compliance. Validate its frozen bytes
        # and schema here; apply current capacity limits to the NEW target.
        raw = encoded({"schema": "HH-CONFIG-v1", "revision": revision, **canonical_spec(spec)})
        compiled = CompiledConfiguration(spec, revision, raw, hashlib.sha256(raw).hexdigest())
        if (
            raw.decode() != payload
            or compiled.sha256 != snapshot["payload_hash"]
            or revision != snapshot["desired_revision"]
        ):
            raise ConfigurationError("STORED_CONFIG_INVALID")
        return compiled

    def preview(self, identifier, desired: GatewayConfiguration, expected_revision: int):
        snapshot = self.get(identifier)
        if snapshot["node_id"] != desired.node_id:
            raise ConfigurationError("GATEWAY_NODE_MISMATCH")
        plan = plan_configuration(
            self._previous(snapshot), desired, expected_revision, self._effective_profile(identifier)
        )
        if self.require_metric_admission:
            gateway, station = self._context(identifier)
            accepted = self._call(
                gateway,
                station,
                "gateway.read",
                "SELECT admin_rpc.sensor_configuration_metric_preview(%s::uuid,%s::jsonb)",
                (gateway.gateway_id, Jsonb(canonical_spec(desired))),
            )
            if accepted is not True:
                raise ConfigurationError("CONFIG_METRIC_VALIDATION_UNAVAILABLE")
        return plan

    def save(
        self,
        identifier,
        desired: GatewayConfiguration,
        expected_revision: int,
        idempotency_key: str,
        trace_id: str | None = None,
    ):
        if (
            not isinstance(idempotency_key, str)
            or not 1 <= len(idempotency_key) <= 256
            or any(ord(c) < 33 or ord(c) > 126 for c in idempotency_key)
        ):
            raise ConfigurationError("IDEMPOTENCY_KEY_INVALID")
        trace = str(UUID(trace_id)) if trace_id else str(uuid4())
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest()
        request_hash = hashlib.sha256(
            encoded({"expected_revision": expected_revision, "desired": canonical_spec(desired)})
        ).hexdigest()
        gateway, station = self._context(identifier)
        cached = self._call(
            gateway,
            station,
            "gateway.update",
            "SELECT admin_rpc.sensor_configuration_replay(%s::uuid,%s,%s)",
            (gateway.gateway_id, key_hash, request_hash),
            write=True,
        )
        if cached is not None:
            return cached
        plan = self.preview(identifier, desired, expected_revision)
        config: CompiledConfiguration = plan.configuration
        return self._call(
            gateway,
            station,
            "gateway.update",
            "SELECT admin_rpc.sensor_configuration_save(%s::uuid,%s,%s,%s,%s,%s,%s::uuid)",
            (
                gateway.gateway_id,
                expected_revision,
                config.payload.decode(),
                config.sha256,
                key_hash,
                request_hash,
                trace,
            ),
            write=True,
        )
