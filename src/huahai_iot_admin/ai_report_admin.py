"""承保基地 AI 分析报告（第 1 期，只平台超管）：保险期、报告列表、重新生成、按公司开通的平台后台接口。

- GET /insurers/{insurer_id}/ai-reports                              某家保险公司的授权（含保险期）与报告（迁移 096）
- PUT /insurers/{insurer_id}/grants/{grant_id}/insured-period        设保险期（迁移 094），请求体 {insured_from, insured_until}
- POST /insurers/{insurer_id}/ai-reports/{report_id}/regenerate      重新生成（迁移 096）
- GET /organizations/ai-report-access                                已有开通记录的公司（迁移 094）
- PUT /organizations/{organization_id}/ai-report-access              开通/关闭（迁移 094），请求体 {enabled, expected_version, reason}

平台超管在这里先判一次，数据库函数按本事务会话再判一次。
写接口要求 CSRF + Idempotency-Key；同一人、同一操作与对象、同一 Key → 同一个操作编号，数据库据此重放。
保险期日期：YYYY-MM-DD 且结束不早于开始，在进库之前判；原因 1–200 字。
设保险期、重新生成先核对授权/报告属于路径里的保险公司（数据库函数只按编号找），不属于就 404，不调写函数。
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .iam_management import effective_user
from .metadata_repository import MetadataRepositoryError
from .models import SystemRole
from .security import user_agent_hash

PREFIX = "/api/iot/admin/v1"
ACTION = "surface.backend.access"
_COMMAND_NAMESPACE = UUID("3b7e9c42-5d1a-5f60-8e2b-c4a91d7f0e36")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_VALIDATION_MESSAGE = "填写的内容不完整或格式不对"
_ERRORS: dict[str, tuple[int, str]] = {
    "ROLE_FORBIDDEN": (403, "只有平台超级管理员可以操作"),
    "FUNCTION_FORBIDDEN": (403, "只有平台超级管理员可以操作"),
    "SCOPE_FORBIDDEN": (403, "只有平台超级管理员可以操作"),
    "VALIDATION_FAILED": (422, _VALIDATION_MESSAGE),
    "RESOURCE_NOT_FOUND": (404, "没有找到，可能已被删除"),
    "VERSION_CONFLICT": (409, "内容已被别人修改，请刷新后再试"),
    "SETTING_UNCHANGED": (409, "已经是这个状态，不用再改"),
    # 094 设保险期：授权已收回；096 重新生成：报告正在生成或已有排队任务
    "CONFLICT": (409, "现在不能这样操作，请刷新后再试"),
    "IDEMPOTENCY_KEY_REUSED": (409, "请求已失效，请刷新后重试。"),
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": (409, "上一次提交仍在处理，请稍后重试。"),
    "SERIALIZATION_CONFLICT": (409, "同时有其他修改，请稍后重试。"),
    "AUTH_SESSION_INVALID": (401, "登录已失效，请重新登录。"),
    "AUTH_SESSION_REVOKED": (401, "登录已失效，请重新登录。"),
}


class InsuredPeriodRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    insured_from: str = Field(max_length=10)
    insured_until: str = Field(max_length=10)


class CompanyAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: bool = Field(strict=True)
    # 没有开通记录的公司版本是 0
    expected_version: int = Field(strict=True, ge=0, le=2**63 - 1)
    reason: str = Field(min_length=1, max_length=200)


class PostgresAiReportAdminStore:
    """固定 RPC（迁移 094、096）；每次调用先由 iam.authorize_request 绑定本事务会话。方法名与数据库函数同名。"""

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

    def insurer_ai_report_list(self, insurer_id):
        return self._call("SELECT admin_rpc.insurer_ai_report_list(%s::uuid)", (insurer_id,))

    def insurer_grant_set_insured(self, grant_id, insured_from, insured_until, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_grant_set_insured(%s::uuid,%s::date,%s::date,%s::jsonb)",
            (grant_id, insured_from, insured_until, self._json(command_value)), write=True,
        )

    def insurer_ai_report_regenerate(self, report_id, command_value):
        return self._call(
            "SELECT admin_rpc.insurer_ai_report_regenerate(%s::uuid,%s::jsonb)",
            (report_id, self._json(command_value)), write=True,
        )

    def company_ai_report_access_list(self):
        return self._call("SELECT admin_rpc.company_ai_report_access_list()")

    def company_ai_report_access_set(self, organization_id, enabled, expected_version, reason, command_value):
        return self._call(
            "SELECT admin_rpc.company_ai_report_access_set(%s::uuid,%s,%s::bigint,%s,%s::jsonb)",
            (organization_id, enabled, expected_version, reason, self._json(command_value)), write=True,
        )


def install_ai_report_routes(
    app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event
) -> None:
    store = (
        PostgresAiReportAdminStore(repository)
        if callable(getattr(repository, "_protected_rpc", None))
        else repository
    )

    def rpc(method_name: str, /, *args):
        method = getattr(store, method_name, None)
        if method is None:
            raise api_error(503, "AI_REPORT_ADMIN_UNAVAILABLE", "当前环境不支持此操作。")
        try:
            return method(*args)
        except MetadataRepositoryError as exc:
            status, message = _ERRORS.get(exc.reason_code, (exc.status_code, "请求未完成，请刷新后重试。"))
            raise api_error(status, exc.reason_code, message) from exc

    def invalid(message: str = _VALIDATION_MESSAGE):
        return api_error(422, "VALIDATION_FAILED", message)

    def require_platform(request: Request, principal, action: str) -> None:
        if SystemRole.PLATFORM_SUPER_ADMIN in effective_user(principal.user, clock()).roles:
            return
        record_event(
            request,
            action=action,
            result="DENIED",
            reason_code="ROLE_FORBIDDEN",
            actor_hint=principal.user.user_id,
            target_hint=request.url.path,
        )
        raise api_error(403, "ROLE_FORBIDDEN", _ERRORS["ROLE_FORBIDDEN"][1])

    def idempotency_key(request: Request) -> str:
        key = request.headers.get("Idempotency-Key", "").strip()
        if not key:
            raise api_error(428, "IDEMPOTENCY_KEY_REQUIRED", "请提供幂等请求编号。")
        if len(key) > 256:
            raise api_error(422, "IDEMPOTENCY_KEY_INVALID", "幂等请求编号无效。")
        return key

    def command_value(request: Request, principal, route_key: str, target: str) -> dict[str, Any]:
        # 同一人、同一操作与对象、同一 Idempotency-Key → 同一个操作编号，数据库据此重放第一次结果。
        key = idempotency_key(request)
        seed = f"{principal.user.user_id}|{route_key}:{target}|{key}"
        command_id = str(uuid.uuid5(_COMMAND_NAMESPACE, seed))
        # 写法同保险公司后台（迁移 047 的 audit_event 原样写进审计，trace_id 取操作编号）。
        return {
            "command_id": command_id,
            "audit_event": {
                "event_id": uuid.uuid4().hex,
                "trace_id": command_id,
                "actor_hint": principal.user.user_id,
                "action": route_key,
                "target_hint": target,
                "result": "SUCCESS",
                "reason_code": route_key.upper().replace(".", "_"),
                "occurred_at": clock().isoformat(),
                "organization_id": None,
                "station_id": None,
                "remote_address": request.client.host if request.client else None,
                "user_agent_hash": user_agent_hash(request.headers.get("user-agent")),
            },
        }

    def insured_days(payload: InsuredPeriodRequest) -> tuple[str, str]:
        days = []
        for value in (payload.insured_from, payload.insured_until):
            if not _DATE.fullmatch(value):
                raise invalid("日期格式应为 YYYY-MM-DD")
            try:
                days.append(date.fromisoformat(value))
            except ValueError as exc:
                raise invalid("日期格式应为 YYYY-MM-DD") from exc
        if days[1] < days[0]:
            raise invalid("保险结束日期不能早于开始日期")
        return payload.insured_from, payload.insured_until

    def require_owned(collection: str, id_field: str, insurer_id: UUID, object_id: UUID) -> None:
        # 数据库写函数只按编号找；改写之前核对它属于路径里的保险公司，否则一律 404，不调写函数。
        items = rpc("insurer_ai_report_list", str(insurer_id)).get(collection) or []
        if not any(isinstance(item, dict) and str(item.get(id_field)) == str(object_id) for item in items):
            raise api_error(404, "RESOURCE_NOT_FOUND", _ERRORS["RESOURCE_NOT_FOUND"][1])

    @app.get(f"{PREFIX}/insurers/{{insurer_id}}/ai-reports")
    def insurer_ai_report_list(request: Request, insurer_id: UUID, principal=authenticated_dependency):
        require_platform(request, principal, "insurer.ai_report.read")
        return success(request, rpc("insurer_ai_report_list", str(insurer_id)))

    @app.put(f"{PREFIX}/insurers/{{insurer_id}}/grants/{{grant_id}}/insured-period")
    def insurer_grant_set_insured(
        request: Request, insurer_id: UUID, grant_id: UUID, payload: InsuredPeriodRequest,
        principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.grant.insured")
        command = command_value(request, principal, "insurer.grant.insured", str(grant_id))
        insured_from, insured_until = insured_days(payload)
        require_owned("grants", "grant_id", insurer_id, grant_id)
        value = rpc("insurer_grant_set_insured", str(grant_id), insured_from, insured_until, command)
        return success(request, value)

    @app.post(f"{PREFIX}/insurers/{{insurer_id}}/ai-reports/{{report_id}}/regenerate")
    def insurer_ai_report_regenerate(
        request: Request, insurer_id: UUID, report_id: UUID, principal=write_dependency,
    ):
        require_platform(request, principal, "insurer.ai_report.regenerate")
        command = command_value(request, principal, "insurer.ai_report.regenerate", str(report_id))
        require_owned("reports", "report_id", insurer_id, report_id)
        return success(request, rpc("insurer_ai_report_regenerate", str(report_id), command))

    # 固定路径：必须在 GET /organizations/{organization_id} 之前登记（见 api.py 的安装位置）。
    @app.get(f"{PREFIX}/organizations/ai-report-access")
    def company_ai_report_access_list(request: Request, principal=authenticated_dependency):
        require_platform(request, principal, "company.ai_report_access.read")
        return success(request, rpc("company_ai_report_access_list"))

    @app.put(f"{PREFIX}/organizations/{{organization_id}}/ai-report-access")
    def company_ai_report_access_set(
        request: Request, organization_id: UUID, payload: CompanyAccessRequest, principal=write_dependency,
    ):
        require_platform(request, principal, "company.ai_report_access.update")
        command = command_value(request, principal, "company.ai_report_access.update", str(organization_id))
        value = rpc(
            "company_ai_report_access_set", str(organization_id), payload.enabled, payload.expected_version,
            payload.reason, command,
        )
        return success(request, value)
