"""个人提醒开关与微信发件；供应商接收不代表用户已读，超时不盲目重发。"""

from __future__ import annotations

import json
import os
import re
import stat
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator

from huahai_iot.controlled_https_proxy import controlled_https_proxy_handler

from . import nutrient_risk
from .alert_presentation import authorized_units, location_label
from .models import Command
from .pond_alerts import instant
from .repository import FarmError, digest, fail
from .wechat_auth import _NoRedirect, _text


class SubscriptionSave(Command):
    template_results: dict[str, str] = Field(min_length=1, max_length=3)

    @field_validator("template_results")
    @classmethod
    def valid_results(cls, value):
        if any(
            not _text(key, 200) or result not in {"accept", "reject", "ban", "filter"}
            for key, result in value.items()
        ):
            raise ValueError("订阅授权结果无效")
        return value


class AlertMute(Command):
    notification_generation: int = Field(ge=1, strict=True)


def read_config(tx, provider):
    tx.require("iot.alerts.read")
    if provider is None:
        return {
            "state": "NOT_CONFIGURED",
            "mode": "SUBSCRIBE",
            "template_ids": [],
            "reason": "微信预警模板尚未配置",
            "delivery_is_read_receipt": False,
        }
    return {
        "state": "AVAILABLE",
        "mode": "SUBSCRIBE",
        "template_ids": [provider.template_id],
        "reason": "微信授权一次可发送一条通知",
        "delivery_is_read_receipt": False,
    }


def save_subscription(tx, body, provider):
    read_config(tx, provider)
    if provider is None:
        fail("ALERT_NOTIFICATION_NOT_CONFIGURED", "微信预警模板尚未配置", 503)
    if set(body.template_results) != {provider.template_id}:
        fail("VALIDATION_FAILED", "订阅模板与当前配置不一致", 422)
    identity = tx.one(
        "SELECT identity_id FROM farm.wechat_identities WHERE user_id=%s AND appid=%s",
        (tx.actor, provider.appid),
    )
    if not identity:
        fail("WECHAT_IDENTITY_REQUIRED", "请使用本小程序微信账号登录后订阅", 409)

    def save():
        for template, result in body.template_results.items():
            tx.execute(
                "INSERT INTO farm.pond_alert_subscriptions"
                "(grant_id,organization_id,user_id,appid,template_id,result,available) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (
                    body.client_command_id,
                    tx.org,
                    tx.actor,
                    provider.appid,
                    template,
                    result,
                    result == "accept",
                ),
            )
            if result in {"reject", "ban"}:
                tx.execute(
                    "UPDATE farm.pond_alert_subscriptions SET available=false "
                    "WHERE organization_id=%s AND user_id=%s AND template_id=%s",
                    (tx.org, tx.actor, template),
                )
        return {
            "saved": True,
            "source": "CLIENT_REPORTED",
            "template_results": body.template_results,
            "message": "授权结果已记录，实际发送仍由微信校验",
        }

    return tx.command("alert-subscription", body, save)


def decorate_center(tx, value):
    rows = tx.all(
        "SELECT event_id,notification_generation FROM farm.pond_alert_mutes "
        "WHERE organization_id=%s AND user_id=%s",
        (tx.org, tx.actor),
    )
    muted = {str(row["event_id"]): row["notification_generation"] for row in rows}
    return {
        **value,
        "items": [
            {**row, "muted": muted.get(str(row["alert_id"])) == row["notification_generation"]}
            for row in value.get("items", [])
        ],
    }


def mute(tx, event_id, body):
    tx.require("iot.alerts.read")
    event = tx.one(
        "SELECT * FROM farm.pond_alert_events WHERE organization_id=%s AND event_id=%s FOR UPDATE",
        (tx.org, event_id),
    )
    if not event:
        fail()
    tx.resource("unit", event["unit_id"])
    if event["notification_generation"] != body.notification_generation:
        fail("VERSION_CONFLICT", "预警已升级，请重新查看", 409)

    def save():
        tx.execute(
            "INSERT INTO farm.pond_alert_mutes(organization_id,event_id,user_id,notification_generation) "
            "VALUES(%s,%s,%s,%s) ON CONFLICT(organization_id,event_id,user_id) DO UPDATE "
            "SET notification_generation=excluded.notification_generation,created_at=now()",
            (tx.org, event_id, tx.actor, body.notification_generation),
        )
        return {
            "alert_id": str(event_id),
            "notification_generation": body.notification_generation,
            "muted": True,
            "risk_status": event["status"],
        }

    return tx.command("alert-mute:" + str(event_id), body, save)


class WechatDeliveryError(Exception):
    def __init__(self, reason, *, unknown=False, retryable=False):
        self.reason, self.unknown, self.retryable = reason, unknown, retryable
        super().__init__(reason)


def _post_json(url, payload):
    request = Request(
        url,
        json.dumps(payload, ensure_ascii=False).encode(),
        {"Content-Type": "application/json", "Accept": "application/json"},
    )
    with build_opener(controlled_https_proxy_handler(), _NoRedirect()).open(request, timeout=8) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("响应过大")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("响应无效")
    return value


class WechatAlertProvider:
    """仅普通订阅；设备长期/语音能力未获准时不伪造设备票据或授权。"""

    def __init__(
        self, *, appid, app_secret, template_id, field_map, transport=None, miniprogram_state="developer"
    ):
        if not isinstance(appid, str) or not re.fullmatch(r"wx[0-9a-f]{16}", appid):
            raise ValueError("微信AppID无效")
        if not _text(app_secret, 256) or not _text(template_id, 200):
            raise ValueError("微信通知凭据或模板无效")
        allowed = {"location", "type_label", "value", "time"}
        if (
            not isinstance(field_map, dict)
            or not {"location", "type_label"} <= set(field_map)
            or not set(field_map) <= allowed
            or any(
                not isinstance(key, str) or not re.fullmatch(r"(?:thing|time)\d{1,3}", key)
                for key in field_map.values()
            )
            or len(set(field_map.values())) != len(field_map)
        ):
            raise ValueError("通知模板必须明确映射位置和预警类型")
        if any((name == "time") != key.startswith("time") for name, key in field_map.items()):
            raise ValueError("模板字段类型与预警内容不符")
        if miniprogram_state not in {"developer", "trial", "formal"}:
            raise ValueError("小程序通知环境无效")
        self.appid, self.template_id = appid, template_id
        self._secret, self.field_map = app_secret, dict(field_map)
        self._transport = transport or _post_json
        self._token, self._expires = None, 0
        self._lock, self.miniprogram_state = Lock(), miniprogram_state

    def _access_token(self):
        with self._lock:
            if self._token and monotonic() < self._expires:
                return self._token
            try:
                value = self._transport(
                    "https://api.weixin.qq.com/cgi-bin/stable_token",
                    {
                        "grant_type": "client_credential",
                        "appid": self.appid,
                        "secret": self._secret,
                        "force_refresh": False,
                    },
                )
                token, duration = value.get("access_token"), value.get("expires_in")
                if not _text(token, 2048) or type(duration) is not int or not 120 <= duration <= 86400:
                    raise ValueError("无效令牌")
            except Exception:
                raise WechatDeliveryError("TOKEN_UNAVAILABLE", retryable=True) from None
            self._token, self._expires = token, monotonic() + duration - 60
            return token

    def send(self, *, openid, event):
        forecast = (event.get("source_type") == "WEATHER_FORECAST" and event.get("alert_type") == "FORECAST"
                    and bool(event.get("evidence", {}).get("source_versions"))
                    and bool(event.get("evidence", {}).get("_company_rule_hash")))
        if event.get("test_only") is not False or not (event.get("source_type") == "DEVICE" or forecast):
            raise WechatDeliveryError("TEST_OR_UNVERIFIED_SOURCE_BLOCKED")
        if not _text(openid, 200):
            raise WechatDeliveryError("IDENTITY_UNAVAILABLE")
        try:
            at = datetime.fromisoformat(str(event["triggered_at"]).replace("Z", "+00:00"))
            if at.tzinfo is None:
                raise ValueError("无时区")
            values = {
                **event,
                "location": event.get("location_label")
                or location_label(event, event.get("show_base_name") is not False),
                "time": at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M"),
                "value": str(event.get("value") if event.get("value") is not None else "间接风险，查看原因" if nutrient_risk.event_assessment(event) else "暂无有效读数"),
            }
            unit_id, organization_id = UUID(str(event["unit_id"])), UUID(str(event["organization_id"]))
            page_query = {
                "unit_id": str(unit_id), "organization_id": str(organization_id), "alert_status": "ALL",
            }
            alert_id = event.get("alert_id", event.get("event_id"))
            if alert_id is not None:
                page_query["alert_id"] = str(UUID(str(alert_id)))
            data = {
                key: {"value": _template_value(name, values[name], event)}
                for name, key in self.field_map.items()
            }
        except (ValueError, KeyError, TypeError):
            raise WechatDeliveryError("INVALID_EVENT") from None
        return self._post_template(openid, data, "pages/aiDetection/index?" + urlencode(page_query))

    def send_message(self, *, openid, values, page):
        """新预警通知用：values 按字段名（location/type_label/value/time）给出已排好的文字。"""
        if not _text(openid, 200):
            raise WechatDeliveryError("IDENTITY_UNAVAILABLE")
        if not isinstance(page, str) or not 1 <= len(page) <= 512:
            raise WechatDeliveryError("INVALID_EVENT")
        try:
            data = {
                key: {"value": _clip(name, str(values[name]))} for name, key in self.field_map.items()
            }
        except (KeyError, TypeError):
            raise WechatDeliveryError("INVALID_EVENT") from None
        return self._post_template(openid, data, page)

    def _post_template(self, openid, data, page):
        token = self._access_token()
        payload = {
            "touser": openid,
            "template_id": self.template_id,
            "data": data,
            "page": page,
            "miniprogram_state": self.miniprogram_state,
            "lang": "zh_CN",
        }
        try:
            result = self._transport(
                "https://api.weixin.qq.com/cgi-bin/message/subscribe/send?"
                + urlencode({"access_token": token}),
                payload,
            )
            code = result.get("errcode")
            if type(code) is not int:
                raise ValueError("无效回执")
        except (HTTPError, ValueError, AttributeError):
            # 微信返回非 200 或回执无法解析：按可重试处理（分发器在 3 次上限内重试）。
            raise WechatDeliveryError("UPSTREAM_UNAVAILABLE", retryable=True) from None
        except Exception:
            raise WechatDeliveryError("SEND_RESULT_UNKNOWN", unknown=True) from None
        if code != 0:
            if code in {40001, 40014, 42001}:
                self._token = None
            raise WechatDeliveryError(
                "WECHAT_" + str(code), retryable=code in {40001, 40014, 42001, 45009, -1}
            )
        return {
            "status": "ACCEPTED",
            "provider_message_id": str(result.get("msgid", ""))[:200],
            "user_read": None,
        }


def dispatch_once(service, actor, organization_id, *, provider=None, now=None, limit=20):
    """独立发送进程使用；每个收件人发送前重验塘权、个人静音和一次性授权。"""
    at = now or datetime.now(UTC)
    provider = provider or service.alert_notification_provider
    if provider is None:
        return {"state": "NOT_CONFIGURED", "attempted": 0, "sent": 0}

    def pending(tx):
        tx.require("iot.alerts.configure")
        scope, params = tx.scope_sql("unit", "u")
        return tx.all(
            "SELECT o.*,e.notification_generation AS current_generation,e.status AS event_status "
            "FROM farm.pond_alert_outbox o JOIN farm.production_units u USING(organization_id,unit_id) "
            "JOIN farm.pond_alert_events e ON e.event_id=o.event_id AND e.organization_id=o.organization_id "
            f"WHERE o.organization_id=%s AND o.status='PENDING' AND o.next_attempt_at<=%s AND ({scope}) "
            "ORDER BY o.created_at,o.outbox_id LIMIT %s",
            (organization_id, at, *params, limit),
        )

    outboxes = service.run(actor, organization_id, pending)
    attempted = sent = 0
    for box in outboxes:
        with _outbox_lock(service, box["outbox_id"]) as acquired:
            if not acquired:
                continue
            current = service.run(actor, organization_id, pending)
            box = next((row for row in current if row["outbox_id"] == box["outbox_id"]), None)
            if box is None:
                continue
            service.run(
                actor, organization_id,
                lambda tx: _recover_interrupted_deliveries(tx, box["outbox_id"], at),
            )
            payload = box["payload"]
            # 已恢复的短时异常仍提醒；过时代和测试数据不会成为正式通知。
            generation = payload.get("notification_generation")
            if (
                box["test_only"]
                or payload.get("test_only") is not False
                or box["event_status"] not in {"ACTIVE", "RECOVERED"}
                or generation != box["current_generation"]
            ):
                service.run(
                    actor,
                    organization_id,
                    lambda tx, box=box: tx.execute(
                        "UPDATE farm.pond_alert_outbox SET status='SKIPPED',last_error='INELIGIBLE_EVENT' "
                        "WHERE organization_id=%s AND outbox_id=%s",
                        (organization_id, box["outbox_id"]),
                    ),
                )
                continue
            policy = payload.get("notification_policy", {})
            if policy.get("mode") != "ALL_AUTHORIZED":
                continue
            recipients = service.run(
                actor,
                organization_id,
                lambda tx: tx.all(
                    "SELECT user_id FROM farm.alert_notification_candidates()",
                ),
            )
            box_attempted = 0
            retry_box = False
            for recipient in recipients:
                recipient_actor = {
                    "user_id": recipient["user_id"],
                    "scope_kind": "COMPANY",
                    "organization_id": organization_id,
                }
                try:
                    reserved = service.run(
                        recipient_actor,
                        organization_id,
                        lambda tx, box=box, generation=generation: _reserve(
                            tx, box, provider, generation, at
                        ),
                    )
                except FarmError as exc:
                    if exc.status in {401, 403, 404}:
                        continue
                    raise
                if not reserved:
                    continue
                attempted += 1
                box_attempted += 1
                try:
                    recipient_payload = {**payload, **reserved["presentation"]}
                    receipt = provider.send(openid=reserved["openid"], event=recipient_payload)
                    status, reason, retryable = "SENT", None, False
                    sent += 1
                except WechatDeliveryError as exc:
                    receipt = {}
                    status, reason, retryable = (
                        ("UNKNOWN" if exc.unknown else "FAILED"),
                        exc.reason,
                        exc.retryable,
                    )
                except Exception:
                    receipt, status, reason, retryable = {}, "UNKNOWN", "SEND_RESULT_UNKNOWN", False
                retry_box = retry_box or retryable
                service.run(
                    recipient_actor,
                    organization_id,
                    partial(
                        _finish,
                        reserved=reserved,
                        status=status,
                        reason=reason,
                        retryable=retryable,
                        receipt=receipt,
                        at=at,
                    ),
                )
            outcomes = service.run(
                actor, organization_id, lambda tx: _delivery_outcomes(tx, box["outbox_id"]),
            )
            # 新成员不补发旧批通知；之后的持续/升级批次会按届时权限重新选人。
            box_status = (
                "PENDING"
                if retry_box and box["attempts"] < 3
                else "FAILED"
                if outcomes & {"UNKNOWN", "FAILED"}
                else ("SENT" if "SENT" in outcomes else "SKIPPED")
            )
            service.run(
                actor,
                organization_id,
                lambda tx, box=box, box_status=box_status, box_attempted=box_attempted: tx.execute(
                    "UPDATE farm.pond_alert_outbox SET status=%s,attempts=attempts+1,"
                    "next_attempt_at=%s,last_error=%s "
                    "WHERE organization_id=%s AND outbox_id=%s AND status='PENDING'",
                    (
                        box_status,
                        at + timedelta(seconds=60),
                        None
                        if box_status == "SENT"
                        else "CHECK_DELIVERY_RESULTS"
                        if box_attempted or box_status == "FAILED"
                        else "NO_ELIGIBLE_SUBSCRIBED_RECIPIENT",
                        organization_id,
                        box["outbox_id"],
                    ),
                ),
            )
    return {"state": "COMPLETE", "attempted": attempted, "sent": sent, "delivery_is_read_receipt": False}


def _recover_interrupted_deliveries(tx, outbox_id, at):
    # 拿到该发件批次的会话锁后，遗留的 SENDING 已无执行者，送达结果无法确认。
    tx.execute(
        "UPDATE farm.pond_alert_deliveries SET status='UNKNOWN',reason='SEND_RESULT_UNKNOWN',"
        "retryable=false,updated_at=%s WHERE organization_id=%s AND outbox_id=%s AND status='SENDING'",
        (at, tx.org, outbox_id),
    )


def _delivery_outcomes(tx, outbox_id):
    return {
        row["status"] for row in tx.all(
            "SELECT DISTINCT status FROM farm.pond_alert_deliveries "
            "WHERE organization_id=%s AND outbox_id=%s",
            (tx.org, outbox_id),
        )
    }


@contextmanager
def _outbox_lock(service, outbox_id):
    # 会话锁覆盖外部发送，不持有业务事务；多进程不会同时展开同一批收件人。
    connection = service.repository.connect_factory()
    try:
        connection.autocommit = True
        key = int(UUID(str(outbox_id))) % (2**63)
        row = connection.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (key,)).fetchone()
        yield row["acquired"] if isinstance(row, dict) else row[0]
    finally:
        connection.close()


def _reserve(tx, box, provider, generation, at):
    tx.require("iot.alerts.read")
    tx.resource("unit", box["unit_id"])
    if not tx.one("SELECT 1 FROM farm.business_users WHERE user_id=%s AND status='ACTIVE'", (tx.actor,)):
        return None
    event = tx.one(
        "SELECT status,notification_generation,rule_version,rule_id,evidence FROM farm.pond_alert_events "
        "WHERE organization_id=%s AND event_id=%s FOR SHARE",
        (tx.org, box["event_id"]),
    )
    if (
        not event
        or event["status"] not in {"ACTIVE", "RECOVERED"}
        or event["notification_generation"] != generation
    ):
        return None
    settings = tx.one(
        "SELECT version,rules,notification_policy FROM farm.pond_alert_settings "
        "WHERE organization_id=%s AND unit_id=%s",
        (tx.org, box["unit_id"]),
    )
    company_definition = event["evidence"].get("_company_rule")
    if company_definition:
        rule = tx.one("SELECT active_version,active_definition,status FROM farm.company_alert_rules "
                      "WHERE organization_id=%s AND rule_id=%s FOR SHARE", (tx.org, event["rule_id"]))
        allowed = bool(rule and rule["status"] == "ENABLED"
                       and rule["active_version"] == event["rule_version"]
                       and digest(rule["active_definition"]) == event["evidence"].get("_company_rule_hash")
                       and (not settings or settings["notification_policy"].get("mode") == "ALL_AUTHORIZED"))
    else:
        allowed = bool(settings and settings["notification_policy"].get("mode") == "ALL_AUTHORIZED" and any(
            str(rule.get("rule_id")) == str(event["rule_id"]) and rule.get("enabled", True)
            and rule == event["evidence"].get("_alert_rule") for rule in settings["rules"]))
    if not allowed or event["evidence"].get("current_source") is False:
        return None
    versions = event["evidence"].get("latest_source_versions", event["evidence"].get("source_versions", []))
    for source in versions:
        current = tx.one("SELECT w.version AS source_version,w.provider,w.observed_point_ids,w.station_snapshot,"
            "s.organization_id,s.station_id,s.latitude,s.longitude,to_jsonb(s)->>'version' AS station_version "
            "FROM farm.production_units u JOIN farm.alert_weather_sources w USING(organization_id,station_id) "
            "JOIN iot.stations s USING(organization_id,station_id) WHERE u.organization_id=%s AND u.unit_id=%s FOR SHARE OF w",
            (tx.org, box["unit_id"]))
        if not current or current["source_version"] != source.get("source_version"):
            return None
        position = {key: str(current.get(key)) for key in ("organization_id", "station_id", "latitude", "longitude")}
        position["version"] = str(current.get("station_version"))
        if source.get("forecast_batch_id"):
            if current["station_snapshot"] != position:
                return None
            expires = instant(source.get("expires_at"))
            if not current.get("provider") or expires is None or expires <= at:
                return None
        elif str(source.get("point_id")) not in set(map(str, current.get("observed_point_ids", []))):
            return None
    if tx.one(
        "SELECT 1 FROM farm.pond_alert_mutes WHERE organization_id=%s AND event_id=%s AND user_id=%s "
        "AND notification_generation=%s",
        (tx.org, box["event_id"], tx.actor, generation),
    ):
        return None
    identity = tx.one(
        "SELECT openid FROM farm.wechat_identities WHERE user_id=%s AND appid=%s", (tx.actor, provider.appid)
    )
    if not identity:
        return None
    old = tx.one(
        "SELECT * FROM farm.pond_alert_deliveries WHERE organization_id=%s AND outbox_id=%s "
        "AND user_id=%s FOR UPDATE",
        (tx.org, box["outbox_id"], tx.actor),
    )
    if old and not (old["status"] == "FAILED" and old["retryable"]):
        return None
    grant = take_grant(tx, provider.appid, provider.template_id)
    if not grant:
        return None
    row = tx.one(
        "INSERT INTO farm.pond_alert_deliveries(organization_id,outbox_id,event_id,user_id,"
        "notification_generation,status,grant_id,template_id,created_at,updated_at) "
        "VALUES(%s,%s,%s,%s,%s,'SENDING',%s,%s,%s,%s) "
        "ON CONFLICT(outbox_id,user_id) DO UPDATE SET status='SENDING',reason=NULL,retryable=false,"
        "grant_id=excluded.grant_id,template_id=excluded.template_id,updated_at=excluded.updated_at "
        "WHERE farm.pond_alert_deliveries.status='FAILED' AND farm.pond_alert_deliveries.retryable "
        "RETURNING delivery_id",
        (
            tx.org,
            box["outbox_id"],
            box["event_id"],
            tx.actor,
            generation,
            grant["grant_id"],
            provider.template_id,
            at,
            at,
        ),
    )
    show_base = len({str(unit["station_id"]) for unit in authorized_units(tx)}) != 1
    payload = box["payload"]
    label = str(payload.get("type_label") or "预警")
    metric = str(payload.get("metric_label") or "")
    label = (metric + "·" if metric and metric not in label else "") + label
    if event["status"] == "RECOVERED":
        label = "曾" + label + ("，触发条件已解除" if nutrient_risk.event_assessment(payload) else "，现已恢复")
    return {
        **row,
        "openid": identity["openid"],
        "presentation": {
            "show_base_name": show_base,
            "location_label": location_label(payload, show_base),
            "status": event["status"],
            "type_label": label,
        },
    }


def provider_from_files(settings_path, login_settings_path):
    """复用已有私密微信登录凭据；模板配置必须由运营核对获准，不自动启用。"""

    def private_json(path):
        path = Path(path)
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or path.is_symlink()
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or info.st_size > 8192
        ):
            raise ValueError("微信配置必须是当前用户独占的私密普通文件")
        try:
            value = json.loads(path.read_text())
        except Exception:
            raise ValueError("微信配置不可读取") from None
        if not isinstance(value, dict):
            raise ValueError("微信配置格式无效")
        return value

    settings, login = private_json(settings_path), private_json(login_settings_path)
    if (
        settings.pop("approved", None) is not True
        or set(settings) != {"template_id", "field_map", "miniprogram_state"}
        or set(login) != {"appid", "app_secret"}
    ):
        raise ValueError("微信预警模板尚未核对获准或配置字段不完整")
    return WechatAlertProvider(**login, **settings)


def build_from_environment():
    settings = os.environ.get("HUAI_FARM_ALERT_SETTINGS_FILE")
    login = os.environ.get("HUAI_FARM_WECHAT_LOGIN_FILE")
    if not settings and not login:
        return None
    if not settings or not login:
        raise ValueError("微信预警模板与已有登录凭据路径必须同时配置")
    return provider_from_files(settings, login)


def _finish(tx, reserved, status, reason, retryable, receipt, at):
    row = tx.one(
        "UPDATE farm.pond_alert_deliveries SET status=%s,reason=%s,retryable=%s,provider_message_id=%s,"
        "updated_at=%s WHERE organization_id=%s AND delivery_id=%s AND status='SENDING' "
        "RETURNING grant_id,template_id,user_id",
        (status, reason, retryable, receipt.get("provider_message_id"), at, tx.org, reserved["delivery_id"]),
    )
    if row and status == "FAILED":
        settle_grant(tx, row["user_id"], row["grant_id"], row["template_id"], reason)
    return row is not None


# 一次性订阅授权：发送前占用一次，发送明确失败时归还；用户拒收/身份失效时整模板停用。
GRANT_REVOKING_REASONS = frozenset({"WECHAT_43101", "WECHAT_40003"})
GRANT_NOT_SUPERSEDED = (
    "NOT EXISTS(SELECT 1 FROM farm.pond_alert_subscriptions r WHERE r.organization_id=s.organization_id "
    "AND r.user_id=s.user_id AND r.appid=s.appid AND r.template_id=s.template_id "
    "AND r.result IN('reject','ban') AND r.created_at>=s.created_at)"
)


def count_grants(tx, appid, template_id):
    """本人还能收几条（行级隔离只允许读自己的授权）。"""
    return tx.one(
        "SELECT count(*)::int AS n FROM farm.pond_alert_subscriptions s WHERE organization_id=%s AND user_id=%s "
        f"AND appid=%s AND template_id=%s AND available AND result='accept' AND {GRANT_NOT_SUPERSEDED}",
        (tx.org, tx.actor, appid, template_id),
    )["n"]


def take_grant(tx, appid, template_id):
    grant = tx.one(
        "SELECT s.grant_id FROM farm.pond_alert_subscriptions s "
        "WHERE organization_id=%s AND user_id=%s "
        "AND appid=%s AND template_id=%s AND available AND result='accept' "
        f"AND {GRANT_NOT_SUPERSEDED} ORDER BY created_at,grant_id "
        "LIMIT 1 FOR UPDATE SKIP LOCKED",
        (tx.org, tx.actor, appid, template_id),
    )
    if grant:
        tx.execute(
            "UPDATE farm.pond_alert_subscriptions SET available=false WHERE organization_id=%s AND user_id=%s "
            "AND grant_id=%s AND template_id=%s",
            (tx.org, tx.actor, grant["grant_id"], template_id),
        )
    return grant


def settle_grant(tx, user_id, grant_id, template_id, reason):
    """发送明确失败后：一般错误归还这次授权；拒收/身份失效则该模板全部停用。"""
    if reason in GRANT_REVOKING_REASONS:
        tx.execute(
            "UPDATE farm.pond_alert_subscriptions SET available=false "
            "WHERE organization_id=%s AND user_id=%s "
            "AND template_id=%s",
            (tx.org, user_id, template_id),
        )
        return
    tx.execute(
        "UPDATE farm.pond_alert_subscriptions s SET available=true "
        "WHERE organization_id=%s AND user_id=%s "
        f"AND grant_id=%s AND template_id=%s AND result='accept' AND {GRANT_NOT_SUPERSEDED}",
        (tx.org, user_id, grant_id, template_id),
    )


def _clip(name, text):
    # 订阅消息 thing 字段最多 20 字；time 字段原样。
    if name == "time" or len(text) <= 20:
        return text
    return text[:19] + "…"


def _template_value(name, value, event):
    text = str(value)
    if name == "time" or len(text) <= 20:
        return text
    if name == "location":
        pond = location_label(event, False)
        if len(pond) >= 20:
            raise WechatDeliveryError("POND_CODE_EXCEEDS_TEMPLATE_LIMIT")
        return text[: max(0, 19 - len(pond))] + "…" + pond
    if name == "type_label":
        for suffix in ("，现已恢复", "，触发条件已解除"):
            if text.endswith(suffix):
                return text[:19 - len(suffix)] + "…" + suffix
    return text[:19] + "…"
