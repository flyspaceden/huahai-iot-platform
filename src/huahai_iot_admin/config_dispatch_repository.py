"""PostgreSQL service-role adapter for durable gateway control dispatch.

The adapter calls only the narrow ``service_rpc.sensor_control_*`` functions
created by the candidate 003 migration.  A supplied ``connect_factory`` must
return a connection authenticated as the dedicated dispatch service role (or
an equivalent tightly restricted pool); this adapter never reuses the admin
LOGIN and never executes table DML.  The ``authorize_offer`` cursor seam is
intended for v2 telemetry transactions that already hold the authenticated
identity lock.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from huahai_iot.config_dispatch import (
    AckResult,
    ConfigAck,
    ControlState,
    GatewayHello,
    OfferedConfiguration,
    OfferManifest,
    OfferRecord,
    OfferReservation,
    TrustedCompiledTarget,
)

from .metadata_repository import MetadataRepositoryError

SERVICE_ROLE = "huahai_config_dispatch"
_RESPONSE_ERROR = "控制服务返回无效结果。"


def _parse_response(parser: Callable[[object], Any], value: object) -> Any:
    try:
        return parser(value)
    except MetadataRepositoryError:
        raise
    except Exception as exc:
        raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", _RESPONSE_ERROR) from exc


def _json_bytes(value: Mapping[str, object]) -> str:
    try:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise MetadataRepositoryError(422, "CONFIG_DISPATCH_INPUT_INVALID", "控制报文格式无效。") from exc


def _mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", _RESPONSE_ERROR) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", _RESPONSE_ERROR)


def _required(value: Mapping[str, object], name: str) -> object:
    try:
        return value[name]
    except KeyError as exc:
        raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", _RESPONSE_ERROR) from exc


def _timestamp(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", _RESPONSE_ERROR) from exc


def _state(value: object) -> ControlState:
    item = _mapping(value)
    return ControlState(
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        control_epoch=_required(item, "control_epoch"),
        current_boot_nonce=str(_required(item, "current_boot_nonce")),
        boot_id=str(_required(item, "boot_id")),
        next_seq=_required(item, "next_seq"),
        last_ack_seq=_required(item, "last_ack_seq"),
        reported_revision=item.get("reported_revision"),
        reported_hash=item.get("reported_hash"),
    )


def _target(value: object) -> TrustedCompiledTarget:
    item = _mapping(value)
    payload = _required(item, "payload")
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if not isinstance(payload, bytes):
        raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", "控制服务返回无效结果。")
    return TrustedCompiledTarget(
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        revision=_required(item, "revision"),
        payload=payload,
        payload_sha256=str(_required(item, "payload_hash")),
    )


def _manifest(value: object) -> OfferManifest | None:
    if value is None:
        return None
    item = _mapping(value)
    raw = _required(item, "manifest")
    if isinstance(raw, str):
        raw = raw.encode("ascii")
    if not isinstance(raw, bytes):
        raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", "控制服务返回无效结果。")
    return OfferManifest(
        node=str(_required(item, "node_id")),
        control_epoch=_required(item, "control_epoch"),
        nonce=str(_required(item, "nonce")),
        seq=_required(item, "seq"),
        revision=_required(item, "revision"),
        payload_sha256=str(_required(item, "payload_hash")),
        signature=str(_required(item, "signature")),
        raw=raw,
    )


def _reservation(value: object) -> OfferReservation:
    item = _mapping(value)
    return OfferReservation(
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        control_epoch=_required(item, "control_epoch"),
        nonce=str(_required(item, "nonce")),
        seq=_required(item, "seq"),
        revision=_required(item, "revision"),
        payload_sha256=str(_required(item, "payload_hash")),
        offer_id=str(item["offer_id"]) if item.get("offer_id") is not None else None,
        manifest=_manifest(item) if item.get("manifest") is not None else None,
    )


def _offer(value: object) -> OfferRecord:
    item = _mapping(value)
    manifest = _manifest(item)
    if manifest is None:
        raise MetadataRepositoryError(503, "CONFIG_DISPATCH_RESPONSE_INVALID", "控制服务返回无效结果。")
    return OfferRecord(
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        control_epoch=_required(item, "control_epoch"),
        nonce=str(_required(item, "nonce")),
        seq=_required(item, "seq"),
        revision=_required(item, "revision"),
        payload_sha256=str(_required(item, "payload_hash")),
        offer_id=str(_required(item, "offer_id")),
        manifest=manifest,
        published_at=_timestamp(item.get("published_at")),
    )


def _ack_result(value: object) -> AckResult:
    item = _mapping(value)
    return AckResult(
        accepted=item.get("accepted") is True,
        advanced=item.get("advanced") is True,
        reason_code=str(_required(item, "reason_code")),
        duplicate=item.get("duplicate") is True,
    )


def _offered_configuration(value: object) -> OfferedConfiguration:
    item = _mapping(value)
    return OfferedConfiguration(
        gateway_id=str(_required(item, "gateway_id")),
        node=str(_required(item, "node_id")),
        control_epoch=_required(item, "control_epoch"),
        seq=_required(item, "seq"),
        revision=_required(item, "revision"),
        payload_sha256=str(_required(item, "payload_hash")),
    )


class ConfigDispatchRepository:
    """Narrow RPC adapter used by :class:`ConfigDispatchService`."""

    service_role = SERVICE_ROLE

    def __init__(self, connect_factory: Callable[[], Any]) -> None:
        self._connect = connect_factory

    def _rpc(self, statement: str, params: tuple[object, ...] = ()) -> object:
        try:
            with self._connect() as connection:
                row = connection.execute(statement, params).fetchone()
                return None if row is None else row[0]
        except MetadataRepositoryError:
            raise
        except Exception as exc:
            primary = getattr(getattr(exc, "diag", None), "message_primary", "")
            reason = re.fullmatch(r"HUAI_REASON:([A-Z0-9_]+)", primary or "")
            if reason and reason[1] in {"DEVICE_NOT_ADMITTED", "DOWNLOAD_GRANT_INVALID"}:
                raise MetadataRepositoryError(403, reason[1], "设备接入或下载授权无效。") from exc
            raise MetadataRepositoryError(503, "CONFIG_DISPATCH_UNAVAILABLE", "控制服务暂不可用。") from exc

    def register_hello(self, hello: GatewayHello) -> ControlState:
        value = self._rpc(
            "SELECT service_rpc.sensor_control_register_hello(%s,%s,%s,%s,%s,%s,%s::jsonb)",
            (
                hello.node,
                hello.control_epoch,
                hello.boot_nonce,
                hello.boot_id,
                hello.reported_revision,
                hello.reported_hash,
                _json_bytes(hello.capabilities),
            ),
        )
        return _parse_response(_state, value)

    def network_settings_waiting(self, node: str) -> bool:
        """后台有没有刚存、盒子还没来取的联网设置（迁移 159）。只答有没有，不含内容。"""

        return self._rpc("SELECT service_rpc.gateway_network_waiting(%s)", (node,)) is True

    def camera_plan_waiting(self, node: str) -> bool:
        """后台有没有刚改、盒子还没来取的拍照安排（迁移 160）。只答有没有。"""

        return self._rpc("SELECT service_rpc.camera_plan_waiting(%s)", (node,)) is True

    def latest_desired(self, node: str) -> TrustedCompiledTarget | None:
        value = self._rpc("SELECT service_rpc.sensor_control_latest_desired(%s)", (node,))
        return None if value is None else _parse_response(_target, value)

    def get_download(self, node: str, revision: int, token_hash: str) -> TrustedCompiledTarget | None:
        """Fetch bytes only after the fixed-path grant/identity RPC authorizes them."""

        value = self._rpc(
            "SELECT service_rpc.sensor_control_download(%s,%s,%s)",
            (node, revision, token_hash),
        )
        return None if value is None else _parse_response(_target, value)

    def reserve_offer(
        self, *, node: str, control_epoch: int, nonce: str, revision: int, payload_sha256: str
    ) -> OfferReservation:
        value = self._rpc(
            "SELECT service_rpc.sensor_control_reserve_offer(%s,%s,%s,%s,%s)",
            (node, control_epoch, nonce, revision, payload_sha256),
        )
        return _parse_response(_reservation, value)

    def store_offer(self, reservation: OfferReservation, manifest: OfferManifest) -> OfferRecord:
        value = self._rpc(
            "SELECT service_rpc.sensor_control_store_offer(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                reservation.node,
                reservation.control_epoch,
                reservation.nonce,
                reservation.seq,
                reservation.revision,
                reservation.payload_sha256,
                manifest.raw.decode("ascii"),
                manifest.signature,
            ),
        )
        return _parse_response(_offer, value)

    def store_download_grant(self, offer_id: str, token_hash: str, expires_at: datetime) -> None:
        self._rpc(
            "SELECT service_rpc.sensor_control_store_download_grant(%s::uuid,%s,%s)",
            (offer_id, token_hash, expires_at),
        )

    def mark_offer_published(self, offer_id: str) -> None:
        self._rpc("SELECT service_rpc.sensor_control_mark_offer_published(%s::uuid)", (offer_id,))

    def mark_offer_failed(self, offer_id: str, reason_code: str) -> None:
        self._rpc("SELECT service_rpc.sensor_control_mark_offer_failed(%s::uuid,%s)", (offer_id, reason_code))

    def record_ack(self, ack: ConfigAck) -> AckResult:
        value = self._rpc(
            "SELECT service_rpc.sensor_control_record_ack(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                ack.node,
                ack.control_epoch,
                ack.offer_seq,
                ack.ack_seq,
                ack.nonce,
                ack.boot_id,
                ack.revision,
                ack.payload_sha256,
                ack.status,
                ack.error_code,
            ),
        )
        return _parse_response(_ack_result, value)

    def offered_configuration(
        self, gateway_id: str, control_epoch: int, revision: int, payload_sha256: str
    ) -> OfferedConfiguration | None:
        value = self._rpc(
            "SELECT service_rpc.sensor_control_offered_configuration(%s::uuid,%s,%s,%s)",
            (gateway_id, control_epoch, revision, payload_sha256),
        )
        if value is None:
            return None
        return _parse_response(_offered_configuration, value)

    def authorize_offer(
        self, cursor: Any, gateway_id: str, control_epoch: int, revision: int, payload_sha256: str
    ) -> bool:
        """Check an offered tuple on a caller-owned authenticated transaction."""

        try:
            row = cursor.execute(
                "SELECT service_rpc.sensor_control_authorize_offer(%s::uuid,%s,%s,%s)",
                (gateway_id, control_epoch, revision, payload_sha256),
            ).fetchone()
            return row is not None and row[0] is True
        except MetadataRepositoryError:
            raise
        except Exception as exc:
            raise MetadataRepositoryError(503, "CONFIG_DISPATCH_UNAVAILABLE", "控制服务暂不可用。") from exc


__all__ = ["ConfigDispatchRepository", "SERVICE_ROLE"]
