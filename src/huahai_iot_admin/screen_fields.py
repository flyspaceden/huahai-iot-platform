"""公司大屏的地块画面（第 5 期 Task 1，“数据约定 B”）：选中地块时的快照。

在同一个大屏只读事务里读完：探头土壤四项（insurer_monitor.reading_rows，入口只靠 can_read_unit，
只收真实设备的合格读数），探头采集了氮磷钾时再加“参考值”三项、
最近一次土壤化验（soil_nutrient_reads.latest，按大屏的资料可见范围）、同基地各地块化验一览、
基地气象站七项，站上带二氧化碳时再加一项（weather_observed.observed，不另过“看天气”权限：本事务已核对能读本基地单元）、
这块地的预警加本基地进行中的天气预警（结构与塘口快照的预警项相同）。
不读塘口的通道、历史、设备目录和增氧建议。
点读数看走势（2026-12-19）：探头各项走塘口的历史接口（已放行地块），气象各项走这里的 weather_series。"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from huahai_iot_farm import (
    alert_settings,
    alert_view,
    field_profiles,
    insurer_monitor,
    quality_reports,
    soil_nutrient_reads,
    soil_nutrients,
    weather_observed,
)
from huahai_iot_farm.alert_engine import NO_UNIT
from huahai_iot_farm.repository import FarmError, fail

from .screen_ponds import ALERT_FIELDS, _actor, _alert_page, _context, _instant, published_refs

BEIJING = ZoneInfo("Asia/Shanghai")
# 样稿顺序：土壤温度、土壤湿度、电导率、pH
READING_CODES = (41301, 41302, 41303, 41304)
# 探头里的氮磷钾是“暂存值”（按电导率换算或人工写入，不是实测），只在本公司大屏显示，名称必须带“参考值”。
# 探头采集了哪项才出哪项；保险侧、AI 报告、预警和分级都不用它们。
REFERENCE_LABELS = {41307: "氮（参考值）", 41308: "磷（参考值）", 41309: "钾（参考值）"}
FRESH = timedelta(minutes=30)
STALE = timedelta(hours=6)
BASE_FIELDS_LIMIT = 12
ALERT_LIMIT = 200  # 与塘口快照的预警块同一上限（alert_view.center 默认 200）
EMPTY_NUTRIENTS = {"available": False, "items": []}
ITEM_KEYS = ("code", "element", "name", "value_text", "unit", "grade", "grade_label")


def snapshot(service, user, station, revision_id, config, unit_id) -> dict:
    """单独读地块快照（只认地块，塘口编号 404）。
    大屏路由经 screen_ponds.snapshot 在同一事务里分派到 build。"""
    actor = _actor(service, user, station)

    def get(tx):
        scope, rows, unit, permissions = _context(
            tx, user, station, revision_id, unit_id, unit_types=("POND", "FIELD")
        )
        if unit["unit_type"] != "FIELD":
            fail()
        return build(tx, station, config, scope, rows, unit, permissions)

    return service.run(actor, station.organization_id, get)


def _moment(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _beijing(value: datetime) -> str:
    return value.astimezone(BEIJING).isoformat()


def _published(config, refs, code, gateway_id, channel_id) -> bool:
    """大屏指标白名单，口径同塘口（screen_ponds._channels）：metric_codes 非空只认里面的指标，
    refs 非空时 (盒子, 通道) 必须在里面。"""
    codes = set(config["metric_codes"])
    return (not codes or code in codes) and (not refs or (str(gateway_id), channel_id) in refs)


def _readings(tx, unit_id, now: datetime, allowed: bool, config) -> list[dict]:
    """固定四项，探头采集了氮磷钾时后面再加参考值；同一指标有几路时取最新的一路。
    30 分钟内 AVAILABLE，6 小时内 STALE，更久或没有 NO_DATA。
    参考值为 0 表示电导率太低、探头没有输出，按 NO_DATA。
    不在大屏指标白名单里的项为 NOT_PUBLISHED（指标被排除，或这项的读数通道都不在白名单里）。"""
    metrics = alert_settings._metric_lookup()
    codes = set(config["metric_codes"])
    latest: dict[int, tuple[datetime, str]] = {}
    unpublished: set[int] = {code for code in READING_CODES if codes and code not in codes}
    references: set[int] = set()
    refs = published_refs(tx, unit_id, config) if allowed else set()
    if allowed:
        for row in insurer_monitor.reading_rows(tx, unit_id):
            code = row.get("metric_code")
            at = _moment(row.get("observed_at"))
            if code not in READING_CODES and code not in REFERENCE_LABELS or at is None:
                continue
            if code in REFERENCE_LABELS:
                references.add(code)
            gateway_id, _, channel_id = str(row.get("channel_key") or "").partition("~")
            if not _published(config, refs, code, gateway_id, channel_id):
                unpublished.add(code)
                continue
            if code not in latest or at > latest[code][0]:
                latest[code] = (at, row["value_text"])
    items = []
    for code in (*READING_CODES, *sorted(references)):
        meta = metrics.get(code, {})
        unit = (meta.get("unit") or "").strip()
        item = {
            "code": code,
            "label": REFERENCE_LABELS.get(code) or meta.get("name") or str(code),
            "value_text": None,
            "unit": None if not unit or unit in NO_UNIT else unit,
            "observed_at": None,
            "state": "NO_DATA",
        }
        if code in latest:
            at, text = latest[code]
            age = now - at
            if age <= STALE and not (code in REFERENCE_LABELS and Decimal(text) == 0):
                item.update(
                    value_text=text,
                    observed_at=_beijing(at),
                    state="AVAILABLE" if age <= FRESH else "STALE",
                )
        elif code in unpublished:
            item["state"] = "NOT_PUBLISHED"
        items.append(item)
    return items


def _weather(tx, station_id, now: datetime, station_name, config, allowed: bool):
    """气象各项，与土壤读数同一闸门（metrics 模块 + 读数权限）。白名单：metric_codes 非空只出里面的指标；
    channel_refs 非空时整块不出（保守口径，气象站通道不在塘口通道白名单的口径里）。返回 (结构, 状态)。"""
    if not allowed or config["channel_refs"]:
        source = tx.one(
            "SELECT observed_point_ids FROM farm.alert_weather_sources "
            "WHERE organization_id=%s AND station_id=%s",
            (tx.org, station_id),
        )
        configured = bool(source and source.get("observed_point_ids"))
        status = (
            "DISABLED"
            if "metrics" not in config["modules"]
            else "FORBIDDEN"
            if not allowed
            else "NOT_PUBLISHED"
        )
        return {"configured": configured, "station_name": station_name, "items": []}, status
    weather = weather_observed.observed(tx, station_id, now=now, station_name=station_name, extras=True)
    codes = set(config["metric_codes"])
    if codes and weather["configured"]:
        names = dict((*weather_observed.ITEMS, *weather_observed.EXTRA_ITEMS))
        weather = {**weather, "items": [i for i in weather["items"] if names.get(i["code"]) in codes]}
        if not weather["items"]:
            return weather, "NOT_PUBLISHED"
    return weather, "OK"


def _lab_visible(tx):
    """大屏能看化验单时给可见范围（与塘口大屏看化验单同一口径），否则 None。"""
    try:
        quality_reports.require_any(tx, {quality_reports.LAB_READ, quality_reports.LAB_EDIT})
    except FarmError as error:
        if error.status != 403:
            raise
        return None
    return quality_reports.lab_visibility_sql(tx, "d")


def _cells(found_items) -> dict:
    """一次化验的三项：{"N": {"value_text", "grade_short"} | None, …}。"""
    values = {item["code"]: item for item in found_items if item.get("value_text") is not None}
    return {
        code: {
            "value_text": values[code]["value_text"],
            "grade_short": soil_nutrients.grade_short(values[code]["grade"]),
        }
        if code in values
        else None
        for code in soil_nutrients.CODES
    }


def _nutrients(tx, unit_id, visibility, today: date, trends: bool) -> dict:
    """三期结构 B：每项多 range_text，document_id 旁多 version；不带资产编号和方向性提示。
    大屏开了趋势栏目时多 trend：历次化验值，日期早的在前（点开卡片看走势，2026-12-24）。"""
    if visibility is None:
        return dict(EMPTY_NUTRIENTS, items=[])
    found = soil_nutrient_reads.latest(tx, unit_id, visibility=visibility, today=today)
    if not found.get("available"):
        return dict(EMPTY_NUTRIENTS, items=[])
    # 直接填写的化验值没有原件：不查化验单版本
    version = found["document_id"] and tx.one(
        "SELECT current_version FROM farm.lab_documents WHERE organization_id=%s AND document_id=%s",
        (tx.org, found["document_id"]),
    )
    return {
        "available": True,
        "sampled_on": found["sampled_on"],
        "institution": found["institution"],
        "document_id": found["document_id"],
        "version": version["current_version"] if version else None,
        "stale": found["stale"],
        "basis": found["basis"],
        "items": [
            {
                **{key: item[key] for key in ITEM_KEYS},
                "range_text": soil_nutrients.range_text(item["code"], item["grade"])
                if item["grade"]
                else None,
            }
            for item in found["items"]
        ],
        "trend": [
            {"sampled_on": row["sampled_on"].isoformat(), **_cells(soil_nutrients.items(row["picked"]))}
            for row in soil_nutrient_reads.trend(tx, unit_id, visibility=visibility)
        ]
        if trends
        else [],
    }


def _base_fields(tx, rows, unit_id, visibility, today: date):
    """本基地本事务能看的在用地块（目录顺序 code,unit_id），各自最近一次化验的三项；最多 12 块。"""
    fields = [row for row in rows if row["unit_type"] == "FIELD" and row["status"] == "ACTIVE"]
    listed, more = fields[:BASE_FIELDS_LIMIT], max(0, len(fields) - BASE_FIELDS_LIMIT)
    out = []
    for row in listed:
        crop = field_profiles.crop_of(tx, row["unit_id"])
        found = (
            soil_nutrient_reads.latest(tx, row["unit_id"], visibility=visibility, today=today)
            if visibility is not None
            else EMPTY_NUTRIENTS
        )
        out.append(
            {
                "unit_id": str(row["unit_id"]),
                "name": row["name"],
                "crop_name": crop["name"] if crop else None,
                "selected": str(row["unit_id"]) == str(unit_id),
                **_cells(found.get("items", [])),
            }
        )
    return out, more


def _weather_alerts(tx, station_id, show_base_name):
    """本基地进行中的天气预警（不挂单元），转成塘口快照预警项的结构。
    能读本基地单元即能看（同 alert_cases._visible）。"""
    found = tx.all(
        """SELECT a.*,st.name AS base_name,NULL::text AS pond_code,NULL::text AS pond_name,
 NULL::text AS unit_type FROM farm.alerts a
 LEFT JOIN iot.stations st ON st.organization_id=a.organization_id AND st.station_id=a.station_id
 WHERE a.organization_id=%s AND a.kind='WEATHER' AND a.station_id=%s AND a.condition='ACTIVE'
 ORDER BY CASE a.severity WHEN 'CRITICAL' THEN 0 ELSE 1 END,a.opened_at DESC,a.alert_id DESC LIMIT %s""",
        (tx.org, station_id, ALERT_LIMIT + 1),
    )
    metrics = alert_settings._metric_lookup()
    items = []
    for row in found:
        # 标题按灾害取（暴雨 / 大风 / 高温 / 低温），严重度写法同提醒：“暴雨严重预警”；
        # row_view 的标题是“指标名+预警”，天气预警不能用（高温低温都会成“空气温度预警”）
        hazard = alert_view.type_label("WEATHER", None, row.get("hazard")).removesuffix("预警")
        level = "严重" if row["severity"] == "CRITICAL" else ""
        item = {
            **alert_view.row_view(row, metrics),
            "title": f"{hazard}{level}预警",
            "show_base_name": show_base_name,
            "location_label": row.get("base_name") or "基地待核对",
        }
        items.append({key: item.get(key) for key in ALERT_FIELDS})
    return items


def _alerts(tx, station, unit_id, config, permissions) -> dict:
    if "alerts" not in config["modules"]:
        return {"items": [], "has_more": False, "module_status": "DISABLED"}
    if "iot.alerts.read" not in permissions:
        return {"items": [], "has_more": False, "module_status": "FORBIDDEN"}
    page = _alert_page(tx, unit_id=unit_id, station_id=station.station_id)
    single = (page.get("location_context") or {}).get("single_base", True)
    weather = _weather_alerts(tx, station.station_id, not single)
    # 严重在前，再按开始时间倒序，同一刻按编号倒序（与 alert_view.center 一致）
    merged = sorted([*page["items"], *weather], key=lambda row: str(row["alert_id"]), reverse=True)
    merged.sort(
        key=lambda row: (0 if row["severity"] == "CRITICAL" else 1, -_moment(row["triggered_at"]).timestamp())
    )
    has_more = bool(page["has_more"]) or len(merged) > ALERT_LIMIT
    return {"items": merged[:ALERT_LIMIT], "has_more": has_more, "module_status": "OK"}


def build(tx, station, config, scope, rows, unit, permissions) -> dict:
    """选中地块时的快照（数据约定 B）。scope / rows / unit / permissions 来自 screen_ponds._context
    （unit_types 含 FIELD），rows 是本事务能看的本基地目录。"""
    if unit["unit_type"] != "FIELD":
        fail()
    now = scope["scope_checked_at"]
    today = now.astimezone(BEIJING).date()
    unit_id = str(unit["unit_id"])
    telemetry = "metrics" in config["modules"] and "iot.telemetry.read" in permissions
    visibility = _lab_visible(tx)
    station_name = getattr(station, "name", None)
    base_fields, more = _base_fields(tx, rows, unit_id, visibility, today)
    weather, weather_status = _weather(tx, station.station_id, now, station_name, config, telemetry)
    readings = _readings(tx, unit_id, now, telemetry, config)
    alerts = _alerts(tx, station, unit_id, config, permissions)
    return {
        **scope,
        "unit_id": unit_id,
        "unit_type": "FIELD",
        "name": unit["name"],
        "station_name": station_name,
        "crop": field_profiles.crop_of(tx, unit_id),
        "as_of": _beijing(now),
        "readings": readings,
        "nutrients": _nutrients(tx, unit_id, visibility, today, "trends" in config["modules"]),
        "base_fields": base_fields,
        "base_fields_more": more,
        "weather": weather,
        "alerts": alerts,
        "module_status": {
            "readings": "DISABLED"
            if "metrics" not in config["modules"]
            else "FORBIDDEN"
            if not telemetry
            else "NOT_PUBLISHED"
            if all(r["state"] == "NOT_PUBLISHED" for r in readings)
            else "OK",
            "weather": weather_status,
            "nutrients": "OK" if visibility is not None else "FORBIDDEN",
            "alerts": alerts["module_status"],
        },
        "read_only": True,
    }


WEATHER_TREND = dict((*weather_observed.ITEMS, *weather_observed.EXTRA_ITEMS))


def weather_series(service, user, station, revision_id, config, unit_id, *, item, start, end, buckets=48) -> dict:
    """地块画面点气象格子看走势：本基地气象站这一项在 [start, end) 分 buckets 段，每段一个点
    （weather_observed.trend）。闸门是塘口趋势的（trends 模块 + 读数权限）加上地块气象块的
    （metrics 模块；channel_refs 非空整块不出；metric_codes 非空只出里面的指标）。只认地块。"""
    if item not in WEATHER_TREND:
        fail("VALIDATION_FAILED", "没有这一项气象读数", 422)
    start, end = _instant(start), _instant(end)
    if not timedelta(0) < end - start <= weather_observed.TREND_MAX or not 12 <= buckets <= 96:
        fail("VALIDATION_FAILED", "大屏趋势范围须在7天以内，分段为12至96", 422)
    code = WEATHER_TREND[item]
    actor = _actor(service, user, station)

    def get(tx):
        scope, _, unit, permissions = _context(tx, user, station, revision_id, unit_id, unit_types=("FIELD",))
        codes = set(config["metric_codes"])
        state = (
            "DISABLED"
            if "trends" not in config["modules"] or "metrics" not in config["modules"]
            else "FORBIDDEN"
            if "iot.telemetry.read" not in permissions
            else "NOT_PUBLISHED"
            if config["channel_refs"] or (codes and code not in codes)
            else None
        )
        items = []
        if state is None:
            try:
                rows = weather_observed.trend_rows(
                    tx, station.station_id, code,
                    start - weather_observed.TREND_RAIN_LEAD if item == "rain_24h" else start, end,
                )
            except weather_observed.TrendTooLarge:
                fail("SCREEN_TELEMETRY_TOO_LARGE", "所选时间段读数过多，请缩短时间", 422)
            items = weather_observed.trend(rows, item, start, end, buckets)
        unit_text = None if item == "wind_dir" else (weather_observed.METRIC_REGISTRY[code].unit or None)
        return {
            **scope,
            "unit_id": str(unit["unit_id"]),
            "item": item,
            "unit": "°" if item == "wind_dir" else unit_text,
            "time_from": _beijing(start),
            "time_to": _beijing(end),
            "items": [{**row, "quality": "GOOD", "source_type": "DEVICE"} for row in items],
            "module_status": state or ("OK" if items else "NO_DATA"),
            "sampling": "RAIN_PER_BUCKET" if item == "rain_24h" else "LAST_OBSERVATION_PER_BUCKET",
            "aggregated": False,
            "read_only": True,
        }

    return service.run(actor, station.organization_id, get)
