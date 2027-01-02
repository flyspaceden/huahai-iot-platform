"""Uninstalled admin routes for the sensor configuration journal.

The factory in this module is deliberately not imported by ``api.py`` yet.
When a caller installs it, the caller supplies the existing authenticated
session dependency and the CSRF-enforcing write dependency.  The repository
continues to own gateway scope checks, optimistic revisions, and idempotency;
these routes only validate the HTTP boundary and translate safe domain errors.

Saving a target configuration records a desired state.  It does not mean that
the gateway received, applied, or acknowledged that target.  Before save is
available, callers must inject a validator that confirms every inline template
is an exact immutable published-template/version reference.  There is no
inline-draft fallback.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from huahai_iot.sensor_configuration import ConfigurationError, GatewayConfiguration

from .metadata_repository import MetadataRepositoryError

API_PREFIX = "/api/iot/admin/v1"
CONFIGURATION_PATH = API_PREFIX + "/gateways/{gateway_id}/configuration"

_SENSITIVE_KEY_PARTS = frozenset(
    {
        "password",
        "password_hash",
        "secret",
        "token",
        "credential",
        "credentials",
        "control_key",
        "private_key",
        "api_key",
    }
)


class ConfigurationRequest(BaseModel):
    """Strict target body accepted by preview and save.

    ``desired`` carries the immutable :class:`GatewayConfiguration` target.
    The body intentionally has no generic or compatibility target aliases so
    that the idempotency hash has one unambiguous representation.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    desired: GatewayConfiguration
    expected_revision: StrictInt = Field(ge=0)
    unit_id: UUID | None = Field(default=None, strict=False)


def _safe_message(reason_code: str) -> str:
    """Translate internal configuration failures without echoing payloads."""

    return {
        "GATEWAY_NODE_MISMATCH": "配置目标与网关节点不一致。",
        "GATEWAY_MOVE_REQUIRES_MIGRATION": "网关归属变更必须使用迁移流程。",
        "CONFIG_VERSION_CONFLICT": "配置版本已变化，请刷新后重试。",
        "CONFIGURATION_INVALID": "配置内容不符合当前网关能力。",
        "CONFIG_SIZE_EXCEEDED": "配置大小超过网关限制。",
        "BUS_CAPACITY_EXCEEDED": "采样计划超过总线通信预算，请延长周期或拆分到另一盒子。",
        "MESSAGE_CAPACITY_EXCEEDED": "采样计划超过上传速率预算，请延长周期或减少启用通道。",
        "BUS_COUNT_UNSUPPORTED": "这台盒子没有这么多路 485。",
        "BASE_BOX_WEATHER_ONLY": "水质和土壤探头要装在塘或地块的盒子上",
        "CONFIG_BUS_LIST_INVALID": "这台盒子的 485 路数和配置对不上，请刷新后重试。",
        "DEVICE_PROFILE_NOT_VERIFIED": "请先完成这台盒子的首次通用程序安装与能力登记；现有采集保持不变。",
        "CONFIG_METRIC_STATION_MISMATCH": (
            "已启用指标不适用于当前基地类别。请核对基地类别或停用不匹配的通道；本次未发布。"
        ),
        "CONFIG_METRIC_UNAVAILABLE": "已启用指标尚未获准入库。请核对指标登记状态；本次未发布。",
        "CONFIG_METRIC_UNIT_MISMATCH": "模板单位与登记指标不一致。请审核模板的单位与换算；本次未发布。",
        "CONFIG_METRIC_VALIDATION_UNAVAILABLE": "指标入库校验不可用，暂不能发布配置。",
        "MODBUS_ADDRESS_CONFLICT": "总线地址存在冲突。",
        "TEMPLATE_VERSION_MUTATED": "已发布模板版本不可修改。",
        "TEMPLATE_PLATFORM_CONFLICT": "本公司已有编号相同、内容不同的探头型号，请刷新后重新选择。",
        "TEMPLATE_NOT_PUBLISHED": "这个探头型号还没有发布，请刷新后重新选择。",
        "PUBLISHED_TEMPLATE_UNTRUSTED": (
            "设置里有探头和现在的登记对不上。换过或取下过探头的，请先点“再发一次”，再来保存。"
        ),
        "IDEMPOTENCY_KEY_INVALID": "幂等请求编号格式无效。",
        "IDEMPOTENCY_CONFLICT": "幂等请求与已有请求不一致。",
        "RESOURCE_NOT_FOUND": "资源不存在。",
        "SCOPE_FORBIDDEN": "资源不在当前权限范围内。",
        "GATEWAY_REVOKED_IMMUTABLE": "当前网关状态不允许修改。",
    }.get(reason_code, "配置请求无法完成。")


def _redact(value: object) -> object:
    """Copy JSON-like repository output while dropping obvious secret keys."""

    if isinstance(value, Mapping):
        result: dict[object, object] = {}
        for key, item in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if normalized in _SENSITIVE_KEY_PARTS or any(
                part in normalized for part in ("password", "secret", "token", "credential", "private_key")
            ):
                continue
            result[key] = _redact(item)
        return result
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, tuple):
        return [_redact(item) for item in value]
    return value


def _value_from_write_result(value: object) -> object:
    """Unwrap repository ``WriteResult`` without importing its concrete class."""

    if isinstance(value, Mapping):
        return value
    candidate = getattr(value, "value", value)
    return candidate


def _trace_id(request: Request) -> str:
    supplied = getattr(request.state, "trace_id", None)
    try:
        return str(uuid.UUID(str(supplied)))
    except (AttributeError, TypeError, ValueError):
        return str(uuid.uuid4())


def install_sensor_config_routes(
    app: FastAPI,
    *,
    repository: Any,
    authenticated_dependency: Any,
    write_dependency: Any,
    api_error: Callable[[int, str, str], Exception],
    published_template_validator: Callable[..., object] | None = None,
    success: Callable[..., Any] | None = None,
    require_pond_context: bool = False,
) -> None:
    """Install the configuration journal routes into ``app``.

    This factory is intentionally opt-in.  ``api.py`` must explicitly call it
    with a repository, the normal authenticated dependency, the CSRF-protected
    write dependency, and the application's error/response helpers before any
    route exists.  ``published_template_validator`` must return the literal
    ``True`` after checking every template id/version against an authoritative
    published registry; absence or any other result leaves save unavailable.
    """

    def result(request: Request, value: object, status_code: int = 200) -> Any:
        safe = _redact(value)
        return success(request, safe, status_code=status_code) if success is not None else safe

    def fail_domain(error: MetadataRepositoryError) -> None:
        raise api_error(error.status_code, error.reason_code, _safe_message(error.reason_code)) from error

    def fail_configuration(error: ConfigurationError) -> None:
        status_code = 409 if error.reason_code == "CONFIG_VERSION_CONFLICT" else 422
        raise api_error(status_code, error.reason_code, _safe_message(error.reason_code)) from error

    async def invoke(method: Callable[..., Any], *args: object) -> object:
        """Run synchronous repository work off the event loop and translate failures."""

        try:
            return await asyncio.to_thread(method, *args)
        except MetadataRepositoryError as error:
            fail_domain(error)
        except ConfigurationError as error:
            fail_configuration(error)
        except ValueError as error:
            # Do not expose JSON/Pydantic internals or untrusted payload text.
            raise api_error(422, "CONFIGURATION_INVALID", _safe_message("CONFIGURATION_INVALID")) from error
        except Exception as error:
            raise api_error(500, "INTERNAL_ERROR", "配置请求无法完成。") from error
        raise AssertionError("unreachable")

    def idempotency_key(request: Request) -> str:
        value = request.headers.get("Idempotency-Key")
        if value is None or not value.strip():
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        value = value.strip()
        if len(value) > 256 or any(ord(character) < 33 or ord(character) > 126 for character in value):
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", _safe_message("IDEMPOTENCY_KEY_INVALID"))
        return value

    async def require_published_templates(configuration: GatewayConfiguration, gateway_id: str, unit_id: str | None = None) -> None:
        if not callable(published_template_validator):
            raise api_error(
                503,
                "PUBLISHED_TEMPLATE_VALIDATION_UNAVAILABLE",
                "已发布模板校验服务不可用，暂不能保存配置。",
            )
        try:
            arguments = (configuration, gateway_id, unit_id) if unit_id else (configuration, gateway_id)
            decision = await asyncio.to_thread(published_template_validator, *arguments)
            if inspect.isawaitable(decision):
                decision = await decision
        except MetadataRepositoryError as error:
            fail_domain(error)
        except ConfigurationError as error:
            fail_configuration(error)
        except Exception as error:
            raise api_error(
                503,
                "PUBLISHED_TEMPLATE_VALIDATION_UNAVAILABLE",
                "已发布模板校验服务不可用，暂不能保存配置。",
            ) from error
        if decision is not True:
            raise api_error(
                422,
                "PUBLISHED_TEMPLATE_UNTRUSTED",
                _safe_message("PUBLISHED_TEMPLATE_UNTRUSTED"),
            )

    def preview_json(plan: object) -> dict[str, object]:
        """Serialize a local plan without claiming persistence or application."""

        if isinstance(plan, Mapping):
            value = dict(_redact(plan))
            value.setdefault("device_applied", False)
            value.setdefault("application_status", "PENDING_NOT_APPLIED")
            return value

        configuration = getattr(plan, "configuration", None)
        spec = getattr(configuration, "spec", None)
        if spec is None or not hasattr(spec, "model_dump"):
            raise api_error(500, "INTERNAL_ERROR", "配置预览结果无法读取。")
        compiled_payload = getattr(configuration, "payload", b"")
        if type(compiled_payload) is not bytes:
            raise api_error(500, "INTERNAL_ERROR", "配置预览结果无法读取。")
        return {
            "configuration": _redact(spec.model_dump(mode="json")),
            "revision": getattr(configuration, "revision", None),
            "payload_hash": getattr(configuration, "sha256", None),
            "payload_size": len(compiled_payload),
            "noop": bool(getattr(plan, "noop", False)),
            "added": list(getattr(plan, "added", ())),
            "removed": list(getattr(plan, "removed", ())),
            "changed": list(getattr(plan, "changed", ())),
            "state": getattr(plan, "state", "PENDING_PERSISTENCE"),
            "device_applied": False,
            "application_status": "PENDING_NOT_APPLIED",
        }

    def saved_json(value: object) -> dict[str, object]:
        """Serialize a saved desired state and make its non-ACK status explicit."""

        unwrapped = _value_from_write_result(value)
        if isinstance(unwrapped, Mapping):
            result_value = dict(_redact(unwrapped))
        else:
            raise api_error(500, "INTERNAL_ERROR", "配置保存结果无法读取。")
        result_value["device_applied"] = False
        result_value["application_status"] = "PENDING_NOT_APPLIED"
        return result_value

    @app.get(CONFIGURATION_PATH)
    async def get_configuration(
        gateway_id: UUID,
        request: Request,
        unit_id: UUID | None = None,
        principal=authenticated_dependency,
    ):
        del principal  # Dependency execution is the authentication boundary.
        if require_pond_context and unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
        value = await invoke(repository.get, str(gateway_id), str(unit_id)) if unit_id else await invoke(repository.get, str(gateway_id))
        return result(request, value)

    @app.post(CONFIGURATION_PATH + "/preview")
    async def preview_configuration(
        gateway_id: UUID,
        payload: ConfigurationRequest,
        request: Request,
        principal=write_dependency,
    ):
        del principal  # Dependency execution is the authentication/CSRF boundary.
        if require_pond_context and payload.unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
        args = (str(gateway_id), payload.desired, payload.expected_revision)
        plan = await invoke(repository.preview, *args, str(payload.unit_id)) if payload.unit_id else await invoke(repository.preview, *args)
        return result(request, preview_json(plan))

    @app.post(CONFIGURATION_PATH)
    async def save_configuration(
        gateway_id: UUID,
        payload: ConfigurationRequest,
        request: Request,
        principal=write_dependency,
    ):
        del principal  # Dependency execution is the authentication/CSRF boundary.
        if require_pond_context and payload.unit_id is None:
            raise api_error(422, "POND_REQUIRED", "请先选择塘口或地块。")
        await require_published_templates(payload.desired, str(gateway_id), str(payload.unit_id) if payload.unit_id else None)
        key = idempotency_key(request)
        args = (
            str(gateway_id),
            payload.desired,
            payload.expected_revision,
            key,
            _trace_id(request),
        )
        value = await invoke(repository.save, *args, str(payload.unit_id)) if payload.unit_id else await invoke(repository.save, *args)
        return result(request, saved_json(value))


__all__ = [
    "API_PREFIX",
    "CONFIGURATION_PATH",
    "ConfigurationRequest",
    "install_sensor_config_routes",
]
