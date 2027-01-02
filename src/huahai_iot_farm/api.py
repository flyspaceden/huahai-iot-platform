"""农户API可独立本地启动，也可显式安装至既有IAM后台。"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field

from . import (
    insurer_access,
    insurer_api,
    oa_binding,
    drug_detail_switch,
    alert_cases,
    alert_delivery,
    alert_settings,
    join_requests,
    koi_board,
    koi_detail,
    koi_fish,
    koi_fish_photos,
    koi_fish_records,
    koi_manual,
    koi_scores,
    alert_notifications,
    alert_rule_center,
    alert_weather,
    bases,
    formulas,
    inventory_options,
    media,
    member_lifecycle,
    member_access,
    member_authority,
    member_people,
    member_adjustments,
    member_directory,
    member_configuration,
    member_preview,
    managed_directory,
    company_owners,
    device_board,
    device_detail,
    camera_ai_reads,
    camera_ptz,
    camera_registry,
    camera_section,
    field_profiles,
    overview,
    photo_dates,
    phone_binding,
    planting_records,
    soil_nutrient_entries,
    pond_board,
    production,
    record_lists,
    structure_move,
    task_scopes,
    template_catalog,
    unit_profiles,
    warehouse,
    weather,
    weather_observed,
)
from . import models as m
from . import login_records
from .repository import (
    can_review_records, FarmError, authorize_command_receipt, by_number, day_range, digest, effective_photo, fail,
    items, like, narrow, serializable,
)
from .record_lists import LOCAL_DAY, REVIEW_STATUS
from .service import FarmService

log = logging.getLogger(__name__)

PREFIX = "/api/iot/farm/v1"
ORG_PATH = "/organizations/{organization_id}"


class LocalSession(m.Input):
    profile: str


class WechatLogin(m.Input):
    code: str = Field(min_length=1, max_length=512)


class CompanyContext(m.Input):
    organization_id: UUID


class AccessPurpose(m.Input):
    purpose: str = Field(default="VIEW", max_length=100)


def install_farm_routes(app: FastAPI, *, service: FarmService):
    router = APIRouter(prefix=PREFIX, tags=["farm"])
    signing_key = secrets.token_bytes(32)

    @app.middleware("http")
    async def farm_trace(request, call_next):
        if request.url.path.startswith(PREFIX):
            request.state.trace_id = str(uuid4())
            header = request.headers.get("if-match")
            if header and request.headers.get("content-type", "").split(";")[0] == "application/json":
                try:
                    payload = json.loads(await request.body())
                    expected = (
                        payload.get("expected_version", payload.get("revision"))
                        if isinstance(payload, dict)
                        else None
                    )
                    text = header.strip()
                    if text.startswith('"') and text.endswith('"'):
                        text = text[1:-1]
                    valid = (
                        text.isdigit()
                        and isinstance(expected, int)
                        and not isinstance(expected, bool)
                        and int(text) == expected
                    )
                except (ValueError, TypeError):
                    valid = False
                if not valid:
                    return JSONResponse(
                        status_code=422,
                        content={
                            "error": {
                                "reason_code": "VALIDATION_FAILED",
                                "message": "If-Match与请求版本不一致",
                            },
                            "trace_id": request.state.trace_id,
                        },
                    )
        return await call_next(request)

    @app.exception_handler(FarmError)
    async def farm_error(request, exc):
        return JSONResponse(
            status_code=exc.status,
            content={
                "error": {
                    "reason_code": exc.code, "message": exc.message,
                    # 少数可稍后重试的错误（如 AI 识别未开放）才带 retryable，其余错误体不变
                    **({"retryable": True} if getattr(exc, "retryable", False) is True else {}),
                },
                "trace_id": getattr(request.state, "trace_id", str(uuid4())),
            },
        )

    previous_validation = app.exception_handlers.get(RequestValidationError)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if not request.url.path.startswith(PREFIX) and previous_validation:
            return await previous_validation(request, exc)
        from .quality_report_api import validation_fields

        translated=validation_fields(request.url.path,exc.body,exc.errors())
        if "join-requests" in request.url.path:
            translated = [
                {"loc": list(error["loc"]), "message": "申请字段缺失、类型或格式不正确，请核对后重试"}
                for error in exc.errors()
            ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "reason_code": "VALIDATION_FAILED",
                    "message": m.ACTUAL_TIME_MESSAGE if any(
                        e["type"] == "actual_time_in_future" for e in exc.errors()
                    ) else "请求字段不符合契约",
                    "fields": translated if translated is not None else [
                        {"loc": list(e["loc"]), "message": e["msg"]} for e in exc.errors()
                    ],
                },
                "trace_id": getattr(request.state, "trace_id", str(uuid4())),
            },
        )

    def result(request, data, status=200):
        return JSONResponse(
            status_code=status,
            headers={"Cache-Control": "private, no-store"},
            content={
                "data": serializable(data),
                "trace_id": getattr(request.state, "trace_id", str(uuid4())),
            },
        )

    def run(request, org, callback, write=False, status=200, platform=False, queue=None, actor=None,
            read_only=False, then=None):
        # then：事务结束后再做的慢活（例如读照片文件），拿到事务的返回，给出接口的返回
        # read_only：普通只读事务。默认的可串行化事务读得多、开得久时，会让同时在写的事务冲突重试
        # actor：调用方已认过人时直接给（保险 /insurer/me、/insurer/units 先要分出大屏幕账号），不再认第二次
        if actor is None:
            actor = service.context(request, org, write)
        expected_actor = request.headers.get("x-farm-expected-actor")
        if expected_actor is not None and expected_actor != str(actor["user_id"]):
            fail("SCOPE_FORBIDDEN", "当前登录账号已变化，请切回原账号核对操作", 403)
        if platform and (actor.get("platform_super_admin") is not True or not actor.get("admin_user_id")):
            fail("SCOPE_FORBIDDEN", "仅平台管理员可维护共享模板", 403)

        def operation(tx):
            tx.iam_organizations = actor.get("iam_organizations")
            tx.oa_binding = getattr(service, "oa_binding", None)  # 接收人服务号状态按当前 AppID 判断
            tx.alert_cursor_key = getattr(service, "alert_cursor_key", None)  # 预警列表游标（稳定密钥）
            tx.pagination = (
                signing_key,
                request.query_params.get("cursor"),
                request.query_params.get("limit"),
                {k: v for k, v in request.query_params.items() if k not in {"cursor", "limit"}},
            )
            return formulas.filter_response(tx, callback(tx))

        if read_only:
            data = service.run(actor, org, operation, read_only=True)
        elif queue is None:
            data = service.run(actor, org, operation)
        else:
            # 已认证之后、事务开始之前排队（见 alert_cases.case_lock）
            with queue():
                data = service.run(actor, org, operation)
        return result(request, then(data) if then else data, status)

    def alert_queue(organization_id, alert_id=None):
        connect_factory = getattr(service.repository, "connect_factory", None)
        return lambda: alert_cases.case_lock(connect_factory, organization_id, alert_id)

    @router.get("/platform/template-access")
    def platform_template_access(request: Request):
        actor = service.context(request)
        return result(
            request, {"allowed": actor.get("platform_super_admin") is True and bool(actor.get("admin_user_id"))}
        )

    @router.get("/platform/templates")
    def platform_templates(request: Request):
        return run(request, None, template_catalog.catalog, platform=True)

    @router.post("/platform/templates")
    def platform_template_create(request: Request, body: m.TemplateCreate):
        return run(request, None, lambda tx: template_catalog.create(tx, body), True, 201, platform=True)

    @router.get("/platform/templates/{template_id}/versions")
    def platform_template_versions(request: Request, template_id: UUID):
        return run(request, None, lambda tx: template_catalog.versions(tx, template_id), platform=True)

    @router.post("/platform/templates/{template_id}/versions")
    def platform_template_publish(request: Request, template_id: UUID, body: m.TemplateVersion):
        return run(
            request, None, lambda tx: template_catalog.publish(tx, template_id, body), True, 201, platform=True
        )

    @router.get(ORG_PATH + "/weather/stations")
    def weather_stations(request: Request, organization_id: UUID):
        return run(request, organization_id, weather.stations)

    @router.get(ORG_PATH + "/stations/{station_id}/weather")
    def station_weather(request: Request, organization_id: UUID, station_id: UUID):
        actor = service.context(request, organization_id)
        station = service.run(actor, organization_id, lambda tx: weather.target(tx, station_id))
        proof = service.weather_coordinate_proof(station) if service.weather_coordinate_proof else None
        value = weather.current(station, service.weather_provider, proof)
        actor = service.context(request, organization_id)
        current = service.run(actor, organization_id, lambda tx: weather.target(tx, station_id))
        position = ("organization_id", "station_id", "latitude", "longitude", "version")
        if any(current.get(key) != station.get(key) for key in position):
            fail("VERSION_CONFLICT", "基地资料已变化，请重新读取天气", 409)
        return result(request, value)

    @router.get(ORG_PATH + "/stations/{station_id}/weather-observed")
    def station_weather_observed(request: Request, organization_id: UUID, station_id: UUID):
        # 基地气象站实测七项和近 24 小时雨量（二期 Task 4）；气象站带二氧化碳时多一项
        return run(request, organization_id, lambda tx: weather_observed.read(tx, station_id, extras=True))

    @router.get(ORG_PATH + "/overview")
    def overview_get(
        request: Request,
        organization_id: UUID,
        scope: str = "COMPANY",
        unit_id: UUID | None = None,
        station_id: UUID | None = None,
        group_id: UUID | None = None,
        q: str | None = None,
    ):
        if scope not in {"COMPANY", "RESPONSIBLE", "FOLLOWING"}:
            fail("VALIDATION_FAILED", "首页范围无效", 422)
        return run(
            request,
            organization_id,
            lambda tx: overview.read(
                tx,
                scope=scope,
                unit_id=unit_id,
                station_id=station_id,
                group_id=group_id,
                iot_enabled=service.iot_reader is not None,
                q=q,
            ),
        )

    @router.get(ORG_PATH + "/weather-source-options")
    def rule_weather_source_options(request: Request, organization_id: UUID):
        return run(request, organization_id, alert_weather.source_options)

    @router.get(ORG_PATH + "/stations/{station_id}/weather-sources")
    def rule_weather_sources(request: Request, organization_id: UUID, station_id: UUID):
        return run(request, organization_id, lambda tx: alert_rule_center.weather_sources(tx, station_id))

    @router.put(ORG_PATH + "/stations/{station_id}/weather-sources")
    def rule_weather_sources_save(request: Request, organization_id: UUID, station_id: UUID, body: alert_weather.SourceSave):
        actor = service.context(request, organization_id, True)
        station = service.run(actor, organization_id, lambda tx: alert_weather.configuration_target(tx, station_id))
        proof = service.weather_coordinate_proof(station) if service.weather_coordinate_proof else None
        return run(request, organization_id, lambda tx: alert_weather.save(tx, station_id, body, proof), True)

    @router.post(ORG_PATH + "/stations/{station_id}/weather-forecast/refresh")
    def rule_weather_refresh(request: Request, organization_id: UUID, station_id: UUID, body: alert_weather.Refresh):
        from .weather_forecast import for_station
        actor = service.context(request, organization_id, True)
        prepared = service.run(actor, organization_id, lambda tx: alert_weather.prepare_refresh(tx, station_id, body))
        request_id = prepared["request"]["request_id"]
        claim = service.run(actor, organization_id, lambda tx: alert_weather.claim_refresh(tx, request_id))
        if not claim["claimed"]:
            return result(request, {"request_id": request_id, "status": claim["status"], "forecast": claim.get("response"),
                                    "replayed": True})
        try:
            value = for_station(prepared["station"], service.weather_provider, prepared["proof"], horizon_hours=24)
        except Exception:
            value = {"state": "ERROR", "reason_code": "WEATHER_PROVIDER_ERROR", "items": []}
        # 身份、范围、绑定版本及坐标必须在transport之后重验，网络不占数据库事务锁。
        actor = service.context(request, organization_id, True)
        data = service.run(actor, organization_id, lambda tx: alert_weather.finish_refresh(tx, request_id, value))
        return result(request, {**data, "replayed": False})

    @router.get(ORG_PATH + "/stations/{station_id}/weather-forecast")
    def rule_weather_forecast(request: Request, organization_id: UUID, station_id: UUID, horizon_hours: int = 24):
        return run(request, organization_id, lambda tx: alert_rule_center.forecast(tx, station_id, horizon_hours))

    @router.get(ORG_PATH + "/alert-notifications/config")
    def alert_notification_config(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: alert_notifications.read_config(
            tx, service.alert_notification_provider))

    @router.post(ORG_PATH + "/alert-notifications/subscriptions")
    def alert_subscription(request: Request, organization_id: UUID, body: alert_notifications.SubscriptionSave):
        return run(request, organization_id, lambda tx: alert_notifications.save_subscription(
            tx, body, service.alert_notification_provider), True, 201)

    @router.get(ORG_PATH + "/overview-settings")
    def overview_settings_get(request: Request, organization_id: UUID):
        return run(request, organization_id, overview.settings)

    @router.put(ORG_PATH + "/overview-settings")
    def overview_settings_put(request: Request, organization_id: UUID, body: overview.OverviewSettings):
        return run(request, organization_id, lambda tx: overview.save_settings(tx, body), True)

    @router.get(ORG_PATH + "/responsibility-resources")
    def responsibility_resources(request: Request, organization_id: UUID):
        return run(request, organization_id, overview.responsibility_resources)

    @router.get(ORG_PATH + "/members/{membership_id}/responsibilities")
    def responsibilities_get(request: Request, organization_id: UUID, membership_id: UUID):
        return run(
            request, organization_id, lambda tx: overview.unit_list(tx, "responsibilities", membership_id)
        )

    @router.put(ORG_PATH + "/members/{membership_id}/responsibilities")
    def responsibilities_put(
        request: Request, organization_id: UUID, membership_id: UUID, body: overview.UnitList
    ):
        return run(
            request,
            organization_id,
            lambda tx: overview.save_list(tx, "responsibilities", body, membership_id),
            True,
        )

    @router.get(ORG_PATH + "/me/follows")
    def follows_get(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: overview.unit_list(tx, "follows"))

    @router.put(ORG_PATH + "/me/follows")
    def follows_put(request: Request, organization_id: UUID, body: overview.UnitList):
        return run(request, organization_id, lambda tx: overview.save_list(tx, "follows", body), True)

    @router.post("/auth/local-session")
    def local_session(request: Request, body: LocalSession):
        return result(request, service.local_session(request, body.profile))

    @router.post("/auth/wechat")
    def wechat(request: Request, body: WechatLogin):
        if service.wechat_code_exchange is None:
            fail("WECHAT_AUTH_UNAVAILABLE", "真实微信登录尚未配置", 503)
        identity = service.wechat_code_exchange(body.code)
        if not isinstance(identity, dict) or not identity.get("appid") or not identity.get("openid"):
            fail("AUTH_REQUIRED", "微信服务端身份交换失败", 401)
        user_id = service.repository.wechat_user(identity)
        return result(request, service.repository.session(user_id))

    @router.post("/auth/company-context")
    def company_context(request: Request, body: CompanyContext):
        actor = service.context(request, write=True)
        if actor.get("admin_user_id"):
            # 后台仅切换经过原IAM核验的业务上下文，不签发可绕过IAM范围的农户令牌。
            actor = service.context(request, body.organization_id, True)
            user = service.run(
                actor,
                body.organization_id,
                lambda tx: tx.one(
                    "SELECT user_id,display_name,version FROM farm.business_users WHERE user_id=%s",
                    (tx.actor,),
                ),
            )
            return result(
                request,
                {
                    "user": user,
                    "organization_id": body.organization_id,
                    "scope_kind": "COMPANY",
                    "token_type": "IAM_COOKIE",
                },
            )
        return result(request, service.repository.session(actor["user_id"], body.organization_id))

    @router.post("/auth/refresh")
    def refresh(request: Request):
        actor = service.context(request, write=True)
        if not actor.get("session_id"):
            fail("AUTH_REQUIRED", "电脑登录请使用原登录续期", 401)
        service.run(
            actor,
            actor.get("organization_id"),
            lambda tx: (
                tx.execute(
                    "UPDATE farm.app_sessions SET revoked_at=now() WHERE session_id=%s",
                    (actor["session_id"],),
                )
                and {}
            ),
        )
        return result(
            request,
            service.repository.session(actor["user_id"], actor.get("organization_id"), actor["family_id"]),
        )

    @router.post("/auth/logout")
    def logout(request: Request):
        actor = service.context(request, write=True)
        if actor.get("session_id"):
            service.run(
                actor,
                actor.get("organization_id"),
                lambda tx: (
                    tx.execute(
                        "UPDATE farm.app_sessions SET revoked_at=now() WHERE family_id=%s AND user_id=%s",
                        (actor["family_id"], actor["user_id"]),
                    )
                    and {}
                ),
            )
        return result(request, {"logged_out": True})

    @router.get("/me")
    def me(request: Request):
        def get(tx):
            row = tx.one(
                "SELECT user_id,display_name,version,phone FROM farm.business_users WHERE user_id=%s",
                (tx.actor,),
            )
            if row:
                row["phone_masked"] = phone_binding.mask(row.pop("phone"))  # 小程序“我的账号”显示
                row["login_alert_count"] = login_records.alert_count(tx)  # 没看过的新电脑登录（迁移 020）
                # 保险公司的人：小程序据此进保险查看界面。保存点包住：库还没执行 072（没有
                # farm.current_insurer）时按“不是保险人员”处理，/me 不能因此 500
                try:
                    with tx.connection.transaction():
                        insurer = insurer_access.identity(tx)
                except psycopg.errors.UndefinedFunction:
                    insurer = None
                row["insurer"] = (
                    {"insurer_id": insurer["insurer_id"], "name": insurer["name"]} if insurer else None
                )
            return row

        return run(request, None, get)

    @router.get("/me/phone")
    def me_phone(request: Request):
        return run(request, None, phone_binding.status)

    @router.post("/me/phone/codes")
    def me_phone_code(request: Request, body: m.PhoneCodeRequest):
        return run(request, None, lambda tx: phone_binding.request_code(tx, service.phone_binding, body.phone), True)

    @router.post("/me/phone")
    def me_phone_bind(request: Request, body: m.PhoneBind):
        actor = service.context(request, write=True)
        value = service.run(actor, None, lambda tx: phone_binding.bind(tx, service.phone_binding, body))
        if isinstance(value, dict) and value.get("_error"):
            fail(*value["_error"])
        if value.get("claimed_user_id"):
            # 认领 / 换绑：微信已改挂到对方，旧（空白记录的）会话已在同一事务作废；为对方签发新会话，
            # 字段与 POST /auth/wechat 一致。旧版小程序不认 data.session 时：
            # 旧令牌 401 → 重新微信登录即落到对方。
            session = service.repository.session(value["claimed_user_id"])
            value = {**value, "display_name": session["user"]["display_name"], "session": session}
        return result(request, value)

    @router.post("/me/phone/change")
    def me_phone_change(request: Request, body: m.PhoneChange):
        # 本人换手机号（第四期 F14）：验证码用 POST /me/phone/codes 发到新号
        from huahai_iot_admin.phone_auth import PhoneAuthError, hmac_phone_hash

        actor = service.context(request, write=True)
        binding = service.phone_binding
        try:
            phone_hash = hmac_phone_hash(binding.secret, body.phone) if binding is not None else None
        except PhoneAuthError:
            fail("VALIDATION_FAILED", "请填写正确的 11 位手机号", 422)
        value = service.run(actor, None, lambda tx: phone_binding.change(tx, binding, body, phone_hash))
        if isinstance(value, dict) and value.get("_error"):
            fail(*value["_error"])  # 错误次数已随本事务保存
        return result(request, value)

    @router.patch("/me")
    def me_patch(request: Request, body: m.ProfilePatch):
        def apply(tx):
            def update():
                user = tx.one(
                    """UPDATE farm.business_users SET display_name=%s,version=version+1 WHERE user_id=%s AND
version=%s RETURNING user_id,display_name,version""",
                    (body.display_name, tx.actor, body.expected_version),
                )
                if not user:
                    fail("VERSION_CONFLICT", "本人资料已有新版", 409)
                return user

            return tx.command("me", body, update, True)

        return run(request, None, apply, True)

    @router.get("/companies/public-search")
    def companies_search(request: Request, q: str = ""):
        return run(
            request,
            None,
            lambda tx: items(
                tx.page(
                    """SELECT d.organization_id,o.name,d.public_summary FROM farm.company_directory_settings d JOIN
 iot.organizations o USING(organization_id) WHERE d.public_join_enabled AND
o.status='ACTIVE' AND o.name ILIKE %s ORDER BY o.name LIMIT 200""",
                    ("%" + q[:100] + "%",),
                )
            ),
        )

    @router.get("/me/companies")
    def my_companies(request: Request):
        actor = service.context(request)

        def get(tx):
            if actor.get("platform_super_admin"):
                return items(
                    tx.page(
                        """SELECT organization_id,name,'PLATFORM_SUPER_ADMIN'::text AS role_code,'ALL_COMPANY'::text AS
 scope_mode,business_type FROM iot.organizations ORDER BY name"""
                    )
                )
            orgs = actor.get("iam_organizations")
            return items(
                tx.page(
                    """SELECT m.organization_id,o.name,m.role_code,m.scope_mode,o.business_type
FROM farm.company_memberships m JOIN iot.organizations o USING(organization_id) WHERE m.user_id=%s AND m.status='ACTIVE' AND
 (%s::uuid[] IS NULL OR m.organization_id=ANY(%s::uuid[]))
 UNION ALL SELECT o.organization_id,o.name,'PERMISSION_OWNER'::text,'SCOPED'::text,o.business_type
 FROM iot.organizations o
 WHERE o.organization_id=ANY(farm.current_admin_permission_company_ids())
 AND (%s::uuid[] IS NULL OR o.organization_id=ANY(%s::uuid[]))
 AND NOT EXISTS(SELECT 1 FROM farm.company_memberships m WHERE m.user_id=%s AND m.organization_id=o.organization_id AND m.status='ACTIVE')
 ORDER BY name""",
                    (tx.actor, orgs, orgs, orgs, orgs, tx.actor),
                )
            )

        def operation(tx):
            tx.pagination = (
                signing_key,
                request.query_params.get("cursor"),
                request.query_params.get("limit"),
                {},
            )
            return get(tx)

        return result(request, service.run(actor, None, operation))

    # 保险公司查看（第 1 期只证明通道）：保险公司的人只有身份级会话，一律不走 run(request, org, …)
    # 带 as_insurer（第 3 期平台预览）：经 insurer_api.Ctx.who 取预览身份和单元——
    # 平台超管按这家保险公司此刻的授权返回，别人、编号不合法或保险公司不存在一律 404
    insurer_ctx = insurer_api.Ctx(service=service, result=result, signing_key=signing_key)

    def insurer_groups(units):
        # insurer_visible_units 已按公司、基地、塘名排好；valid_until 已是北京时间结束日
        groups, index = [], {}
        for unit in units:
            key = (str(unit["organization_id"]), str(unit["station_id"]))
            if key not in index:
                index[key] = {
                    "organization": {"id": unit["organization_id"], "name": unit["organization_name"]},
                    "station": {"station_id": unit["station_id"], "name": unit["station_name"]},
                    "units": [],
                }
                groups.append(index[key])
            fields = ("unit_id", "name", "code", "unit_type", "categories", "valid_until")
            index[key]["units"].append({name: unit[name] for name in fields})
        return {"groups": groups}

    @router.get("/insurer/me")
    def insurer_me(request: Request):
        if request.query_params.get("as_insurer") is not None:
            _actor, insurer, _units = insurer_ctx.who(request)
            return result(
                request,
                {
                    "insurer": {"insurer_id": insurer["insurer_id"], "name": insurer["name"]},
                    "display_name": None,
                    "alert_push": insurer.get("alert_push"),
                },
            )

        actor = insurer_ctx._actor(request)
        if actor.get("insurer_display") is True:
            # 大屏幕账号：保险身份由库按电脑会话认（farm.insurer_display_view），名字是账号名称，不收提醒
            insurer, _units = insurer_access.resolve(service, actor)
            if not insurer:
                fail()
            return result(
                request,
                {
                    "insurer": {"insurer_id": insurer["insurer_id"], "name": insurer["name"]},
                    "display_name": actor.get("insurer_display_name"),
                    "alert_push": False,
                },
            )

        def get(tx):
            insurer = insurer_access.identity(tx)
            if not insurer:
                fail()
            user = tx.one("SELECT display_name FROM farm.business_users WHERE user_id=%s", (tx.actor,))
            return {
                "insurer": {"insurer_id": insurer["insurer_id"], "name": insurer["name"]},
                "display_name": user["display_name"] if user else None,
                "alert_push": insurer.get("alert_push"),
            }

        return run(request, None, get, actor=actor)

    @router.get("/insurer/units")
    def insurer_units(request: Request):
        if request.query_params.get("as_insurer") is not None:
            _actor, _insurer, units = insurer_ctx.who(request)
            return result(request, insurer_groups(units))
        actor = insurer_ctx._actor(request)
        if actor.get("insurer_display") is True:
            _insurer, units = insurer_access.resolve(service, actor)
            return result(request, insurer_groups(units))
        return run(request, None, lambda tx: insurer_groups(insurer_access.visible_units(tx)), actor=actor)

    # 第 2 期起各类数据的保险查看接口（见 insurer_api；GET /insurer/units/{unit_id} 在 insurer_monitor）
    insurer_api.install(router, service=service, result=result, signing_key=signing_key)

    @router.get("/companies/{organization_id}/join-stations")
    def join_stations(request: Request, organization_id: UUID):
        def get(tx):
            # 公司开放申请且在用时才列基地；否则 404（不暴露公司是否存在）
            if not tx.one(
                """SELECT 1 FROM farm.company_directory_settings d
                JOIN iot.organizations o USING(organization_id)
                WHERE d.organization_id=%s AND d.public_join_enabled AND o.status='ACTIVE'""",
                (organization_id,),
            ):
                fail()
            return {"items": tx.all("SELECT * FROM farm.public_join_stations(%s)", (organization_id,))}

        return run(request, None, get)

    @router.post("/companies/{organization_id}/join-requests")
    def join(request: Request, organization_id: UUID, body: m.JoinRequest):
        return run(request, None, lambda tx: join_requests.create(tx, organization_id, body), True, 201)

    @router.get("/me/managed-join-requests")
    def managed_joins(request: Request, status: str = "PENDING", q: str | None = None, organization_id: UUID | None = None, sort: str | None = None):
        return run(request, None, lambda tx: join_requests.managed(tx, status)
            if status == "PENDING" and q is None and organization_id is None and sort is None
            else managed_directory.join_requests(tx, status, q, organization_id, sort or "-created_at"))

    @router.get("/me/managed-members")
    def managed_members(request: Request, q: str | None = None, status: str | None = None, role_code: str | None = None,
                        identity_kind: str | None = None, organization_id: UUID | None = None, sort: str = "name"):
        return run(request, None, lambda tx: managed_directory.members(tx, q, status, role_code, identity_kind, organization_id, sort))

    @router.patch("/me/join-requests/{request_id}")
    def join_profile_patch(request: Request, request_id: UUID, body: m.JoinRequestPatch):
        return run(request, None, lambda tx: join_requests.patch(tx, request_id, body), True)

    @router.get("/me/join-requests")
    def joins(request: Request):
        return run(
            request,
            None,
            lambda tx: items(
                tx.page(
                    """SELECT q.*,o.name AS organization_name,
                    farm.join_request_station_name(q.request_id) AS station_name
                    FROM farm.company_join_requests q
                    LEFT JOIN iot.organizations o USING(organization_id)
                    WHERE q.user_id=%s ORDER BY q.created_at DESC,q.request_id DESC""",
                    (tx.actor,),
                )
            ),
        )

    @router.post("/me/join-requests/{request_id}/withdraw")
    def withdraw(request: Request, request_id: UUID, body: m.Void):
        def apply(tx):
            def update():
                row = tx.one(
                    """UPDATE farm.company_join_requests SET status='WITHDRAWN',version=version+1 WHERE
request_id=%s AND user_id=%s AND status='PENDING' AND version=%s RETURNING *""",
                    (request_id, tx.actor, body.expected_version),
                )
                if not row:
                    fail("VERSION_CONFLICT", "申请已处理或版本变化", 409)
                return row

            return tx.command(f"withdraw:{request_id}", body, update, True)

        return run(request, None, apply, True)

    @router.get(ORG_PATH + "/bootstrap")
    def bootstrap(request: Request, organization_id: UUID):
        return run(request, organization_id, service.bootstrap)

    def catalog_get(kind):
        def endpoint(request: Request, organization_id: UUID):
            return run(request, organization_id, lambda tx: items(service.catalog(tx, kind, paginated=True)))

        return endpoint

    def catalog_post(kind, model):
        def endpoint(request: Request, organization_id: UUID, body):
            return run(request, organization_id, lambda tx: service.create_catalog(tx, kind, body), True, 201)

        endpoint.__annotations__["body"] = model
        return endpoint

    for kind, model in [
        ("groups", m.GroupCreate),
        ("units", m.UnitCreate),
        ("warehouses", m.WarehouseCreate),
        ("species", m.SpeciesCreate),
        ("feed-products", m.FeedProductCreate),
        ("feed-lots", m.FeedLotCreate),
        ("templates", m.TemplateCreate),
    ]:
        internal = kind.replace("-", "_")
        router.add_api_route(
            ORG_PATH + "/" + kind, catalog_get(internal), methods=["GET"], name=f"farm_{internal}_get"
        )
        router.add_api_route(
            ORG_PATH + "/" + kind,
            catalog_post(internal, model),
            methods=["POST"],
            name=f"farm_{internal}_create",
        )
    router.add_api_route(ORG_PATH + "/stations", catalog_get("stations"), methods=["GET"])

    @router.get(ORG_PATH + "/units/{unit_id}")
    def unit_profile(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: unit_profiles.detail(tx, unit_id))

    @router.get(ORG_PATH + "/units/{unit_id}/soil-nutrients")
    def unit_soil_nutrients(request: Request, organization_id: UUID, unit_id: UUID):
        from . import soil_nutrient_reads

        return run(request, organization_id, lambda tx: soil_nutrient_reads.read(tx, unit_id))

    # 直接填写的土壤化验值：看（检测资料共享阅读）、填、改 / 停用 / 恢复（lab.edit）
    @router.get(ORG_PATH + "/units/{unit_id}/soil-nutrient-entries")
    def unit_soil_entries(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: soil_nutrient_entries.listing(tx, unit_id))

    @router.post(ORG_PATH + "/units/{unit_id}/soil-nutrient-entries")
    def unit_soil_entry_create(
        request: Request, organization_id: UUID, unit_id: UUID, body: soil_nutrient_entries.EntryCreate
    ):
        return run(request, organization_id, lambda tx: soil_nutrient_entries.create(tx, unit_id, body), True)

    @router.patch(ORG_PATH + "/units/{unit_id}/soil-nutrient-entries/{entry_id}")
    def unit_soil_entry_update(
        request: Request, organization_id: UUID, unit_id: UUID, entry_id: UUID,
        body: soil_nutrient_entries.EntryUpdate,
    ):
        return run(
            request, organization_id,
            lambda tx: soil_nutrient_entries.update(tx, unit_id, entry_id, body), True,
        )

    @router.get(ORG_PATH + "/crops")
    def field_crop_options(request: Request, organization_id: UUID):
        return run(request, organization_id, field_profiles.crops)

    @router.get(ORG_PATH + "/units/{unit_id}/field-profile")
    def unit_field_profile(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: field_profiles.read(tx, unit_id))

    @router.put(ORG_PATH + "/units/{unit_id}/field-profile")
    def unit_field_profile_save(
        request: Request, organization_id: UUID, unit_id: UUID, body: field_profiles.FieldProfileSave
    ):
        return run(request, organization_id, lambda tx: field_profiles.save(tx, unit_id, body), True)

    @router.get(ORG_PATH + "/units/{unit_id}/cameras")
    def unit_camera_section(request: Request, organization_id: UUID, unit_id: UUID):
        now = camera_section.current_time()
        return run(request, organization_id, lambda tx: camera_section.section(tx, unit_id, now=now))

    @router.get(ORG_PATH + "/units/{unit_id}/camera-photos")
    def unit_camera_photos(
        request: Request, organization_id: UUID, unit_id: UUID, camera_id: UUID,
        preset_no: int | None = Query(default=None, ge=1, le=300),
        before: str | None = Query(default=None, max_length=100),
        limit: int = Query(default=30, ge=1, le=60),
    ):
        return run(request, organization_id, lambda tx: camera_section.photos(
            tx, unit_id, camera_id, preset_no, before=before, limit=limit), read_only=True)

    @router.get(ORG_PATH + "/units/{unit_id}/camera-season")
    def unit_camera_season(
        request: Request, organization_id: UUID, unit_id: UUID, days: int = Query(default=365, ge=30, le=400)
    ):
        now = camera_section.current_time()
        return run(request, organization_id, lambda tx: camera_ai_reads.season(
            tx, unit_id, days=days, now=now), read_only=True)

    @router.get(ORG_PATH + "/camera-evidence")
    def camera_evidence_days(
        request: Request, organization_id: UUID, before: date | None = None,
        limit: int = Query(default=30, ge=1, le=60),
    ):
        return run(request, organization_id, lambda tx: camera_ai_reads.evidence_days(
            tx, before=before, limit=limit), read_only=True)

    @router.get(ORG_PATH + "/camera-evidence/{day}")
    def camera_evidence_check(request: Request, organization_id: UUID, day: date):
        return run(request, organization_id, lambda tx: camera_ai_reads.evidence_check(tx, day), read_only=True,
                   then=lambda checked: camera_ai_reads.evidence_files(
                       checked, organization_id=organization_id, day=day, root=service.camera_storage_root))

    @router.post(ORG_PATH + "/units/{unit_id}/camera-ptz")
    def unit_camera_ptz_create(
        request: Request, organization_id: UUID, unit_id: UUID, body: camera_ptz.PtzCreate
    ):
        return run(request, organization_id, lambda tx: camera_ptz.create(tx, unit_id, body), True)

    @router.get(ORG_PATH + "/units/{unit_id}/camera-ptz/{request_id}")
    def unit_camera_ptz_read(request: Request, organization_id: UUID, unit_id: UUID, request_id: UUID):
        return run(request, organization_id, lambda tx: camera_ptz.get(tx, unit_id, request_id))

    @router.post(ORG_PATH + "/units/{unit_id}/cameras")
    def unit_camera_create(
        request: Request, organization_id: UUID, unit_id: UUID, body: camera_registry.CameraCreate
    ):
        return run(request, organization_id, lambda tx: camera_registry.create_camera(tx, unit_id, body), True)

    @router.put(ORG_PATH + "/units/{unit_id}/cameras/{camera_id}")
    def unit_camera_update(
        request: Request, organization_id: UUID, unit_id: UUID, camera_id: UUID,
        body: camera_registry.CameraUpdate,
    ):
        return run(
            request, organization_id, lambda tx: camera_registry.update_camera(tx, unit_id, camera_id, body), True
        )

    @router.post(ORG_PATH + "/units/{unit_id}/camera-views")
    def unit_camera_view_add(
        request: Request, organization_id: UUID, unit_id: UUID, body: camera_registry.ViewCreate
    ):
        return run(request, organization_id, lambda tx: camera_registry.add_view(tx, unit_id, body), True)

    @router.post(ORG_PATH + "/units/{unit_id}/sample-trees")
    def unit_sample_tree_create(
        request: Request, organization_id: UUID, unit_id: UUID, body: camera_registry.TreeCreate
    ):
        return run(request, organization_id, lambda tx: camera_registry.create_tree(tx, unit_id, body), True)

    @router.put(ORG_PATH + "/units/{unit_id}/sample-trees/{tree_id}")
    def unit_sample_tree_update(
        request: Request, organization_id: UUID, unit_id: UUID, tree_id: UUID, body: camera_registry.TreeUpdate
    ):
        return run(
            request, organization_id, lambda tx: camera_registry.update_tree(tx, unit_id, tree_id, body), True
        )

    @router.put(ORG_PATH + "/units/{unit_id}/camera-boxes/{gateway_id}/schedule")
    def unit_camera_schedule_save(
        request: Request, organization_id: UUID, unit_id: UUID, gateway_id: UUID,
        body: camera_registry.ScheduleSave | camera_registry.CaptureNow,
    ):
        # “马上拍一次”也走这个地址：入口服务器按地址放行，另开一个要改两层入口配置
        action = (camera_registry.capture_now if isinstance(body, camera_registry.CaptureNow)
                  else camera_registry.save_schedule)
        return run(request, organization_id, lambda tx: action(tx, unit_id, gateway_id, body), True)

    @router.get(ORG_PATH + "/units/{unit_id}/profile-history")
    def unit_profile_history(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: unit_profiles.history(tx, unit_id))

    @router.patch(ORG_PATH + "/units/{unit_id}")
    def unit_profile_patch(
        request: Request, organization_id: UUID, unit_id: UUID, body: unit_profiles.UnitPatch
    ):
        return run(request, organization_id, lambda tx: unit_profiles.patch(tx, unit_id, body), True)

    def metadata_patch(kind, table, id_column):
        def endpoint(request: Request, organization_id: UUID, resource_id: UUID, body: m.MetadataPatch):
            def apply(tx):
                tx.require(
                    {
                        "management_groups": "structure.group.update",
                        "production_units": "structure.unit.update",
                        "warehouses": "inventory.purchase",
                        "species": "species.update",
                        "feed_products": "inventory.purchase",
                    }[table]
                )
                if kind:
                    resource = tx.resource(kind, resource_id)
                    if table == "warehouses" and resource["station_id"] is None:
                        from .effective_permissions import require_company_wide

                        require_company_wide(tx)  # 公司级仓库只能由全公司范围的人改

                def update():
                    row = tx.one(
                        f"UPDATE farm.{table} SET name=coalesce(%s,name),status=coalesce(%s,status),version=version+1 WHERE organization_id=%s AND {id_column}=%s AND version=%s RETURNING *",
                        (body.name, body.status, tx.org, resource_id, body.expected_version),
                    )
                    if not row:
                        fail("VERSION_CONFLICT", "档案已有新版或不存在", 409)
                    return row

                return tx.command(f"patch:{table}:{resource_id}", body, update)

            return run(request, organization_id, apply, True)

        return endpoint

    for path, kind, table, col in [
        ("groups", "group", "management_groups", "group_id"),
        ("warehouses", "warehouse", "warehouses", "warehouse_id"),
        ("species", None, "species", "species_id"),
        ("feed-products", None, "feed_products", "product_id"),
    ]:
        router.add_api_route(
            ORG_PATH + "/" + path + "/{resource_id}", metadata_patch(kind, table, col), methods=["PATCH"]
        )

    @router.get(ORG_PATH + "/join-requests")
    def admin_joins(request: Request, organization_id: UUID, status: str | None = None):
        def get(tx):
            tx.require("members.join_review")
            tx.admin()
            auth = member_authority.require_manager(tx)
            if status is not None and status not in {"PENDING", "APPROVED", "REJECTED", "WITHDRAWN"}:
                fail("VALIDATION_FAILED", "申请筛选值无效", 422)
            params = [tx.org]
            where = ""
            if status:
                where += " AND q.status=%s"
                params.append(status)
            if not auth.is_super:
                # 场长只看到申请本基地的；不带基地的旧版申请只到公司超级管理员
                where += " AND q.station_id=ANY(%s::uuid[])"
                params.append(sorted(auth.station_ids))
            result = items(
                tx.page(
                    """SELECT q.*,s.name AS station_name,coalesce(q.applicant_name,
                    nullif(farm.current_company_join_request_display_name(q.request_id),'新用户'))
                    AS display_name
                    FROM farm.company_join_requests q
                    LEFT JOIN iot.stations s
                    ON s.organization_id=q.organization_id AND s.station_id=q.station_id
                    WHERE q.organization_id=%s"""
                    + where
                    + " ORDER BY q.created_at DESC,q.request_id DESC LIMIT 200",
                    params,
                )
            )
            for row in result["items"]:
                phone = row.get("contact_phone") or ""
                row["phone_masked"] = phone_binding.mask(phone) if phone.startswith("+861") else None
                if not auth.is_super:
                    row.pop("contact_phone", None)  # 场长只看遮掩后的手机号
            return result

        return run(request, organization_id, get)

    @router.post(ORG_PATH + "/join-requests/{request_id}/decision")
    def decide(request: Request, organization_id: UUID, request_id: UUID, body: m.JoinDecision):
        def apply(tx):
            tx.require("members.join_review")
            tx.admin()
            auth = member_authority.require_manager(tx)

            def update():
                member_lifecycle.lock_company(tx)
                pending = tx.one(
                    "SELECT station_id FROM farm.company_join_requests "
                    "WHERE organization_id=%s AND request_id=%s",
                    (tx.org, request_id),
                )
                if not pending or (not auth.is_super and (
                        pending["station_id"] is None or str(pending["station_id"]) not in auth.station_ids)):
                    fail()  # 场长处理不是本基地的申请（含不带基地的旧版申请）：当作不存在
                resolved = None
                legacy_scope = bool({"scope_mode", "scopes"} & body.model_fields_set)
                if body.decision == "APPROVED" and body.scope is not None:
                    resolved = member_authority.check_assignment(tx, body.role_code, body.scope)
                elif body.decision == "APPROVED" and not auth.is_super:
                    # 场长通过申请必须用新的 scope（整体替换范围行）；
                    # 旧字段 scope_mode / scopes 会留下原有范围，不接受
                    fail("SCOPE_REQUIRED" if not legacy_scope else "SCOPE_FIELD_NOT_ALLOWED",
                         "请选择范围（整个基地或指定的塘和地块）后再通过", 422)
                row = tx.one(
                    """UPDATE farm.company_join_requests SET
status=%s,decided_by=%s,decided_at=now(),decision_note=%s,version=version+1 WHERE
organization_id=%s AND request_id=%s AND version=%s AND status='PENDING' RETURNING *""",
                    (body.decision, tx.actor, body.reason or "通过加入申请", tx.org, request_id, body.expected_version),
                )
                if not row:
                    fail("VERSION_CONFLICT", "申请已有新状态", 409)
                if not auth.is_super:
                    # 场长只看遮掩后的手机号（与申请列表一致）
                    phone = row.pop("contact_phone", None) or ""
                    row["phone_masked"] = phone_binding.mask(phone) if phone.startswith("+861") else None
                if body.decision == "APPROVED":
                    # 申请人在本公司已有（停用的）成员关系：恢复前同样过闸门——场长只能恢复本基地的人
                    # （对方不是场长 / 超管、没有旧后台账号、原范围全在本基地）；通过后范围行由 scope 整体替换
                    # 加锁顺序：公司 → 人 → 成员关系（申请人还不是本公司成员时看不到他，approve 写入后再锁）
                    member_lifecycle.lock_person(tx, row["user_id"])
                    existing = tx.one(
                        "SELECT * FROM farm.company_memberships "
                        "WHERE organization_id=%s AND user_id=%s FOR UPDATE",
                        (tx.org, row["user_id"]),
                    )
                    if existing:
                        member_authority.check_target(tx, existing)
                    approved_member = member_lifecycle.approve(tx, row["user_id"], body)
                    if not existing:
                        # 刚新建的成员关系：没有原范围可查，申请的基地与新范围已在上面核验
                        member_authority.clear(tx, approved_member["membership_id"])
                    if resolved is not None:
                        member_people.apply_scope(
                            tx, approved_member["membership_id"], resolved, body.client_command_id
                        )
                    onboarding = join_requests.configure_approved(tx, approved_member["membership_id"], body)
                    if not body.reason:
                        row["decision_note"] = f"通过加入申请，实际职责：{onboarding['role_code']}，范围模式：{onboarding['scope_mode']}"
                        tx.execute("UPDATE farm.company_join_requests SET decision_note=%s WHERE organization_id=%s AND request_id=%s", (row["decision_note"], tx.org, request_id))
                    return {
                        **row,
                        "membership_id": approved_member["membership_id"],
                        "onboarding_result": onboarding,
                        "member": member_people.item(tx, approved_member["membership_id"]),
                    }
                return row

            return tx.command(f"decide:{request_id}", body, update)

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/me/member-authority")
    def member_authority_get(request: Request, organization_id: UUID):
        return run(request, organization_id, member_people.my_authority)

    @router.post(ORG_PATH + "/members/phone-check")
    def member_phone_check(request: Request, organization_id: UUID, body: m.PhoneCheck):
        return run(request, organization_id, lambda tx: member_people.phone_check(tx, body))

    @router.post(ORG_PATH + "/members")
    def member_add(request: Request, organization_id: UUID, body: m.MemberAdd):
        return run(request, organization_id, lambda tx: member_people.add(tx, body), True, 201)

    @router.put(ORG_PATH + "/members/{membership_id}/assignment")
    def member_assignment(request: Request, organization_id: UUID, membership_id: UUID, body: m.Assignment):
        return run(request, organization_id, lambda tx: member_people.assign(tx, membership_id, body), True)

    @router.post(ORG_PATH + "/members/{membership_id}/wechat-unbind")
    def member_wechat_unbind(
        request: Request, organization_id: UUID, membership_id: UUID, body: m.WechatUnbind
    ):
        return run(request, organization_id, lambda tx: member_people.unbind(tx, membership_id, body), True)

    @router.patch(ORG_PATH + "/members/{membership_id}/name-phone")
    def member_profile(request: Request, organization_id: UUID, membership_id: UUID, body: m.MemberProfile):
        return run(
            request, organization_id, lambda tx: member_people.edit_profile(tx, membership_id, body), True
        )

    @router.get(ORG_PATH + "/members")
    def members(request: Request, organization_id: UUID, q: str | None = None, status: str | None = None,
                role_code: str | None = None, identity_kind: str | None = None,
                station_id: UUID | None = None, unit_id: UUID | None = None, sort: str = "joined_at"):
        return run(request, organization_id, lambda tx: member_directory.list_members(
            tx, q=q, status=status, role_code=role_code, identity_kind=identity_kind,
            station_id=station_id, unit_id=unit_id, sort=sort,
        ))

    @router.post(ORG_PATH + "/members/configuration-preview")
    def member_configuration_preview(request: Request, organization_id: UUID, body: member_preview.Preview):
        return run(request, organization_id, lambda tx: member_preview.read(tx, body))

    @router.get(ORG_PATH + "/members/{membership_id}")
    def member_get(request: Request, organization_id: UUID, membership_id: UUID):
        return run(request, organization_id, lambda tx: member_directory.get(tx, membership_id))

    @router.patch(ORG_PATH + "/members/{membership_id}/profile")
    def admin_member_profile_patch(request: Request, organization_id: UUID, membership_id: UUID, body: company_owners.AdminProfilePatch):
        return run(request, organization_id, lambda tx: company_owners.replace_profile(tx, membership_id, body), True)

    @router.post(ORG_PATH + "/members/{membership_id}/configuration")
    def member_configuration_post(request: Request, organization_id: UUID, membership_id: UUID, body: member_configuration.Configuration):
        return run(request, organization_id, lambda tx: member_configuration.replace(tx, membership_id, body), True)

    @router.patch(ORG_PATH + "/members/{membership_id}")
    def member_patch(request: Request, organization_id: UUID, membership_id: UUID, body: m.MemberPatch):
        def apply(tx):
            tx.require("members.update")
            tx.admin()

            return tx.command(
                f"member:{membership_id}", body, lambda: member_lifecycle.patch(tx, membership_id, body)
            )

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/members/{membership_id}/scopes")
    def member_scopes(request: Request, organization_id: UUID, membership_id: UUID):
        def get(tx):
            tx.admin()
            if not member_people.visible_to(tx, membership_id):
                fail()  # 场长看不到不在本基地的人
            return items(
                tx.all(
                    """SELECT * FROM farm.member_scopes WHERE organization_id=%s AND membership_id=%s AND
(valid_until IS NULL OR valid_until>now()) AND (valid_until IS NULL OR valid_until>valid_from)""",
                    (tx.org, membership_id),
                )
            )

        return run(request, organization_id, get)

    @router.put(ORG_PATH + "/members/{membership_id}/scopes")
    def set_scopes(request: Request, organization_id: UUID, membership_id: UUID, body: m.ScopesSet):
        def apply(tx):
            tx.require("members.scope_manage")
            tx.admin()

            def update():
                return member_access.replace_scopes(tx, membership_id, body)

            return tx.command(f"scopes:{membership_id}", body, update)

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/permission-resources")
    def permission_resources(request: Request, organization_id: UUID):
        def get(tx):
            tx.require("members.scope_manage")
            result = {}
            for key, query in {
                "stations": "SELECT station_id,name,status FROM iot.stations WHERE organization_id=%s ORDER BY name,station_id LIMIT 10001",
                "groups": "SELECT group_id,station_id,name,status FROM farm.management_groups WHERE organization_id=%s ORDER BY name,group_id LIMIT 10001",
                "units": "SELECT unit_id,group_id,station_id,unit_type,name,status FROM farm.production_units WHERE organization_id=%s ORDER BY name,unit_id LIMIT 10001",
                "warehouses": "SELECT warehouse_id,station_id,warehouse_type,name,status FROM farm.warehouses WHERE organization_id=%s ORDER BY name,warehouse_id LIMIT 10001",
            }.items():
                values = tx.all(query, (tx.org,))
                if len(values) > 10000:
                    fail("DIRECTORY_TOO_LARGE", "公司授权目录超过一次操作上限", 422)
                auth = member_authority.authority(tx)
                if not auth.is_super:
                    # 场长只看到本基地的基地 / 组 / 塘 / 仓库（公司级仓库不算）
                    values = [
                        v for v in values if v.get("station_id") and str(v["station_id"]) in auth.station_ids
                    ]
                result[key] = values
            return result

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/permissions")
    def permission_catalog(request: Request, organization_id: UUID):
        # 非锦鲤公司不显示锦鲤专用码（目录与改动前一致）
        return run(request, organization_id, lambda tx: items(koi_manual.visible_catalog(tx)))


    @router.get(ORG_PATH + "/members/{membership_id}/permissions")
    def member_permission_get(request: Request, organization_id: UUID, membership_id: UUID):
        return run(request, organization_id, lambda tx: member_access.permissions(tx, membership_id))

    @router.put(ORG_PATH + "/members/{membership_id}/permissions")
    def member_permission_set(
        request: Request, organization_id: UUID, membership_id: UUID, body: m.PermissionsSet
    ):
        def apply(tx):
            tx.require("members.permission_manage")
            if not tx.is_company_permission_owner():
                fail("SCOPE_FORBIDDEN", "仅本公司超级管理员可管理成员功能权限", 403)

            def update():
                return member_access.replace_permissions(tx, membership_id, body)

            return tx.command(f"permissions:{membership_id}", body, update)

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/members/{membership_id}/adjustments")
    def member_adjustments_get(request: Request, organization_id: UUID, membership_id: UUID):
        return run(request, organization_id, lambda tx: member_adjustments.read(tx, membership_id))

    @router.put(ORG_PATH + "/members/{membership_id}/adjustments")
    def member_adjustments_put(
        request: Request,
        organization_id: UUID,
        membership_id: UUID,
        body: member_adjustments.AdjustmentsSet,
    ):
        def apply(tx):
            # 只公司超级管理员 / 进入公司的平台超级管理员；带 client_command_id 时同一命令重放第一次结果
            member_adjustments.require_manager(tx)
            if body.client_command_id is None:
                return member_adjustments.replace(tx, membership_id, body)
            def update():
                return member_adjustments.replace(tx, membership_id, body)

            return tx.command(f"adjustments:{membership_id}", body, update)

        return run(request, organization_id, apply, True)

    @router.get("/role-definitions")
    def role_definitions(request: Request):
        # 7 个职责与默认项（只读）：任何已登录的小程序 / 电脑后台成员会话
        return run(request, None, member_adjustments.role_definitions)

    @router.get(ORG_PATH + "/reviewers")
    def reviewers(request: Request, organization_id: UUID):
        def get(tx):
            tx.admin()
            return items(
                tx.all(
                    """SELECT * FROM farm.company_reviewers WHERE organization_id=%s AND (valid_until IS NULL OR
valid_until>now()) AND (valid_until IS NULL OR valid_until>valid_from)""",
                    (tx.org,),
                )
            )

        return run(request, organization_id, get)

    @router.put(ORG_PATH + "/reviewers")
    def set_reviewers(request: Request, organization_id: UUID, body: m.ReviewersSet):
        def apply(tx):
            tx.require("members.reviewer_manage")
            tx.admin()

            def update():
                member_lifecycle.lock_company(tx)
                for user in body.user_ids:
                    if not tx.one(
                        """SELECT 1 FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s AND
status='ACTIVE'""",
                        (tx.org, user),
                    ):
                        fail()
                tx.execute(
                    """UPDATE farm.company_reviewers SET valid_until=greatest(now(),valid_from)
                    WHERE organization_id=%s AND (valid_until IS NULL OR valid_until>now())
                    AND (valid_until IS NULL OR valid_until>valid_from)""",
                    (tx.org,),
                )
                for user in body.user_ids:
                    tx.insert(
                        "company_reviewers",
                        {"organization_id": tx.org, "user_id": user, "assigned_by": tx.actor},
                    )
                return {"user_ids": body.user_ids}

            return tx.command("reviewers", body, update)

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/directory-settings")
    def directory(request: Request, organization_id: UUID):
        def get(tx):
            tx.admin()
            # updated_by_name：公司设置页“这个设置刚被 xx 改过”（读不到改动人时为 null，页面显示“别人”）
            return tx.one(
                """SELECT d.*,nullif(nullif(btrim(u.display_name),''),'新用户') AS updated_by_name
                FROM farm.company_directory_settings d
                LEFT JOIN farm.business_users u ON u.user_id=d.updated_by
                WHERE d.organization_id=%s""",
                (tx.org,),
            ) or {
                "organization_id": tx.org,
                "public_join_enabled": False,
                "public_summary": None,
                "version": 1,
            }

        return run(request, organization_id, get)

    @router.patch(ORG_PATH + "/directory-settings")
    def set_directory(request: Request, organization_id: UUID, body: m.DirectoryPatch):
        def apply(tx):
            tx.require("company.directory.update")
            tx.admin()

            def update():
                tx.execute(
                    """INSERT INTO farm.company_directory_settings(organization_id,public_join_enabled)
VALUES(%s,false) ON CONFLICT(organization_id) DO NOTHING""",
                    (tx.org,),
                )
                row = tx.one(
                    """UPDATE farm.company_directory_settings SET
public_join_enabled=%s,public_summary=%s,updated_by=%s,version=version+1 WHERE
organization_id=%s AND version=%s RETURNING *""",
                    (body.public_join_enabled, body.public_summary, tx.actor, tx.org, body.expected_version),
                )
                if not row:
                    fail("VERSION_CONFLICT", "公开申请设置已有新版", 409)
                return row

            return tx.command("directory", body, update)

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/stations/{station_id}/settings")
    def site_settings(request: Request, organization_id: UUID, station_id: UUID):
        def get(tx):
            tx.resource("station", station_id)
            return tx.one(
                "SELECT * FROM farm.site_settings WHERE organization_id=%s AND station_id=%s",
                (tx.org, station_id),
            ) or {
                "station_id": station_id,
                "organization_id": tx.org,
                "version": 0,
                "business_timezone": None,
            }

        return run(request, organization_id, get)

    @router.put(ORG_PATH + "/stations/{station_id}/settings")
    def site_settings_put(request: Request, organization_id: UUID, station_id: UUID, body: m.SiteSettingsSet):
        def operation(tx):
            tx.require("structure.station.configure")
            tx.resource("station", station_id)

            def update():
                old = tx.one(
                    "SELECT * FROM farm.site_settings WHERE organization_id=%s AND station_id=%s FOR UPDATE",
                    (tx.org, station_id),
                )
                if (old["version"] if old else 0) != body.expected_version:
                    fail("VERSION_CONFLICT", "基地业务时区已有新版本", 409)
                if old:
                    row = tx.one(
                        """UPDATE farm.site_settings SET business_timezone=%s,version=version+1 WHERE station_id=%s
RETURNING *""",
                        (body.business_timezone, station_id),
                    )
                else:
                    row = tx.insert(
                        "site_settings",
                        {
                            "organization_id": tx.org,
                            "station_id": station_id,
                            "business_timezone": body.business_timezone,
                            "farm_enabled_at": datetime.now(UTC),
                        },
                    )
                return {**row, "historical_business_dates_recomputed": False}

            return tx.command(f"site-settings:{station_id}", body, update)

        return run(request, organization_id, operation, True)

    @router.post(ORG_PATH + "/structure/preview")
    def structure_preview(request: Request, organization_id: UUID, body: m.StructurePreview):
        from .structure import preview

        return run(request, organization_id, lambda tx: preview(tx, body), True)

    @router.post(ORG_PATH + "/structure/apply")
    def structure_apply(request: Request, organization_id: UUID, body: m.StructureApply):
        from .structure import apply

        return run(request, organization_id, lambda tx: apply(tx, body), True)

    @router.get(ORG_PATH + "/units/{unit_id}/source-intakes")
    def source_intakes(
        request: Request,
        organization_id: UUID,
        unit_id: UUID,
        occurred_at: datetime,
        cycle_id: UUID | None = None,
    ):
        return run(
            request, organization_id, lambda tx: formulas.source_preview(tx, unit_id, occurred_at, cycle_id)
        )

    @router.post(ORG_PATH + "/units/{unit_id}/group-moves")
    def move_unit_group(
        request: Request, organization_id: UUID, unit_id: UUID, body: structure_move.UnitGroupMove
    ):
        return run(request, organization_id, lambda tx: structure_move.move(tx, unit_id, body), True, 201)

    @router.get(ORG_PATH + "/units/{unit_id}/group-moves")
    def unit_group_history(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: items(structure_move.history(tx, unit_id)))

    # ---- 塘口 AI 分析（只读；由水温、pH、溶氧推算，不触发预警）
    @router.get(ORG_PATH + "/units/{unit_id}/water-analysis")
    def unit_water_analysis(request: Request, organization_id: UUID, unit_id: UUID):
        # 延迟导入：本包 __init__ 会导入 api，顶层导入 water_analysis（→ market_export）会让
        # `python -m huahai_iot_farm.market_export / water_analysis` 启动时报 RuntimeWarning
        from . import water_analysis

        return run(request, organization_id, lambda tx: water_analysis.read_unit(tx, unit_id))

    @router.get(ORG_PATH + "/units/{unit_id}/workspace")
    def workspace(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: service.workspace(tx, unit_id))

    @router.get(ORG_PATH + "/units/{unit_id}/cycles")
    def cycles(request: Request, organization_id: UUID, unit_id: UUID):
        def get(tx):
            tx.resource("unit", unit_id)
            rows = tx.page(
                "SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s "
                "ORDER BY opened_at DESC",
                (tx.org, unit_id), id_key="cycle_id", time_key="opened_at",
            )
            from . import cycle_lifecycle

            events = cycle_lifecycle.read_events(tx, cycle_ids=[row["cycle_id"] for row in rows])
            for row in rows:
                row["lifecycle_events"] = [event for event in events if event["cycle_id"] == row["cycle_id"]]
            return items(rows)

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/pond-board")
    def pond_board_cards(request: Request, organization_id: UUID, station_id: UUID | None = None,
                         group_id: UUID | None = None, mine: bool = False, day: date | None = None):
        return run(request, organization_id, lambda tx: pond_board.cards(
            tx, station_id=station_id, group_id=group_id, mine=mine, day=day))

    @router.get(ORG_PATH + "/pond-board/units/{unit_id}")
    def pond_board_detail(request: Request, organization_id: UUID, unit_id: UUID, limit: int = 60,
                          record_kind: str | None = None, date_from: date | None = None,
                          date_to: date | None = None, todo: Literal["reconcile", "review"] | None = None):
        # 带 offset 时只翻这口塘的记录，不再重算整个基地的卡片
        if "offset" in request.query_params:
            return run(request, organization_id, lambda tx: pond_board.timeline(
                tx, unit_id, record_kind=record_kind, date_from=date_from, date_to=date_to, todo=todo))
        return run(request, organization_id, lambda tx: pond_board.detail(tx, unit_id, limit=limit))

    @router.get(ORG_PATH + "/pond-board/unreconciled-feeds")
    def pond_board_unreconciled(request: Request, organization_id: UUID, station_id: UUID | None = None):
        return run(request, organization_id, lambda tx: pond_board.unreconciled_feeds(tx, station_id=station_id))

    @router.get(ORG_PATH + "/pond-board/review-days")
    def pond_board_review_days(request: Request, organization_id: UUID, station_id: UUID | None = None,
                               days: int = 7, until: date | None = None):
        return run(request, organization_id, lambda tx: pond_board.review_days(
            tx, station_id=station_id, days=days, until=until))

    @router.post(ORG_PATH + "/pond-board/units/{unit_id}/days/{day}/confirm")
    def pond_board_confirm_day(request: Request, organization_id: UUID, unit_id: UUID, day: date,
                               body: m.ConfirmDay):
        return run(request, organization_id, lambda tx: pond_board.confirm_day(tx, unit_id, day, body), True)

    @router.get(ORG_PATH + "/alert-defaults")
    def alert_defaults_get(request: Request, organization_id: UUID):
        return run(request, organization_id, alert_settings.defaults)

    @router.put(ORG_PATH + "/alert-defaults")
    def alert_defaults_put(request: Request, organization_id: UUID, body: m.AlertDefaultsSave):
        return run(request, organization_id, lambda tx: alert_settings.save_defaults(tx, body), True)

    @router.get(ORG_PATH + "/alert-settings")
    def alert_settings_overview(request: Request, organization_id: UUID):
        return run(request, organization_id, alert_settings.overview)

    @router.get(ORG_PATH + "/units/{unit_id}/alert-items")
    def alert_items_get(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: alert_settings.unit_settings(tx, unit_id))

    @router.put(ORG_PATH + "/units/{unit_id}/alert-items")
    def alert_items_put(request: Request, organization_id: UUID, unit_id: UUID, body: m.AlertItemsSave):
        return run(request, organization_id, lambda tx: alert_settings.save_unit_items(tx, unit_id, body), True)

    @router.get(ORG_PATH + "/units/{unit_id}/alert-recipients")
    def alert_recipients_get(request: Request, organization_id: UUID, unit_id: UUID):
        def read(tx):
            data = alert_settings.unit_settings(tx, unit_id)
            return {k: data[k] for k in ("unit_id", "recipients", "recipients_fallback", "recipients_version")}

        return run(request, organization_id, read)

    @router.put(ORG_PATH + "/units/{unit_id}/alert-recipients")
    def alert_recipients_put(request: Request, organization_id: UUID, unit_id: UUID, body: m.AlertRecipientsSave):
        return run(
            request, organization_id, lambda tx: alert_settings.save_unit_recipients(tx, unit_id, body), True
        )

    # ---- 锦鲤通道：手工水质（只对锦鲤公司开放，其他公司 409 KOI_ONLY）
    @router.post(ORG_PATH + "/units/{unit_id}/koi/manual-readings")
    def koi_manual_submit(request: Request, organization_id: UUID, unit_id: UUID, body: m.KoiManualReadingIn):
        return run(request, organization_id, lambda tx: koi_manual.submit(tx, unit_id, body), True, 201)

    @router.get(ORG_PATH + "/units/{unit_id}/koi/manual-readings")
    def koi_manual_list(
        request: Request, organization_id: UUID, unit_id: UUID, indicator: str | None = None, limit: int = 50,
        offset: Annotated[int | None, Query(ge=0, le=1_000_000)] = None,
        date_from: date | None = None, date_to: date | None = None,
    ):
        return run(request, organization_id, lambda tx: koi_manual.readings(
            tx, unit_id, indicator=indicator, limit=limit, offset=offset, date_from=date_from, date_to=date_to))

    @router.post(ORG_PATH + "/koi/manual-readings/{reading_id}/voids")
    def koi_manual_void(request: Request, organization_id: UUID, reading_id: UUID, body: m.KoiManualVoid):
        return run(request, organization_id, lambda tx: koi_manual.void(tx, reading_id, body), True)

    # ---- 锦鲤通道：鱼池列表与鱼池看板（只读；非锦鲤公司 409 KOI_ONLY）
    @router.get(ORG_PATH + "/koi/pools")
    def koi_pools(request: Request, organization_id: UUID):
        return run(request, organization_id, koi_board.pools)

    @router.get(ORG_PATH + "/koi/disease-knowledge")
    def koi_disease_knowledge(request: Request, organization_id: UUID):
        # 权限 iot.knowledge.read 由 route_permission 在进业务前核；先判公司类型（非锦鲤 409 KOI_ONLY）
        from huahai_iot_admin import koi_disease_guide

        def load(tx):
            koi_manual.require_koi(tx)
            # 开关读取出错已在 enabled 里按关闭处理；串行化冲突照常抛出，不被下面的兜底吞掉
            detail_enabled = drug_detail_switch.enabled(tx)
            try:
                return koi_disease_guide.build(detail_enabled)
            except Exception:
                # require_koi 在 try 外，KOI_ONLY 等 FarmError 原样抛出；这里只兜资料读取/组装失败
                log.warning("锦鲤病害知识组装失败", exc_info=True)
                fail("KNOWLEDGE_UNAVAILABLE", "锦鲤病害知识暂不可用", 503)

        return run(request, organization_id, load)

    @router.get(ORG_PATH + "/units/{unit_id}/koi/board")
    def koi_unit_board(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: koi_board.board(tx, unit_id))

    # 指标详情：range 在业务里核（先判公司类型再回 422），所以直接从查询串取，不交给 FastAPI 校验
    @router.get(ORG_PATH + "/units/{unit_id}/koi/indicators/{key}")
    def koi_indicator_detail(request: Request, organization_id: UUID, unit_id: UUID, key: str):
        range_key = request.query_params.get("range", "1d")
        return run(request, organization_id, lambda tx: koi_detail.detail(tx, unit_id, key, range_key))

    # ---- 锦鲤通道：鱼档案（我的鱼；非锦鲤公司 409 KOI_ONLY）。筛选参数在业务里核（先判公司类型再回 422）
    @router.get(ORG_PATH + "/koi/fish-options")
    def koi_fish_options(request: Request, organization_id: UUID):
        return run(request, organization_id, koi_fish.options)

    @router.get(ORG_PATH + "/koi/fish")
    def koi_fish_list(request: Request, organization_id: UUID):
        query = request.query_params
        return run(
            request,
            organization_id,
            lambda tx: koi_fish.listing(
                tx,
                status=query.get("status", "KEEPING"),
                unit_id=query.get("unit_id"),
                variety=query.get("variety"),
                q=query.get("q"),
                offset=query.get("offset"),
                limit=query.get("limit"),
                sort=query.get("sort"),
            ),
        )

    @router.post(ORG_PATH + "/koi/fish")
    def koi_fish_create(request: Request, organization_id: UUID, body: m.KoiFishCreate):
        return run(request, organization_id, lambda tx: koi_fish.create(tx, body), True, 201)

    @router.get(ORG_PATH + "/koi/fish/{fish_id}")
    def koi_fish_detail(request: Request, organization_id: UUID, fish_id: UUID):
        return run(request, organization_id, lambda tx: koi_fish.detail(tx, fish_id))

    @router.post(ORG_PATH + "/koi/fish/{fish_id}/profile")
    def koi_fish_profile(request: Request, organization_id: UUID, fish_id: UUID, body: m.KoiFishProfile):
        return run(request, organization_id, lambda tx: koi_fish.update_profile(tx, fish_id, body), True)

    @router.post(ORG_PATH + "/koi/fish/{fish_id}/moves")
    def koi_fish_move(request: Request, organization_id: UUID, fish_id: UUID, body: m.KoiFishMove):
        return run(request, organization_id, lambda tx: koi_fish_records.move(tx, fish_id, body), True)

    @router.post(ORG_PATH + "/koi/fish/{fish_id}/status")
    def koi_fish_status(request: Request, organization_id: UUID, fish_id: UUID, body: m.KoiFishStatusIn):
        return run(request, organization_id, lambda tx: koi_fish_records.set_status(tx, fish_id, body), True)

    @router.post(ORG_PATH + "/koi/fish/{fish_id}/shows")
    def koi_fish_show_add(request: Request, organization_id: UUID, fish_id: UUID, body: m.KoiFishShowIn):
        return run(request, organization_id, lambda tx: koi_fish_records.add_show(tx, fish_id, body), True, 201)

    @router.post(ORG_PATH + "/koi/fish-shows/{show_id}/voids")
    def koi_fish_show_void(request: Request, organization_id: UUID, show_id: UUID, body: m.KoiFishShowVoid):
        return run(request, organization_id, lambda tx: koi_fish_records.void_show(tx, show_id, body), True)

    @router.post(ORG_PATH + "/koi/fish/{fish_id}/deletion")
    def koi_fish_delete(request: Request, organization_id: UUID, fish_id: UUID, body: m.KoiFishDeletion):
        return run(request, organization_id, lambda tx: koi_fish_records.delete_fish(tx, fish_id, body), True)

    @router.post(ORG_PATH + "/koi/fish/{fish_id}/photos")
    def koi_fish_photo_add(request: Request, organization_id: UUID, fish_id: UUID, body: m.KoiFishPhotoIn):
        return run(
            request,
            organization_id,
            lambda tx: koi_fish_photos.register(tx, fish_id, body, storage_root=service.private_storage_root),
            True,
            201,
        )

    @router.post(ORG_PATH + "/koi/fish-photos/{photo_id}/voids")
    def koi_fish_photo_void(request: Request, organization_id: UUID, photo_id: UUID, body: m.KoiFishPhotoVoid):
        return run(request, organization_id, lambda tx: koi_fish_photos.void(tx, photo_id, body), True)

    @router.post(ORG_PATH + "/koi/fish-photos/{photo_id}/length")
    def koi_fish_photo_length(request: Request, organization_id: UUID, photo_id: UUID, body: m.KoiFishPhotoLength):
        return run(request, organization_id, lambda tx: koi_fish_photos.set_length(tx, photo_id, body), True)

    # ---- 锦鲤品相评分：发起评分（koi.fish.manage）、读最新一条结果（photos.read）
    @router.post(ORG_PATH + "/koi/fish-photos/{photo_id}/scores")
    def koi_fish_photo_score_add(
        request: Request, organization_id: UUID, photo_id: UUID, body: m.KoiPhotoScoreIn
    ):
        return run(request, organization_id, lambda tx: koi_scores.request(
            tx, photo_id, body, getattr(service, "ai_gate", None)), True, 201)

    @router.get(ORG_PATH + "/koi/fish-photos/{photo_id}/score")
    def koi_fish_photo_score(request: Request, organization_id: UUID, photo_id: UUID):
        return run(request, organization_id, lambda tx: koi_scores.current(tx, photo_id))

    @router.get(ORG_PATH + "/alerts")
    def alerts_list(
        request: Request,
        organization_id: UUID,
        status: Literal["active", "handling", "ended"] = "active",
        unit_id: UUID | None = None,
        kind: Literal["WATER", "DEVICE", "WEATHER"] | None = None,
        limit: int = 50,
        cursor: str | None = None,
        offset: Annotated[int | None, Query(ge=0, le=1_000_000)] = None,
        sort: str | None = None,
        severity: Literal["CRITICAL", "WARNING"] | None = None,
        station_id: UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ):
        return run(
            request,
            organization_id,
            lambda tx: alert_cases.list_alerts(
                tx, status=status, unit_id=unit_id, kind=kind, limit=limit, cursor=cursor, offset=offset, sort=sort,
                severity=severity, station_id=station_id, date_from=date_from, date_to=date_to,
            ),
        )

    @router.get(ORG_PATH + "/alerts/{alert_id}")
    def alert_get(request: Request, organization_id: UUID, alert_id: UUID):
        return run(request, organization_id, lambda tx: alert_cases.alert_detail(tx, alert_id))

    @router.post(ORG_PATH + "/alerts/{alert_id}/claim")
    def alert_claim(request: Request, organization_id: UUID, alert_id: UUID, body: m.AlertClaim):
        return run(request, organization_id, lambda tx: alert_cases.claim(tx, alert_id, body), True,
                   queue=alert_queue(organization_id, alert_id))

    @router.post(ORG_PATH + "/alerts/{alert_id}/handle")
    def alert_handle(request: Request, organization_id: UUID, alert_id: UUID, body: m.AlertHandle):
        return run(request, organization_id, lambda tx: alert_cases.handle(tx, alert_id, body), True,
                   queue=alert_queue(organization_id, alert_id))

    @router.post(ORG_PATH + "/alerts/{alert_id}/notes")
    def alert_note(request: Request, organization_id: UUID, alert_id: UUID, body: m.AlertNote):
        return run(request, organization_id, lambda tx: alert_cases.add_note(tx, alert_id, body), True,
                   queue=alert_queue(organization_id))

    @router.post(ORG_PATH + "/alert-test")
    def alert_test_send(request: Request, organization_id: UUID, body: m.AlertTestSend):
        # 外部发送不占数据库事务：先在本人事务里准备，事务外发送，再在本人事务里记回执（client_command_id 幂等）。
        actor = service.context(request, organization_id, True)
        expected_actor = request.headers.get("x-farm-expected-actor")
        if expected_actor is not None and expected_actor != str(actor["user_id"]):
            fail("SCOPE_FORBIDDEN", "当前登录账号已变化，请切回原账号核对操作", 403)
        data = alert_delivery.send_test(
            lambda fn: service.run(actor, organization_id, fn),
            actor["user_id"],
            service.alert_channels,
            body=body,
            connect_factory=getattr(service.repository, "connect_factory", None),
        )
        return result(request, data)

    # ---------------- 服务号绑定（默认关闭；见 oa_binding 模块说明）。绑定按公司。
    def me_actor(request, org, write=False):
        actor = service.context(request, org, write)
        expected_actor = request.headers.get("x-farm-expected-actor")
        if expected_actor is not None and expected_actor != str(actor["user_id"]):
            fail("SCOPE_FORBIDDEN", "当前登录账号已变化，请切回原账号核对操作", 403)
        return actor

    @router.get(ORG_PATH + "/me/alert-channels")
    def my_alert_channels(request: Request, organization_id: UUID):
        actor = me_actor(request, organization_id)
        data = service.run(actor, organization_id, lambda tx: alert_delivery.my_channels(tx, service.alert_channels))
        data["wechat_oa"] = oa_binding.status(service, actor, organization_id)
        return result(request, data)

    @router.post(ORG_PATH + "/me/alert-channels/wechat-oa/bind-token")
    def oa_bind_token(request: Request, organization_id: UUID):
        actor = me_actor(request, organization_id, True)
        oa = service.oa_binding
        oa.require_enabled()
        service.run(actor, organization_id, lambda tx: tx.require(alert_delivery.READ))
        token, expires = oa.issue(actor["user_id"], organization_id)
        url = oa.origin() + PREFIX + "/oa/bind?" + urlencode({"token": token})
        return result(request, {"url": url, "expires_at": expires})

    @router.delete(ORG_PATH + "/me/alert-channels/wechat-oa")
    def oa_unbind(request: Request, organization_id: UUID):
        actor = me_actor(request, organization_id, True)
        return result(request, {"wechat_oa": oa_binding.unbind(service, actor, organization_id)})

    def oa_cookie(token):
        # __Host- 前缀：浏览器只接受 Path=/、Secure、不带 Domain 的这个名字，兄弟子域写不进来（F-M5）；
        # 名字按令牌区分，同时开两家公司的绑定链接互不覆盖（F-M4）。
        return oa_binding.cookie_name(service.oa_binding, token)
    OA_PAGE_HEADERS = {
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }

    @router.delete(ORG_PATH + "/alert-recipients/{user_id}/wechat-oa")
    def oa_admin_unbind(request: Request, organization_id: UUID, user_id: UUID, body: m.Command):
        # 后台“提醒设置”里替某人解除服务号绑定：iot.alerts.configure（与编辑接收人相同），幂等，命令回执留痕
        return run(request, organization_id, lambda tx: oa_binding.admin_unbind(tx, user_id, body), True)

    def oa_page(outcome, status=200):
        return HTMLResponse(oa_binding.page(outcome), status_code=status, headers=OA_PAGE_HEADERS)

    @router.get("/oa/bind")
    def oa_bind_page(request: Request, token: str = "", confirm: str = "", nonce: str = ""):
        # 公开地址（微信内置浏览器打开，不带登录令牌）：只凭签名令牌行事，不消耗令牌。
        # 第一次打开先显示确认页（绑到谁、哪家公司），点“确认绑定”（confirm=1）才跳微信授权。
        oa = service.oa_binding
        try:
            outcome, detail = oa_binding.confirmation(service, token)
        except Exception as error:  # noqa: BLE001 —— 页面兜底
            log.warning("服务号绑定确认页失败（%s）", type(error).__name__)
            outcome, detail = "FAILED", None
        if outcome != "CONFIRM":
            return oa_page(outcome)
        cookie_options = {
            "max_age": oa_binding.TOKEN_TTL_SECONDS, "path": "/",
            "secure": True, "httponly": True, "samesite": "lax",
        }
        if confirm != "1" or not oa.nonce_matches(token, nonce, request.cookies.get(oa_cookie(token))):
            # 第一次打开（或确认参数与这个浏览器的 Cookie 对不上）：只显示确认页并换一个新的一次性值，
            # 绝不直接跳授权（N1）。
            fresh, cookie = oa.new_nonce(token)
            href = PREFIX + "/oa/bind?" + urlencode({"token": token, "confirm": "1", "nonce": fresh})
            response = HTMLResponse(oa_binding.confirm_page(detail, href), headers=OA_PAGE_HEADERS)
            response.set_cookie(oa_cookie(token), cookie, **cookie_options)
            return response
        target = oa.authorize_url(oa.origin() + PREFIX + "/oa/callback", token)
        response = RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store",
                                                                      "Referrer-Policy": "no-referrer"})
        response.set_cookie(oa_cookie(token), oa.confirmed_cookie(token), **cookie_options)  # 回调只认“已确认”
        return response

    @router.get("/oa/callback")
    def oa_callback(request: Request, code: str = "", state: str = ""):
        try:
            outcome = oa_binding.complete(service, state, code, request.cookies.get(oa_cookie(state) or ""))
        except Exception as error:  # noqa: BLE001 —— 结果页兜底，不把内部错误给微信页面
            log.warning("服务号绑定回调失败（%s）", type(error).__name__)
            outcome = "FAILED"
        response = oa_page(outcome)
        if outcome in {"BOUND", "NOT_SUBSCRIBED", "EXPIRED"}:
            if oa_cookie(state):
                response.delete_cookie(oa_cookie(state), path="/", secure=True, httponly=True, samesite="lax")
        return response

    @router.get(ORG_PATH + "/bases")
    def base_list(request: Request, organization_id: UUID):
        return run(request, organization_id, bases.listing)

    @router.get(ORG_PATH + "/bases/{station_id}")
    def base_detail(request: Request, organization_id: UUID, station_id: UUID):
        return run(request, organization_id, lambda tx: bases.detail(tx, station_id))

    @router.get(ORG_PATH + "/device-board")
    def device_board_list(request: Request, organization_id: UUID, unit_id: UUID | None = None,
                          include_scrapped: bool = False):
        return run(request, organization_id,
                   lambda tx: device_board.devices(tx, unit_id=unit_id, include_scrapped=include_scrapped))

    @router.get(ORG_PATH + "/device-board/{gateway_id}")
    def device_board_detail(request: Request, organization_id: UUID, gateway_id: UUID):
        return run(request, organization_id, lambda tx: device_detail.detail(tx, gateway_id))

    @router.get(ORG_PATH + "/device-work-orders")
    def device_work_orders(request: Request, organization_id: UUID,
                           status: Literal["ACTIVE", "OPEN", "IN_PROGRESS", "DONE"] | None = None,
                           device_id: UUID | None = None, unit_id: UUID | None = None,
                           limit: Annotated[int, Query(ge=1, le=200)] = 200,
                           offset: Annotated[int | None, Query(ge=0, le=1_000_000)] = None):
        return run(request, organization_id, lambda tx: device_board.list_orders(
            tx, status=status, device_id=device_id, unit_id=unit_id, limit=limit, offset=offset))

    @router.post(ORG_PATH + "/device-work-orders")
    def device_work_order_create(request: Request, organization_id: UUID, body: m.WorkOrderCreate):
        return run(request, organization_id, lambda tx: device_board.create_order(tx, body), True, 201)

    @router.post(ORG_PATH + "/device-work-orders/{order_id}/updates")
    def device_work_order_update(request: Request, organization_id: UUID, order_id: UUID, body: m.WorkOrderUpdate):
        return run(request, organization_id, lambda tx: device_board.update_order(tx, order_id, body), True)

    @router.get(ORG_PATH + "/units/{unit_id}/daily-totals")
    def daily(request: Request, organization_id: UUID, unit_id: UUID):
        return run(request, organization_id, lambda tx: items(service.daily(tx, unit_id)))

    @router.post(ORG_PATH + "/production/events")
    def post_event(request: Request, organization_id: UUID, body: m.ProductionEvent):
        return run(
            request,
            organization_id,
            lambda tx: tx.command("production/events", body, lambda: production.post(tx, body)),
            True,
            201,
        )

    @router.get(ORG_PATH + "/production/events")
    def events(
        request: Request, organization_id: UUID, unit_id: UUID | None = None, event_type: str | None = None,
        station_id: UUID | None = None, date_from: date | None = None, date_to: date | None = None,
        review_status: str | None = None, q: str | None = None,
    ):
        def get(tx):
            scope, params = tx.scope_sql("unit", "u")
            primary_scope, primary_params = tx.scope_sql("unit", "primary_u")
            # 牵涉看不到的塘的记录不给备注，也就不能让人拿备注里的字一个个试
            whole, whole_params = record_lists.seen_whole(tx, "r")
            extra, chosen = narrow(
                ("u.station_id=%s", station_id),
                *day_range("r.business_date", date_from, date_to),
                (REVIEW_STATUS + "=%s", review_status or None),
                (f"(primary_u.name ILIKE %s OR e.note ILIKE %s AND {whole})", *like(q, 2), *whole_params),
            )
            return items(
                record_lists.amounts(tx, tx.listing(
                    f"""SELECT DISTINCT b.*,r.occurred_at,r.business_date,r.review_requirement,r.revision_no AS revision,e.event_type,e.primary_cycle_id,coalesce((SELECT z.unit_id FROM farm.unit_cycles z WHERE z.cycle_id=e.primary_cycle_id),e.observation_unit_id) AS unit_id,primary_u.name AS unit_name,CASE WHEN r.operation='VOID' THEN 'VOIDED' ELSE 'POSTED' END AS effect_status,{REVIEW_STATUS} AS review_status
                FROM farm.production_events e JOIN farm.record_revisions r USING(revision_id) JOIN farm.business_records b ON b.current_revision_id=r.revision_id
                LEFT JOIN farm.production_units primary_u ON primary_u.unit_id=coalesce((SELECT z.unit_id FROM farm.unit_cycles z WHERE z.cycle_id=e.primary_cycle_id),e.observation_unit_id) AND primary_u.organization_id=b.organization_id AND ({primary_scope})
                JOIN farm.production_record_locations l ON l.revision_id=r.revision_id
                JOIN farm.production_units u ON u.unit_id=l.unit_id WHERE b.organization_id=%s AND ({scope})
                AND (%s::uuid IS NULL OR u.unit_id=%s) AND (%s::text IS NULL OR e.event_type=%s){extra} ORDER BY r.occurred_at DESC LIMIT 200""",
                    (*primary_params, tx.org, *params, unit_id, unit_id, event_type, event_type, *chosen),
                    id_key="record_id", default="-occurred_at",
                    sorts={"occurred_at": "occurred_at", "unit_name": by_number("unit_name"), "event_type": "event_type"},
                ))
            )

        return run(request, organization_id, get)

    # 地块种植记录（四期 Task 5）：记（production.observation）、看（production.read）、
    # 作废（本人或公司管理员）
    @router.get(ORG_PATH + "/units/{unit_id}/planting-records")
    def planting_record_list(
        request: Request, organization_id: UUID, unit_id: UUID, cursor: str | None = None,
        limit: int = planting_records.DEFAULT_LIMIT, include_voided: bool = False,
        offset: Annotated[int | None, Query(ge=0, le=1_000_000)] = None, record_type: str | None = None,
        date_from: date | None = None, date_to: date | None = None,
    ):
        return run(request, organization_id, lambda tx: planting_records.listing(
            tx, str(unit_id), cursor=cursor, limit=limit, include_voided=include_voided, offset=offset,
            record_type=record_type, date_from=date_from, date_to=date_to))

    @router.post(ORG_PATH + "/units/{unit_id}/planting-records")
    def planting_record_create(
        request: Request, organization_id: UUID, unit_id: UUID, body: m.PlantingRecordCreate
    ):
        return run(request, organization_id, lambda tx: planting_records.create(tx, str(unit_id), body), True)

    @router.post(ORG_PATH + "/units/{unit_id}/planting-records/{record_id}/void")
    def planting_record_void(request: Request, organization_id: UUID, unit_id: UUID, record_id: UUID):
        return run(
            request, organization_id, lambda tx: planting_records.void(tx, str(unit_id), str(record_id)), True
        )

    def production_unit_options(tx, permission):
        tx.membership()
        tx.require(permission)
        scope, params = tx.scope_sql("unit", "u")
        rows = tx.page(
            f"""SELECT u.unit_id,u.name,u.station_id,s.name AS station_name,u.group_id,
                g.name AS group_name,u.unit_type,u.status,t.business_timezone
            FROM farm.production_units u
            JOIN iot.stations s ON s.station_id=u.station_id AND s.organization_id=u.organization_id
            JOIN farm.management_groups g ON g.group_id=u.group_id AND g.organization_id=u.organization_id
            LEFT JOIN farm.site_settings t ON t.station_id=u.station_id
                AND t.organization_id=u.organization_id
            WHERE u.organization_id=%s AND ({scope}) ORDER BY u.unit_id""",
            (tx.org, *params), id_key="unit_id",
        )
        required = {"unit_id", "name", "station_id", "station_name", "group_id", "group_name",
                    "unit_type", "status", "business_timezone"}
        mandatory = required - {"business_timezone"}
        if any(set(row) != required or any(row[name] is None for name in mandatory) for row in rows):
            fail("RESPONSE_INVALID", "作业塘口目录未完整读取，请重试", 503)
        return items(rows)

    @router.get(ORG_PATH + "/production/feed-unit-options")
    def feed_unit_options(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: production_unit_options(tx, "production.feed"))

    @router.get(ORG_PATH + "/production/supplement-unit-options")
    def supplement_unit_options(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: production_unit_options(tx, "production.supplement"))

    @router.get(ORG_PATH + "/production/supplement-options")
    def supplement_options(request: Request, organization_id: UUID, unit_id: UUID):
        def get(tx):
            tx.membership()
            tx.require("production.supplement")
            unit = tx.resource("unit", unit_id)
            cycles = tx.all(
                """SELECT cycle_id,unit_id,station_id,state,opened_at,closed_at FROM farm.unit_cycles
                WHERE organization_id=%s AND unit_id=%s AND state<>'VOIDED' ORDER BY opened_at DESC""",
                (tx.org, unit_id),
            )
            scope, params = tx.scope_sql("unit", "u")
            rows = tx.page(
                f"""SELECT p.batch_id,p.station_id,p.species_id,b.batch_code,b.species,
                    b.start_date,b.end_date,b.status
                FROM farm.batch_profiles p JOIN iot.production_batches b USING(batch_id)
                WHERE p.organization_id=%s AND p.station_id=%s AND b.status<>'CANCELLED'
                AND EXISTS(SELECT 1 FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
                    JOIN farm.production_units u ON u.unit_id=c.unit_id
                    WHERE l.organization_id=p.organization_id AND l.batch_id=p.batch_id AND ({scope}))
                ORDER BY b.start_date DESC,p.batch_id DESC""",
                (tx.org, unit["station_id"], *params), id_key="batch_id",
            )
            required = {
                "batch_id", "station_id", "species_id", "batch_code", "species", "start_date", "end_date", "status"
            }
            if any(
                set(row) != required or any(row[key] is None for key in required - {"end_date"}) for row in rows
            ):
                fail("RESPONSE_INVALID", "补苗原批次目录未完整读取，请重试", 503)
            return {"unit_id": unit_id, "cycles": cycles, **items(rows)}

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/production/feed-sources")
    def feed_sources(request: Request, organization_id: UUID, unit_id: UUID):
        def get(tx):
            tx.membership()
            tx.require("production.feed")
            tx.resource("unit", unit_id)
            # 分料沿用交接时的领料版本，不因原领料更正而自动换源。
            query = """WITH sources AS (
                SELECT 'ISSUE' AS source_kind,l.line_id AS source_id,l.line_id AS issue_line_id,
                    l.revision_id AS source_binding_revision_id,NULL::uuid AS allocation_id,
                    NULL::uuid AS allocation_revision_id,l.lot_id,l.quantity_kg AS source_quantity_kg,r.occurred_at
                FROM farm.inventory_line_versions l
                JOIN farm.inventory_documents d ON d.revision_id=l.revision_id
                    AND d.organization_id=l.organization_id
                JOIN farm.business_records b ON b.current_revision_id=l.revision_id
                    AND b.organization_id=l.organization_id
                JOIN farm.record_revisions r ON r.revision_id=l.revision_id
                    AND r.organization_id=l.organization_id
                WHERE l.organization_id=%s AND l.recipient_unit_id=%s AND l.recipient_group_id IS NULL
                    AND d.document_type='ISSUE' AND r.operation<>'VOID'
                UNION ALL
                SELECT 'ALLOCATION',a.allocation_id,a.source_issue_line_id,a.source_binding_revision_id,
                    a.allocation_id,a.revision_id,a.lot_id,a.quantity_kg,r.occurred_at
                FROM farm.material_allocations a
                JOIN farm.business_records b ON b.current_revision_id=a.revision_id
                    AND b.organization_id=a.organization_id
                JOIN farm.record_revisions r ON r.revision_id=a.revision_id
                    AND r.organization_id=a.organization_id
                JOIN farm.inventory_line_versions l ON l.line_id=a.source_issue_line_id
                    AND l.revision_id=a.source_binding_revision_id AND l.organization_id=a.organization_id
                JOIN farm.inventory_documents d ON d.revision_id=l.revision_id
                    AND d.organization_id=a.organization_id
                JOIN farm.record_revisions sr ON sr.revision_id=l.revision_id
                    AND sr.organization_id=a.organization_id
                WHERE a.organization_id=%s AND a.to_unit_id=%s AND r.operation<>'VOID'
                    AND d.document_type='ISSUE' AND sr.operation<>'VOID' AND l.lot_id=a.lot_id
                    AND l.recipient_group_id IS NOT NULL
            ) SELECT s.*,p.name AS feed_name,p.brand,f.lot_number FROM sources s
                JOIN farm.feed_lots f ON f.lot_id=s.lot_id AND f.organization_id=%s
                JOIN farm.feed_products p ON p.product_id=f.product_id
                    AND p.organization_id=f.organization_id"""
            params = (tx.org, unit_id, tx.org, unit_id, tx.org)
            key, limit, binding, after = tx.pagination_state(query, params)
            keys = [("occurred_at", "timestamptz"), ("source_kind", "text"), ("source_id", "uuid")]
            values = after.get("values") if after else None
            if after and (not isinstance(values, list) or len(values) != len(keys)):
                fail("CURSOR_INVALID", "来源游标无效，请重新读取", 409)
            predicate = (
                " WHERE (q.occurred_at,q.source_kind,q.source_id)<(%s::timestamptz,%s::text,%s::uuid)"
                if after else ""
            )
            rows = tx.all(
                "SELECT * FROM (" + query + ") q" + predicate
                + " ORDER BY q.occurred_at DESC,q.source_kind DESC,q.source_id DESC LIMIT %s",
                [*params, *(values or []), limit + 1],
            )
            required = {
                "source_kind", "source_id", "issue_line_id", "source_binding_revision_id", "allocation_id",
                "allocation_revision_id", "lot_id", "feed_name", "brand", "lot_number", "source_quantity_kg",
                "occurred_at",
            }
            mandatory = required - {"allocation_id", "allocation_revision_id"}
            if any(set(row) != required or any(row[name] is None for name in mandatory) for row in rows):
                fail("RESPONSE_INVALID", "投喂来源未完整读取，请重试", 503)
            return {"unit_id": unit_id, **items(tx.finish_page(rows, keys, key, limit, binding))}

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/batches")
    def batches(
        request: Request, organization_id: UUID, unit_id: UUID | None = None, station_id: UUID | None = None,
        species_id: UUID | None = None, status: str | None = None, date_from: date | None = None,
        date_to: date | None = None, q: str | None = None,
    ):
        def get(tx):
            scope, params = tx.scope_sql("unit", "u")
            extra, chosen = narrow(
                ("u.unit_id=%s", unit_id), ("u.station_id=%s", station_id), ("p.species_id=%s", species_id),
                # 和小程序显示的状态同一口径：结束依据有冲突的单独算“有冲突”
                ("(CASE WHEN p.lifecycle_issue_state='CLOSURE_CONFLICT' THEN 'CONFLICT' ELSE b.status END)=%s",
                 status or None),
                *day_range("b.start_date", date_from, date_to),
                ("(b.batch_code ILIKE %s OR b.species ILIKE %s)", *like(q, 2)),
            )
            return items(
                tx.listing(
                    f"""SELECT DISTINCT p.*,b.batch_code,b.species,b.start_date,b.end_date,b.status,NULL::numeric AS source_quantity
                FROM farm.batch_profiles p JOIN iot.production_batches b USING(batch_id) JOIN farm.cycle_batch_links l USING(batch_id)
                JOIN farm.unit_cycles c USING(cycle_id) JOIN farm.production_units u ON u.unit_id=c.unit_id
                WHERE p.organization_id=%s AND ({scope}){extra} ORDER BY b.start_date DESC LIMIT 200""",
                    (tx.org, *params, *chosen), id_key="batch_id", default="-start_date",
                    sorts={"start_date": "start_date", "end_date": "end_date", "batch_code": by_number("batch_code")},
                )
            )

        return run(request, organization_id, get)

    def batch_detail(tx, batch_id):
        scope, params = tx.scope_sql("unit", "u")
        batch = tx.one(
            f"""SELECT p.*,b.batch_code,b.species,b.start_date,b.end_date,b.status FROM farm.batch_profiles p JOIN iot.production_batches b USING(batch_id)
            WHERE p.organization_id=%s AND p.batch_id=%s AND EXISTS(SELECT 1 FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
            JOIN farm.production_units u ON u.unit_id=c.unit_id WHERE l.batch_id=p.batch_id AND ({scope}))""",
            (tx.org, batch_id, *params),
        )
        if not batch:
            fail()
        # 来源图涉及范围必须全部获权，否则不返回其他塘的细节。
        cycles = tx.all(
            """SELECT DISTINCT c.* FROM farm.unit_cycles c JOIN farm.cycle_batch_links l USING(cycle_id)
WHERE l.organization_id=%s AND l.batch_id=%s ORDER BY c.opened_at""",
            (tx.org, batch_id),
        )
        for cycle in cycles:
            tx.resource("unit", cycle["unit_id"])
        return {
            "batch": batch,
            "cycles": cycles,
            "edges": tx.all(
                """SELECT DISTINCT e.*,r.record_id FROM farm.lineage_edges e JOIN farm.record_revisions r ON
r.revision_id=e.revision_id JOIN farm.cycle_batch_links l ON l.cycle_id=e.from_cycle_id
WHERE l.organization_id=%s AND l.batch_id=%s ORDER BY e.occurred_at""",
                (tx.org, batch_id),
            ),
            "intakes": tx.all(
                """SELECT i.*,r.record_id FROM farm.batch_intakes i JOIN farm.production_event_lines l ON
l.line_id=i.source_line_id JOIN farm.record_revisions r ON r.revision_id=l.revision_id WHERE
 i.organization_id=%s AND i.batch_id=%s ORDER BY i.arrival_at""",
                (tx.org, batch_id),
            ),
            "lifecycle_events": tx.all(
                """SELECT e.*,r.record_id AS trigger_record_id FROM farm.batch_lifecycle_events e JOIN
farm.record_revisions r ON r.revision_id=e.trigger_revision_id WHERE e.organization_id=%s
AND e.batch_id=%s ORDER BY e.computed_at""",
                (tx.org, batch_id),
            ),
            "source_contexts": tx.all(
                """SELECT cycle_id,batch_id,basis,interpretation_version,valid_from,valid_until FROM
farm.cycle_batch_links WHERE organization_id=%s AND batch_id=%s ORDER BY
interpretation_version,valid_from""",
                (tx.org, batch_id),
            ),
            "source_precision": "UNIT_CYCLE_ONLY",
        }

    @router.get(ORG_PATH + "/batches/{batch_id}")
    def batch(request: Request, organization_id: UUID, batch_id: UUID):
        return run(request, organization_id, lambda tx: batch_detail(tx, batch_id))

    @router.get(ORG_PATH + "/batches/{batch_id}/trace")
    def trace(request: Request, organization_id: UUID, batch_id: UUID):
        return run(request, organization_id, lambda tx: batch_detail(tx, batch_id))

    @router.get(ORG_PATH + "/records/{record_id}")
    def record(request: Request, organization_id: UUID, record_id: UUID, revision_id: UUID | None = None):
        return run(request, organization_id, lambda tx: service.record_detail(tx, record_id, revision_id))

    @router.get(ORG_PATH + "/records/{record_id}/revisions")
    def revisions(request: Request, organization_id: UUID, record_id: UUID):
        def get(tx):
            record = tx.record(record_id)
            query = """SELECT r.*,coalesce(c.source_intakes,'[]'::jsonb) AS source_intakes,
coalesce(c.source_context,'{"state":"NOT_RECORDED"}'::jsonb) AS source_context,
coalesce(c.calculation_snapshots,'[]'::jsonb) AS calculation_snapshots
FROM farm.record_revisions r LEFT JOIN farm.reference_calculations c USING(revision_id)
WHERE r.organization_id=%s AND r.record_id=%s"""
            key, limit, binding, after = tx.pagination_state(query, (tx.org, record_id))
            values = after.get("values") if after else None
            if values is not None and (not isinstance(values, list) or len(values) != 2):
                fail("CURSOR_INVALID", "版本游标无效", 409)
            predicate = " AND (r.revision_no,r.revision_id)>(%s::bigint,%s::uuid)" if after else ""
            rows = tx.all(
                query + predicate + " ORDER BY r.revision_no,r.revision_id LIMIT %s",
                [tx.org, record_id, *(values or []), limit + 1],
            )
            if record and record.get("record_kind") == "TRANSFER":
                from . import cycle_lifecycle

                events = cycle_lifecycle.read_events(
                    tx, revision_ids=[row["revision_id"] for row in rows[:limit]],
                )
                for row in rows:
                    row["cycle_lifecycle_events"] = [
                        event for event in events if event["trigger_revision_id"] == row["revision_id"]
                    ]
            return items(
                tx.finish_page(
                    rows, [("revision_no", "bigint"), ("revision_id", "uuid")], key, limit, binding
                )
            )

        return run(request, organization_id, get)

    @router.post(ORG_PATH + "/records/{record_id}/corrections")
    def correct(request: Request, organization_id: UUID, record_id: UUID, body: m.Correction):
        return run(request, organization_id, lambda tx: service.correction(tx, record_id, body), True)

    @router.post(ORG_PATH + "/records/{record_id}/voids")
    def void(request: Request, organization_id: UUID, record_id: UUID, body: m.Void):
        return run(request, organization_id, lambda tx: service.void(tx, record_id, body), True)

    @router.post(ORG_PATH + "/records/{record_id}/reviews")
    def review(request: Request, organization_id: UUID, record_id: UUID, body: m.Review):
        return run(request, organization_id, lambda tx: service.review(tx, record_id, body), True)

    @router.get(ORG_PATH + "/review-queue")
    def review_queue(
        request: Request, organization_id: UUID, unit_id: UUID | None = None, record_kind: str | None = None,
        date_from: date | None = None, date_to: date | None = None, q: str | None = None,
    ):
        def get(tx):
            # 路由已要求 records.review（每日确认），不再另要求是公司指定的复核负责人。
            acl, acl_params = tx.visible_record_sql("b")
            place = f"EXISTS(SELECT 1 FROM farm.production_units pu WHERE pu.unit_id IN {record_lists.RECORD_UNITS} AND "
            extra, chosen = narrow(
                (place + "pu.unit_id=%s)", unit_id), ("b.record_kind=%s", record_kind),
                *day_range("r.business_date", date_from, date_to),
                ("(" + place + """pu.name ILIKE %s) OR EXISTS(SELECT 1 FROM farm.business_users bu
                    WHERE bu.user_id=r.submitted_by AND bu.display_name ILIKE %s))""", *like(q, 2)),
            )
            return items(
                record_lists.places(tx, tx.listing(
                    f"SELECT b.*,r.revision_no AS revision,r.occurred_at,r.received_at,CASE WHEN r.operation='VOID' THEN 'VOIDED' ELSE 'POSTED' END AS effect_status,{REVIEW_STATUS} AS review_status FROM farm.business_records b JOIN farm.record_revisions r ON b.current_revision_id=r.revision_id WHERE b.organization_id=%s AND ({acl}) AND r.review_requirement='REQUIRED' AND NOT EXISTS(SELECT 1 FROM farm.record_reviews v WHERE v.revision_id=r.revision_id){extra} ORDER BY r.received_at LIMIT 200",
                    (tx.org, *acl_params, *chosen), id_key="record_id", default="received_at",
                    sorts={"received_at": "received_at", "occurred_at": "occurred_at"},
                ))
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/discrepancies")
    def discrepancies(
        request: Request, organization_id: UUID, status: Literal["OPEN", "RESOLVED"] | None = None,
        reason_code: str | None = None, date_from: date | None = None, date_to: date | None = None,
    ):
        def get(tx):
            if not tx.permissions() & {"production.read", "inventory.read", "photos.read"}:
                fail("SCOPE_FORBIDDEN", "没有相关业务差异的读取权限", 403)
            acl, params = tx.visible_record_sql("b")
            extra, chosen = narrow(
                ("d.status=%s", status), ("d.reason_code=%s", reason_code),
                *day_range(LOCAL_DAY.format("d.created_at"), date_from, date_to),
            )
            return items(
                tx.listing(
                    f"""SELECT d.* FROM farm.record_discrepancies d JOIN farm.business_records b USING(record_id)
                WHERE d.organization_id=%s AND (b.original_author_id=%s OR %s) AND ({acl}){extra}
                ORDER BY d.created_at DESC LIMIT 200""",
                    (tx.org, tx.actor, can_review_records(tx), *params, *chosen),
                    id_key="discrepancy_id", default="-created_at",
                    sorts={"created_at": "created_at", "difference": "difference"},
                )
            )

        return run(request, organization_id, get)

    @router.post(ORG_PATH + "/inventory/documents")
    def inventory_post(request: Request, organization_id: UUID, body: m.InventoryDocument):
        return run(
            request,
            organization_id,
            lambda tx: tx.command("inventory/documents", body, lambda: warehouse.post(tx, body)),
            True,
            201,
        )

    @router.get(ORG_PATH + "/inventory/operation-options")
    def inventory_operation_options(
        request: Request, organization_id: UUID, operation: str, kind: str
    ):
        return run(request, organization_id, lambda tx: inventory_options.options(tx, operation, kind))

    @router.get(ORG_PATH + "/inventory/balances")
    def inventory_balances(
        request: Request, organization_id: UUID, warehouse_id: UUID | None = None, lot_id: UUID | None = None
    ):
        def get(tx):
            scope, params = tx.scope_sql("warehouse", "w")
            return items(
                tx.page(
                    f"""SELECT l.warehouse_id,l.lot_id,sum(l.quantity_delta_kg) AS quantity_kg FROM farm.inventory_ledger l
                JOIN farm.warehouses w USING(warehouse_id) WHERE l.organization_id=%s AND ({scope}) AND (%s::uuid IS NULL OR l.warehouse_id=%s)
                AND (%s::uuid IS NULL OR l.lot_id=%s) GROUP BY l.warehouse_id,l.lot_id ORDER BY l.warehouse_id,l.lot_id""",
                    (tx.org, *params, warehouse_id, warehouse_id, lot_id, lot_id),
                )
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/inventory/ledger")
    def ledger(
        request: Request,
        organization_id: UUID,
        warehouse_id: UUID | None = None,
        lot_id: UUID | None = None,
        revision_id: UUID | None = None,
    ):
        def get(tx):
            scope, params = tx.scope_sql("warehouse", "w")
            return items(
                tx.page(
                    f"""SELECT l.* FROM farm.inventory_ledger l JOIN farm.warehouses w USING(warehouse_id)
                WHERE l.organization_id=%s AND ({scope}) AND (%s::uuid IS NULL OR l.warehouse_id=%s)
                AND (%s::uuid IS NULL OR l.lot_id=%s) AND (%s::uuid IS NULL OR l.revision_id=%s)
                ORDER BY l.occurred_at DESC LIMIT 200""",
                    (tx.org, *params, warehouse_id, warehouse_id, lot_id, lot_id, revision_id, revision_id),
                )
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/inventory/documents")
    def documents(
        request: Request, organization_id: UUID, document_type: str | None = None,
        warehouse_id: UUID | None = None, lot_id: UUID | None = None, date_from: date | None = None,
        date_to: date | None = None, review_status: str | None = None,
    ):
        def get(tx):
            scope, params = tx.scope_sql("warehouse", "w")
            extra, chosen = narrow(
                ("d.document_type=%s", document_type), ("w.warehouse_id=%s", warehouse_id), ("l.lot_id=%s", lot_id),
                *day_range(LOCAL_DAY.format("r.occurred_at"), date_from, date_to),
                (REVIEW_STATUS + "=%s", review_status or None),
            )
            return items(
                record_lists.feeds(tx, tx.listing(
                    f"""SELECT DISTINCT b.*,d.document_type,r.occurred_at,r.revision_no AS revision,r.review_requirement,CASE WHEN r.operation='VOID' THEN 'VOIDED' ELSE 'POSTED' END AS effect_status,{REVIEW_STATUS} AS review_status
                FROM farm.inventory_documents d JOIN farm.business_records b ON b.current_revision_id=d.revision_id
                JOIN farm.record_revisions r ON r.revision_id=d.revision_id JOIN farm.inventory_line_versions l ON l.revision_id=d.revision_id
                JOIN farm.warehouses w ON w.warehouse_id=coalesce(l.from_warehouse_id,l.to_warehouse_id)
                WHERE d.organization_id=%s AND ({scope}){extra} ORDER BY r.occurred_at DESC LIMIT 200""",
                    (tx.org, *params, *chosen), id_key="record_id", default="-occurred_at",
                    sorts={"occurred_at": "occurred_at", "document_type": "document_type"},
                ))
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/material-issues")
    def issues(
        request: Request,
        organization_id: UUID,
        unit_id: UUID | None = None,
        group_id: UUID | None = None,
        lot_id: UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ):
        def get(tx):
            us, up = tx.scope_sql("unit", "u")
            gs, gp = tx.scope_sql("group", "g")
            extra, chosen = narrow(*day_range(LOCAL_DAY.format("r.occurred_at"), date_from, date_to))
            return items(
                tx.listing(
                    f"""SELECT l.*,k.record_id,r.occurred_at FROM farm.inventory_line_versions l JOIN farm.inventory_line_keys k USING(line_id)
                JOIN farm.inventory_documents d USING(revision_id) JOIN farm.business_records b ON b.current_revision_id=d.revision_id
                JOIN farm.record_revisions r ON r.revision_id=d.revision_id LEFT JOIN farm.production_units u ON u.unit_id=l.recipient_unit_id
                LEFT JOIN farm.management_groups g ON g.group_id=l.recipient_group_id WHERE l.organization_id=%s AND d.document_type='ISSUE'
                AND r.operation<>'VOID' AND ((u.unit_id IS NOT NULL AND ({us})) OR (g.group_id IS NOT NULL AND ({gs})))
                AND (%s::uuid IS NULL OR l.recipient_unit_id=%s)
                AND (%s::uuid IS NULL OR l.recipient_group_id=%s)
                AND (%s::uuid IS NULL OR l.lot_id=%s){extra} ORDER BY l.line_id LIMIT 200""",
                    (tx.org, *up, *gp, unit_id, unit_id, group_id, group_id, lot_id, lot_id, *chosen),
                    id_key="line_id", default="-occurred_at",
                    sorts={"occurred_at": "occurred_at", "quantity_kg": "quantity_kg"},
                )
            )

        return run(request, organization_id, get)

    @router.post(ORG_PATH + "/material-allocations")
    def allocate(request: Request, organization_id: UUID, body: m.MaterialAllocation):
        return run(
            request,
            organization_id,
            lambda tx: tx.command("material-allocations", body, lambda: warehouse.allocate(tx, body)),
            True,
            201,
        )

    @router.get(ORG_PATH + "/material-allocations")
    def allocations(
        request: Request, organization_id: UUID, unit_id: UUID | None = None, group_id: UUID | None = None,
        lot_id: UUID | None = None, date_from: date | None = None, date_to: date | None = None,
    ):
        def get(tx):
            scope, params = tx.scope_sql("unit", "u")
            extra, chosen = narrow(
                ("a.to_unit_id=%s", unit_id), ("a.from_group_id=%s", group_id), ("a.lot_id=%s", lot_id),
                *day_range(LOCAL_DAY.format("r.occurred_at"), date_from, date_to),
            )
            return items(
                tx.listing(
                    f"""SELECT a.*,r.occurred_at FROM farm.material_allocations a JOIN farm.business_records b ON b.current_revision_id=a.revision_id
                JOIN farm.record_revisions r ON r.revision_id=a.revision_id
                JOIN farm.production_units u ON u.unit_id=a.to_unit_id WHERE a.organization_id=%s AND ({scope}){extra} ORDER BY a.allocation_id LIMIT 200""",
                    (tx.org, *params, *chosen), id_key="allocation_id", default="-occurred_at",
                    sorts={"occurred_at": "occurred_at", "quantity_kg": "quantity_kg"},
                )
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/material-destination-summary")
    def destination_summary(
        request: Request, organization_id: UUID, issue_line_id: UUID | None = None, unit_id: UUID | None = None,
        group_id: UUID | None = None, lot_id: UUID | None = None, date_from: date | None = None,
        date_to: date | None = None, unused: Literal["yes", "over"] | None = None,
    ):
        def get(tx):
            if issue_line_id:
                return items([warehouse.summary(tx, issue_line_id, for_read=True)])
            if "offset" in request.query_params:
                return warehouse.summaries(
                    tx, unit_id=unit_id, group_id=group_id, lot_id=lot_id, date_from=date_from, date_to=date_to,
                    unused=unused,
                )
            gs, gp = tx.scope_sql("group", "g")
            us, up = tx.scope_sql("unit", "u")
            lines = tx.all(
                f"""SELECT l.line_id FROM farm.inventory_line_versions l JOIN farm.inventory_documents d USING(revision_id)
                JOIN farm.business_records b ON b.current_revision_id=d.revision_id LEFT JOIN farm.management_groups g ON g.group_id=l.recipient_group_id
                LEFT JOIN farm.production_units u ON u.unit_id=l.recipient_unit_id WHERE l.organization_id=%s AND d.document_type='ISSUE'
                AND ((g.group_id IS NOT NULL AND ({gs})) OR (u.unit_id IS NOT NULL AND ({us})))""",
                (tx.org, *gp, *up),
            )
            visible = []
            for row in lines:
                try:
                    visible.append(warehouse.summary(tx, row["line_id"], for_read=True))
                except FarmError as error:
                    if error.status not in {403, 404}:
                        raise
            return items(visible)

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/units/{unit_id}/geometry-versions")
    def geometries(request: Request, organization_id: UUID, unit_id: UUID):
        def get(tx):
            tx.resource("unit", unit_id)
            return items(
                tx.page(
                    """SELECT * FROM farm.unit_geometry_versions WHERE organization_id=%s AND unit_id=%s ORDER BY
version""",
                    (tx.org, unit_id), id_key="version",
                )
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/units/{unit_id}/point-bindings")
    def point_bindings(request: Request, organization_id: UUID, unit_id: UUID):
        def get(tx):
            tx.resource("unit", unit_id)
            return items(
                tx.page(
                    """SELECT * FROM farm.unit_point_bindings WHERE organization_id=%s AND unit_id=%s ORDER BY
valid_from""",
                    (tx.org, unit_id), id_key="binding_id", time_key="valid_from",
                )
            )

        return run(request, organization_id, get)

    @router.post(ORG_PATH + "/units/{unit_id}/geometry-versions")
    @router.post(ORG_PATH + "/units/{unit_id}/geometry")
    def geometry(request: Request, organization_id: UUID, unit_id: UUID, body: m.GeometryCreate):
        def apply(tx):
            tx.admin(structure=True)
            tx.resource("unit", unit_id, True)

            def create():
                old = tx.one(
                    """SELECT max(version) AS version FROM farm.unit_geometry_versions WHERE organization_id=%s AND
 unit_id=%s""",
                    (tx.org, unit_id),
                )
                current = old["version"] or 0
                if current + 1 != body.expected_version:
                    fail("VERSION_CONFLICT", "地理范围已有新版本", 409)
                tx.execute(
                    """UPDATE farm.unit_geometry_versions SET valid_until=%s WHERE organization_id=%s AND
unit_id=%s AND valid_until IS NULL""",
                    (body.valid_from, tx.org, unit_id),
                )
                row = tx.insert(
                    "unit_geometry_versions",
                    {
                        "organization_id": tx.org,
                        "unit_id": unit_id,
                        "version": body.expected_version,
                        "shape": Jsonb(body.polygon),
                        "coordinate_system": body.coordinate_system,
                        "source": body.source,
                        "valid_from": body.valid_from,
                        "accuracy_m": body.accuracy_m,
                        "created_by": tx.actor,
                    },
                )
                photos = tx.all(
                    """SELECT p.*,c.effective_capture_at,c.time_basis,c.location_override
FROM farm.photo_records p JOIN farm.business_records b USING(record_id)
JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
JOIN farm.photo_content_revisions c ON c.revision_id=b.current_revision_id
JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
WHERE p.organization_id=%s AND r.operation<>'VOID' AND a.state='UNASSIGNED' AND a.method='AUTO'""",
                    (tx.org,),
                )
                for photo in photos:
                    media.assign(tx, effective_photo(photo))
                return row

            return tx.command(f"geometry:{unit_id}", body, create)

        return run(request, organization_id, apply, True)

    @router.post(ORG_PATH + "/units/{unit_id}/point-bindings")
    def point_binding(request: Request, organization_id: UUID, unit_id: UUID, body: m.PointBinding):
        def apply(tx):
            tx.admin(structure=True)
            unit = tx.resource("unit", unit_id, True)

            def create():
                point = tx.one(
                    "SELECT * FROM iot.measurement_points WHERE point_id=%s AND station_id=%s",
                    (body.point_id, unit["station_id"]),
                )
                if not point:
                    fail("VALIDATION_FAILED", "测点不属于该基地", 422)
                if tx.one(
                    """SELECT 1 FROM farm.unit_point_bindings WHERE point_id=%s AND (valid_until IS NULL OR
valid_until>%s)""",
                    (body.point_id, body.valid_from),
                ):
                    fail("VERSION_CONFLICT", "测点已有重叠单元绑定", 409)
                return tx.insert(
                    "unit_point_bindings",
                    {
                        "organization_id": tx.org,
                        "station_id": unit["station_id"],
                        "unit_id": unit_id,
                        "point_id": body.point_id,
                        "valid_from": body.valid_from,
                    },
                )

            return tx.command(f"point-binding:{unit_id}", body, create)

        return run(request, organization_id, apply, True)

    @router.get(ORG_PATH + "/templates/{template_id}/versions")
    def template_versions(request: Request, organization_id: UUID, template_id: UUID):
        return run(
            request,
            organization_id,
            lambda tx: items(
                tx.page(
                    "SELECT * FROM farm.form_template_versions WHERE template_id=%s ORDER BY version",
                    (template_id,),
                )
            ),
        )

    @router.post(ORG_PATH + "/templates/{template_id}/versions")
    def template_version(request: Request, organization_id: UUID, template_id: UUID, body: m.TemplateVersion):
        def apply(tx):
            tx.admin(structure=True)

            def create():
                template = tx.one(
                    """UPDATE farm.form_templates SET current_version=current_version+1 WHERE organization_id=%s
AND template_id=%s AND current_version=%s RETURNING *""",
                    (tx.org, template_id, body.expected_version),
                )
                if not template:
                    fail("VERSION_CONFLICT", "模板版本已变化或无权修改平台模板", 409)
                fields = [f.model_dump() for f in body.fields]
                current = tx.one(
                    "SELECT fields FROM farm.form_template_versions WHERE template_id=%s AND version=%s",
                    (template_id, body.expected_version),
                )
                previous_formulas = formulas.configuration(current["fields"]) if current else {}
                next_formulas = formulas.configuration(fields)
                if previous_formulas != next_formulas:
                    tx.require("formulas.configure")
                return tx.insert(
                    "form_template_versions",
                    {
                        "template_id": template_id,
                        "organization_id": tx.org,
                        "version": template["current_version"],
                        "sections": Jsonb(body.sections),
                        "fields": Jsonb(fields),
                        "required_attachments": body.required_attachments,
                        "created_by": tx.actor,
                        "content_hash": digest(fields),
                    },
                )

            return tx.command(f"template-version:{template_id}", body, create)

        return run(request, organization_id, apply, True, 201)

    @router.post(ORG_PATH + "/templates/{template_id}/validate")
    def template_validate(
        request: Request, organization_id: UUID, template_id: UUID, body: m.TemplateValidate
    ):
        return run(
            request,
            organization_id,
            lambda tx: formulas.validate([field.model_dump() for field in body.fields], body.sample_inputs),
        )

    @router.post(ORG_PATH + "/templates/{template_id}/calculate")
    def formula_preview(request: Request, organization_id: UUID, template_id: UUID, body: m.FormulaCalculate):
        return run(request, organization_id, lambda tx: formulas.preview(tx, template_id, body))

    @router.post(ORG_PATH + "/media/upload-tickets")
    def ticket(request: Request, organization_id: UUID, body: m.UploadTicket):
        return run(request, organization_id, lambda tx: media.ticket(tx, body, service), True, 201)

    @router.put(ORG_PATH + "/media/{asset_id}/content")
    async def upload(request: Request, organization_id: UUID, asset_id: UUID):
        actor = service.context(request, organization_id, True)
        allowed = service.run(
            actor,
            organization_id,
            media.may_upload,
        )
        if not allowed:
            fail("SCOPE_FORBIDDEN", "上传对应功能权限已撤销", 403)
        asset = service.run(
            actor,
            organization_id,
            lambda tx: tx.one(
                """SELECT * FROM farm.media_assets WHERE organization_id=%s AND uploaded_by=%s AND asset_id=%s
AND upload_state IN ('PENDING','UPLOADED') AND upload_expires_at>now()""",
                (tx.org, tx.actor, asset_id),
            ),
        )
        if not asset:
            fail("VERSION_CONFLICT", "上传票据不存在、已完成或不可访问", 409)
        service.run(actor, organization_id, lambda tx: media.require_upload(tx, asset=asset))
        if request.headers.get("content-type", "").split(";")[0] != asset["content_type"]:
            fail("VALIDATION_FAILED", "上传类型与票据不同", 422)
        temporary = service.private_storage_root / (str(asset_id) + "." + secrets.token_hex(8) + ".tmp")
        size = 0
        try:
            with temporary.open("xb") as file:
                temporary.chmod(0o600)
                async for chunk in request.stream():
                    size += len(chunk)
                    limit = m.POND_MAP_MAX_BYTES if asset.get("upload_purpose") == "POND_MAP" else media.MAX_BYTES
                    if size > asset["byte_size"] or size > limit:
                        fail("VALIDATION_FAILED", "文件超出声明大小", 422)
                    file.write(chunk)
            if size != asset["byte_size"]:
                fail("VALIDATION_FAILED", "文件大小不完整", 422)
            destination = service.private_storage_root / str(asset_id)
            # 已验证文件绝不覆盖；并发上传同一票据仅接受相同字节。
            if destination.exists():
                if (
                    hashlib.sha256(destination.read_bytes()).digest()
                    != hashlib.sha256(temporary.read_bytes()).digest()
                ):
                    fail("COMMAND_PAYLOAD_CONFLICT", "相同资产上传了不同内容", 409)
                temporary.unlink()
            else:
                import os

                try:
                    os.link(temporary, destination)
                except FileExistsError:
                    if (
                        hashlib.sha256(destination.read_bytes()).digest()
                        != hashlib.sha256(temporary.read_bytes()).digest()
                    ):
                        fail("COMMAND_PAYLOAD_CONFLICT", "并发上传原件不同", 409)
                temporary.unlink()
        finally:
            if temporary.exists():
                temporary.unlink()
        service.run(
            actor,
            organization_id,
            lambda tx: (
                tx.execute(
                    """UPDATE farm.media_assets SET upload_state='UPLOADED' WHERE organization_id=%s AND
asset_id=%s AND uploaded_by=%s AND upload_state IN ('PENDING','UPLOADED')""",
                    (tx.org, asset_id, tx.actor),
                )
                and {}
            ),
        )
        return result(request, {"asset_id": asset_id, "upload_state": "UPLOADED", "byte_size": size})

    @router.post(ORG_PATH + "/media/{asset_id}/complete")
    def complete(request: Request, organization_id: UUID, asset_id: UUID, body: m.MediaComplete):
        return run(request, organization_id, lambda tx: media.complete(tx, asset_id, body, service), True)

    @router.post(ORG_PATH + "/photos")
    def photo_create(request: Request, organization_id: UUID, body: m.PhotoCreate):
        return run(request, organization_id, lambda tx: media.create_photo(tx, body), True, 201)

    @router.get(ORG_PATH + "/photo-assignment-units")
    def photo_assignment_units(request: Request, organization_id: UUID):
        def get(tx):
            tx.membership()
            tx.require("photos.rearchive")
            scope, params = tx.scope_sql("unit", "u")
            rows = tx.page(
                f"""SELECT u.unit_id,u.code,u.name,u.station_id,s.name AS station_name,u.group_id,
                    g.name AS group_name,u.unit_type,u.status,t.business_timezone
                FROM farm.production_units u
                JOIN iot.stations s ON s.station_id=u.station_id AND s.organization_id=u.organization_id
                JOIN farm.management_groups g ON g.group_id=u.group_id AND g.organization_id=u.organization_id
                LEFT JOIN farm.site_settings t ON t.station_id=u.station_id
                    AND t.organization_id=u.organization_id
                WHERE u.organization_id=%s AND ({scope}) ORDER BY u.unit_id""",
                (tx.org, *params), id_key="unit_id",
            )
            fields = {"unit_id", "code", "name", "station_id", "station_name", "group_id", "group_name",
                      "unit_type", "status", "business_timezone"}
            mandatory = fields - {"code", "business_timezone"}
            if any(set(row) != fields or any(row[key] is None for key in mandatory) for row in rows):
                fail("RESPONSE_INVALID", "照片归档塘口选项未完整读取，请重试", 503)
            return items(rows)

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/photo-assignment-options")
    def photo_assignment_options(request: Request, organization_id: UUID, unit_id: UUID):
        def get(tx):
            tx.membership()
            tx.require("photos.rearchive")
            tx.resource("unit", unit_id, True)
            rows = tx.page(
                """SELECT cycle_id,opened_at,closed_at,state FROM farm.unit_cycles
                WHERE organization_id=%s AND unit_id=%s ORDER BY cycle_id""",
                (tx.org, unit_id), id_key="cycle_id",
            )
            fields = {"cycle_id", "opened_at", "closed_at", "state"}
            if any(set(row) != fields or any(row[key] is None for key in fields - {"closed_at"})
                   for row in rows):
                fail("RESPONSE_INVALID", "照片归档轮次选项未完整读取，请重试", 503)
            return items(rows)

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/photos")
    def photos(
        request: Request,
        organization_id: UUID,
        assignment_state: str | None = None,
        unit_id: UUID | None = None,
        category_code: str | None = None,
        capture_from: datetime | None = None,
        capture_to: datetime | None = None,
        capture_date: str | None = None,
        station_id: UUID | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        q: str | None = None,
    ):
        states = media.assignment_states(assignment_state)
        capture_date = photo_dates.validate_filter(capture_date)
        if category_code and category_code not in {"NORMAL", "ABNORMAL", "FEED", "MORTALITY", "OTHER"}:
            fail("VALIDATION_FAILED", "照片类别无效", 422)
        if any(value and value.tzinfo is None for value in [capture_from, capture_to]):
            fail("VALIDATION_FAILED", "照片日期筛选必须含时区", 422)
        if capture_from and capture_to and capture_from > capture_to:
            fail("VALIDATION_FAILED", "照片日期范围无效", 422)

        def get(tx):
            tx.require("photos.read")
            extra, chosen = narrow(
                ("a.unit_id IN (SELECT su.unit_id FROM farm.production_units su WHERE su.station_id=%s)", station_id),
                *day_range("fd.capture_local_date", date_from, date_to),
                ("""(c.note ILIKE %s OR EXISTS(SELECT 1 FROM farm.production_units nu WHERE nu.unit_id=a.unit_id
                    AND nu.name ILIKE %s))""", *like(q, 2)),
            )
            rows = tx.listing(
                f"""SELECT p.photo_id,b.created_at,c.effective_capture_at AS capture_at FROM farm.photo_records p
                JOIN farm.business_records b USING(record_id)
                JOIN farm.photo_content_revisions c ON c.revision_id=b.current_revision_id
                JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
                LEFT JOIN farm.photo_capture_date_revisions fd ON fd.capture_date_id=p.current_capture_date_id
                WHERE p.organization_id=%s AND (%s::text[] IS NULL OR a.state=ANY(%s::text[]))
                AND (%s::uuid IS NULL OR a.unit_id=%s) AND (%s::text IS NULL OR c.category_code=%s)
                AND (%s::timestamptz IS NULL OR c.effective_capture_at>=%s)
                AND (%s::timestamptz IS NULL OR c.effective_capture_at<=%s)
                AND (%s::text IS NULL OR (%s='UNKNOWN' AND fd.capture_local_date IS NULL)
                  OR fd.capture_local_date::text=%s){extra}
                ORDER BY p.capture_at DESC NULLS LAST LIMIT 200""",
                (
                    tx.org,
                    states,
                    states,
                    unit_id,
                    unit_id,
                    category_code,
                    category_code,
                    capture_from,
                    capture_from,
                    capture_to,
                    capture_to,
                    capture_date,
                    capture_date,
                    capture_date,
                    *chosen,
                ),
                id_key="photo_id",
                default="-created_at",
                sorts={"created_at": "created_at", "capture_at": "capture_at"},
            )
            response = items(rows)
            response["items"] = [tx.photo(row["photo_id"]) for row in rows]
            if "total" in response:
                return response  # 按页码取的界面自己有塘口和日期筛选，不用每翻一页都带两份全量选项
            options = tx.all(
                """SELECT DISTINCT u.unit_id,u.name FROM farm.photo_records p
                JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
                JOIN farm.production_units u ON u.unit_id=a.unit_id WHERE p.organization_id=%s
                ORDER BY u.name,u.unit_id LIMIT 10001""",
                (tx.org,),
            )
            if len(options) > 10000:
                fail("PHOTO_DIRECTORY_TOO_LARGE", "照片归属目录超过上限，请联系管理员", 422)
            response["unit_options"] = options
            dates = tx.all(
                """SELECT DISTINCT fd.capture_local_date FROM farm.photo_records p
                JOIN farm.photo_content_revisions c ON c.revision_id=(SELECT current_revision_id FROM farm.business_records WHERE record_id=p.record_id)
                JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
                LEFT JOIN farm.photo_capture_date_revisions fd ON fd.capture_date_id=p.current_capture_date_id
                WHERE p.organization_id=%s AND (%s::text[] IS NULL OR a.state=ANY(%s::text[]))
                AND (%s::uuid IS NULL OR a.unit_id=%s) AND (%s::text IS NULL OR c.category_code=%s)
                ORDER BY fd.capture_local_date DESC NULLS LAST LIMIT 10001""",
                (tx.org, states, states, unit_id, unit_id, category_code, category_code),
            )
            if len(dates) > 10000:
                fail("PHOTO_DATE_DIRECTORY_TOO_LARGE", "拍摄日期超过目录上限，请按单元缩小范围", 422)
            response["date_options"] = [
                {
                    "date": day["capture_local_date"].isoformat() if day["capture_local_date"] else "UNKNOWN",
                    "name": day["capture_local_date"].isoformat()
                    if day["capture_local_date"]
                    else "未知拍摄日期",
                }
                for day in dates
            ]
            return response

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/photos/{photo_id}")
    def photo(request: Request, organization_id: UUID, photo_id: UUID):
        def get(tx):
            p = tx.photo(photo_id)
            p["batch_contexts"] = []
            if p.get("unit_id") and "production.read" in tx.permissions():
                scope, params = tx.scope_sql("unit", "u")
                p["batch_contexts"] = tx.all(
                    f"""SELECT c.* FROM farm.photo_batch_contexts c
                    JOIN farm.production_units u ON u.organization_id=c.organization_id AND u.unit_id=%s
                    WHERE c.organization_id=%s AND c.assignment_id=%s AND ({scope})""",
                    (p["unit_id"], tx.org, p["current_assignment_id"], *params),
                )
            p["allowed_actions"] = [
                action
                for action in ["CORRECT", "VOID"]
                if p["operation"] != "VOID" and "photos." + action.lower() in tx.permissions()
            ]
            return p

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/photos/{photo_id}/capture-date-history")
    def photo_capture_date_history(request: Request, organization_id: UUID, photo_id: UUID):
        def get(tx):
            tx.photo(photo_id)
            return items(
                tx.page(
                    "SELECT * FROM farm.photo_capture_date_revisions WHERE organization_id=%s AND photo_id=%s ORDER BY date_version LIMIT 200",
                    (tx.org, photo_id),
                    id_key="capture_date_id",
                )
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/photos/{photo_id}/content-history")
    def photo_content_history(request: Request, organization_id: UUID, photo_id: UUID):
        def get(tx):
            tx.photo(photo_id)
            return items(
                tx.page(
                    """SELECT c.*,r.record_id,r.revision_no,r.operation,r.reason,r.submitted_by,r.received_at FROM
farm.photo_content_revisions c JOIN farm.record_revisions r USING(revision_id) WHERE
c.organization_id=%s AND c.photo_id=%s ORDER BY r.revision_no""",
                    (tx.org, photo_id),
                )
            )

        return run(request, organization_id, get)

    @router.get(ORG_PATH + "/photos/{photo_id}/assignment-history")
    def photo_history(request: Request, organization_id: UUID, photo_id: UUID):
        def get(tx):
            tx.photo(photo_id)
            return items(
                tx.page(
                    """SELECT * FROM farm.photo_assignment_revisions WHERE organization_id=%s AND photo_id=%s ORDER
 BY assignment_version""",
                    (tx.org, photo_id),
                )
            )

        return run(request, organization_id, get)

    @router.post(ORG_PATH + "/photos/{photo_id}/corrections")
    def photo_correct(request: Request, organization_id: UUID, photo_id: UUID, body: m.PhotoCorrection):
        return run(request, organization_id, lambda tx: media.correct_photo(tx, photo_id, body), True)

    @router.post(ORG_PATH + "/photos/{photo_id}/voids")
    def photo_void(request: Request, organization_id: UUID, photo_id: UUID, body: m.Void):
        def apply(tx):
            return service.void(tx, tx.photo(photo_id)["record_id"], body)

        return run(request, organization_id, apply, True)

    @router.post(ORG_PATH + "/media/{asset_id}/access-url")
    def access_url(request: Request, organization_id: UUID, asset_id: UUID, body: AccessPurpose):
        actor = service.context(request, organization_id, True)
        service.run(actor, organization_id, lambda tx: media.asset_access(tx, asset_id, purpose=body.purpose))
        if actor.get("admin_user_id") and not actor.get("admin_session_id"):
            fail("AUTH_REQUIRED", "电脑端下载必须使用当前登录", 401)
        if not actor.get("admin_user_id") and not actor.get("session_id"):
            fail("AUTH_REQUIRED", "文件访问必须关联当前有效会话", 401)
        claims = {
            "asset": str(asset_id),
            "purpose": body.purpose,
            "org": str(organization_id),
            "actor": str(actor["user_id"]),
            "session": str(actor["session_id"]) if actor.get("session_id") else None,
            "admin_user_id": str(actor["admin_user_id"]) if actor.get("admin_user_id") else None,
            "admin_session_id": str(actor["admin_session_id"]) if actor.get("admin_session_id") else None,
            "exp": int(time.time()) + 120,
        }
        encoded = json.dumps(claims, separators=(",", ":")).encode().hex()
        signature = hmac.new(signing_key, encoded.encode(), hashlib.sha256).hexdigest()
        url = f"{PREFIX}/organizations/{organization_id}/media/{asset_id}/download"
        return result(
            request, {
                "url": url, "access_url": url,
                "headers": {"X-Farm-Media-Grant": f"{encoded}.{signature}"},
                "expires_at": datetime.fromtimestamp(claims["exp"], UTC),
            },
        )

    @router.get(ORG_PATH + "/media/{asset_id}/download")
    def download(request: Request, organization_id: UUID, asset_id: UUID):
        actor = service.context(request, organization_id)
        try:
            token = request.headers.get("X-Farm-Media-Grant", "")
            if not token or len(token) > 4096:
                fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)
            encoded, signature = token.split(".")
            if not hmac.compare_digest(
                signature, hmac.new(signing_key, encoded.encode(), hashlib.sha256).hexdigest()
            ):
                fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)
            claims = json.loads(bytes.fromhex(encoded))
            if type(claims["exp"]) is not int:
                fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)
            if claims["exp"] <= time.time():
                fail("MEDIA_ACCESS_EXPIRED", "文件访问授权已过期，请重新读取", 410)
            if (claims["org"] != str(organization_id) or claims["asset"] != str(asset_id)
                    or claims["actor"] != str(actor["user_id"])):
                fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)
            if claims.get("admin_user_id"):
                if (
                    str(actor.get("admin_user_id")) != str(claims["admin_user_id"])
                    or str(actor.get("admin_session_id")) != str(claims.get("admin_session_id"))
                    or not actor.get("admin_session_id")
                    or claims.get("session") is not None
                ):
                    fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)
            elif (actor.get("admin_user_id") or not actor.get("session_id")
                  or str(actor["session_id"]) != str(claims.get("session"))
                  or claims.get("admin_session_id") is not None):
                fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)

            def read(tx):
                tx.membership()
                if claims.get("session") and not tx.one(
                    "SELECT 1 FROM farm.app_sessions s JOIN farm.business_users u USING(user_id) WHERE s.session_id=%s AND s.user_id=%s AND s.organization_id=%s AND s.revoked_at IS NULL AND s.expires_at>now() AND u.status='ACTIVE'",
                    (claims["session"], tx.actor, tx.org),
                ):
                    fail("AUTH_REQUIRED", "会话已撤销", 401)
                purpose = claims.get("purpose", "VIEW")
                return media.asset_access(tx, asset_id, purpose=purpose)

            asset = service.run(actor, organization_id, read)
            path = service.private_storage_root / str(asset_id)
            if asset.get("upload_purpose") in {"CAMERA_PHOTO", "CAMERA_THUMB", "CAMERA_PREVIEW"}:
                path = camera_section.photo_path(service.camera_storage_root, asset_id)
            if asset.get("upload_purpose") == "REPORT_STANDARD_SOURCE":
                from .quality_standard_source import original_bytes

                return Response(original_bytes(path, asset), media_type="application/pdf", headers={
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                })
            if not path.is_file():
                fail()
            return FileResponse(
                path,
                media_type=asset["content_type"],
                headers={
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                },
            )
        except (ValueError, KeyError, TypeError):
            fail("MEDIA_ACCESS_INVALID", "文件访问授权无效，请重新读取", 403)

    @router.get("/media/private/{token}")
    def retired_media_link(request: Request, token: str):
        fail("MEDIA_LINK_RETIRED", "文件访问方式已更新，请重新打开", 410)

    def job_create(kind, model):
        def endpoint(request: Request, organization_id: UUID, body, background_tasks: BackgroundTasks):
            actor = service.context(request, organization_id, True)
            job = service.run(actor, organization_id, lambda tx: media.job_create(tx, body, kind, service))
            if job["state"] == "QUEUED":
                background_tasks.add_task(
                    media.execute_job, service, actor, str(organization_id), job["job_id"], kind
                )
            return result(request, job, 202)

        endpoint.__annotations__["body"] = model
        return endpoint

    def job_read(kind, request, organization_id, background_tasks, job_id=None):
        pending = []

        def read(tx):
            media.expire_interrupted_jobs(tx, kind, job_id)
            if job_id is None:
                extra, chosen = narrow(("state=%s", request.query_params.get("state") or None))
                page = items(tx.listing(
                    f"SELECT * FROM farm.{kind}_jobs WHERE organization_id=%s AND created_by=%s{extra} "
                    "ORDER BY created_at DESC LIMIT 200",
                    (tx.org, tx.actor, *chosen), id_key="job_id", default="-created_at",
                    sorts={"created_at": "created_at"},
                ))
                pending[:] = [row["job_id"] for row in page["items"] if row["state"] == "QUEUED"][:3]
                return page
            row = tx.one(
                f"SELECT * FROM farm.{kind}_jobs WHERE organization_id=%s AND created_by=%s AND job_id=%s",
                (tx.org, tx.actor, job_id),
            )
            if not row:
                fail()
            pending[:] = [row["job_id"]] if row["state"] == "QUEUED" else []
            return row

        response = run(request, organization_id, read)
        if pending:
            actor = service.context(request, organization_id)
            for pending_id in pending:
                background_tasks.add_task(media.execute_job, service, actor, str(organization_id), pending_id, kind)
        return response

    def jobs_get(kind):
        def endpoint(request: Request, organization_id: UUID, background_tasks: BackgroundTasks):
            return job_read(kind, request, organization_id, background_tasks)
        return endpoint

    def job_get(kind):
        def endpoint(request: Request, organization_id: UUID, job_id: UUID, background_tasks: BackgroundTasks):
            return job_read(kind, request, organization_id, background_tasks, job_id)
        return endpoint

    for kind, model in [("document", m.DocumentJob), ("counting", m.CountingJob)]:
        router.add_api_route(ORG_PATH + f"/{kind}-jobs", job_create(kind, model), methods=["POST"])
        router.add_api_route(ORG_PATH + f"/{kind}-jobs", jobs_get(kind), methods=["GET"])
        router.add_api_route(ORG_PATH + f"/{kind}-jobs" + "/{job_id}", job_get(kind), methods=["GET"])

    @router.get(ORG_PATH + "/sync/receipts/{command_id}")
    def receipt(request: Request, organization_id: UUID, command_id: UUID):
        def get(tx):
            row = tx.one(
                """SELECT receipt_id,response,committed_at,route_key FROM farm.command_receipts WHERE organization_id=%s
AND actor_id=%s AND client_command_id=%s AND scope_kind='COMPANY'""",
                (tx.org, tx.actor, command_id),
            )
            if not row:
                fail()
            if row.get("route_key", "").startswith("alert-drill-step:"):
                # 本地演练执行回执只供私有runner重放，公共sync不暴露其上下文。
                fail()
            authorize_command_receipt(tx, row.get('route_key', ''), row['response'])
            if row.get("route_key", "").startswith("collection:configuration_import:"):
                from .collection_configuration import authorize_import_receipt

                factory = service.collection_configuration_factory
                authorize_import_receipt(
                    tx, row["response"], row["route_key"], factory(request) if callable(factory) else None,
                )
            elif row.get("route_key", "").startswith("collection:"):
                from .collection_service import authorize_receipt

                authorize_receipt(tx, row["response"], row["route_key"])
            own_production_action = (
                row.get("route_key") == "production/events"
                and "production.read" not in tx.permissions()
            )
            own_inventory_action = (
                row.get("route_key") in {"inventory/documents", "material-allocations"}
                and "inventory.read" not in tx.permissions()
            )
            for record in tx.all(
                "SELECT record_id FROM farm.command_records WHERE receipt_id=%s ORDER BY position",
                (row["receipt_id"],),
            ):
                # 本人操作回执沿原动作、提交者及资源范围核对，不开放完整业务详情。
                tx.record(record["record_id"], edit=own_production_action or own_inventory_action)
            return {**row["response"], "replayed": True}

        # 装在基地上的盒子，登记的单元平时看不到
        return run(request, organization_id, lambda tx: tx.with_base_units(get))

    @router.get(ORG_PATH + "/sync/changes")
    def changes(request: Request, organization_id: UUID):
        return run(
            request,
            organization_id,
            lambda tx: {"snapshot_required": True, "bootstrap": service.bootstrap(tx), "cursor": None},
        )

    def iot_get(kind):
        def endpoint(request: Request, organization_id: UUID, unit_id: UUID):
            actor = service.context(request, organization_id)
            unit = service.run(actor, organization_id, lambda tx: tx.resource("unit", unit_id))
            if service.iot_reader is None:
                fail("IOT_READ_UNAVAILABLE", "物联网读取适配尚未配置", 503)
            return result(
                request,
                service.iot_reader(actor, str(organization_id), unit, kind, dict(request.query_params)),
            )

        return endpoint

    for suffix, kind in [
        ("iot/snapshot", "snapshot"),
        ("iot/channels", "history_channels"),
        ("iot/series", "series"),
        ("alerts", "alerts"),
        ("advice", "advice"),
        ("water-monitor", "water_monitor"),
    ]:
        router.add_api_route(ORG_PATH + "/units/{unit_id}/" + suffix, iot_get(kind), methods=["GET"])

    @router.get(ORG_PATH + "/stations/{station_id}/alerts")
    def station_alerts(request: Request, organization_id: UUID, station_id: UUID):
        actor = service.context(request, organization_id)
        service.run(actor, organization_id, lambda tx: tx.resource("station", station_id))
        if service.iot_reader is None:
            fail("IOT_READ_UNAVAILABLE", "物联网读取适配尚未配置", 503)
        return result(
            request,
            service.iot_reader(
                actor,
                str(organization_id),
                None,
                "station_alerts",
                {**dict(request.query_params), "station_id": str(station_id)},
            ),
        )

    @router.get(ORG_PATH + "/stations/{station_id}/water-monitor")
    def station_water_monitor(request: Request, organization_id: UUID, station_id: UUID):
        actor = service.context(request, organization_id)
        service.run(actor, organization_id, lambda tx: tx.resource("station", station_id))
        if service.iot_reader is None:
            fail("IOT_READ_UNAVAILABLE", "物联网读取适配尚未配置", 503)
        return result(
            request,
            service.iot_reader(
                actor,
                str(organization_id),
                None,
                "station_water_monitor",
                {**dict(request.query_params), "station_id": str(station_id)},
            ),
        )

    @router.get(ORG_PATH + "/knowledge")
    def knowledge(request: Request, organization_id: UUID):
        actor = service.context(request, organization_id)
        if service.iot_reader is None:
            fail("IOT_READ_UNAVAILABLE", "知识读取适配尚未配置", 503)
        return result(
            request,
            service.iot_reader(actor, str(organization_id), None, "knowledge", dict(request.query_params)),
        )

    @router.get(ORG_PATH + "/knowledge/pathogen-media/{filename}")
    def knowledge_pathogen_media(request: Request, organization_id: UUID, filename: str):
        # 与 /knowledge 同一登录与权限（route_permission 按 knowledge 资源取 iot.knowledge.read）
        service.context(request, organization_id)
        from huahai_iot_admin.pathogen_guide import media_path

        path = media_path(filename)
        if path is None:
            fail("RESOURCE_NOT_FOUND", "图片不存在", 404)
        return FileResponse(path, media_type="image/webp", headers={
            "Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff",
        })

    # ---- 品种病虫害知识：与 /knowledge 同为 iot.knowledge.read（route_permission 按 knowledge 资源判定），不限公司类型
    @router.get(ORG_PATH + "/knowledge/species")
    def knowledge_species(request: Request, organization_id: UUID):
        from huahai_iot_admin import species_knowledge

        def load(tx):
            # 开关读取出错已在 enabled 里按关闭处理；串行化冲突照常抛出，不被下面的兜底吞掉
            detail_enabled = drug_detail_switch.enabled(tx)
            try:
                items = species_knowledge.species_list()
            except Exception:
                log.warning("品种知识列表组装失败", exc_info=True)
                fail("KNOWLEDGE_UNAVAILABLE", "品种知识暂不可用", 503)
            return {"detail_enabled": detail_enabled, "items": items}

        return run(request, organization_id, load)

    @router.get(ORG_PATH + "/knowledge/species/{key}")
    def knowledge_species_detail(request: Request, organization_id: UUID, key: str):
        from huahai_iot_admin import species_knowledge

        def load(tx):
            detail_enabled = drug_detail_switch.enabled(tx)
            try:
                return species_knowledge.build(key, detail_enabled)
            except species_knowledge.UnknownSpecies:
                # 未知品种、fish、资料里没有的品种：一律 404，不回显 key 或文件路径
                fail("RESOURCE_NOT_FOUND", "品种不存在", 404)
            except Exception:
                log.warning("品种知识组装失败", exc_info=True)
                fail("KNOWLEDGE_UNAVAILABLE", "品种知识暂不可用", 503)

        return run(request, organization_id, load)

    from . import alert_retired

    alert_retired.install(router, service, result, ORG_PATH)

    from .pond_map_api import install as install_pond_maps

    install_pond_maps(router, run, service)
    from .kb_recognition_api import install as install_kb_recognition

    install_kb_recognition(router, service, result)
    from .collection_api import install as install_collection

    install_collection(router, run, service, result)
    from .quality_report_api import install as install_quality_reports

    install_quality_reports(router, run, service)
    from .ai_report_company_api import install as install_company_ai_reports

    install_company_ai_reports(router, run, service)  # 养殖公司查看公司版承保基地 AI 分析报告
    from .ai_membership_api import install as install_ai_membership

    install_ai_membership(router, run, service)  # 公司侧“AI 会员”：概况给成员，办理只给最高权限
    from .koi_monthly_api import install as install_koi_monthly_reports

    install_koi_monthly_reports(router, run, service)  # 锦鲤月度养殖报告列表（文件走通用 media 接口）
    from .location import install_location_routes
    install_location_routes(router, service, result)
    from .qr_login import install as install_qr_login

    install_qr_login(router, service, result)
    from .login_records import install as install_login_records

    install_login_records(router, service, result)
    from .screen_accounts import install as install_screen_accounts

    install_screen_accounts(router, run)  # 办公室大屏幕账号（迁移 022）
    app.include_router(router)
    app.state.farm_service = service
    return app


def create_farm_app(connect_factory, *, private_storage_root, **kwargs):
    from .repository import PostgresFarmRepository

    service = FarmService(
        PostgresFarmRepository(connect_factory), private_storage_root=private_storage_root, **kwargs
    )
    return install_farm_routes(FastAPI(title="华海农户本地业务接口"), service=service)
