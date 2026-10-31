"""移接计划只复用现有受控配置保存；不发送配置、不接触凭据。"""

import hashlib
import re
from copy import copy
from uuid import UUID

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
        return self.configurations._context(str(UUID(str(gateway_id))))

    def authorize(self, gateway_ids):
        for identifier in sorted({str(UUID(str(value))) for value in gateway_ids}):
            gateway, station = self._context(identifier)
            self._require_function("gateway:update", station.organization_id)
            allowed = self.repository._protected_rpc(
                "gateway.update",
                "SELECT admin_rpc.collection_configuration_authorize(%s::uuid)",
                (gateway.gateway_id,),
                organization_id=station.organization_id,
                station_id=station.station_id,
                write=True,
            )
            if allowed is not True:
                raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "没有设备配置修改权限。")

    def _configuration_call(self, gateway, station, action, statement, values, write=False):
        # 跨基地配置由原SQL复验技术与业务范围，不把本次能力固定在其中一个基地。
        return self.repository._protected_rpc(
            action, statement, values, organization_id=station.organization_id, write=write
        )

    def get(self, gateway_id):
        self.authorize([gateway_id])
        configurations = copy(self.configurations)
        configurations._call = self._configuration_call
        return configurations.get(str(gateway_id))

    def authorize_target(self, gateway_id):
        self.authorize([gateway_id])
        gateway, station = self._context(gateway_id)
        self._require_function("sensor:update", station.organization_id)
        allowed = self.repository._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.collection_configuration_target_authorize(%s::uuid)",
            (gateway.gateway_id,),
            organization_id=station.organization_id,
            station_id=station.station_id,
            write=True,
        )
        if allowed is not True:
            raise MetadataRepositoryError(403, "ROLE_FORBIDDEN", "没有目标探头配置权限。")

    def ensure_point(self, change_id, gateway_id, point_id, command_id, reason):
        self.authorize_target(gateway_id)
        gateway, station = self._context(gateway_id)
        return self.repository._protected_rpc(
            "sensor.create",
            "SELECT admin_rpc.collection_plan_point_create(%s::uuid,%s::uuid,%s::uuid,%s::uuid,%s)",
            (str(change_id), gateway.gateway_id, str(point_id), str(command_id), reason),
            organization_id=station.organization_id,
            station_id=station.station_id,
            write=True,
        )

    def validate_templates(self, gateway_id, desired):
        self.authorize([gateway_id])
        if not callable(self.published_template_validator):
            raise MetadataRepositoryError(
                503, "PUBLISHED_TEMPLATE_VALIDATION_UNAVAILABLE", "已发布模板校验服务不可用。"
            )
        return self.published_template_validator(desired, str(gateway_id)) is True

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
        self.authorize([gateway_id])
        if side == "TARGET":
            self.authorize_target(gateway_id)
        if not self.validate_templates(gateway_id, desired):
            raise MetadataRepositoryError(
                422, "PUBLISHED_TEMPLATE_UNTRUSTED", "配置必须引用已发布模板和有效采集点。"
            )
        if side not in {"SOURCE", "TARGET"}:
            raise MetadataRepositoryError(422, "VALIDATION_FAILED", "未知配置计划方向。")
        if not isinstance(command_payload_hash, str) or not re.fullmatch(
            "[0-9a-f]{64}", command_payload_hash
        ):
            raise MetadataRepositoryError(422, "VALIDATION_FAILED", "配置命令摘要无效。")
        change_id = str(UUID(str(change_id)))
        configurations = copy(self.configurations)
        original_call = self._configuration_call

        def plan_call(gateway, station, action, statement, values, write=False):
            def bound_digest(value):
                return hashlib.sha256(
                    f"collection-plan-v1:{change_id}:{side}:{command_payload_hash}:{value}".encode()
                ).hexdigest()

            if statement == "SELECT admin_rpc.sensor_configuration_replay(%s::uuid,%s,%s)":
                statement = (
                    "SELECT admin_rpc.collection_plan_configuration_replay(%s::uuid,%s,%s::uuid,%s,%s)"
                )
                values = (change_id, side, *values[:-1], bound_digest(values[-1]))
            elif statement == "SELECT admin_rpc.sensor_configuration_save(%s::uuid,%s,%s,%s,%s,%s,%s::uuid)":
                statement = (
                    "SELECT admin_rpc.collection_plan_configuration_save("
                    "%s::uuid,%s,%s::uuid,%s,%s,%s,%s,%s,%s::uuid)"
                )
                values = (change_id, side, *values[:5], bound_digest(values[5]), values[6])
            return original_call(gateway, station, action, statement, values, write=write)

        configurations._call = plan_call
        return configurations.save(
            str(gateway_id), desired, expected_revision, idempotency_key, trace_id=trace_id
        )
