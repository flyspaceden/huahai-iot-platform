"""Dispatch one durable signed read request and accept correlated device evidence."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from huahai_iot_admin.metadata_repository import MetadataRepositoryError

from .config_dispatch import _publisher_succeeded, control_topic
from .sensor_diagnostic import DiagnosticError, ReadRequest, parse_result, signed_message


class DiagnosticControlService:
    def __init__(self, repository, key_vault, publisher):
        self.repository = repository
        self.key_vault = key_vault
        self.publisher = publisher

    def dispatch_one(self):
        job = self.repository.claim()
        if job is None:
            return False
        if type(job) is not dict:
            raise MetadataRepositoryError(503, "DIAGNOSTIC_CONTROL_INVALID", "试读控制服务返回无效结果。")
        request_id = job["request_id"]
        seq = job["seq"]
        digest = None
        try:
            request = ReadRequest(
                request_id=request_id, bus_id=job["bus_id"], address=job["address"],
                function=job["function"], start=job["start"], count=job["count"],
                expires_at_ms=job["expires_at_ms"],
            )
            digest = hashlib.sha256(request.payload()).hexdigest()
            raw = signed_message(
                request=request, node=job["node"], epoch=job["epoch"],
                nonce=job["nonce"], seq=seq,
                key=self.key_vault.get_control_key(job["node"]),
            )
            self.repository.mark(request_id, seq, digest, "SENT")
            result = self.publisher.publish(
                control_topic(job["node"], "desired"), raw, qos=1, retain=False,
            )
            if not _publisher_succeeded(result):
                raise RuntimeError("diagnostic publish failed")
        except Exception:
            self.repository.mark(request_id, seq, digest, "FAILED", "DIAGNOSTIC_DISPATCH_FAILED")
            return False
        return True

    def handle_result(self, topic: str, raw: bytes):
        if type(raw) is not bytes or not 1 <= len(raw) <= 2048:
            raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID")
        node = topic.split("/")[-2]
        if topic != control_topic(node, "diagnostic"):
            raise DiagnosticError("DIAGNOSTIC_TOPIC_INVALID")
        try:
            untrusted = json.loads(raw.decode("ascii"))
            request_id = str(UUID(untrusted["request_id"]))
            if request_id != untrusted["request_id"]:
                raise ValueError
        except (ValueError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
            raise DiagnosticError("DIAGNOSTIC_RESULT_INVALID") from exc
        job = self.repository.for_result(request_id, node)
        if type(job) is not dict:
            raise DiagnosticError("DIAGNOSTIC_RESULT_UNSOLICITED")
        request = ReadRequest(
            request_id=request_id, bus_id=job["bus_id"], address=job["address"],
            function=job["function"], start=job["start"], count=job["count"],
            expires_at_ms=job["expires_at_ms"],
        )
        body = parse_result(
            raw, node=node, request=request, epoch=job["epoch"],
            nonce=job["nonce"], seq=job["seq"], digest=job["payload_hash"],
        )
        if body["boot_id"] != job["boot_id"]:
            raise DiagnosticError("DIAGNOSTIC_BOOT_MISMATCH")
        return self.repository.record(body)
