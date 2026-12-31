"""Admin and dispatch RPC adapters for reviewed application releases.

The browser-facing methods use the existing authenticated admin repository and
its scoped ``_protected_rpc`` capability.  Device offer/download methods use a
separate connection factory configured for the dedicated control service role.
The operator registration method accepts only a :class:`ReviewedRelease`
loaded from the fixed private artifact directory; there is no arbitrary HTTP
file-upload path here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from huahai_iot.app_release import (
    AppReleaseAck,
    AppReleaseOffer,
    AppReleaseOfferReservation,
    GatewayReleaseContext,
    PendingRelease,
    ReleaseAckResult,
    ReleaseRecord,
    ReviewedRelease,
    load_reviewed_release,
    validate_package_manifest,
)
from huahai_iot.config_dispatch import ControlState, GatewayHello

from .config_dispatch_repository import ConfigDispatchRepository
from .metadata_repository import MetadataRepositoryError

_REASON_RE = re.compile(r"HUAI_REASON:([A-Z0-9_]+)")
_STATUS_BY_REASON = {
    "RESOURCE_NOT_FOUND": 404,
    "SCOPE_FORBIDDEN": 404,
    "VERSION_CONFLICT": 409,
    "ACK_ID_CONFLICT": 409,
    "ACK_SEQ_REPLAY": 409,
    "ACK_STATUS_CONFLICT": 409,
    "APP_RELEASE_OFFER_CONFLICT": 409,
    "OFFER_SEQUENCE_CONFLICT": 409,
    "CONTROL_SESSION_MISMATCH": 409,
    "APP_RELEASE_VERSION_CONFLICT": 409,
    "APP_RELEASE_DEPLOYMENT_CONFLICT": 409,
    # 盒子连上来时那次升级刚被顶掉；算 503 会让下发服务退出，所有盒子都停
    "APP_RELEASE_DEPLOYMENT_INVALID": 409,
    "NO_PREVIOUS_HEALTHY_RELEASE": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "APP_RELEASE_INVALID": 422,
    "APP_RELEASE_NOT_COMPATIBLE": 422,
    "APP_RELEASE_OFFER_INVALID": 422,
    "APP_RELEASE_ACK_INVALID": 422,
    "APP_RELEASE_DOWNLOAD_INVALID": 403,
    # 盒子刚打完招呼就被停用；同上，只丢这一台的消息
    "DEVICE_NOT_ADMITTED": 403,
    "CONTROL_NODE_MISMATCH": 403,
}
_GENERIC_DB_ERROR = "应用发布服务暂不可用。"
_MAX_BIGINT = (1 << 63) - 1
_IDEMPOTENCY_MAX = 256
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}\Z")


def _idempotency_key(value: object) -> str:
    if type(value) is not str or not 1 <= len(value) <= _IDEMPOTENCY_MAX:
        raise ValueError("IDEMPOTENCY_KEY_INVALID")
    if any(ord(character) < 33 or ord(character) > 126 for character in value):
        raise ValueError("IDEMPOTENCY_KEY_INVALID")
    return value


def _expected_version(value: object) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_BIGINT:
        raise ValueError("EXPECTED_VERSION_INVALID")
    return value


def _release_version(value: object) -> str:
    if type(value) is not str or not _VERSION_RE.fullmatch(value):
        raise ValueError("RELEASE_VERSION_INVALID")
    return value


def _mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR)


def _required(value: Mapping[str, object], key: str) -> object:
    if key not in value:
        raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR)
    return value[key]


def _uuid(value: UUID | str, reason: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if type(value) is not str:
        raise ValueError(reason)
    try:
        return UUID(value)
    except ValueError as exc:
        raise ValueError(reason) from exc


def _trace(value: UUID | str | None) -> UUID:
    return _uuid(value, "TRACE_ID_INVALID") if value is not None else uuid4()


def _release_from_mapping(value: object) -> ReleaseRecord:
    item = _mapping(value)
    raw = _required(item, "manifest_raw")
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if not isinstance(raw, bytes):
        raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR)
    try:
        manifest = json.loads(raw.decode("utf-8"))
        validate_package_manifest(manifest)
        return ReleaseRecord(
            release_id=str(_required(item, "release_id")),
            version=str(_required(item, "version")),
            manifest=manifest,
            manifest_raw=raw,
            package_sha256=str(_required(item, "package_sha256")),
            test_evidence_sha256=str(_required(item, "test_evidence_sha256")),
            registered_at=_datetime(item.get("registered_at")),
        )
    except MetadataRepositoryError:
        raise
    except Exception as exc:
        raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR) from exc


def _datetime(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR) from exc


def _pending(value: object) -> PendingRelease:
    item = _mapping(value)
    return PendingRelease(
        deployment_id=str(_required(item, "deployment_id")),
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        release=_release_from_mapping(item),
        context=GatewayReleaseContext(
            gateway_id=str(_required(item, "gateway_id")),
            node=str(_required(item, "node_id")),
            hardware=str(_required(item, "hardware")),
            vendor_firmware=str(_required(item, "vendor_firmware")),
            config_schema=str(_required(item, "config_schema")),
            launcher_version=str(_required(item, "launcher_version")),
        ),
    )


def _offer(value: object) -> AppReleaseOffer:
    item = _mapping(value)
    raw = _required(item, "offer_manifest")
    if isinstance(raw, str):
        raw = raw.encode("ascii")
    if not isinstance(raw, bytes):
        raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR)
    try:
        return AppReleaseOffer(
            node=str(_required(item, "node_id")),
            control_epoch=_required(item, "control_epoch"),
            nonce=str(_required(item, "nonce")),
            seq=_required(item, "seq"),
            version=str(_required(item, "version")),
            package_sha256=str(_required(item, "package_hash")),
            signature=str(_required(item, "signature")),
            manifest_path=str(_required(item, "manifest_path")),
            raw=raw,
        )
    except MetadataRepositoryError:
        raise
    except Exception as exc:
        raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR) from exc


def _reservation(value: object) -> AppReleaseOfferReservation:
    item = _mapping(value)
    offer_value = item.get("offer_manifest")
    if offer_value is not None:
        offer_item = dict(item)
        offer_item["offer_manifest"] = offer_value
        offer = _offer(offer_item)
    else:
        offer = None
    return AppReleaseOfferReservation(
        deployment_id=str(_required(item, "deployment_id")),
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        control_epoch=_required(item, "control_epoch"),
        nonce=str(_required(item, "nonce")),
        seq=_required(item, "seq"),
        release_id=str(_required(item, "release_id")),
        version=str(_required(item, "version")),
        package_sha256=str(_required(item, "package_hash")),
        offer_id=str(item["offer_id"]) if item.get("offer_id") is not None else None,
        offer=offer,
    )


def _ack_result(value: object) -> ReleaseAckResult:
    item = _mapping(value)
    return ReleaseAckResult(
        accepted=item.get("accepted") is True,
        advanced=item.get("advanced") is True,
        reason_code=str(_required(item, "reason_code")),
        duplicate=item.get("duplicate") is True,
    )


class AppReleaseRepository:
    """Scoped admin RPC and dedicated control service repository."""

    def __init__(
        self,
        repository: Any | None = None,
        *,
        connect_factory: Callable[[], Any] | None = None,
        operator_connect_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.repository = repository
        self._connect = connect_factory
        self._operator_connect = operator_connect_factory or connect_factory
        self._control = ConfigDispatchRepository(connect_factory) if connect_factory is not None else None

    def _service_rpc(self, statement: str, params: tuple[object, ...] = ()) -> object:
        if self._connect is None:
            raise MetadataRepositoryError(503, "APP_RELEASE_UNAVAILABLE", _GENERIC_DB_ERROR)
        try:
            with self._connect() as connection:
                row = connection.execute(statement, params).fetchone()
                return None if row is None else row[0]
        except MetadataRepositoryError:
            raise
        except Exception as exc:
            message = str(exc)
            match = _REASON_RE.search(message)
            reason = match.group(1) if match else "APP_RELEASE_UNAVAILABLE"
            raise MetadataRepositoryError(
                _STATUS_BY_REASON.get(reason, 503), reason, _GENERIC_DB_ERROR
            ) from exc

    def _admin_call(
        self,
        action: str,
        statement: str,
        params: tuple[object, ...] = (),
        *,
        gateway_id: UUID | str | None = None,
        station_id: UUID | str | None = None,
        write: bool = False,
    ) -> object:
        if self.repository is None or not callable(getattr(self.repository, "_protected_rpc", None)):
            raise MetadataRepositoryError(503, "APP_RELEASE_ADMIN_UNAVAILABLE", _GENERIC_DB_ERROR)
        organization_id = None
        if gateway_id is not None:
            gateway = self.repository.get_gateway(str(gateway_id))
            if gateway is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "资源不存在。")
            station_id = str(gateway.station_id)
        if station_id is not None:
            station = self.repository.get_station(str(station_id))
            if station is None:
                raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "资源不存在。")
            organization_id = str(station.organization_id)
        return self.repository._protected_rpc(
            action,
            statement,
            params,
            organization_id=organization_id,
            station_id=str(station_id) if station_id is not None else None,
            write=write,
        )

    def register_reviewed_release(self, release: ReviewedRelease) -> ReleaseRecord:
        """Register a local reviewed artifact through the operator-only RPC."""

        if self._operator_connect is None:
            raise MetadataRepositoryError(503, "APP_RELEASE_OPERATOR_UNAVAILABLE", _GENERIC_DB_ERROR)
        if not isinstance(release, ReviewedRelease):
            raise ValueError("REVIEWED_RELEASE_REQUIRED")
        files = [
            {
                "path": path,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "body_b64": base64.b64encode(payload).decode("ascii"),
            }
            for path, payload in release.files.items()
        ]
        files_raw = json.dumps(files, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        value = self._operator_rpc(
            "SELECT operator_rpc.sensor_app_release_register(%s,%s,%s,%s)",
            (
                release.manifest_raw.decode("utf-8"),
                release.package_sha256,
                release.test_evidence_sha256,
                files_raw,
            ),
        )
        return _release_from_mapping(value)

    def register_artifact_directory(self, artifact_directory: str) -> ReleaseRecord:
        """Operator-only convenience path: load and verify the fixed bundle first."""

        return self.register_reviewed_release(load_reviewed_release(artifact_directory))

    def _operator_rpc(self, statement: str, params: tuple[object, ...]) -> object:
        try:
            with self._operator_connect() as connection:
                row = connection.execute(statement, params).fetchone()
                return None if row is None else row[0]
        except MetadataRepositoryError:
            raise
        except Exception as exc:
            message = str(exc)
            match = _REASON_RE.search(message)
            reason = match.group(1) if match else "APP_RELEASE_OPERATOR_UNAVAILABLE"
            raise MetadataRepositoryError(
                _STATUS_BY_REASON.get(reason, 503), reason, _GENERIC_DB_ERROR
            ) from exc

    def list_releases(self) -> object:
        return self._admin_call("sensor.read", "SELECT admin_rpc.sensor_app_release_list()")

    def gateway_state(self, gateway_id: str) -> object:
        identifier = _uuid(gateway_id, 'GATEWAY_ID_INVALID')
        return self._admin_call('gateway.read', 'SELECT admin_rpc.sensor_app_gateway_get(%s::uuid)',
                                (identifier,), gateway_id=identifier)

    def get_release(self, version: str) -> object:
        checked_version = _release_version(version)
        return self._admin_call(
            "sensor.read", "SELECT admin_rpc.sensor_app_release_get(%s)", (checked_version,)
        )

    def get_release_files(self, version: str) -> object:
        """整包程序，给浏览器插 USB 写盒子用。另一项权限 gateway.update 由数据库函数核对。"""
        checked_version = _release_version(version)
        return self._admin_call(
            "gateway.create", "SELECT admin_rpc.sensor_app_release_files(%s)", (checked_version,)
        )

    def create_deployment(
        self,
        gateway_id: UUID | str,
        release_version: str,
        expected_version: int,
        idempotency_key: str,
        trace_id: UUID | str | None = None,
        *,
        replace_pending: bool = False,
    ) -> object:
        """replace_pending：盒子离线时顶掉卡住的升级，另要 gateway.create，由数据库函数核对。"""
        gateway_uuid = _uuid(gateway_id, "GATEWAY_ID_INVALID")
        version = _release_version(release_version)
        expected = _expected_version(expected_version)
        key = _idempotency_key(idempotency_key)
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            json.dumps(
                {
                    "operation": "create",
                    "gateway_id": str(gateway_uuid),
                    "release_version": version,
                    "expected_version": expected,
                    **({"replace_pending": True} if replace_pending else {}),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        trace = _trace(trace_id).hex
        params = (str(gateway_uuid), version, expected, key_hash, request_hash, trace)
        if replace_pending:
            # 下发服务也用这个类，不让它一启动就带进整个农事包
            from huahai_iot_farm.device_state import OFFLINE_AFTER

            return self._admin_call(
                "gateway.update",
                "SELECT admin_rpc.sensor_app_deployment_replace(%s::uuid,%s,%s,%s,%s,%s::uuid,%s)",
                (*params, OFFLINE_AFTER),
                gateway_id=gateway_uuid,
                write=True,
            )
        return self._admin_call(
            "gateway.update",
            "SELECT admin_rpc.sensor_app_deployment_create(%s::uuid,%s,%s,%s,%s,%s::uuid)",
            params,
            gateway_id=gateway_uuid,
            write=True,
        )

    def _deployment_scope(self, deployment_id: UUID | str) -> Mapping[str, object]:
        checked_deployment = _uuid(deployment_id, "DEPLOYMENT_ID_INVALID")
        value = self._admin_call(
            "gateway.read",
            "SELECT admin_rpc.sensor_app_deployment_scope(%s::uuid)",
            (str(checked_deployment),),
        )
        item = _mapping(value)
        return item

    def get_deployment(self, deployment_id: UUID | str) -> object:
        checked_deployment = _uuid(deployment_id, "DEPLOYMENT_ID_INVALID")
        scope = self._deployment_scope(checked_deployment)
        return self._admin_call(
            "gateway.read",
            "SELECT admin_rpc.sensor_app_deployment_get(%s::uuid)",
            (str(checked_deployment),),
            station_id=str(_required(scope, "station_id")),
        )

    def rollback_deployment(
        self,
        deployment_id: UUID | str,
        expected_version: int,
        idempotency_key: str,
        trace_id: UUID | str | None = None,
    ) -> object:
        deployment_uuid = _uuid(deployment_id, "DEPLOYMENT_ID_INVALID")
        expected = _expected_version(expected_version)
        key = _idempotency_key(idempotency_key)
        key_hash = hashlib.sha256(key.encode("ascii")).hexdigest()
        request_hash = hashlib.sha256(
            json.dumps(
                {
                    "operation": "rollback",
                    "deployment_id": str(deployment_uuid),
                    "expected_version": expected,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        trace = _trace(trace_id).hex
        scope = self._deployment_scope(deployment_uuid)
        return self._admin_call(
            "gateway.update",
            "SELECT admin_rpc.sensor_app_deployment_rollback(%s::uuid,%s,%s,%s,%s::uuid)",
            (str(deployment_uuid), expected, key_hash, request_hash, trace),
            station_id=str(_required(scope, "station_id")),
            write=True,
        )

    def register_hello(self, hello: GatewayHello) -> ControlState:
        if self._control is None:
            raise MetadataRepositoryError(503, "APP_RELEASE_UNAVAILABLE", _GENERIC_DB_ERROR)
        return self._control.register_hello(hello)

    def pending_release(self, node: str) -> PendingRelease | None:
        value = self._service_rpc("SELECT service_rpc.sensor_app_pending_release(%s)", (node,))
        return None if value is None else _pending(value)

    def reserve_release_offer(
        self,
        *,
        deployment_id: str,
        gateway_id: str,
        node: str,
        control_epoch: int,
        nonce: str,
        release_id: str,
        version: str,
        package_sha256: str,
    ) -> AppReleaseOfferReservation:
        value = self._service_rpc(
            "SELECT service_rpc.sensor_app_reserve_offer(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                deployment_id,
                gateway_id,
                node,
                control_epoch,
                nonce,
                release_id,
                version,
                package_sha256,
            ),
        )
        return _reservation(value)

    def store_release_offer(
        self, reservation: AppReleaseOfferReservation, offer: AppReleaseOffer
    ) -> AppReleaseOfferReservation:
        value = self._service_rpc(
            "SELECT service_rpc.sensor_app_store_offer(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                reservation.deployment_id,
                reservation.gateway_id,
                reservation.node,
                reservation.control_epoch,
                reservation.nonce,
                reservation.seq,
                reservation.release_id,
                reservation.version,
                reservation.package_sha256,
                offer.raw.decode("ascii"),
            ),
        )
        return _reservation(value)

    def store_release_grant(self, offer_id: str, token_hash: str, expires_at: datetime) -> None:
        self._service_rpc(
            "SELECT service_rpc.sensor_app_store_grant(%s::uuid,%s,%s)",
            (offer_id, token_hash, expires_at),
        )

    def mark_release_offer_published(self, offer_id: str) -> None:
        self._service_rpc("SELECT service_rpc.sensor_app_mark_offer_published(%s::uuid)", (offer_id,))

    def mark_release_offer_failed(self, offer_id: str, reason_code: str) -> None:
        self._service_rpc(
            "SELECT service_rpc.sensor_app_mark_offer_failed(%s::uuid,%s)", (offer_id, reason_code)
        )

    def record_release_ack(self, ack: AppReleaseAck) -> ReleaseAckResult:
        value = self._service_rpc(
            "SELECT service_rpc.sensor_app_record_ack(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                ack.node,
                ack.control_epoch,
                ack.offer_seq,
                ack.ack_seq,
                ack.nonce,
                ack.boot_id,
                ack.version,
                ack.package_sha256,
                ack.destination_slot,
                ack.status,
                ack.local_health,
                ack.cloud_confirmation,
                ack.error_code,
            ),
        )
        return _ack_result(value)

    def get_manifest(self, node: str, version: str, token_hash: str) -> ReleaseRecord | None:
        value = self._service_rpc(
            "SELECT service_rpc.sensor_app_release_manifest(%s,%s,%s)",
            (node, version, token_hash),
        )
        return None if value is None else _release_from_mapping(value)

    def get_file(self, node: str, version: str, path: str, token_hash: str) -> bytes | None:
        value = self._service_rpc(
            "SELECT service_rpc.sensor_app_release_file(%s,%s,%s,%s)",
            (node, version, path, token_hash),
        )
        if value is None:
            return None
        item = _mapping(value)
        body = _required(item, "body_b64")
        try:
            payload = base64.b64decode(body, validate=True)
        except (TypeError, ValueError) as exc:
            raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR) from exc
        if len(payload) != _required(item, "size") or hashlib.sha256(payload).hexdigest() != _required(
            item, "sha256"
        ):
            raise MetadataRepositoryError(503, "APP_RELEASE_RESPONSE_INVALID", _GENERIC_DB_ERROR)
        return payload


__all__ = ["AppReleaseRepository"]
