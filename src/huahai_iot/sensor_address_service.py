"""Issue exactly one signed address operation and verify device-side proof."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from huahai_iot_admin.metadata_repository import MetadataRepositoryError

from .config_dispatch import _publisher_succeeded, control_topic
from .sensor_address_maintenance import (
    AddressChangeRequest,
    AddressMaintenanceError,
    parse_result,
    signed_message,
)


class AddressControlService:
    def __init__(self, repository, key_vault, publisher):
        self.repository = repository
        self.key_vault = key_vault
        self.publisher = publisher

    def dispatch_one(self):
        job = self.repository.claim()
        if job is None:
            return False
        if type(job) is not dict:
            raise MetadataRepositoryError(503, "ADDRESS_CONTROL_INVALID", "改址控制服务返回无效结果。")
        request_id, seq = job["request_id"], job["seq"]
        digest = None
        try:
            request = AddressChangeRequest(
                request_id=request_id,
                bus_id=job["bus_id"],
                profile_id=job["profile_id"],
                old_address=job["old_address"],
                new_address=job["new_address"],
                expires_at_ms=job["expires_at_ms"],
                isolation_confirmed=job["isolation_confirmed"],
            )
            digest = hashlib.sha256(request.payload()).hexdigest()
            raw = signed_message(
                request=request,
                node=job["node"],
                epoch=job["epoch"],
                nonce=job["nonce"],
                seq=seq,
                key=self.key_vault.get_control_key(job["node"]),
            )
            self.repository.mark(request_id, seq, digest, "SENT")
            result = self.publisher.publish(control_topic(job["node"], "desired"), raw, qos=1, retain=False)
            if not _publisher_succeeded(result):
                raise RuntimeError("address publish unconfirmed")
        except Exception:
            # The write may have reached the device despite a publish error.
            self.repository.mark(request_id, seq, digest, "UNCERTAIN", "DISPATCH_UNCONFIRMED")
            return False
        return True

    def handle_result(self, topic: str, raw: bytes):
        if type(raw) is not bytes or not 1 <= len(raw) <= 2048:
            raise AddressMaintenanceError("ADDRESS_RESULT_INVALID")
        node = topic.split("/")[-2]
        if topic != control_topic(node, "diagnostic"):
            raise AddressMaintenanceError("ADDRESS_TOPIC_INVALID")
        try:
            untrusted = json.loads(raw.decode("ascii"))
            request_id = str(UUID(untrusted["request_id"]))
            if request_id != untrusted["request_id"]:
                raise ValueError
        except (ValueError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
            raise AddressMaintenanceError("ADDRESS_RESULT_INVALID") from exc
        job = self.repository.for_result(request_id, node)
        if type(job) is not dict:
            raise AddressMaintenanceError("ADDRESS_RESULT_UNSOLICITED")
        request = AddressChangeRequest(
            request_id=request_id,
            bus_id=job["bus_id"],
            profile_id=job["profile_id"],
            old_address=job["old_address"],
            new_address=job["new_address"],
            expires_at_ms=job["expires_at_ms"],
            isolation_confirmed=True,
        )
        body = parse_result(
            raw,
            node=node,
            request=request,
            epoch=job["epoch"],
            nonce=job["nonce"],
            boot_id=job["boot_id"],
            seq=job["seq"],
            digest=job["payload_hash"],
        )
        return self.repository.record(body)
