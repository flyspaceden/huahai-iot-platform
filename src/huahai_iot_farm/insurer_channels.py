"""保险公司查看接口：预警提醒渠道（第 4 期 Task 3）。经 insurer_api.Ctx 取身份。

保险人员只有身份级会话；开关、服务号绑定、小程序订阅额度全部经 076 的“保险人员自己用的函数”读写
（平台级的表，不进养殖公司名下的 alert_channel_bindings / pond_alert_subscriptions）。
- 每条路由先 ctx.who(request)（不是保险人员 404）；
- 带 as_insurer 的预览请求一律 404（预览不看、也不改个人设置）；
- 小程序通道是否可用、模板编号取 service.alert_notification_provider（同 alert_notifications.read_config）；
  服务号是否可用取 service.oa_binding.enabled（已经过 reconcile）。"""

from __future__ import annotations

import json
from urllib.parse import urlencode

from fastapi import Request
from pydantic import Field

from .alert_notifications import SubscriptionSave
from .models import Input
from .repository import fail

PREFIX = "/api/iot/farm/v1"
BASE = "/insurer/me/alert-channels"


class AlertPushPatch(Input):
    alert_push: bool = Field(strict=True)


def _me(ctx, request, write=False):
    actor, insurer, _units = ctx.who(request, write=write)
    if "as_insurer" in request.query_params:
        fail()  # 预览不看个人设置，写请求同样不放行
    if actor.get("insurer_display") is True:
        fail()  # 大屏幕账号不是人：没有提醒开关、服务号绑定和订阅
    return actor, insurer


def _miniapp(service):
    """(小程序 AppID, [模板编号])；没配置时 (None, [])。"""
    provider = getattr(service, "alert_notification_provider", None)
    if provider is None:
        return None, []
    return provider.appid, [provider.template_id]


def _channels(service, tx):
    """Channels {alert_push, oa:{available, bound, subscribed, bound_at},
    miniapp:{available, template_ids, remaining}}。"""
    appid, templates = _miniapp(service)
    raw = tx.one("SELECT farm.insurer_my_channels(%s,%s) AS c", (appid, templates or None))["c"]
    oa = raw["oa"]
    return {
        "alert_push": raw["alert_push"],
        "oa": {
            "available": bool(service.oa_binding.enabled),
            "bound": oa["bound"],
            "subscribed": oa["subscribed"],
            "bound_at": oa["bound_at"],
        },
        "miniapp": {
            "available": appid is not None,
            "template_ids": templates,
            "remaining": raw["miniapp_remaining"] if appid is not None else 0,
        },
    }


def install(router, ctx):
    service = ctx.service

    def respond(request, actor, write=None):
        """write(tx) 先执行（调写函数），再在同一事务里按配置的模板取 Channels。"""

        def operation(tx):
            if write is not None:
                write(tx)
            return _channels(service, tx)

        return ctx.result(request, service.run(actor, None, operation))

    @router.get(BASE)
    def insurer_alert_channels(request: Request):
        actor, _insurer = _me(ctx, request)
        return respond(request, actor)

    @router.patch("/insurer/me")
    def insurer_set_alert_push(request: Request, body: AlertPushPatch):
        actor, _insurer = _me(ctx, request, write=True)
        def write(tx):
            tx.one("SELECT farm.insurer_set_alert_push(%s) AS r", (body.alert_push,))

        return respond(request, actor, write)

    @router.post(BASE + "/wechat-oa/bind-token")
    def insurer_oa_bind_token(request: Request):
        actor, insurer = _me(ctx, request, write=True)
        oa = service.oa_binding
        if not oa.enabled:
            fail("OA_UNAVAILABLE", "服务号提醒未开通", 409)
        token = oa.issue_insurer(actor["user_id"], insurer["insurer_id"])
        return ctx.result(request, {"url": oa.origin() + PREFIX + "/oa/bind?" + urlencode({"token": token})})

    @router.delete(BASE + "/wechat-oa")
    def insurer_oa_unbind(request: Request):
        actor, _insurer = _me(ctx, request, write=True)
        return respond(request, actor, lambda tx: tx.one("SELECT farm.insurer_oa_unbind() AS r"))

    @router.post("/insurer/me/alert-subscriptions")
    def insurer_alert_subscription(request: Request, body: SubscriptionSave):
        actor, _insurer = _me(ctx, request, write=True)
        appid, templates = _miniapp(service)
        if appid is None:
            fail("ALERT_NOTIFICATION_NOT_CONFIGURED", "微信预警模板尚未配置", 503)
        if set(body.template_results) != set(templates):
            fail("VALIDATION_FAILED", "订阅模板与当前配置不一致", 422)

        def save(tx):
            tx.one(
                "SELECT farm.insurer_save_subscription(%s,%s,%s::jsonb) AS r",
                (body.client_command_id, appid, json.dumps(body.template_results)),
            )

        return respond(request, actor, save)
