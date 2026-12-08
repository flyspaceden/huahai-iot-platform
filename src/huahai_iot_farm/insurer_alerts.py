"""保险公司查看接口：跨公司预警列表、单塘预警列表与详情（第 2 期 Task 3）。经 insurer_api.Ctx 取身份、开查看事务。

- 只算水质类（kind='WATER'：塘口水质、地块土壤）和基地天气预警（kind='WEATHER'，第 4 期），
  设备类预警在任何保险接口里都不出现；
- 天气预警不挂单元：项里的 unit_id 填这个保险人员在该基地能看预警的单元里名字排第一的那个
  （只在本事务的 tx.insurer_units 里挑，只作跳详情用），多 place“某某基地（全基地）”；详情不给曲线；
- 单元的预警列表同时列出所在基地的天气预警（alert_cases.list_alerts 按单元筛时自带）；
- 借用 alert_cases.list_alerts / _load / _series（按替身范围过滤），结果只挑白名单字段（alert_view），
  不给规则阈值、认领人和处理人、处理过程、提醒接收人、建议措施；
- state=open：还没结束的（active + handling 两次合并）；state=ended：已恢复或已关闭的。
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import Request

from . import alert_cases, alert_settings
from .repository import fail

ALERT_FIELDS = (
    "alert_id",
    "unit_id",
    "unit_name",
    "station_name",
    "metric_name",
    "unit",
    "severity",
    "condition",
    "handling",
    "display_state",
    "last_value",
    "peak_value",
    "opened_at",
    "recovered_at",
    "duration_minutes",
)
# 每项另加 title（水质预警 / 土壤预警 / 暴雨·大风·高温·低温预警）、
# place（天气预警“某某基地（全基地）”，其余 null）、kind（WATER / WEATHER）、
# unit_type（塘口 POND / 地块 FIELD / 天气预警 null；页面据此分“养殖方 / 种植方”）
KINDS = ("WATER", "WEATHER")
STATES = ("open", "ended")
FETCH_LIMIT = 200  # 每次调 list_alerts 最多取多少
COMPANY_LIMIT = 50  # 跨公司列表：每家公司最多、合并后最多
PAGE_LIMIT = 50  # 单塘 ended 每页


def alert_view(row: dict, organization_name: str) -> dict:
    """从 list_alerts 的一项（alert_cases._view 的结果）挑出 Alert 的白名单字段。
    天气预警的 unit_id 在调用前已换成跳转用的单元（见 _weather_units）。"""
    weather = row.get("kind") == "WEATHER"
    return {
        **{key: row[key] for key in ALERT_FIELDS},
        "unit_name": None if weather else row["unit_name"],
        "organization_name": organization_name,
        "title": row["title"],
        "place": f"{row['station_name'] or '基地'}（全基地）" if weather else None,
        "kind": row["kind"],
        "unit_type": None if weather else row.get("unit_type"),
    }


def _weather_units(tx, alert_ids):
    """{天气预警编号: 跳转单元编号}：这条预警的基地里、本事务 tx.insurer_units 中（开了“预警”的）
    在用塘口或地块按名字排第一的那个（棚舍等其他类型没有“预警”这一类，不作跳转）。
    挑不到的（两次事务之间失效）不在结果里。"""
    if not alert_ids:
        return {}
    rows = tx.all(
        """SELECT a.alert_id,(SELECT u.unit_id FROM farm.production_units u
            WHERE u.organization_id=a.organization_id AND u.station_id=a.station_id AND u.status='ACTIVE'
            AND u.unit_type IN ('POND','FIELD') AND u.unit_id=ANY(%s::uuid[])
            ORDER BY u.name,u.unit_id LIMIT 1) AS unit_id
        FROM farm.alerts a WHERE a.organization_id=%s AND a.kind='WEATHER' AND a.alert_id=ANY(%s::uuid[])""",
        (list(tx.insurer_units), tx.org, [str(i) for i in alert_ids]),
    )
    return {str(r["alert_id"]): str(r["unit_id"]) for r in rows if r["unit_id"] is not None}


def _jump(tx, items):
    """天气预警的 unit_id 换成跳转单元；挑不到跳转单元的天气预警去掉。"""
    found = _weather_units(tx, [i["alert_id"] for i in items if i["kind"] == "WEATHER"])
    out = []
    for item in items:
        if item["kind"] == "WEATHER":
            unit_id = found.get(str(item["alert_id"]))
            if unit_id is None:
                continue
            item = {**item, "unit_id": unit_id}
        out.append(item)
    return out


def _state(request):
    state = request.query_params.get("state") or "open"
    if state not in STATES:
        fail("VALIDATION_FAILED", "预警状态无效", 422)
    return state


def _newest(items):
    return sorted(items, key=lambda item: (item["opened_at"], str(item["alert_id"])), reverse=True)


def _fetch(tx, state, unit_id=None):
    """按 state 取本替身范围里的水质类和天气预警（opened_at 新的在前），返回 (项, 是否还有没取到的)。"""
    items, more = [], False
    for status in ("active", "handling") if state == "open" else ("ended",):
        got = alert_cases.list_alerts(tx, status=status, unit_id=unit_id, kind=KINDS, limit=FETCH_LIMIT)
        items += got["items"]
        more = more or got["next_cursor"] is not None
    return _newest(_jump(tx, items)), more


def install(router, ctx):
    @router.get("/insurer/alerts")
    def insurer_alerts(request: Request):
        ctx.who(request)  # 不是保险人员 → 404；没有任何生效授权 → 下面得到空列表
        state = _state(request)

        def read(tx, units):
            # 替身范围就是这家公司里开了“预警”的塘，不传 unit_id
            items, more = _fetch(tx, state)
            name = units[0]["organization_name"]
            return {
                "items": [alert_view(item, name) for item in items[:COMPANY_LIMIT]],
                "more": more or len(items) > COMPANY_LIMIT,
            }

        companies = ctx.companies(request, "ALERTS", read)
        items = _newest([item for company in companies for item in company["items"]])
        return ctx.result(
            request,
            {
                "items": items[:COMPANY_LIMIT],
                "more": len(items) > COMPANY_LIMIT or any(company["more"] for company in companies),
            },
        )

    @router.get("/insurer/units/{unit_id}/alerts")
    def insurer_unit_alerts(request: Request, unit_id: UUID):
        def read(tx):
            state = _state(request)
            if not ctx.supports(tx, "ALERTS"):
                return {"available": False, "items": [], "next_cursor": None}
            if state == "open":  # 一次给全
                items, next_cursor = _fetch(tx, "open", str(unit_id))[0], None
            else:
                got = alert_cases.list_alerts(
                    tx,
                    status="ended",
                    unit_id=str(unit_id),
                    kind=KINDS,
                    limit=PAGE_LIMIT,
                    cursor=request.query_params.get("cursor") or None,
                )
                items, next_cursor = _jump(tx, got["items"]), got["next_cursor"]
            name = tx.insurer_unit["organization_name"]
            return {
                "available": True,
                "items": [alert_view(item, name) for item in items],
                "next_cursor": next_cursor,
            }

        return ctx.unit(request, unit_id, "ALERTS", read)

    @router.get("/insurer/units/{unit_id}/alerts/{alert_id}")
    def insurer_alert_detail(request: Request, unit_id: UUID, alert_id: UUID):
        def read(tx):
            if not ctx.supports(tx, "ALERTS"):
                fail()
            row = alert_cases._load(tx, str(alert_id))
            weather = row["kind"] == "WEATHER"
            if row["kind"] not in KINDS:
                fail()
            if not weather and str(row["unit_id"]) != str(unit_id):
                fail()
            # 天气预警：必须是这个单元所在基地的（替身范围只有这一个单元，_load 已按它的基地筛过，再核一次）
            jump = _weather_units(tx, [row["alert_id"]]).get(str(row["alert_id"])) if weather else None
            if weather and jump != str(unit_id):
                fail()
            now = datetime.now(UTC)
            item = alert_cases._view(row, alert_settings._metric_lookup(), now)
            if weather:
                item = {**item, "unit_id": str(unit_id)}
            # 曲线只在这口塘同时开了“读数”时给（also 只在开了时才并进 iot.telemetry.read）；
            # 天气预警不给曲线
            series = (
                alert_cases._series(tx, row, now)
                if not weather and "READINGS" in tx.insurer_unit["categories"]
                else None
            )
            return {**alert_view(item, tx.insurer_unit["organization_name"]), "series": series}

        return ctx.unit(request, unit_id, "ALERTS", read, also=("READINGS",))
