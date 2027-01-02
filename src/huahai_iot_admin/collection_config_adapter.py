"""移接计划只复用现有受控配置保存；不发送配置、不接触凭据。"""

import hashlib
import re
from copy import copy
from uuid import UUID

from huahai_iot.sensor_configuration import canonical_spec, encoded

from .metadata_repository import MetadataRepositoryError


class CollectionConfigurationAdapter:
    def __init__(
        self,
        repository,
        configurations,
        published_template_validator,
        *,
        function_permission_service,
        current_principal,
    ):
        self.repository = repository
        self.configurations = configurations
        self.published_template_validator = published_template_validator
        self.function_permission_service = function_permission_service
        self.current_principal = current_principal

    def _require_function(self, code, organization_id):
        if self.function_permission_service is None or not callable(self.current_principal):
            raise MetadataRepositoryError(
                503, "FUNCTION_AUTHORIZATION_UNAVAILABLE", "当前功能授权服务不可用。"
            )
        user = self.current_principal()
        if user is None:
            raise MetadataRepositoryError(401, "AUTH_SESSION_REQUIRED", "需要当前登录会话。")
        self.function_permission_service.require(user, code, str(organization_id), surface="BACKEND")

    def _context(self, gateway_id):
        gateway_id = str(UUID(str(gateway_id)))
        value = self.repository._protected_rpc(
            "gateway.update",
            "SELECT admin_rpc.collection_configuration_pond(%s::uuid)",
            (gateway_id,),
        )
        if not isinstance(value, dict) or not value.get("unit_id") or not value.get("organization_id"):
            raise MetadataRepositoryError(404, "RESOURCE_NOT_FOUND", "当前设备所在的塘或地块不可访问。")
        self._require_function("gateway:update", value["organization_id"])
        return value

    def authorize(self, gateway_ids):
        for identifier in sorted({str(UUID(str(value))) for value in gateway_ids}):
            self._context(identifier)

    def get(self, gateway_id):
        context = self._context(gateway_id)
        return self.configurations.get(str(gateway_id), unit_id=context["unit_id"])

    def authorize_target(self, gateway_id):
        context = self._context(gateway_id)
        self._require_function("sensor:update", context["organization_id"])
        allowed = self.repository._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.collection_configuration_target_authorize(%s::uuid)",
            (str(gateway_id),),
            organization_id=context["organization_id"],
            write=True,
        )
        if allowed is not True:
            raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "没有目标探头配置权限。")
        return context

    def ensure_point(self, change_id, gateway_id, point_id, command_id, reason):
        context = self.authorize_target(gateway_id)
        return self.repository._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.collection_plan_point_create(%s::uuid,%s::uuid,%s::uuid,%s::uuid,%s)",
            (str(change_id), str(gateway_id), str(point_id), str(command_id), reason),
            organization_id=context["organization_id"],
            write=True,
        )

    def _validate_templates(self, gateway_id, desired, context):
        if not callable(self.published_template_validator):
            raise MetadataRepositoryError(
                503, "PUBLISHED_TEMPLATE_VALIDATION_UNAVAILABLE", "已发布模板校验服务不可用。"
            )
        return self.published_template_validator(desired, str(gateway_id), context["unit_id"]) is True

    def validate_templates(self, gateway_id, desired):
        return self._validate_templates(gateway_id, desired, self._context(gateway_id))

    def save(
        self,
        gateway_id,
        desired,
        expected_revision,
        idempotency_key,
        trace_id=None,
        *,
        change_id,
        side,
        command_payload_hash,
    ):
        if side not in {"SOURCE", "TARGET"}:
            raise MetadataRepositoryError(422, "VALIDATION_FAILED", "未知配置计划方向。")
        if not isinstance(command_payload_hash, str) or not re.fullmatch(
            "[0-9a-f]{64}", command_payload_hash
        ):
            raise MetadataRepositoryError(422, "VALIDATION_FAILED", "配置命令摘要无效。")
        change_id = str(UUID(str(change_id)))
        context = self.authorize_target(gateway_id) if side == "TARGET" else self._context(gateway_id)
        if not self._validate_templates(gateway_id, desired, context):
            raise MetadataRepositoryError(
                422, "PUBLISHED_TEMPLATE_UNTRUSTED", "配置必须引用已发布模板和有效采集点。"
            )
        configurations = copy(self.configurations)
        original_call = self.configurations._call
        # 旧换盒回执的摘要没有塘字段，保持原命令可核对。
        original_digest = hashlib.sha256(encoded({
            "expected_revision": expected_revision, "desired": canonical_spec(desired),
        })).hexdigest()
        digest = hashlib.sha256(
            f"collection-plan-v1:{change_id}:{side}:{command_payload_hash}:{original_digest}".encode()
        ).hexdigest()

        def plan_call(gateway, station, action, statement, values, write=False):
            if statement == "SELECT admin_rpc.sensor_configuration_replay_for_pond(%s::uuid,%s::uuid,%s,%s)":
                statement = (
                    "SELECT admin_rpc.collection_plan_configuration_replay(%s::uuid,%s,%s::uuid,%s,%s)"
                )
                values = (change_id, side, values[0], values[2], digest)
            elif statement == (
                "SELECT admin_rpc.sensor_configuration_save_for_pond("
                "%s::uuid,%s::uuid,%s,%s,%s,%s,%s,%s::uuid)"
            ):
                statement = (
                    "SELECT admin_rpc.collection_plan_configuration_save("
                    "%s::uuid,%s,%s::uuid,%s,%s,%s,%s,%s,%s::uuid)"
                )
                values = (change_id, side, values[0], *values[2:6], digest, values[7])
            elif not write:
                return original_call(gateway, station, action, statement, values)
            else:
                raise RuntimeError("Unexpected collection plan configuration write")
            return self.repository._protected_rpc(
                action, statement, values, organization_id=station.organization_id, write=True
            )

        configurations._call = plan_call
        return configurations.save(
            str(gateway_id), desired, expected_revision, idempotency_key,
            trace_id=trace_id, unit_id=context["unit_id"],
        )
