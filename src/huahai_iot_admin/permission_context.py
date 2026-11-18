"""Verified request context; never populated from client-supplied role flags."""

from contextvars import ContextVar
from dataclasses import dataclass, field

from .metadata_repository import MetadataRepositoryError

SCREEN_READ_ACTIONS = frozenset(
    {
        "organization.read",
        "station.read",
        "gateway.read",
        "sensor.read",
        "batch.read",
        "inspection.read",
        "alert.read",
        "advice.read",
        "telemetry.read",
        "metric.read",
        "screen.read",
        "ingest.read",
    }
)

# 只用于已验证服务器路由的范围摘要读取，不把模块授权扩成父档案详情权。
MODULE_READ_ACTIONS = {
    "station:read": "station.read",
    "gateway:read": "gateway.read",
    "gateway:create": "gateway.create",
    "sensor:read": "sensor.read",
    "sensor:create": "sensor.create",
    "batch:read": "batch.read",
    "inspection:read": "inspection.read",
    "alert:read": "alert.read",
    "advice:read": "advice.read",
    "feeding:read": "feeding.read",
    "telemetry:read": "telemetry.read",
}


@dataclass
class FunctionContext:
    user_id: str
    code: str
    surface: str
    service: object
    cache: dict = field(default_factory=dict)


current_function_context: ContextVar[FunctionContext | None] = ContextVar("function_context", default=None)


def function_state_key(user_id, code, surface, organization_id):
    return ("function_state", user_id, code, surface, str(organization_id) if organization_id is not None else None)


def _required_state(context, user, organization_id):
    key = function_state_key(context.user_id, context.code, context.surface, organization_id)
    if key not in context.cache:
        context.cache[key] = context.service.require(user, context.code, organization_id, surface=context.surface)
    return context.cache[key]


def permits_resource(user, organization_id):
    context = current_function_context.get()
    if context is None or context.user_id != user.user_id:
        return True
    key = ("resource", function_state_key(context.user_id, context.code, context.surface, organization_id))
    if key not in context.cache:
        try:
            _required_state(context, user, str(organization_id))
            context.cache[key] = True
        except MetadataRepositoryError:
            context.cache[key] = False
    return context.cache[key]


def has_function_grant(user, organization_id=None):
    context = current_function_context.get()
    if context is None or context.user_id != user.user_id:
        return False
    try:
        state = _required_state(context, user, organization_id)
    except MetadataRepositoryError:
        return False
    highest = bool(state.get("is_company_permission_owner")) or any(
        row.get("is_company_permission_owner") and context.code in row.get("effective_permissions", [])
        for row in state.get("organization_permissions", [])
    )
    return highest or any(
        item["permission_code"] == context.code and item["allowed"] for item in state.get("grants", [])
    )


def has_company_full_access(user, organization_id):
    context = current_function_context.get()
    if context is None or context.user_id != user.user_id:
        return False
    try:
        state = _required_state(context, user, str(organization_id))
    except MetadataRepositoryError:
        return False
    return bool(state.get("is_company_permission_owner")) or "PLATFORM_SUPER_ADMIN" in {
        role.value for role in user.roles
    }


def pond_station_access(user, organization_id, station_id):
    """旧无农事成员沿用IAM基地范围；有关联时只读本次公司配置。"""
    context = current_function_context.get()
    if context is None or context.user_id != user.user_id:
        return None
    org = str(organization_id)
    key = ("pond_station_ids", function_state_key(context.user_id, context.code, context.surface, org))
    if key not in context.cache:
        try:
            state = _required_state(context, user, org)
        except MetadataRepositoryError:
            return False
        context.cache[key] = state.get("pond_station_ids")
    stations = context.cache[key]
    return None if stations is None else str(station_id) in stations
