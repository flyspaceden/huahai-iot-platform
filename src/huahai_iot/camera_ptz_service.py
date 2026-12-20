"""下发一条签名的调球机指令，并收下和它对得上的盒子回报。"""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from huahai_iot_admin.metadata_repository import MetadataRepositoryError

from .camera_ptz_control import MAX_RESULT_BYTES, CameraPtzError, PtzRequest, parse_result, signed_message
from .config_dispatch import ConfigDispatchError, _publisher_succeeded, control_topic, parse_control_topic


class CameraPtzControlService:
    def __init__(self, repository, key_vault, publisher):
        self.repository = repository
        self.key_vault = key_vault
        self.publisher = publisher

    def dispatch_one(self) -> bool:
        job = self.repository.claim()
        if job is None:
            return False
        if type(job) is not dict:
            raise MetadataRepositoryError(503, "CAMERA_PTZ_CONTROL_INVALID", "调球机控制服务返回无效结果。")
        request_id = job["request_id"]
        seq = job["seq"]
        digest = None
        try:
            request = PtzRequest.from_job(job)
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
                raise RuntimeError("camera ptz publish failed")
        except Exception:
            self.repository.mark(request_id, seq, digest, "FAILED", "CAMERA_PTZ_DISPATCH_FAILED")
            return False
        return True

    def handle_result(self, topic: str, raw: bytes) -> bool:
        """返回 True 表示入库；False 表示库里核对后丢掉（迟到、重发、换了启动轮次等，库里已记日志）。"""
        if type(raw) is not bytes or not 1 <= len(raw) <= MAX_RESULT_BYTES:
            raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID")
        try:
            node = parse_control_topic(topic).node
            if topic != control_topic(node, "diagnostic"):
                raise ConfigDispatchError("INVALID_CONTROL_CHANNEL")
        except ConfigDispatchError as exc:
            raise CameraPtzError("CAMERA_PTZ_TOPIC_INVALID") from exc
        try:
            untrusted = json.loads(raw.decode("ascii"))
            request_id = str(UUID(untrusted["request_id"]))
            if request_id != untrusted["request_id"]:
                raise ValueError
        except (ValueError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
            raise CameraPtzError("CAMERA_PTZ_RESULT_INVALID") from exc
        job = self.repository.for_result(request_id, node)
        if job is None:
            return False
        if type(job) is not dict:
            raise MetadataRepositoryError(503, "CAMERA_PTZ_CONTROL_INVALID", "调球机控制服务返回无效结果。")
        body = parse_result(
            raw, node=node, request=PtzRequest.from_job(job), epoch=job["epoch"],
            nonce=job["nonce"], seq=job["seq"], digest=job["payload_hash"],
        )  # fmt: skip
        if body["boot_id"] != job["boot_id"]:
            raise CameraPtzError("CAMERA_PTZ_BOOT_MISMATCH")
        return self.repository.record(body) is True
