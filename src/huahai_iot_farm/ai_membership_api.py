"""公司侧“AI 会员”（AI 计费第二期 Task 9）：前缀 /organizations/{organization_id}/ai-membership。

- GET /ai-membership：任何公司成员都能看概况（状态、到期、本周百分比、重置时刻）；
  数据来自收费服务的 tenant_quota，拿不到时回 status=None、unavailable=true，不报错。
  最高权限（can_manage）另带待确认订单。
- 其余五条（objects / quote / orders 列表 / 下单 / 取消）只给公司最高权限
  （Tx.is_company_permission_owner，平台超管也算），否则 403 SCOPE_FORBIDDEN；不另加权限码。
- 所选单元必须是这家公司 ACTIVE 的塘或地块（在 Tx 里读，行级安全天然只有本公司），否则 404。
- 下单和取消的操作人取登录用户（tx.actor），actor_kind 固定 COMPANY，tenant_id 取路径里的公司。
- 公司侧不出现点数：所有应答都按字段白名单挑出来，收费服务多给的字段一律不带。
- 收费服务调用走 service.ai_gate（AiGate）；没配置时管理类调用回 503 BILLING_UNAVAILABLE。"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import Request
from pydantic import Field

from .models import Input
from .repository import FarmError, fail

ORG = "/organizations/{organization_id}"
BASE = ORG + "/ai-membership"
UNIT_TYPES = ("POND", "FIELD")
MAX_OBJECTS = 1000

QUOTA_FIELDS = ("status", "expires_at", "days_left", "percent", "warn", "resets_at", "bonus_notice")
ORDER_FIELDS = (
    "order_id", "order_no", "tenant_id", "kind", "cycle", "status", "list_fen", "discount_fen",
    "promotion_name", "payable_fen", "paid_fen", "covers_from", "covers_until", "hold_until", "addon_ratio",
    "created_by_kind", "created_at", "confirmed_at",
)
ITEM_FIELDS = (
    "object_id", "display_name", "category_code", "area_value", "area_unit", "units", "unit_price_fen",
    "subtotal_fen",
)
QUOTE_FIELDS = ("list_fen", "discount_fen", "payable_fen", "covers_from", "covers_until")


class QuoteInput(Input):
    kind: Literal["OPEN", "RENEW", "ADD_OBJECT", "ADDON"]
    cycle: Literal["MONTH", "YEAR"] | None = None
    object_ids: list[UUID] | None = Field(default=None, max_length=MAX_OBJECTS)
    addon_ratio: str | float | None = None


class OrderInput(QuoteInput):
    client_command_id: UUID


class CancelInput(Input):
    reason: str | None = Field(default=None, max_length=200)


def _gate(service):
    return getattr(service, "ai_gate", None)


def _admin(service, method, path, **kwargs) -> dict:
    gate = _gate(service)
    if gate is None:
        raise FarmError("BILLING_UNAVAILABLE", "收费服务暂时不可用", 503)
    return gate.admin(method, path, **kwargs)


def _pick(value, fields) -> dict:
    value = value if isinstance(value, dict) else {}
    return {key: value.get(key) for key in fields}


def _order(value) -> dict:
    return {
        **_pick(value, ORDER_FIELDS),
        "items": [_pick(item, ITEM_FIELDS) for item in (value or {}).get("items") or []],
    }


def _not_insurer_view(tx) -> None:
    """保险查看替身完全看不到公司的 AI 会员（照 ai_report_company_api 一律 404）。"""
    if tx.membership().get("role_code") == "INSURER_VIEWER":
        fail()


def _require_owner(tx) -> None:
    _not_insurer_view(tx)
    if not tx.is_company_permission_owner():
        fail("SCOPE_FORBIDDEN", "只有公司最高权限可以办理 AI 会员", 403)


def _tenant(tx) -> str:
    return str(tx.org)


def _company_units(tx, unit_ids: list[str] | None = None) -> list[dict]:
    """这家公司 ACTIVE 的塘和地块；给了 unit_ids 时只取其中这些。"""
    sql = (
        "SELECT u.unit_id::text AS unit_id,u.name,s.name AS station_name,u.unit_type,"
        "u.area_value,u.area_unit "
        "FROM farm.production_units u LEFT JOIN iot.stations s ON s.station_id=u.station_id "
        "WHERE u.organization_id=%s AND u.status='ACTIVE' "
        "AND u.unit_type=ANY(%s)"
    )
    params: list = [tx.org, list(UNIT_TYPES)]
    if unit_ids is not None:
        sql += " AND u.unit_id=ANY(%s::uuid[])"
        params.append(unit_ids)
    sql += " ORDER BY u.unit_type<>'POND',u.code,u.unit_id"
    return tx.all(sql, params)


def _billing_request(tx, body: QuoteInput) -> dict:
    """校验所选单元都属于本公司，拼成收费服务的报价请求（不带的字段不发）。"""
    request: dict = {"kind": body.kind}
    if body.cycle is not None:
        request["cycle"] = body.cycle
    if body.object_ids is not None:
        ids = sorted({str(value) for value in body.object_ids})
        found = {str(row["unit_id"]) for row in _company_units(tx, ids)}
        if found != set(ids):
            fail()
        request["object_ids"] = list(dict.fromkeys(str(value) for value in body.object_ids))
    if body.addon_ratio is not None:
        request["addon_ratio"] = body.addon_ratio
    return request


def _pending_orders(tx, service) -> list[dict]:
    listed = _admin(
        service, "GET", "/v1/admin/orders", query={"tenant_id": _tenant(tx), "status": "PENDING"}
    )
    return [_order(item) for item in listed.get("items") or []]


def overview(tx, service) -> dict:
    _not_insurer_view(tx)
    gate = _gate(service)
    quota = gate.quota(_tenant(tx)) if gate is not None else None
    can_manage = bool(tx.is_company_permission_owner())
    data = _pick(quota, QUOTA_FIELDS)
    data["entitled_count"] = len((quota or {}).get("entitled_object_ids") or []) if quota else None
    data["unavailable"] = quota is None
    data["can_manage"] = can_manage
    if can_manage:
        try:
            data["pending_orders"] = _pending_orders(tx, service)
        except FarmError:
            # 概况页不因收费服务故障报错；页面按“暂时看不到”处理
            data["pending_orders"] = None
    return data


def objects(tx, service) -> dict:
    _require_owner(tx)
    units = _company_units(tx)
    tenant = _tenant(tx)
    verified = {
        str(item.get("object_id")): item
        for item in _admin(service, "GET", f"/v1/admin/tenants/{tenant}/objects").get("items") or []
    }
    categories = {
        item.get("category_code"): item
        for item in _admin(service, "GET", "/v1/admin/categories").get("items") or []
    }
    items = []
    for unit in units:
        unit_id = str(unit["unit_id"])
        billed = verified.get(unit_id)
        entitled_until = (billed or {}).get("entitled_until")
        row = {
            "unit_id": unit_id, "name": unit["name"], "unit_type": unit["unit_type"], "verified": False,
            "station_name": unit["station_name"],  # 两个基地都有“1号塘”时靠它分清
            "category_code": None, "category_name": None,
            "area_value": None if unit["area_value"] is None else str(unit["area_value"]),
            "area_unit": unit["area_unit"], "units": None, "monthly_fen": None,
            "entitled": entitled_until is not None, "entitled_until": entitled_until,
        }
        if billed is not None and billed.get("status") == "VERIFIED":
            category = categories.get(billed.get("category_code")) or {}
            price = category.get("monthly_price_fen")
            units_count = billed.get("units")
            priced = isinstance(units_count, int) and isinstance(price, int)
            row.update(
                verified=True, category_code=billed.get("category_code"), category_name=category.get("name"),
                area_value=billed.get("area_value"), area_unit=billed.get("area_unit"), units=units_count,
                monthly_fen=units_count * price if priced else None,
            )
        items.append(row)
    return {"items": items}


def quote(tx, service, body: QuoteInput) -> dict:
    _require_owner(tx)
    value = _admin(service, "POST", f"/v1/admin/tenants/{_tenant(tx)}/quote", body=_billing_request(tx, body))
    promotion = value.get("promotion")
    return {
        **_pick(value, QUOTE_FIELDS),
        "promotion": _pick(promotion, ("code", "name")) if isinstance(promotion, dict) else None,
        "items": [_pick(item, ITEM_FIELDS) for item in value.get("items") or []],
    }


def list_orders(tx, service, status: str | None) -> dict:
    _require_owner(tx)
    query = {"tenant_id": _tenant(tx)}
    if status is not None:
        query["status"] = status
    listed = _admin(service, "GET", "/v1/admin/orders", query=query)
    return {"items": [_order(item) for item in listed.get("items") or []]}


def create_order(tx, service, body: OrderInput) -> dict:
    _require_owner(tx)
    request = _billing_request(tx, body)
    request.update(command_id=str(body.client_command_id), actor=str(tx.actor), actor_kind="COMPANY")
    return _order(_admin(service, "POST", f"/v1/admin/tenants/{_tenant(tx)}/orders", body=request))


def cancel_order(tx, service, order_id: UUID, body: CancelInput) -> dict:
    _require_owner(tx)
    # 只认本公司的订单：待确认的才去取消；已取消的（重试）原样返回已取消的订单；别家的、其他状态一律 404
    listed = _admin(service, "GET", "/v1/admin/orders", query={"tenant_id": _tenant(tx)})
    current = next(
        (item for item in listed.get("items") or [] if str(item.get("order_id")) == str(order_id)), None
    )
    if current is None or current.get("status") not in {"PENDING", "CANCELLED"}:
        fail()
    if current.get("status") == "CANCELLED":
        return _order(current)
    request: dict = {"actor": str(tx.actor), "actor_kind": "COMPANY"}
    if body.reason:
        request["reason"] = body.reason
    return _order(_admin(service, "POST", f"/v1/admin/orders/{order_id}/cancel", body=request))


def install(router, run, service):
    @router.get(BASE)
    def ai_membership(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: overview(tx, service))

    @router.get(BASE + "/objects")
    def ai_membership_objects(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: objects(tx, service))

    # 报价不写库，但仍按写请求走（write=True），与其他 POST 一样要过 CSRF 校验
    @router.post(BASE + "/quote")
    def ai_membership_quote(request: Request, organization_id: UUID, body: QuoteInput):
        return run(request, organization_id, lambda tx: quote(tx, service, body), True)

    @router.get(BASE + "/orders")
    def ai_membership_orders(
        request: Request,
        organization_id: UUID,
        status: Literal["PENDING", "ACTIVE", "CANCELLED", "REFUNDED", "PARTIALLY_REFUNDED"] | None = None,
    ):
        return run(request, organization_id, lambda tx: list_orders(tx, service, status))

    @router.post(BASE + "/orders")
    def ai_membership_order_create(request: Request, organization_id: UUID, body: OrderInput):
        return run(request, organization_id, lambda tx: create_order(tx, service, body), True, 201)

    @router.post(BASE + "/orders/{order_id}/cancel")
    def ai_membership_order_cancel(
        request: Request, organization_id: UUID, order_id: UUID, body: CancelInput | None = None
    ):
        cancel = body or CancelInput()
        return run(request, organization_id, lambda tx: cancel_order(tx, service, order_id, cancel), True)
