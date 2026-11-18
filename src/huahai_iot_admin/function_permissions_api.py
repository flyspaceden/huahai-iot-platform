"""Company-scoped function-permission management; existing IAM session only."""

import re
from uuid import UUID

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .metadata_repository import MetadataRepositoryError
from .permission_context import MODULE_READ_ACTIONS


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    permission_code: str = Field(min_length=1, max_length=128)
    allowed: bool


class FunctionGrants(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_command_id: UUID
    expected_version: int = Field(ge=0, strict=True)
    grants: list[Grant] = Field(max_length=200)
    surface_mode: str = "BACKEND_AND_SCREEN"
    reason: str = Field(min_length=1, max_length=2000)


class OwnerAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_command_id: UUID
    expected_version: int = Field(ge=0, strict=True)
    state: str
    reason: str = Field(min_length=1, max_length=2000)


def install_function_permission_routes(
    app, *, service, authenticated_dependency, write_dependency, success, api_error
):
    prefix = "/api/iot/admin/v1"

    def reply(request, operation):
        try:
            return success(request, operation())
        except MetadataRepositoryError as error:
            raise api_error(error.status_code, error.reason_code, error.message) from error

    def require_version(request, version):
        supplied = request.headers.get("If-Match")
        if supplied is not None:
            matched = re.fullmatch(r'(?:W/)?(?:"([0-9]+)"|([0-9]+))', supplied.strip())
            if matched is None or int(matched.group(1) or matched.group(2)) != version:
                raise api_error(422, "VERSION_HEADER_MISMATCH", "If-Match与本次提交的版本不一致。")

    @app.get(prefix + "/function-permissions")
    def catalog(request: Request, principal=authenticated_dependency):
        return success(request, {"items": service.catalog()})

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

    @app.get(prefix + "/organizations/{organization_id}/users/{user_id}/function-permissions")
    def get_permissions(
        request: Request, organization_id: UUID, user_id: UUID, principal=authenticated_dependency
    ):
        return reply(request, lambda: service.get(principal.user.user_id, str(user_id), str(organization_id)))

    @app.put(prefix + "/organizations/{organization_id}/users/{user_id}/function-permissions")
    def replace_permissions(
        request: Request,
        organization_id: UUID,
        user_id: UUID,
        body: FunctionGrants,
        principal=write_dependency,
    ):
        require_version(request, body.expected_version)
        return reply(
            request,
            lambda: service.replace(
                principal.user.user_id,
                str(user_id),
                str(organization_id),
                expected_version=body.expected_version,
                grants=[item.model_dump() for item in body.grants],
                surface_mode=body.surface_mode,
                reason=body.reason,
                command_id=str(body.client_command_id),
            ),
        )

    @app.get(prefix + "/organizations/{organization_id}/function-users")
    def company_users(
        request: Request,
        organization_id: UUID,
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = Query(None, max_length=8192),
        q: str | None = Query(None, max_length=200),
        status: str | None = None,
        role_code: str | None = None,
        sort: str | None = None,
        principal=authenticated_dependency,
    ):
        from .iam_directory_query import query_users

        return reply(request, lambda: query_users(
            service, principal.user.user_id, str(organization_id), limit=limit, cursor=cursor,
            q=q, status=status, role_code=role_code, sort=sort or "name",
        ) if any(value is not None for value in (q,status,role_code,sort)) else service.list_company_users(
            principal.user.user_id, str(organization_id), limit=limit, cursor=cursor,
        ))

    @app.get(prefix + "/organizations/{organization_id}/permission-owners")
    def owners(request: Request, organization_id: UUID, principal=authenticated_dependency):
        return reply(
            request,
            lambda: service.list_company_permission_owners(principal.user.user_id, str(organization_id)),
        )

    @app.put(prefix + "/organizations/{organization_id}/permission-owners/{user_id}")
    def appoint_owner(
        request: Request,
        organization_id: UUID,
        user_id: UUID,
        body: OwnerAssignment,
        principal=write_dependency,
    ):
        require_version(request, body.expected_version)
        return reply(
            request,
            lambda: service.set_company_permission_owner(
                principal.user.user_id,
                str(user_id),
                str(organization_id),
                expected_version=body.expected_version,
                state=body.state,
                reason=body.reason,
                command_id=str(body.client_command_id),
            ),
        )
