"""作物管理（地块底座第 2 期，只平台超管）：全平台共用一份作物清单的平台后台接口。

- GET    /crops                                   作物清单（含几个地块在用、有没有低温判断）
- POST   /crops                                   新加作物（只填名字）
- PATCH  /crops/{crop_code}                       改名 / 停用恢复 / 排序（expected_version）
- POST   /crops/{crop_code}/delete                删除（expected_version；只有没有地块在用的、非内置作物）

平台超管在这里先判一次，数据库函数（迁移 097 的 admin_rpc.crop_*）按本事务会话再判一次。
删除用 POST …/delete（照保险公司“收回授权”的 POST …/revoke）：后台路由表与安装脚本不放行 DELETE 方法。
写接口要求 CSRF + Idempotency-Key；同一人、同一操作、同一 Key → 同一个操作编号，数据库据此重放。
内置四种不能改名、不能删，可以停用；有地块在用只能停用：这些规则由数据库判，这里只把原因换成中文。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Path, Request
from pydantic import BaseModel, ConfigDict, Field

from huahai_iot_farm.ai_report_standards import COLD_RULE_CROPS

from .insurer_admin import _ERRORS as _INSURER_ERRORS
from .insurer_admin import platform_write_helpers
from .metadata_repository import MetadataRepositoryError

PREFIX = "/api/iot/admin/v1"
ACTION = "surface.backend.access"
# 报告低温判断只认这几个内置编码（设计稿 §9.1）：荔枝 QX/T 258-2015、龙眼 QX/T 168-2012、
# 圣女果（番茄）QX/T 88-2008。沉香没有对应的国家/行业低温标准；后台新加的作物都没有低温判断。
# 与 AI 分析报告的低温判断共用 ai_report_standards 里的同一份，两处不会不一致。
_VALIDATION_MESSAGE = "填写的内容不完整或格式不对"
_SHARED = (
    "ROLE_FORBIDDEN", "FUNCTION_FORBIDDEN", "SCOPE_FORBIDDEN", "VALIDATION_FAILED", "RESOURCE_NOT_FOUND",
    "VERSION_CONFLICT", "IDEMPOTENCY_KEY_REUSED", "IDEMPOTENCY_REQUEST_IN_PROGRESS", "SERIALIZATION_CONFLICT",
    "AUTH_SESSION_INVALID", "AUTH_SESSION_REVOKED",
)
_ERRORS: dict[str, tuple[int, str]] = {
    **{code: _INSURER_ERRORS[code] for code in _SHARED},
    "CROP_NAME_TAKEN": (409, "已经有同名作物"),
    "CROP_BUILTIN": (409, "内置作物不能改名或删除，可以停用"),
    "CROP_IN_USE": (409, "还有地块在用这个作物，只能停用"),
}
_VERSION = Field(strict=True, ge=1, le=2**63 - 1)
_CROP_CODE = Path(min_length=2, max_length=40, pattern=r"^[a-z][a-z0-9_]{1,39}$")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CropCreateRequest(_Body):
    name: str = Field(min_length=1, max_length=20)


class CropUpdateRequest(_Body):
    name: str | None = Field(default=None, min_length=1, max_length=20)
    status: Literal["ACTIVE", "DISABLED"] | None = None
    sort_order: int | None = Field(default=None, strict=True, ge=0, le=999_999_999)
    expected_version: int = _VERSION


class CropDeleteRequest(_Body):
    expected_version: int = _VERSION


class PostgresCropStore:
    """固定 RPC（迁移 097）；每次调用先由 iam.authorize_request 绑定本事务会话。方法名与数据库函数同名。"""

    def __init__(self, repo):
        self.repo = repo

    def _call(self, statement: str, params: tuple = (), *, write: bool = False) -> dict[str, Any]:
        value = self.repo._protected_rpc(ACTION, statement, params, write=write)
        if not isinstance(value, dict):
            raise RuntimeError("POSTGRES_ADMIN_RPC_RESPONSE_INVALID")
        return value

    @staticmethod
    def _json(value):
        from psycopg.types.json import Jsonb

        return Jsonb(value)

    def crop_list(self):
        return self._call("SELECT admin_rpc.crop_list()")

    def crop_create(self, name, command_value):
        return self._call("SELECT admin_rpc.crop_create(%s,%s::jsonb)", (name, self._json(command_value)),
                          write=True)

    def crop_update(self, crop_code, patch, expected_version, command_value):
        return self._call(
            "SELECT admin_rpc.crop_update(%s,%s::jsonb,%s::bigint,%s::jsonb)",
            (crop_code, self._json(patch), expected_version, self._json(command_value)), write=True,
        )

    def crop_delete(self, crop_code, expected_version, command_value):
        return self._call(
            "SELECT admin_rpc.crop_delete(%s,%s::bigint,%s::jsonb)",
            (crop_code, expected_version, self._json(command_value)), write=True,
        )


def with_cold_rule(crop: Any) -> Any:
    """按编码补上“有没有低温判断”（程序里的标准表，不进库）。"""
    if isinstance(crop, dict) and "crop_code" in crop:
        return {**crop, "has_cold_rule": crop["crop_code"] in COLD_RULE_CROPS}
    return crop


def install_crop_routes(
    app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event
) -> None:
    store = (
        PostgresCropStore(repository)
        if callable(getattr(repository, "_protected_rpc", None))
        else repository
    )

    def rpc(method_name: str, /, *args):
        method = getattr(store, method_name, None)
        if method is None:
            raise api_error(503, "CROP_ADMIN_UNAVAILABLE", "当前环境不支持此操作。")
        try:
            return method(*args)
        except MetadataRepositoryError as exc:
            status, message = _ERRORS.get(exc.reason_code, (exc.status_code, "请求未完成，请刷新后重试。"))
            raise api_error(status, exc.reason_code, message) from exc

    require_platform, _idempotency_key, command_value = platform_write_helpers(
        clock=clock, api_error=api_error, record_event=record_event
    )

    @app.get(f"{PREFIX}/crops")
    def crop_list(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "crop.read")
        value = rpc("crop_list")
        items = [with_cold_rule(item) for item in value.get("items") or []]
        return success(request, {**value, "items": items})

    @app.post(f"{PREFIX}/crops")
    def crop_create(request: Request, payload: CropCreateRequest, principal=write_dependency):
        require_platform(request, principal, "crop.create")
        command = command_value(request, principal, "crop.create", "new")
        return success(request, with_cold_rule(rpc("crop_create", payload.name, command)), status_code=201)

    @app.patch(f"{PREFIX}/crops/{{crop_code}}")
    def crop_update(request: Request, payload: CropUpdateRequest, crop_code: str = _CROP_CODE,
                    principal=write_dependency):
        require_platform(request, principal, "crop.update")
        command = command_value(request, principal, "crop.update", crop_code)
        patch = {name: getattr(payload, name) for name in payload.model_fields_set - {"expected_version"}}
        if not patch or any(value is None for value in patch.values()):
            raise api_error(422, "VALIDATION_FAILED", _VALIDATION_MESSAGE)
        value = rpc("crop_update", crop_code, patch, payload.expected_version, command)
        return success(request, with_cold_rule(value))

    @app.post(f"{PREFIX}/crops/{{crop_code}}/delete")
    def crop_delete(
        request: Request, payload: CropDeleteRequest, crop_code: str = _CROP_CODE, principal=write_dependency,
    ):
        require_platform(request, principal, "crop.delete")
        command = command_value(request, principal, "crop.delete", crop_code)
        return success(request, rpc("crop_delete", crop_code, payload.expected_version, command))
