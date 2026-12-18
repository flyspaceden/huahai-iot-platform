"""Thread-safe Phase 2 metadata operations for the memory demo adapter.

The mixin is deliberately persistence-neutral at the API boundary, but its
atomicity guarantee applies only to one Python process.  A PostgreSQL adapter
must later replace it with transactions, RPC/RLS enforcement, and database
constraints from the Phase 0 migration.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, TypeVar
from uuid import uuid4

from huahai_iot.remote_monitoring import configure as configure_remote

from .models import (
    ChangeRequestRecord,
    ChangeRequestReview,
    ChangeRequestStatus,
    DataTruth,
    GatewayCredentialRecord,
    GatewayRecord,
    GatewayStatus,
    MetricDefinitionRecord,
    OrganizationRecord,
    OrganizationStatus,
    SecurityAuditEvent,
    SensorCalibrationRecord,
    SensorRecord,
    SensorStatus,
    StationRecord,
    StationStatus,
)
from .security import canonical_json_hash

T = TypeVar("T")


class MetadataRepositoryError(Exception):
    """A safe domain failure with a stable API reason code."""

    def __init__(self, status_code: int, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason_code = reason_code
        self.message = message


@dataclass(frozen=True, slots=True)
class WriteCommand:
    actor_id: str
    route_key: str
    request_hash: str
    audit_event: SecurityAuditEvent
    idempotency_key_hash: str | None = None


@dataclass(frozen=True, slots=True)
class WriteResult:
    value: Any
    replayed: bool = False


DEFAULT_METRICS = (
    MetricDefinitionRecord(40105, "在线状态", "bool", "BOOLEAN"),
    MetricDefinitionRecord(41101, "空气温度", "℃"),
    MetricDefinitionRecord(41102, "相对湿度", "%"),
    MetricDefinitionRecord(41105, "光照强度", "lux"),
    MetricDefinitionRecord(41107, "二氧化碳", "ppm"),
    MetricDefinitionRecord(41108, "氨气", "ppm"),
    MetricDefinitionRecord(41201, "水温", "℃"),
    MetricDefinitionRecord(41202, "pH", "—", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(41203, "浊度", "NTU"),
    MetricDefinitionRecord(41204, "电导率", "μS/cm", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(41206, "溶解氧", "mg/L"),
    MetricDefinitionRecord(41207, "氨氮", "mg/L"),
    MetricDefinitionRecord(41208, "亚硝酸盐", "mg/L"),
    MetricDefinitionRecord(41209, "蓝绿藻浓度", "cells/mL"),
    MetricDefinitionRecord(41212, "硝酸盐", "mg/L"),
    MetricDefinitionRecord(41213, "氧化还原电位（ORP）", "mV"),
    MetricDefinitionRecord(41301, "土壤温度", "℃"),
    MetricDefinitionRecord(41302, "土壤湿度", "%VWC"),
    MetricDefinitionRecord(41303, "土壤电导率", "mS/cm"),
    MetricDefinitionRecord(41304, "土壤pH", "—"),
    MetricDefinitionRecord(41307, "速效氮", "mg/kg"),
    MetricDefinitionRecord(41308, "速效磷", "mg/kg"),
    MetricDefinitionRecord(41309, "速效钾", "mg/kg"),
    MetricDefinitionRecord(41311, "底泥氨氮", "mg/kg"),
    MetricDefinitionRecord(42201, "个体重量", "kg", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42202, "平均日龄", "d"),
    MetricDefinitionRecord(42203, "存栏数量", "头", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42204, "品种信息", "string", "STRING"),
    MetricDefinitionRecord(42208, "日采食量", "kg", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42211, "日饮水量", "L", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42215, "活动量指数", "—"),
    MetricDefinitionRecord(42216, "体温", "℃"),
    MetricDefinitionRecord(42301, "存栏数量", "只", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42302, "平均日龄", "d"),
    MetricDefinitionRecord(42303, "品种信息", "string", "STRING"),
    MetricDefinitionRecord(42304, "平均体重", "kg", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42305, "日产蛋量", "枚"),
    MetricDefinitionRecord(42306, "产蛋率", "%"),
    MetricDefinitionRecord(42310, "采食活跃度", "%"),
    MetricDefinitionRecord(42312, "活动量指数", "—"),
    MetricDefinitionRecord(42401, "鱼群密度", "尾/m³", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42402, "平均日龄", "d"),
    MetricDefinitionRecord(42403, "存活数量", "尾", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42404, "平均体重", "kg", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42405, "品种信息", "string", "STRING"),
    MetricDefinitionRecord(42406, "摄食活跃度", "%", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42407, "游动速度", "cm/s"),
    MetricDefinitionRecord(42410, "单次投喂量", "kg"),
    MetricDefinitionRecord(42411, "日摄食量", "kg", registry_status="PENDING_CONFIRMATION"),
    MetricDefinitionRecord(42413, "生长阶段", "string", "STRING"),
    MetricDefinitionRecord(
        42414,
        "DNA品种编码",
        "string",
        "STRING",
        "PENDING_CONFIRMATION",
    ),
)


class Phase2MetadataMixin:
    """Methods mixed into :class:`InMemoryAdminRepository`."""

    def _init_phase2_metadata(
        self,
        *,
        gateways: tuple[GatewayRecord, ...] | list[GatewayRecord] = (),
        sensors: tuple[SensorRecord, ...] | list[SensorRecord] = (),
        credentials: tuple[GatewayCredentialRecord, ...] | list[GatewayCredentialRecord] = (),
        calibrations: tuple[SensorCalibrationRecord, ...] | list[SensorCalibrationRecord] = (),
        metrics: tuple[MetricDefinitionRecord, ...] | list[MetricDefinitionRecord] = DEFAULT_METRICS,
        change_requests: tuple[ChangeRequestRecord, ...] | list[ChangeRequestRecord] = (),
    ) -> None:
        self._gateways = {item.gateway_id: item for item in gateways}
        self._sensors = {item.sensor_id: item for item in sensors}
        self._credentials = {item.credential_id: item for item in credentials}
        self._calibrations = {item.calibration_id: item for item in calibrations}
        self._metrics = {item.code: item for item in metrics}
        self._change_requests = {item.request_id: item for item in change_requests}
        self._idempotency: dict[tuple[str, str, str], tuple[str, Any]] = {}
        if len(self._gateways) != len(gateways):
            raise ValueError("gateways must have unique ids")
        if len({item.gateway_code for item in gateways}) != len(gateways):
            raise ValueError("gateways must have unique codes")
        if len({item.node_id for item in gateways}) != len(gateways):
            raise ValueError("gateways must have unique node ids")
        if any(item.station_id not in self._stations for item in gateways):
            raise ValueError("every gateway must reference a known station")
        if len(self._sensors) != len(sensors):
            raise ValueError("sensors must have unique ids")
        if len({item.sensor_code for item in sensors}) != len(sensors):
            raise ValueError("sensors must have unique codes")
        if any(item.gateway_id not in self._gateways for item in sensors):
            raise ValueError("every sensor must reference a known gateway")
        if any(item.gateway_id not in self._gateways for item in credentials):
            raise ValueError("every credential must reference a known gateway")
        if any(item.sensor_id not in self._sensors for item in calibrations):
            raise ValueError("every calibration must reference a known sensor")

    def _write(self, command: WriteCommand, operation: Callable[[], T]) -> WriteResult:
        with self._lock:
            idempotency_identity: tuple[str, str, str] | None = None
            if command.idempotency_key_hash is not None:
                idempotency_identity = (
                    command.actor_id,
                    command.route_key,
                    command.idempotency_key_hash,
                )
                previous = self._idempotency.get(idempotency_identity)
                if previous is not None:
                    previous_hash, previous_value = previous
                    if previous_hash != command.request_hash:
                        raise MetadataRepositoryError(
                            409,
                            "IDEMPOTENCY_KEY_REUSED",
                            "The idempotency key was already used for a different request.",
                        )
                    return WriteResult(deepcopy(previous_value), replayed=True)

            value = operation()
            # Domain mutation and its success audit are committed under one lock.
            self._audit_events.append(command.audit_event)
            if idempotency_identity is not None:
                self._idempotency[idempotency_identity] = (
                    command.request_hash,
                    deepcopy(value),
                )
            return WriteResult(deepcopy(value))

    @staticmethod
    def _version_guard(actual: int, expected: int) -> None:
        if actual != expected:
            raise MetadataRepositoryError(
                409,
                "VERSION_CONFLICT",
                "The resource version changed; reload before retrying.",
            )

    def _station_locked(self, identifier: str) -> StationRecord | None:
        direct = self._stations.get(identifier)
        if direct is not None:
            return direct
        return next(
            (item for item in self._stations.values() if item.station_code == identifier),
            None,
        )

    def _gateway_locked(self, identifier: str) -> GatewayRecord | None:
        direct = self._gateways.get(identifier)
        if direct is not None:
            return direct
        return next(
            (item for item in self._gateways.values() if item.gateway_code == identifier),
            None,
        )

    def _sensor_locked(self, identifier: str) -> SensorRecord | None:
        direct = self._sensors.get(identifier)
        if direct is not None:
            return direct
        return next(
            (item for item in self._sensors.values() if item.sensor_code == identifier),
            None,
        )

    def list_gateways(self) -> list[GatewayRecord]:
        with self._lock:
            return sorted(self._gateways.values(), key=lambda item: item.gateway_code)

    def get_gateway(self, identifier: str) -> GatewayRecord | None:
        with self._lock:
            return self._gateway_locked(identifier)

    def list_sensors(self) -> list[SensorRecord]:
        with self._lock:
            return sorted(self._sensors.values(), key=lambda item: item.sensor_code)

    def get_sensor(self, identifier: str) -> SensorRecord | None:
        with self._lock:
            return self._sensor_locked(identifier)

    def list_metrics(self) -> list[MetricDefinitionRecord]:
        with self._lock:
            return sorted(self._metrics.values(), key=lambda item: item.code)

    def list_gateway_credentials(self, gateway_id: str) -> list[GatewayCredentialRecord]:
        with self._lock:
            return sorted(
                (item for item in self._credentials.values() if item.gateway_id == gateway_id),
                key=lambda item: item.version_no,
            )

    def list_sensor_calibrations(self, sensor_id: str) -> list[SensorCalibrationRecord]:
        with self._lock:
            return deepcopy(
                sorted(
                    (item for item in self._calibrations.values() if item.sensor_id == sensor_id),
                    key=lambda item: item.version_no,
                )
            )

    def get_change_request(self, request_id: str) -> ChangeRequestRecord | None:
        with self._lock:
            return deepcopy(self._change_requests.get(request_id))

    def create_organization(
        self,
        *,
        name: str,
        credit_subject_ref: str | None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> OrganizationRecord:
            item = OrganizationRecord(
                organization_id=uuid4().hex,
                name=name,
                status=OrganizationStatus.INACTIVE,
                data_truth=DataTruth.FIELD_UNVERIFIED,
                source_type="ADMIN_MANAGED",
                truth_label="管理建档（现场遥测未验收）",
                field_telemetry_verified=False,
                credit_subject_ref=credit_subject_ref,
            )
            self._organizations[item.organization_id] = item
            return item

        return self._write(command, operation)

    def update_organization(
        self,
        organization_id: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> OrganizationRecord:
            item = self._organizations.get(organization_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            updated = replace(item, version=item.version + 1, **changes)
            self._organizations[item.organization_id] = updated
            return updated

        return self._write(command, operation)

    def transition_organization(
        self,
        organization_id: str,
        *,
        expected_version: int,
        target_status: OrganizationStatus,
        command: WriteCommand,
    ) -> WriteResult:
        allowed = {
            OrganizationStatus.INACTIVE: {OrganizationStatus.ACTIVE},
            OrganizationStatus.ACTIVE: {
                OrganizationStatus.SUSPENDED,
                OrganizationStatus.INACTIVE,
            },
            OrganizationStatus.SUSPENDED: {
                OrganizationStatus.ACTIVE,
                OrganizationStatus.INACTIVE,
            },
        }

        def operation() -> OrganizationRecord:
            item = self._organizations.get(organization_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            current = OrganizationStatus(item.status)
            if target_status not in allowed[current]:
                raise MetadataRepositoryError(
                    409,
                    "STATE_TRANSITION_INVALID",
                    "The requested state transition is not allowed.",
                )
            if target_status is not OrganizationStatus.ACTIVE and any(
                station.organization_id == item.organization_id
                and StationStatus(station.status) is StationStatus.ACTIVE
                for station in self._stations.values()
            ):
                raise MetadataRepositoryError(
                    409,
                    "ORGANIZATION_ACTIVE_STATIONS_PRESENT",
                    "Active stations must be transitioned before the organization.",
                )
            updated = replace(item, status=target_status, version=item.version + 1)
            self._organizations[item.organization_id] = updated
            return updated

        return self._write(command, operation)

    def create_station(
        self,
        *,
        organization_id: str,
        station_code: str,
        name: str,
        station_type: str,
        subtype: str | None,
        province: str | None,
        city: str | None,
        district: str | None,
        latitude: float | None,
        longitude: float | None,
        address_detail: str | None = None,
        remote_monitoring: dict | None = None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> StationRecord:
            if organization_id not in self._organizations:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if any(item.station_code == station_code for item in self._stations.values()):
                raise MetadataRepositoryError(
                    409, "STATION_CODE_CONFLICT", "The station code is already registered."
                )
            item = StationRecord(
                station_id=uuid4().hex,
                organization_id=organization_id,
                station_code=station_code,
                name=name,
                status=StationStatus.INACTIVE,
                source_type="ADMIN_MANAGED",
                data_truth=DataTruth.FIELD_UNVERIFIED,
                truth_label="管理建档（现场遥测未验收）",
                field_telemetry_verified=False,
                station_type=station_type,
                subtype=subtype,
                province=province,
                city=city,
                district=district,
                address_detail=address_detail,
                latitude=latitude,
                longitude=longitude,
                remote_monitoring=(
                    configure_remote(
                        remote_monitoring, None, longitude, latitude, command.audit_event.occurred_at
                    )
                    if remote_monitoring
                    else None
                ),
            )
            self._stations[item.station_id] = item
            return item

        return self._write(command, operation)

    def update_station(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> StationRecord:
            item = self._station_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            updated_changes = dict(changes)
            if "remote_monitoring" in updated_changes:
                updated_changes["remote_monitoring"] = configure_remote(
                    updated_changes["remote_monitoring"],
                    item.remote_monitoring,
                    updated_changes.get("longitude", item.longitude),
                    updated_changes.get("latitude", item.latitude),
                    command.audit_event.occurred_at,
                )
            updated = replace(item, version=item.version + 1, **updated_changes)
            self._stations[item.station_id] = updated
            return updated

        return self._write(command, operation)

    def transition_station(
        self,
        identifier: str,
        *,
        expected_version: int,
        target_status: StationStatus,
        command: WriteCommand,
    ) -> WriteResult:
        allowed = {
            StationStatus.INACTIVE: {StationStatus.ACTIVE},
            StationStatus.ACTIVE: {StationStatus.MAINTENANCE, StationStatus.INACTIVE},
            StationStatus.MAINTENANCE: {StationStatus.ACTIVE, StationStatus.INACTIVE},
        }

        def operation() -> StationRecord:
            item = self._station_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            current = StationStatus(item.status)
            if target_status not in allowed[current]:
                raise MetadataRepositoryError(
                    409,
                    "STATE_TRANSITION_INVALID",
                    "The requested state transition is not allowed.",
                )
            if target_status is StationStatus.ACTIVE:
                organization = self._organizations[item.organization_id]
                if OrganizationStatus(organization.status) is not OrganizationStatus.ACTIVE:
                    raise MetadataRepositoryError(
                        409,
                        "STATION_ACTIVE_ORGANIZATION_REQUIRED",
                        "An active organization is required before station activation.",
                    )
            else:
                if any(
                    self._gateways[sensor.gateway_id].station_id == item.station_id
                    and SensorStatus(sensor.status) is SensorStatus.ACTIVE
                    for sensor in self._sensors.values()
                ):
                    raise MetadataRepositoryError(
                        409,
                        "STATION_ACTIVE_SENSORS_PRESENT",
                        "Active sensors must be inactivated before the station transition.",
                    )
                if any(
                    gateway.station_id == item.station_id
                    and GatewayStatus(gateway.auth_status) is GatewayStatus.ACTIVE
                    for gateway in self._gateways.values()
                ):
                    raise MetadataRepositoryError(
                        409,
                        "STATION_ACTIVE_GATEWAYS_PRESENT",
                        "Active gateways must be quarantined before the station transition.",
                    )
            updated = replace(item, status=target_status, version=item.version + 1)
            self._stations[item.station_id] = updated
            return updated

        return self._write(command, operation)

    def create_gateway(
        self,
        *,
        station_id: str,
        gateway_code: str,
        node_id: str,
        serial_no: str | None,
        firmware_version: str | None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> GatewayRecord:
            station = self._station_locked(station_id)
            if station is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if any(item.gateway_code == gateway_code for item in self._gateways.values()):
                raise MetadataRepositoryError(
                    409, "GATEWAY_CODE_CONFLICT", "The gateway code is already registered."
                )
            if any(item.node_id == node_id for item in self._gateways.values()):
                raise MetadataRepositoryError(
                    409, "GATEWAY_NODE_ID_CONFLICT", "The gateway node id is already registered."
                )
            self._ensure_serial_unique_locked(serial_no)
            item = GatewayRecord(
                gateway_id=uuid4().hex,
                station_id=station.station_id,
                gateway_code=gateway_code,
                node_id=node_id,
                serial_no=serial_no,
                firmware_version=firmware_version,
                auth_status=GatewayStatus.PENDING,
            )
            self._gateways[item.gateway_id] = item
            return item

        return self._write(command, operation)

    def _ensure_serial_unique_locked(
        self, serial_no: str | None, *, excluding_gateway_id: str | None = None
    ) -> None:
        if serial_no is None:
            return
        if any(
            item.serial_no == serial_no and item.gateway_id != excluding_gateway_id
            for item in self._gateways.values()
        ):
            raise MetadataRepositoryError(
                409, "GATEWAY_SERIAL_CONFLICT", "The gateway serial number is already registered."
            )

    def update_gateway(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> GatewayRecord:
            item = self._gateway_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if GatewayStatus(item.auth_status) is GatewayStatus.REVOKED:
                raise MetadataRepositoryError(
                    409, "GATEWAY_REVOKED_IMMUTABLE", "A revoked gateway cannot be modified."
                )
            if "serial_no" in changes:
                self._ensure_serial_unique_locked(changes["serial_no"], excluding_gateway_id=item.gateway_id)
            updated = replace(item, version=item.version + 1, **changes)
            if GatewayStatus(updated.auth_status) is GatewayStatus.ACTIVE:
                self._assert_gateway_active_invariants_locked(updated, at)
            self._gateways[item.gateway_id] = updated
            return updated

        return self._write(command, operation)

    def rename_gateway(
        self,
        gateway_id: str,
        *,
        expected_version: int,
        display_name: str,
        command: WriteCommand,
        unit_id: str | None = None,
    ) -> WriteResult:
        del unit_id  # 内存仓库没有塘

        def operation() -> GatewayRecord:
            item = self._gateway_locked(gateway_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if GatewayStatus(item.auth_status) is GatewayStatus.REVOKED:
                raise MetadataRepositoryError(
                    409, "GATEWAY_REVOKED_IMMUTABLE", "A revoked gateway cannot be modified."
                )
            updated = replace(item, version=item.version + 1, display_name=display_name)
            self._gateways[item.gateway_id] = updated
            return updated

        return self._write(command, operation)

    def quarantine_gateway(
        self,
        identifier: str,
        *,
        expected_version: int,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> GatewayRecord:
            item = self._gateway_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            if GatewayStatus(item.auth_status) not in {GatewayStatus.PENDING, GatewayStatus.ACTIVE}:
                raise MetadataRepositoryError(
                    409,
                    "STATE_TRANSITION_INVALID",
                    "The requested state transition is not allowed.",
                )
            self._assert_no_active_gateway_sensors_locked(item)
            updated = replace(
                item,
                auth_status=GatewayStatus.QUARANTINED,
                version=item.version + 1,
            )
            self._gateways[item.gateway_id] = updated
            return updated

        return self._write(command, operation)

    def create_gateway_credential(
        self,
        identifier: str,
        *,
        credential_hash: str,
        hash_key_version: str,
        valid_from: datetime,
        valid_until: datetime | None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> GatewayCredentialRecord:
            gateway = self._gateway_locked(identifier)
            if gateway is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if GatewayStatus(gateway.auth_status) is GatewayStatus.REVOKED:
                raise MetadataRepositoryError(
                    409, "GATEWAY_REVOKED_IMMUTABLE", "A revoked gateway cannot be modified."
                )
            existing = [item for item in self._credentials.values() if item.gateway_id == gateway.gateway_id]
            if any(item.revoked_at is None for item in existing):
                raise MetadataRepositoryError(
                    409,
                    "GATEWAY_CREDENTIAL_CURRENT_EXISTS",
                    "Credential rotation requires a separately approved operation.",
                )
            if valid_until is not None and valid_until <= valid_from:
                raise MetadataRepositoryError(
                    422,
                    "GATEWAY_CREDENTIAL_VALIDITY_INVALID",
                    "Credential validity must end after it starts.",
                )
            item = GatewayCredentialRecord(
                credential_id=uuid4().hex,
                gateway_id=gateway.gateway_id,
                version_no=max((entry.version_no for entry in existing), default=0) + 1,
                credential_hash=credential_hash,
                hash_key_version=hash_key_version,
                valid_from=valid_from,
                valid_until=valid_until,
                created_by=command.actor_id,
            )
            self._credentials[item.credential_id] = item
            return item

        return self._write(command, operation)

    def create_sensor(
        self,
        *,
        gateway_id: str,
        sensor_code: str,
        metric_code: int,
        modbus_address: int | None,
        install_position: str | None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> SensorRecord:
            gateway = self._gateway_locked(gateway_id)
            if gateway is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._require_active_metric_locked(metric_code)
            if any(item.sensor_code == sensor_code for item in self._sensors.values()):
                raise MetadataRepositoryError(
                    409, "SENSOR_CODE_CONFLICT", "The sensor code is already registered."
                )
            self._ensure_sensor_address_unique_locked(gateway.gateway_id, metric_code, modbus_address)
            item = SensorRecord(
                sensor_id=uuid4().hex,
                gateway_id=gateway.gateway_id,
                sensor_code=sensor_code,
                metric_code=metric_code,
                modbus_address=modbus_address,
                install_position=install_position,
                status=SensorStatus.INACTIVE,
            )
            self._sensors[item.sensor_id] = item
            return item

        return self._write(command, operation)

    def _ensure_sensor_address_unique_locked(
        self,
        gateway_id: str,
        metric_code: int,
        modbus_address: int | None,
        *,
        excluding_sensor_id: str | None = None,
    ) -> None:
        if modbus_address is None:
            return
        if any(
            item.gateway_id == gateway_id
            and item.metric_code == metric_code
            and item.modbus_address == modbus_address
            and item.sensor_id != excluding_sensor_id
            for item in self._sensors.values()
        ):
            raise MetadataRepositoryError(
                409,
                "SENSOR_ADDRESS_CONFLICT",
                "The gateway metric and Modbus address are already registered.",
            )

    def update_sensor(
        self,
        identifier: str,
        *,
        expected_version: int,
        changes: dict[str, object],
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> SensorRecord:
            item = self._sensor_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            gateway_id = str(changes.get("gateway_id", item.gateway_id))
            gateway = self._gateway_locked(gateway_id)
            if gateway is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            metric_code = int(changes.get("metric_code", item.metric_code))
            self._require_active_metric_locked(metric_code)
            if (gateway_id != item.gateway_id or metric_code != item.metric_code) and SensorStatus(
                item.status
            ) is not SensorStatus.INACTIVE:
                raise MetadataRepositoryError(
                    409,
                    "SENSOR_INACTIVE_REQUIRED",
                    "The sensor must be inactive before changing its gateway or metric.",
                )
            address = changes.get("modbus_address", item.modbus_address)
            self._ensure_sensor_address_unique_locked(
                gateway.gateway_id,
                metric_code,
                address,
                excluding_sensor_id=item.sensor_id,
            )
            updated = replace(item, version=item.version + 1, **changes)
            if SensorStatus(updated.status) is SensorStatus.ACTIVE:
                self._assert_sensor_activation_locked(updated, at)
            self._sensors[item.sensor_id] = updated
            return updated

        return self._write(command, operation)

    def create_sensor_calibration(
        self,
        identifier: str,
        *,
        version_label: str,
        parameters: dict[str, object],
        calibrated_by: str,
        calibrated_at: datetime,
        valid_from: datetime,
        due_at: datetime | None,
        source_type: str,
        calibration_purpose: str,
        quality_status: str,
        evidence_hash: str,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> SensorCalibrationRecord:
            sensor = self._sensor_locked(identifier)
            if sensor is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            existing = [item for item in self._calibrations.values() if item.sensor_id == sensor.sensor_id]
            if any(item.version_label == version_label for item in existing):
                raise MetadataRepositoryError(
                    409,
                    "CALIBRATION_VERSION_CONFLICT",
                    "The calibration version label already exists.",
                )
            if valid_from < calibrated_at or (due_at is not None and due_at <= valid_from):
                raise MetadataRepositoryError(
                    422,
                    "CALIBRATION_VALIDITY_INVALID",
                    "Calibration validity dates are inconsistent.",
                )
            item = SensorCalibrationRecord(
                calibration_id=uuid4().hex,
                sensor_id=sensor.sensor_id,
                version_no=max((entry.version_no for entry in existing), default=0) + 1,
                version_label=version_label,
                parameters=deepcopy(parameters),
                calibrated_by=calibrated_by,
                calibrated_at=calibrated_at,
                valid_from=valid_from,
                due_at=due_at,
                source_type=source_type,
                calibration_purpose=calibration_purpose,
                quality_status=quality_status,
                evidence_hash=evidence_hash,
                created_by=command.actor_id,
            )
            self._calibrations[item.calibration_id] = item
            return item

        return self._write(command, operation)

    def transition_sensor(
        self,
        identifier: str,
        *,
        expected_version: int,
        target_status: SensorStatus,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        allowed = {
            SensorStatus.INACTIVE: {SensorStatus.ACTIVE},
            SensorStatus.ACTIVE: {
                SensorStatus.INACTIVE,
                SensorStatus.CALIBRATION_DUE,
                SensorStatus.FAULT,
            },
            SensorStatus.CALIBRATION_DUE: {SensorStatus.ACTIVE, SensorStatus.INACTIVE},
            SensorStatus.FAULT: {SensorStatus.ACTIVE, SensorStatus.INACTIVE},
        }

        def operation() -> SensorRecord:
            item = self._sensor_locked(identifier)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(item.version, expected_version)
            current = SensorStatus(item.status)
            if target_status not in allowed[current]:
                raise MetadataRepositoryError(
                    409,
                    "STATE_TRANSITION_INVALID",
                    "The requested state transition is not allowed.",
                )
            if target_status is SensorStatus.ACTIVE:
                self._assert_sensor_activation_locked(item, at)
            updated = replace(item, status=target_status, version=item.version + 1)
            self._sensors[item.sensor_id] = updated
            return updated

        return self._write(command, operation)

    def _assert_sensor_activation_locked(self, sensor: SensorRecord, at: datetime) -> None:
        self._require_active_metric_locked(sensor.metric_code)
        gateway = self._gateways[sensor.gateway_id]
        if GatewayStatus(gateway.auth_status) is not GatewayStatus.ACTIVE:
            raise MetadataRepositoryError(
                409,
                "SENSOR_ACTIVE_GATEWAY_REQUIRED",
                "The parent gateway must be active before sensor activation.",
            )
        station = self._stations[gateway.station_id]
        if StationStatus(station.status) is not StationStatus.ACTIVE:
            raise MetadataRepositoryError(
                409,
                "SENSOR_ACTIVE_STATION_REQUIRED",
                "The parent station must be active before sensor activation.",
            )
        valid = any(
            item.sensor_id == sensor.sensor_id
            and item.revoked_at is None
            and item.source_type != "LEGACY_IMPORT"
            and item.calibration_purpose == "SENSOR_MEASUREMENT"
            and item.quality_status == "VERIFIED"
            and item.valid_from <= at
            and item.due_at is not None
            and item.due_at > at
            for item in self._calibrations.values()
        )
        if not valid:
            raise MetadataRepositoryError(
                409,
                "SENSOR_VALID_CALIBRATION_REQUIRED",
                "A current verified calibration is required before activation.",
            )
        conflict = any(
            other.sensor_id != sensor.sensor_id
            and SensorStatus(other.status) is SensorStatus.ACTIVE
            and other.metric_code == sensor.metric_code
            and self._gateways[other.gateway_id].station_id == gateway.station_id
            for other in self._sensors.values()
        )
        if conflict:
            raise MetadataRepositoryError(
                409,
                "ACTIVE_SENSOR_STATION_METRIC_CONFLICT",
                "Only one active sensor per station and metric is allowed.",
            )

    def _require_active_metric_locked(self, metric_code: int) -> MetricDefinitionRecord:
        metric = self._metrics.get(metric_code)
        if metric is None:
            raise MetadataRepositoryError(
                422, "METRIC_NOT_REGISTERED", "The metric is not in the frozen registry."
            )
        if metric.registry_status != "ACTIVE":
            raise MetadataRepositoryError(
                409, "METRIC_NOT_ACTIVE", "The metric is not approved for active use."
            )
        return metric

    def create_change_request(
        self,
        *,
        action: str,
        object_type: str,
        object_id: str,
        base_version: int,
        payload: dict[str, object],
        expires_at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> ChangeRequestRecord:
            if object_type != "gateway" or action not in {"gateway.activate", "gateway.revoke"}:
                raise MetadataRepositoryError(
                    422,
                    "CHANGE_REQUEST_ACTION_UNSUPPORTED",
                    "This Phase 2 action is not supported.",
                )
            gateway = self._gateway_locked(object_id)
            if gateway is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            self._version_guard(gateway.version, base_version)
            if expires_at <= command.audit_event.occurred_at:
                raise MetadataRepositoryError(
                    422,
                    "CHANGE_REQUEST_EXPIRY_INVALID",
                    "The change request expiry must be in the future.",
                )
            expected_target = "ACTIVE" if action == "gateway.activate" else "REVOKED"
            if payload.get("target_status") != expected_target:
                raise MetadataRepositoryError(
                    422,
                    "CHANGE_REQUEST_PAYLOAD_INVALID",
                    "The target status does not match the requested action.",
                )
            allowed_keys = {"target_status", "reason"}
            if set(payload) - allowed_keys:
                raise MetadataRepositoryError(
                    422,
                    "CHANGE_REQUEST_PAYLOAD_INVALID",
                    "The change request payload contains unsupported fields.",
                )
            if action == "gateway.revoke" and not str(payload.get("reason", "")).strip():
                raise MetadataRepositoryError(
                    422,
                    "CHANGE_REQUEST_REASON_REQUIRED",
                    "A permanent revocation reason is required.",
                )
            effective_payload = deepcopy(payload)
            if action == "gateway.activate":
                credential = self._current_valid_gateway_credential_locked(
                    gateway.gateway_id,
                    command.audit_event.occurred_at,
                )
                if credential is None:
                    raise MetadataRepositoryError(
                        409,
                        "GATEWAY_VALID_CREDENTIAL_REQUIRED",
                        "A current credential version is required before requesting activation.",
                    )
                effective_payload.update(
                    {
                        "credential_version_no": credential.version_no,
                        "credential_binding_hash": self._credential_binding_hash(credential),
                        "credential_set_hash": self._credential_set_hash_locked(gateway.gateway_id),
                    }
                )
            station = self._stations[gateway.station_id]
            scope_hash = canonical_json_hash(
                {"organization_id": station.organization_id, "station_id": station.station_id}
            )
            object_hash = canonical_json_hash(self._gateway_snapshot(gateway))
            item = ChangeRequestRecord(
                request_id=uuid4().hex,
                action=action,
                object_type=object_type,
                object_id=gateway.gateway_code,
                organization_id=station.organization_id,
                station_id=station.station_id,
                payload=effective_payload,
                payload_hash=canonical_json_hash(effective_payload),
                scope_hash=scope_hash,
                object_hash=object_hash,
                base_version=base_version,
                status=ChangeRequestStatus.DRAFT,
                created_by=command.actor_id,
                expires_at=expires_at,
            )
            self._change_requests[item.request_id] = item
            return item

        return self._write(command, operation)

    @staticmethod
    def _gateway_snapshot(gateway: GatewayRecord) -> dict[str, object]:
        return {
            "gateway_id": gateway.gateway_id,
            "station_id": gateway.station_id,
            "gateway_code": gateway.gateway_code,
            "node_id": gateway.node_id,
            "serial_no": gateway.serial_no,
            "firmware_version": gateway.firmware_version,
            "auth_status": str(gateway.auth_status),
            "version": gateway.version,
        }

    def submit_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> ChangeRequestRecord:
            item = self._change_requests.get(request_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if item.created_by != actor_id:
                raise MetadataRepositoryError(
                    403, "CHANGE_REQUEST_MAKER_REQUIRED", "Only the maker can submit this request."
                )
            if item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_EXPIRED", "The change request has expired."
                )
            if item.status is not ChangeRequestStatus.DRAFT:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_STATE_CONFLICT",
                    "The change request cannot be submitted in its current state.",
                )
            self._assert_change_request_binding_locked(item)
            updated = replace(
                item,
                status=ChangeRequestStatus.PENDING_REVIEW,
                submitted_at=at,
                version=item.version + 1,
            )
            self._change_requests[item.request_id] = updated
            return updated

        return self._write(command, operation)

    def review_change_request(
        self,
        request_id: str,
        *,
        reviewer_id: str,
        decision: str,
        supplied_payload_hash: str,
        at: datetime,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> ChangeRequestRecord:
            item = self._change_requests.get(request_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if item.status is not ChangeRequestStatus.PENDING_REVIEW:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_STATE_CONFLICT",
                    "The change request is not pending review.",
                )
            if item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_EXPIRED", "The change request has expired."
                )
            if reviewer_id == item.created_by:
                raise MetadataRepositoryError(
                    403,
                    "CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN",
                    "The maker cannot review the same request.",
                )
            if supplied_payload_hash != item.payload_hash:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_HASH_MISMATCH",
                    "The reviewed payload hash does not match the frozen request.",
                )
            if any(review.reviewer_id == reviewer_id for review in item.reviews):
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_REVIEW_ALREADY_RECORDED",
                    "This reviewer already recorded a decision.",
                )
            self._assert_change_request_binding_locked(item)
            review = ChangeRequestReview(
                review_id=uuid4().hex,
                reviewer_id=reviewer_id,
                decision=decision,
                action=item.action,
                object_type=item.object_type,
                object_id=item.object_id,
                base_version=item.base_version,
                payload_hash=item.payload_hash,
                scope_hash=item.scope_hash,
                object_hash=item.object_hash,
                reviewed_at=at,
            )
            status = ChangeRequestStatus.APPROVED if decision == "APPROVE" else ChangeRequestStatus.REJECTED
            updated = replace(
                item,
                reviews=(*item.reviews, review),
                status=status,
                version=item.version + 1,
            )
            self._change_requests[item.request_id] = updated
            return updated

        return self._write(command, operation)

    def apply_change_request(
        self,
        request_id: str,
        *,
        actor_id: str,
        supplied_payload_hash: str,
        at: datetime,
        expected_action: str | None,
        expected_object_id: str | None,
        command: WriteCommand,
    ) -> WriteResult:
        def operation() -> tuple[ChangeRequestRecord, GatewayRecord]:
            item = self._change_requests.get(request_id)
            if item is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
            if item.status is ChangeRequestStatus.APPLIED:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_ALREADY_APPLIED",
                    "An applied approval cannot be reused.",
                )
            if item.status is not ChangeRequestStatus.APPROVED:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_STATE_CONFLICT",
                    "The change request is not approved.",
                )
            if item.expires_at <= at:
                raise MetadataRepositoryError(
                    409, "CHANGE_REQUEST_EXPIRED", "The change request has expired."
                )
            if actor_id == item.created_by or not any(
                review.reviewer_id == actor_id and review.decision == "APPROVE" for review in item.reviews
            ):
                raise MetadataRepositoryError(
                    403,
                    "CHANGE_REQUEST_APPROVING_CHECKER_REQUIRED",
                    "The approving checker must apply the frozen request.",
                )
            if supplied_payload_hash != item.payload_hash:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_HASH_MISMATCH",
                    "The applied payload hash does not match the frozen request.",
                )
            if expected_action is not None and item.action != expected_action:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_ACTION_MISMATCH",
                    "The approval is bound to a different action.",
                )
            if expected_object_id is not None and item.object_id != expected_object_id:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_OBJECT_MISMATCH",
                    "The approval is bound to a different object.",
                )
            gateway = self._assert_change_request_binding_locked(item)
            if item.action == "gateway.activate":
                self._assert_gateway_activation_locked(gateway, at)
                updated_gateway = replace(
                    gateway,
                    auth_status=GatewayStatus.ACTIVE,
                    version=gateway.version + 1,
                )
            else:
                self._assert_no_active_gateway_sensors_locked(gateway)
                updated_gateway = replace(
                    gateway,
                    auth_status=GatewayStatus.REVOKED,
                    version=gateway.version + 1,
                )
            self._gateways[gateway.gateway_id] = updated_gateway
            updated_request = replace(
                item,
                status=ChangeRequestStatus.APPLIED,
                applied_at=at,
                applied_by=actor_id,
                version=item.version + 1,
            )
            self._change_requests[item.request_id] = updated_request
            return updated_request, updated_gateway

        return self._write(command, operation)

    def _assert_change_request_binding_locked(self, item: ChangeRequestRecord) -> GatewayRecord:
        gateway = self._gateway_locked(item.object_id)
        if gateway is None:
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "The resource was not found.")
        station = self._stations[gateway.station_id]
        scope_hash = canonical_json_hash(
            {"organization_id": station.organization_id, "station_id": station.station_id}
        )
        if (
            gateway.version != item.base_version
            or canonical_json_hash(self._gateway_snapshot(gateway)) != item.object_hash
        ):
            raise MetadataRepositoryError(
                409,
                "CHANGE_REQUEST_OBJECT_CHANGED",
                "The target object changed after the request was created.",
            )
        if scope_hash != item.scope_hash or canonical_json_hash(item.payload) != item.payload_hash:
            raise MetadataRepositoryError(
                409,
                "CHANGE_REQUEST_BINDING_INVALID",
                "The frozen request binding is no longer valid.",
            )
        if item.action == "gateway.activate":
            expected_set_hash = item.payload.get("credential_set_hash")
            version_no = item.payload.get("credential_version_no")
            expected_binding_hash = item.payload.get("credential_binding_hash")
            if (
                expected_set_hash != self._credential_set_hash_locked(gateway.gateway_id)
                or isinstance(version_no, bool)
                or not isinstance(version_no, int)
                or not isinstance(expected_binding_hash, str)
            ):
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_CREDENTIAL_CHANGED",
                    "The gateway credential set changed after the request was created.",
                )
            credential = next(
                (
                    candidate
                    for candidate in self._credentials.values()
                    if candidate.gateway_id == gateway.gateway_id and candidate.version_no == version_no
                ),
                None,
            )
            if credential is None or self._credential_binding_hash(credential) != expected_binding_hash:
                raise MetadataRepositoryError(
                    409,
                    "CHANGE_REQUEST_CREDENTIAL_CHANGED",
                    "The bound gateway credential changed after the request was created.",
                )
        return gateway

    @staticmethod
    def _credential_binding_hash(credential: GatewayCredentialRecord) -> str:
        return canonical_json_hash(
            {
                "credential_id": credential.credential_id,
                "gateway_id": credential.gateway_id,
                "version_no": credential.version_no,
                "credential_hash": credential.credential_hash,
                "hash_key_version": credential.hash_key_version,
                "valid_from": credential.valid_from,
                "valid_until": credential.valid_until,
                "revoked_at": credential.revoked_at,
            }
        )

    def _credential_set_hash_locked(self, gateway_id: str) -> str:
        credentials = sorted(
            (credential for credential in self._credentials.values() if credential.gateway_id == gateway_id),
            key=lambda credential: (credential.version_no, credential.credential_id),
        )
        return canonical_json_hash([self._credential_binding_hash(credential) for credential in credentials])

    def _current_valid_gateway_credential_locked(
        self, gateway_id: str, at: datetime
    ) -> GatewayCredentialRecord | None:
        matches = sorted(
            (
                credential
                for credential in self._credentials.values()
                if credential.gateway_id == gateway_id
                and credential.revoked_at is None
                and credential.valid_from <= at
                and (credential.valid_until is None or credential.valid_until > at)
            ),
            key=lambda credential: credential.version_no,
            reverse=True,
        )
        return matches[0] if matches else None

    def _assert_no_active_gateway_sensors_locked(self, gateway: GatewayRecord) -> None:
        if any(
            sensor.gateway_id == gateway.gateway_id and SensorStatus(sensor.status) is SensorStatus.ACTIVE
            for sensor in self._sensors.values()
        ):
            raise MetadataRepositoryError(
                409,
                "GATEWAY_ACTIVE_SENSORS_PRESENT",
                "Active child sensors must be inactivated before the gateway transition.",
            )

    def _assert_gateway_activation_locked(self, gateway: GatewayRecord, at: datetime) -> None:
        if GatewayStatus(gateway.auth_status) not in {
            GatewayStatus.PENDING,
            GatewayStatus.QUARANTINED,
        }:
            raise MetadataRepositoryError(
                409,
                "STATE_TRANSITION_INVALID",
                "The requested state transition is not allowed.",
            )
        self._assert_gateway_active_invariants_locked(gateway, at)

    def _assert_gateway_active_invariants_locked(self, gateway: GatewayRecord, at: datetime) -> None:
        station = self._stations[gateway.station_id]
        if StationStatus(station.status) is not StationStatus.ACTIVE:
            raise MetadataRepositoryError(
                409,
                "GATEWAY_ACTIVE_STATION_REQUIRED",
                "An active station is required before gateway activation.",
            )
        if not gateway.serial_no:
            raise MetadataRepositoryError(
                409,
                "GATEWAY_SERIAL_REQUIRED",
                "A serial number is required before gateway activation.",
            )
        self._ensure_serial_unique_locked(gateway.serial_no, excluding_gateway_id=gateway.gateway_id)
        if self._current_valid_gateway_credential_locked(gateway.gateway_id, at) is None:
            raise MetadataRepositoryError(
                409,
                "GATEWAY_VALID_CREDENTIAL_REQUIRED",
                "A current credential version is required before gateway activation.",
            )


__all__ = [
    "DEFAULT_METRICS",
    "MetadataRepositoryError",
    "Phase2MetadataMixin",
    "WriteCommand",
    "WriteResult",
]
