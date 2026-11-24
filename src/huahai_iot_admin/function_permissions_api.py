"""Company-scoped station options for module reads; existing IAM session only.

旧的按人功能权限读写接口（organizations/{id}/users/{id}/function-permissions）已删除（用户系统简化第五期）：
后台权限改由成员职责与个人调整（农事侧 members/{id}/adjustments）决定。
"""

from uuid import UUID

from fastapi import Query, Request

from .metadata_repository import MetadataRepositoryError
from .permission_context import MODULE_READ_ACTIONS


def install_function_permission_routes(app, *, service, authenticated_dependency, success, api_error):
    prefix = "/api/iot/admin/v1"

    def reply(request, operation):
        try:
            return success(request, operation())
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, error.message) from error

    @app.get(prefix + "/resource-options/stations")
    def station_options(
        request: Request,
        for_permission: str = Query(..., max_length=128),
        limit: int = Query(100, ge=1, le=200),
        cursor: UUID | None = None,
        include_inactive: bool = False,
        details: bool = False,
        principal=authenticated_dependency,
    ):
        def read():
            action = MODULE_READ_ACTIONS.get(for_permission)
            if action is None:
                raise api_error(422, "VALIDATION_FAILED", "未知的模块读取权限。")
            if (include_inactive or details) and for_permission != "station:read":
                raise api_error(422, "VALIDATION_FAILED", "历史基地目录需要基地查看权限。")
            service.require(principal.user, for_permission, surface="BACKEND")
            protected = getattr(service.repository, "_protected_rpc", None)
            if protected is None:
                raise api_error(503, "RESOURCE_OPTIONS_UNAVAILABLE", "当前存储未提供受控资源选项。")
            # 只签发实际模块的读取能力；SQL逐行执行原公司/基地scope和功能deny过滤。
            source = (
                "admin_rpc.station_management_options()" if details
                else "admin_rpc.station_history_options()" if include_inactive
                else "admin_rpc.function_station_options(%s)"
            )
            projection = "option.value" if details else "to_jsonb(option)"
            params = (cursor, cursor, limit + 1)
            rows = protected(
                action,
                f"SELECT COALESCE(jsonb_agg({projection} ORDER BY option.station_id),'[]'::jsonb) "
                f"FROM (SELECT * FROM {source} "
                "WHERE (%s::uuid IS NULL OR station_id>%s::uuid) ORDER BY station_id LIMIT %s) option",
                params if include_inactive or details else (action, *params),
            )
            more = len(rows) > limit
            items = rows[:limit]
            return {
                "items": items,
                "next_cursor": str(items[-1]["station_id"]) if more else None,
                "has_more": more,
                "limit": limit,
            }

        return reply(request, read)
