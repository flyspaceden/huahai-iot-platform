"""下发服务专用的调球机库函数调用（service_rpc.camera_ptz_*，迁移 149）。"""

from __future__ import annotations

import json

from .metadata_repository import MetadataRepositoryError


class ControlCameraPtzRepository:
    def __init__(self, connect_factory):
        self.connect_factory = connect_factory

    def _rpc(self, statement, params=()):
        try:
            with self.connect_factory() as connection:
                row = connection.execute(statement, params).fetchone()
                value = None if row is None else row[0]
        except Exception as exc:
            raise MetadataRepositoryError(
                503, "CAMERA_PTZ_CONTROL_UNAVAILABLE", "调球机控制服务暂不可用。"
            ) from exc
        if type(value) is str:
            try:
                value = json.loads(value)
            except ValueError as exc:
                raise MetadataRepositoryError(
                    503, "CAMERA_PTZ_CONTROL_INVALID", "调球机控制服务返回无效结果。"
                ) from exc
        return value

    def claim(self):
        return self._rpc("SELECT service_rpc.camera_ptz_claim()")

    def mark(self, request_id, seq, digest, status, error_code=None):
        return self._rpc(
            "SELECT service_rpc.camera_ptz_mark(%s::uuid,%s,%s,%s,%s)",
            (request_id, seq, digest, status, error_code),
        )

    def for_result(self, request_id, node):
        return self._rpc("SELECT service_rpc.camera_ptz_for_result(%s::uuid,%s)", (request_id, node))

    def record(self, body):
        """库里核对不过（迟到、伪造、重发）时返回 False 并记日志，不抛错。"""
        return self._rpc(
            "SELECT service_rpc.camera_ptz_record(%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                body["request_id"], body["node"], body["epoch"], body["nonce"], body["boot_id"],
                body["seq"], body["payload_sha256"], body["status"], body["error_code"],
                body["pan_deg"], body["tilt_deg"], body["zoom"], body["observed_at_ms"],
            ),
        )  # fmt: skip
