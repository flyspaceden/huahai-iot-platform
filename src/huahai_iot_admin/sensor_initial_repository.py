"""本人首次探头任务；整盒原始配置只在服务端编译，不进入公开DTO。"""

from __future__ import annotations

import hashlib
import json

from psycopg.types.json import Jsonb

from huahai_iot.sensor_configuration import Bus, CapabilityProfile, ConfigurationError, encoded

from .metadata_repository import MetadataRepositoryError
from .sensor_config_repository import SensorConfigurationRepository, profile_for_buses
from .sensor_initial_api import public_job, public_options
from .sensor_initial_plan import build_initial_probe_plan


class SensorInitializationRepository:
    def __init__(self, repository, *, profile=None):
        self.repository = repository
        self.profile = profile or CapabilityProfile(max_buses=1)
        self.archive = SensorConfigurationRepository(repository, self.profile)

    def _call(self, name, signature, values, *, write=False):
        return self.repository._protected_rpc(
            "sensor.create", f"SELECT admin_rpc.sensor_initial_{name}({signature})", values, write=write
        )

    @staticmethod
    def _key(value):
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 256
            or any(ord(c) < 33 or ord(c) > 126 for c in value)
        ):
            raise ConfigurationError("IDEMPOTENCY_KEY_INVALID")
        return hashlib.sha256(value.encode()).hexdigest()

    def _bundle(self, unit_id, gateway_id=None, task_id=None):
        value = self._call("bundle", "%s::uuid,%s::uuid,%s::uuid", (unit_id, gateway_id, task_id))
        if not isinstance(value, dict) or not isinstance(value.get("snapshot"), dict):
            raise MetadataRepositoryError(503, "SENSOR_INITIAL_CONTEXT_INVALID", "首次配置资料暂不可确认。")
        return value

    def _profile(self, bundle):
        baseline = bundle.get("baseline")
        if bundle["source_type"] == "DEVICE":
            if (
                not isinstance(baseline, dict)
                or any(
                    baseline.get(k) != bundle[k]
                    for k in ("node_id", "technical_station_id", "organization_id")
                )
                or any(
                    type(baseline.get(k)) is not int or baseline[k] < 1
                    for k in ("max_devices", "max_channels")
                )
            ):
                raise ConfigurationError("DEVICE_PROFILE_NOT_VERIFIED")
            return self.profile.model_copy(
                update={
                    k: min(getattr(self.profile, k), baseline[k]) for k in ("max_devices", "max_channels")
                }
            )
        return self.profile

    def options(self, unit_id, gateway_id):
        bundle = self._bundle(unit_id, gateway_id)
        value = dict(bundle["options"])
        previous = self.archive._previous(bundle["snapshot"])
        # Only enabled devices reserve an address, exactly as in the compiler.
        value["buses"] = [
            {
                **bus,
                "occupied_addresses": sorted(
                    {
                        device.modbus_address
                        for device in previous.spec.devices
                        if device.enabled and device.bus_id == bus["bus_id"]
                    }
                )
                if previous
                else [],
            }
            for bus in value["buses"]
        ]
        value["limits"] = {
            "min_interval_seconds": self.profile.min_interval_seconds,
            "max_interval_seconds": 86400,
        }
        try:
            profile = self._profile(bundle)
            if previous:
                profile_for_buses(profile, bundle["snapshot"], previous.spec.buses)
        except ConfigurationError as error:
            value["can_create"] = False
            value["readiness"] = {"state": "BLOCKED", "reason_code": error.reason_code}
        return public_options(value, unit_id, gateway_id)

    def list(self, unit_id, gateway_id=None, limit=100, cursor=None):
        return self._call("list", "%s::uuid,%s::uuid,%s,%s::uuid", (unit_id, gateway_id, limit, cursor))

    def get(self, task_id, unit_id):
        return self._call("get", "%s::uuid,%s::uuid", (task_id, unit_id))

    def create(self, body, key, trace_id):
        payload = body.model_dump(mode="json")
        return self._call(
            "create",
            "%s::jsonb,%s,%s,%s::uuid",
            (Jsonb(payload), self._key(key), hashlib.sha256(encoded(payload)).hexdigest(), trace_id),
            write=True,
        )

    @staticmethod
    def _settings(body):
        return {
            k: getattr(body, k)
            for k in ("bus_id", "modbus_address", "interval_seconds", "enabled_channel_keys")
        }

    def _plan(self, task_id, body):
        bundle = self._bundle(str(body.unit_id), task_id=task_id)
        job = bundle["job"]
        # Server source facts include frozen protocol and identities; client cannot supply them.
        if job["can_edit"] is not True:
            raise ConfigurationError("SENSOR_INITIAL_CLOSED")
        previous = self.archive._previous(bundle["snapshot"])
        if previous is None:
            if bundle.get("initial_bus_allowed") is not True:
                raise ConfigurationError("SENSOR_INITIAL_BASE_NOT_READY")
            initial_buses = tuple(Bus(bus_id=name) for name in bundle["snapshot"]["bus_ids"])
        else:
            initial_buses = None
        buses = previous.spec.buses if previous else initial_buses
        plan = build_initial_probe_plan(
            previous,
            node_id=bundle["node_id"],
            job=job,
            settings=body,
            profile=profile_for_buses(self._profile(bundle), bundle["snapshot"], buses),
            initial_buses=initial_buses,
        )
        config = plan.configuration
        return bundle, plan, json.loads(config.payload)

    def preview(self, task_id, body):
        bundle, plan, raw = self._plan(task_id, body)
        # SQL revalidates original-current context and admission using the exact candidate.
        self._call(
            "validate",
            "%s::uuid,%s::uuid,%s,%s,%s::jsonb",
            (task_id, str(body.unit_id), body.expected_task_version, body.expected_revision, Jsonb(raw)),
        )
        job = public_job(bundle["public_job"], str(body.unit_id), initialization_id=task_id)
        return {
            **{
                key: job[key]
                for key in (
                    "mode",
                    "organization_id",
                    "station_id",
                    "unit_id",
                    "gateway_id",
                    "control_eligible",
                )
            },
            "initialization_id": task_id,
            "task_version": body.expected_task_version,
            "expected_revision": body.expected_revision,
            "revision": plan.configuration.revision,
            "payload_hash": plan.configuration.sha256,
            "payload_size": len(plan.configuration.payload),
            "noop": plan.noop,
            "device_applied": False,
            "application_status": "PENDING_NOT_APPLIED",
            "new_device_config": self._settings(body),
        }

    def save(self, task_id, body, key, trace_id):
        request = body.model_dump(mode="json")
        key_hash, request_hash = self._key(key), hashlib.sha256(encoded(request)).hexdigest()
        cached = self._call(
            "replay", "%s::uuid,%s::uuid,%s,%s", (task_id, str(body.unit_id), key_hash, request_hash)
        )
        if cached is not None:
            return cached
        _, plan, _ = self._plan(task_id, body)
        value = self._call(
            "save",
            "%s::uuid,%s::jsonb,%s,%s,%s,%s,%s::uuid",
            (
                task_id,
                Jsonb(request),
                plan.configuration.payload.decode(),
                plan.configuration.sha256,
                key_hash,
                request_hash,
                trace_id,
            ),
            write=True,
        )
        # Completion may have been reconciled before the CAS check. Commit that monotonic
        # fact, then report closure outside the transaction rather than rolling it back.
        if value.get("closed") is True:
            raise ConfigurationError("SENSOR_INITIAL_CLOSED")
        return value
