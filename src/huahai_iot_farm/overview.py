"""首页只读投影。职责、关注和数据授权分别存储，每次读取重新求交。"""

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, field_validator

from huahai_iot.metric_catalog import current_snapshot

from . import koi_manual
from . import models as m
from .koi_board import _natural_key
from .device_board import resolve_model, sensor_display_name, template_model_names
from .repository import PageRows, fail, items, like, numbered, serializable
from .task_scopes import human_member_sql


def get_metric(code):
    binding = current_snapshot().get(code)
    return binding.definition if binding else None



DEFAULT_METRICS = [41206, 41201, 41202, 41207]
# 地块卡片固定土壤四项（湿度、温度、电导率、pH）；探头换算的氮磷钾不显示。
FIELD_METRICS = [41302, 41301, 41303, 41304]
# 探头换算的氮磷钾（速效氮、有效磷、速效钾）：首页和保险侧不显示，地块的设备和离线判断也不计；
# 本公司大屏的地块画面按“参考值”显示（huahai_iot_admin/screen_fields.py）
CONVERTED_NPK_METRICS = frozenset({41307, 41308, 41309})
UNIT_READ_PERMISSIONS = {"production.read", "iot.telemetry.read", "iot.alerts.read", "structure.unit.read"}


class UnitList(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    unit_ids: list[UUID] = Field(max_length=2000)

    @field_validator("unit_ids")
    @classmethod
    def unique_units(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("单元不能重复")
        return value


class OverviewSettings(m.Command):
    expected_version: int = Field(strict=True, ge=0)
    metric_codes: list[int] = Field(min_length=1, max_length=12)

    @field_validator("metric_codes")
    @classmethod
    def registered(cls, value):
        allowed = {row["code"] for row in metric_options()}
        if len(set(value)) != len(value) or any(isinstance(c, bool) or c not in allowed for c in value):
            raise ValueError("请选择不重复的已登记数值指标")
        return value


def metric_options():
    return current_snapshot().metric_options()

def settings(tx):
    row = tx.one(
        "SELECT version,metric_codes FROM farm.overview_settings WHERE organization_id=%s", (tx.org,)
    )
    return {
        **(row or {"version": 0, "metric_codes": DEFAULT_METRICS}),
        "metric_options": koi_manual.company_metric_options(tx, metric_options()),
    }


def _audit(tx, kind, target, before, after):
    tx.insert(
        "overview_configuration_audits",
        {
            "organization_id": tx.org,
            "actor_id": tx.actor,
            "kind": kind,
            "target_id": target,
            "previous_value": Jsonb(serializable(before)),
            "new_value": Jsonb(serializable(after)),
        },
    )


def _lock(tx, kind, target):
    tx.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-overview:{tx.org}:{kind}:{target}",)
    )


def save_settings(tx, body):
    tx.require("overview.configure")
    # 非锦鲤公司不能选锦鲤专用指标（目录里也不给它看）
    koi_manual.require_company_metrics(tx, body.metric_codes)

    def save():
        _lock(tx, "settings", tx.org)
        old = settings(tx)
        if old["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "首页指标设置已有新版，请刷新", 409)
        row = tx.one(
            """INSERT INTO farm.overview_settings(organization_id,version,metric_codes,updated_by)
 VALUES(%s,1,%s,%s) ON CONFLICT(organization_id) DO UPDATE SET version=farm.overview_settings.version+1,
 metric_codes=excluded.metric_codes,updated_by=excluded.updated_by,updated_at=now() RETURNING version,metric_codes""",
            (tx.org, body.metric_codes, tx.actor),
        )
        _audit(tx, "METRICS", tx.org, {"version": old["version"], "metric_codes": old["metric_codes"]}, row)
        return {**row, "metric_options": koi_manual.company_metric_options(tx, metric_options())}

    return tx.command("overview-settings", body, save)


def visible_units(tx, *, include_inactive=False):
    if not tx.permissions() & UNIT_READ_PERMISSIONS:
        return []
    scope, params = tx.scope_sql("unit", "u")
    activity = "" if include_inactive else "AND u.status='ACTIVE' AND st.status='ACTIVE'"
    rows = tx.all(
        f"""SELECT u.unit_id,u.station_id,u.group_id,u.name,u.code,u.area_value,u.area_unit,u.unit_type,u.status
 FROM farm.production_units u JOIN iot.stations st ON st.station_id=u.station_id
 WHERE u.organization_id=%s {activity} AND ({scope})
 ORDER BY u.unit_id LIMIT 10001""",
        [tx.org, *params],
    )
    if len(rows) > 10000:
        fail("OVERVIEW_TOO_LARGE", "授权单元超过首页快照上限，请缩小授权范围", 422)
    return rows


def responsibility_resources(tx):
    tx.require("members.read")
    tx.require("members.responsibility_manage")
    iam = getattr(tx, "iam_stations", None)
    units = tx.all(
        """SELECT unit_id,station_id,group_id,name,code,area_value,area_unit,unit_type,status FROM farm.production_units
 WHERE organization_id=%s AND (%s::uuid[] IS NULL OR station_id=ANY(%s::uuid[])) ORDER BY name,unit_id LIMIT 10001""",
        (tx.org, iam, iam),
    )
    members = tx.all(
        f"""SELECT m.membership_id,m.user_id,u.display_name FROM farm.company_memberships m
 JOIN farm.business_users u USING(user_id) WHERE m.organization_id=%s AND m.status='ACTIVE'
 AND ({human_member_sql(tx)}) ORDER BY u.display_name,m.membership_id LIMIT 10001""",
        (tx.org,),
    )
    if len(units) > 10000 or len(members) > 10000:
        fail("DIRECTORY_TOO_LARGE", "职责目录超过读取上限", 422)
    return {"units": units, "members": members}


def unit_list(tx, kind, membership_id=None, *, raw=False):
    if kind == "responsibilities":
        tx.require("members.read")
        tx.require("members.responsibility_manage")
    target = membership_id or tx.membership()["membership_id"]
    member = tx.one(
        "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND membership_id=%s AND status='ACTIVE'",
        (tx.org, target),
    )
    if not member:
        fail()
    table = "member_responsibilities" if kind == "responsibilities" else "member_follows"
    row = tx.one(
        f"SELECT version,unit_ids FROM farm.{table} WHERE organization_id=%s AND membership_id=%s",
        (tx.org, target),
    )
    result = {"membership_id": target, **(row or {"version": 0, "unit_ids": []})}
    if not raw:
        available = responsibility_resources(tx)["units"] if kind == "responsibilities" else visible_units(tx)
        allowed = {str(u["unit_id"]) for u in available}
        result["unit_ids"] = [u for u in result["unit_ids"] if str(u) in allowed]
    return result


def save_list(tx, kind, body, membership_id=None):
    if kind == "responsibilities":
        tx.require("members.read")
        tx.require("members.responsibility_manage")
    target = membership_id or tx.membership()["membership_id"]
    allowed = responsibility_resources(tx)["units"] if kind == "responsibilities" else visible_units(tx)
    allowed_ids = {str(u["unit_id"]) for u in allowed}
    if any(str(u) not in allowed_ids for u in body.unit_ids):
        fail("RESOURCE_NOT_FOUND", "包含其他公司或当前不可选择的单元", 404)

    def save():
        _lock(tx, kind, target)
        before = unit_list(tx, kind, target, raw=True)
        if before["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "单元清单已有新版，请刷新", 409)
        table = "member_responsibilities" if kind == "responsibilities" else "member_follows"
        row = tx.one(
            f"""INSERT INTO farm.{table}(organization_id,membership_id,version,unit_ids,updated_by)
 VALUES(%s,%s,1,%s,%s) ON CONFLICT(organization_id,membership_id) DO UPDATE SET version=farm.{table}.version+1,
 unit_ids=excluded.unit_ids,updated_by=excluded.updated_by,updated_at=now() RETURNING membership_id,version,unit_ids""",
            (tx.org, target, body.unit_ids, tx.actor),
        )
        _audit(tx, kind.upper(), target, before, row)
        return row

    return tx.command(f"overview-{kind}:{target}", body, save)


def _my_ids(tx, table):
    row = tx.one(
        f"SELECT unit_ids FROM farm.{table} WHERE organization_id=%s AND membership_id=%s",
        (tx.org, tx.membership()["membership_id"]),
    )
    return {str(u) for u in row["unit_ids"]} if row else set()


def unavailable(state="FORBIDDEN", **values):
    return {"state": state, **{key: None for key in values}}


def _current_alerts(tx, unit_ids, permissions):
    if "iot.alerts.read" not in permissions:
        return {**unavailable(total=None), "items": []}, {}
    if not unit_ids:
        return {"state": "AVAILABLE", "total": 0, "items": []}, {}
    try:
        with tx.connection.transaction():
            totals = tx.all(
                "SELECT unit_id,count(*) AS total FROM farm.alerts "
                "WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]) "
                "AND condition='ACTIVE' GROUP BY unit_id",
                (tx.org, unit_ids),
            )
            alerts = tx.all(
                "SELECT alert_id,unit_id,station_id,metric_code,kind,severity,handling,"
                "threshold_text,last_value,opened_at FROM farm.alerts "
                "WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]) "
                "AND condition='ACTIVE' "
                "ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 ELSE 1 END,"
                "opened_at DESC,alert_id DESC LIMIT 5",
                (tx.org, unit_ids),
            )
    except psycopg.Error:
        return {**unavailable("ERROR", total=None), "items": []}, {}
    counts = {str(row["unit_id"]): row["total"] for row in totals}
    shown = []
    for row in alerts:
        device = row["kind"] == "DEVICE"
        definition = None if device else get_metric(row["metric_code"])
        name = "设备离线" if device else (definition.name if definition else "水质")
        shown.append(
            {
                "alert_id": row["alert_id"],
                "unit_id": row["unit_id"],
                "unit_ids": [row["unit_id"]],
                "station_id": row["station_id"],
                "metric_code": row["metric_code"],
                "alert_type": row["kind"],
                "kind": row["kind"],
                "severity": row["severity"],
                "status": "ACTIVE",
                "handling": row["handling"],
                "title": name if device else name + ("严重预警" if row["severity"] == "CRITICAL" else "预警"),
                "message": row["threshold_text"],
                "last_value": None if row["last_value"] is None else str(row["last_value"]),
                "triggered_at": row["opened_at"],
                "source_type": row["kind"],
                "actual_scope": "UNIT",
                "read_only": True,
            }
        )
    from .alert_view import evaluator_state

    beat = evaluator_state(tx)
    return {
        "state": "AVAILABLE",
        "total": sum(counts.values()),
        "items": shown,
        "evaluator": {"state": beat["state"], "last_evaluated_at": beat["last_evaluated_at"]},
    }, counts


def _uuid_list(values):
    result = []
    for value in values:
        try:
            result.append(str(UUID(str(value))))
        except (ValueError, TypeError):
            pass
    return sorted(set(result))


def label_readings(tx, readings):
    """标签只是装饰：任何异常（含配置形状异常）都记日志并原样返回读数，绝不让首页读数失败。"""
    try:
        return _label_readings(tx, readings)
    except Exception:
        logging.getLogger(__name__).exception("overview reading labels failed")
        return readings


def _label_readings(tx, readings):
    """给读数补可读标签：gateway_name（盒子名）与 point_name（盒子名 · 探头名，小程序只显示这一个字段）。
    探头名沿用设备中心 sensor_display_name，卡片上是“<型号> · 地址N”；同一口塘的读数来自多个盒子时才前缀盒子名。
    查不到任何信息时不写字段，小程序仍走原回退。"""
    readings = [dict(r) for r in readings]  # 在副本上写，中途失败时调用方的读数不被半改
    gateways = _uuid_list(r.get("gateway_id") for r in readings)
    assets = _uuid_list((r.get("collection_provenance") or {}).get("physical_asset_id") for r in readings)
    if not gateways:
        return readings
    info, names, catalog = {}, {}, {}
    try:
        with tx.connection.transaction():
            for row in tx.all(
                "SELECT x.gateway_id::text AS gateway_id, farm.collection_gateway_evidence(x.gateway_id) AS e"
                " FROM unnest(%s::uuid[]) AS x(gateway_id)",
                (gateways,),
            ):
                evidence = row["e"] or {}
                devices = {
                    d.get("asset_id"): d.get("template") or {}
                    for d in (evidence.get("config") or {}).get("devices", [])
                }
                info[row["gateway_id"]] = (evidence.get("name"), devices)
            template_model_names(
                tx,
                [t.get("template_id") for _, ds in info.values() for t in ds.values() if not t.get("model_name")],
                catalog,
            )
            if assets:
                for row in tx.all(
                    "SELECT physical_asset_id::text AS physical_asset_id, name FROM farm.physical_sensor_assets"
                    " WHERE organization_id=%s AND physical_asset_id=ANY(%s::uuid[])",
                    (tx.org, assets),
                ):
                    names[row["physical_asset_id"]] = row["name"]
    except psycopg.Error:
        return readings  # 取名失败不拖垮首页读数
    gateways_by_unit = {}
    for r in readings:
        if r.get("gateway_id"):  # 没有盒子的读数不算一个盒子
            gateways_by_unit.setdefault(str(r.get("unit_id")), set()).add(str(r["gateway_id"]).lower())
    for r in readings:
        gateway = str(r.get("gateway_id") or "").lower()
        if gateway not in info:
            continue
        gateway_name, devices = info[gateway]
        template = devices.get(r.get("asset_id")) or {}
        asset = str((r.get("collection_provenance") or {}).get("physical_asset_id") or "").lower()
        sensor = sensor_display_name(
            names.get(asset),
            technical_id=r.get("asset_id"),
            model=resolve_model(template, catalog),
            address=r.get("modbus_address"),
            physical_id=asset or None,
        )
        if gateway_name:
            r.setdefault("gateway_name", gateway_name)
        if not r.get("point_name"):
            multi = len(gateways_by_unit.get(str(r.get("unit_id")), ())) > 1
            r["point_name"] = f"{gateway_name} · {sensor}" if gateway_name and multi else sensor
    return readings


def reading_view(row, now):
    row = dict(row)
    definition = get_metric(row["metric_code"])
    frozen = row.get('metric_binding') or {}
    if not isinstance(frozen, dict) or frozen.get('metric_code') != row['metric_code']:
        frozen = {}
    row['metric_label'] = (frozen.get('metric_name') or row.get('metric_label')
                           or (definition.name if definition else '指标未登记'))
    when = row.get("observed_at")
    if when and not isinstance(when, datetime):
        when = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    row["freshness_seconds"] = max(0, int((now - when).total_seconds())) if when else None
    row["freshness_policy"] = "UNCONFIGURED"
    # 采样时间不代表在线或正常；不擅自新增过期阈值和质量判定。
    row["state"] = "AVAILABLE" if when is not None and row.get("value_text") is not None else "NO_DATA"
    return row


def read(
    tx,
    *,
    scope: Literal["COMPANY", "RESPONSIBLE", "FOLLOWING"] = "COMPANY",
    unit_id=None,
    station_id=None,
    group_id=None,
    iot_enabled=False,
    now=None,
    q=None,
):
    now = now or datetime.now(UTC)
    day = now.astimezone(ZoneInfo("Asia/Shanghai")).date()
    permissions = tx.permissions()
    authorized = visible_units(tx)
    history_authorized = visible_units(tx, include_inactive=True)
    responsible, followed = _my_ids(tx, "member_responsibilities"), _my_ids(tx, "member_follows")
    selected = authorized
    historical = history_authorized
    if scope != "COMPANY":
        allowed = responsible if scope == "RESPONSIBLE" else followed
        selected = [u for u in selected if str(u["unit_id"]) in allowed]
        historical = [u for u in historical if str(u["unit_id"]) in allowed]
    for kind, identifier in (("unit", unit_id), ("station", station_id)):
        if identifier:
            tx.resource(kind, identifier)
            selected = [u for u in selected if str(u[kind + "_id"]) == str(identifier)]
            historical = [u for u in historical if str(u[kind + "_id"]) == str(identifier)]
    history_ids = [u["unit_id"] for u in historical]
    if group_id:
        tx.resource("group", group_id)
        selected = [u for u in selected if str(u["group_id"]) == str(group_id)]
    selected_ids = [u["unit_id"] for u in selected]
    whole_company = scope == "COMPANY" and not any((unit_id, station_id, group_id))
    selected_station = station_id if scope == "COMPANY" and not any((unit_id, group_id)) else None
    selected_by_id = {str(u["unit_id"]): u for u in selected}
    configuration = settings(tx)
    codes = configuration["metric_codes"]
    modules = {}
    production = {}
    if "production.read" in permissions:
        production = _production(tx, history_ids, day, group_id)
        modules["production"] = {
            "state": "AVAILABLE",
            "aggregation_basis": "OCCURRENCE_GROUP" if group_id else "SELECTED_UNITS",
            "active_cycle_basis": "CURRENT_GROUP" if group_id else "CURRENT_SELECTED_UNITS",
            "unproven_group_excluded": bool(group_id),
            "active_cycle_count": sum(r["active_cycle_count"] for r in production.values()),
            "today_event_count": _event_count(tx, history_ids, day, group_id),
            "today_feed_kg": sum(
                (r["today_feed_kg"] for r in production.values() if r["today_feed_kg"] is not None),
                Decimal(0),
            )
            if any(r["today_feed_kg"] is not None for r in production.values())
            else None,
            "today_feed_event_count": sum(r.get("today_feed_event_count", 0) for r in production.values()),
        }
    else:
        modules["production"] = unavailable(
            active_cycle_count=None, today_event_count=None, today_feed_kg=None
        )
    photos, photo_total = (
        _photos(tx, history_ids, day, whole_company, group_id)
        if "photos.read" in permissions
        else ({}, unavailable(today_count=None, unarchived_count=None))
    )
    modules["photos"] = photo_total
    modules["inventory"] = _inventory(tx, permissions, whole_company, selected, selected_station)
    modules["review"] = _review(
        tx, permissions, history_ids, whole_company, [selected_station] if selected_station else [], group_id
    )
    modules["alerts"], alert_counts = _current_alerts(tx, selected_ids, permissions)
    page = _page(tx, selected, alert_counts, q)
    # 按页码取时读数只查这一页：几百口塘一起查要十几秒，每翻一批都重来一遍
    paged = numbered(tx) is not None
    read_units = page if paged else selected
    rows = [
        {
            **row,
            "responsible": str(row["unit_id"]) in responsible,
            "followed": str(row["unit_id"]) in followed,
        }
        for row in page
    ]
    reading_rows, iot_error = [], None
    if iot_enabled and "iot.telemetry.read" in permissions:
        field_ids = [u["unit_id"] for u in read_units if u.get("unit_type") == "FIELD"]
        others = [u["unit_id"] for u in read_units if u.get("unit_type") != "FIELD"]
        # 塘口按公司设置的指标查（没有地块时参数与改动前相同）；只选了地块时不查空的塘口
        if others or not field_ids:
            try:
                # SQL异常在独立savepoint内回滚，其他已授权模块仍能显示。
                with tx.connection.transaction():
                    reading_rows = tx.one(
                        "SELECT farm.overview_iot(%s,%s,%s) AS facts", (others, [], codes)
                    )["facts"]["readings"]
            except psycopg.Error:
                iot_error = "ERROR"
        if field_ids and iot_error is None:
            # 地块另查土壤四项（overview_iot 一次最多 12 项），用自己的 savepoint：
            # 地块这一查出错只丢地块读数，塘口读数照常；只选了地块时整张卡为 ERROR。
            try:
                with tx.connection.transaction():
                    reading_rows = [
                        *reading_rows,
                        *tx.one(
                            "SELECT farm.overview_iot(%s,%s,%s) AS facts", (field_ids, [], FIELD_METRICS)
                        )["facts"]["readings"],
                    ]
            except psycopg.Error:
                logging.getLogger(__name__).exception("overview field readings failed")
                if not others:
                    iot_error = "ERROR"
    readings = label_readings(tx, [reading_view(row, now) for row in reading_rows])
    state = (
        "FORBIDDEN"
        if "iot.telemetry.read" not in permissions
        else "NOT_CONFIGURED"
        if not iot_enabled
        else iot_error or "AVAILABLE"
    )
    modules["telemetry"] = {
        "state": state,
        "point_count": len({r["point_id"] for r in readings}) if state == "AVAILABLE" else None,
        "reading_count": sum(r["state"] == "AVAILABLE" for r in readings)
        if state == "AVAILABLE"
        else None,
        "freshness_policy": "UNCONFIGURED",
        **({"aggregation_basis": "PAGE_UNITS"} if paged else {}),
    }
    if state == "AVAILABLE" and not any(r["state"] == "AVAILABLE" for r in readings):
        modules["telemetry"]["state"] = "NO_DATA"
    for row in rows:
        identity = str(row["unit_id"])
        row["production"] = (
            {"state": "AVAILABLE", **production.get(identity, _empty_production())}
            if "production.read" in permissions
            else modules["production"]
        )
        row["photos"] = (
            {"state": "AVAILABLE", "today_count": photos.get(identity, 0)}
            if "photos.read" in permissions
            else photo_total
        )
        unit_codes = FIELD_METRICS if row["unit_type"] == "FIELD" else codes
        if row["unit_type"] != "FIELD":
            # 地块没有塘口预警：不给 alerts 键
            row["alerts"] = {
                "state": modules["alerts"]["state"],
                "total": alert_counts.get(identity, 0)
                if modules["alerts"]["state"] == "AVAILABLE"
                else None,
            }
        selected_readings = [r for r in readings if str(r["unit_id"]) == identity]
        if modules["telemetry"]["state"] in {"AVAILABLE", "NO_DATA"}:
            for code in unit_codes:
                if not any(r["metric_code"] == code for r in selected_readings):
                    definition = get_metric(code)
                    selected_readings.append(
                        {
                            "metric_code": code,
                            "metric_label": definition.name if definition else "指标未登记",
                            "unit": definition.unit if definition else None,
                            "state": "NOT_CONFIGURED",
                            "value_text": None,
                            "observed_at": None,
                            "point_id": None,
                            "point_name": None,
                            "freshness_seconds": None,
                            "freshness_policy": "UNCONFIGURED",
                        }
                    )
            selected_readings.sort(
                key=lambda r: (
                    unit_codes.index(r["metric_code"]),
                    str(r.get("point_id")),
                    str(r.get("channel_id")),
                )
            )
        row["telemetry"] = {"state": modules["telemetry"]["state"], "items": selected_readings}
    units_page = items(page)
    units_page["items"] = rows
    return {
        "scope": scope,
        "scope_label": {"COMPANY": "公司总览", "RESPONSIBLE": "我负责的塘和地块", "FOLLOWING": "我关注的塘和地块"}[scope],
        "generated_at": now,
        "business_date": day,
        "timezone": "Asia/Shanghai",
        "metric_codes": codes,
        "field_metric_codes": FIELD_METRICS,
        "coverage": {
            "authorized_unit_count": len(authorized),
            "history_authorized_unit_count": len(history_authorized),
            "history_selected_unit_count": len(history_ids),
            "selected_unit_count": len(selected_by_id),
            "returned_unit_count": len(rows),
            "complete": True,
            "company_wide": ("members.permission_manage" in permissions or tx.membership()["scope_mode"] == "ALL_COMPANY")
            and getattr(tx, "iam_stations", None) is None,
        },
        "modules": modules,
        "units": units_page,
        "read_only": True,
    }


def _page(tx, selected, alert_counts, q=None):
    """首页塘卡。请求带 offset 就按页码取：有预警的在前（sort=name 不分），再按名字里的数字排；不带的照旧走游标。
    q 搜塘名和编号，只管这份名单，上面各项合计不跟着变。"""
    like(q)  # 太长就拒绝
    words = (q or "").lower().split()
    if words:
        selected = [
            u for u in selected if all(w in f"{u['name']}|{u.get('code') or ''}".lower() for w in words)
        ]
    window = numbered(tx)
    if window is None:
        return tx.page(
            """SELECT unit_id,station_id,group_id,name,code,area_value,area_unit,unit_type,status
 FROM farm.production_units WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]) ORDER BY unit_id""",
            (tx.org, [u["unit_id"] for u in selected]),
            id_key="unit_id",
        )
    limit, offset = window
    sort = tx.pagination[3].get("sort")
    if sort not in {None, "", "name"}:
        fail("VALIDATION_FAILED", "排序方式无效", 422)
    alerts = {} if sort else alert_counts
    ordered = sorted(
        selected, key=lambda u: (not alerts.get(str(u["unit_id"])), _natural_key(u["name"]), str(u["unit_id"]))
    )
    return PageRows(ordered[offset : offset + limit], None, offset + limit < len(ordered), len(ordered))


def _empty_production():
    return {
        "active_cycle_count": 0,
        "today_event_count": 0,
        "today_feed_kg": None,
        "today_feed_event_count": 0,
    }


def _group_expression(alias, unit, when):
    # 旧NULL仅从有依据的有效区间派生；已冻结UNPROVEN仍不归入任一组。
    return (
        f"CASE WHEN {alias}.group_context_basis IS NULL THEN farm.unit_group_at({unit},{when}) "
        f"ELSE {alias}.frozen_group_id END"
    )


def _production(tx, unit_ids, day, group_id=None):
    acl, acl_params = tx.visible_record_sql("b")
    event_group = _group_expression("l", "l.unit_id", "r.occurred_at")
    feed_group = _group_expression("gl", "c.unit_id", "r.occurred_at")
    rows = tx.all(
        f"""WITH units AS (SELECT unnest(%s::uuid[]) unit_id),
 cycles AS (SELECT c.unit_id,count(*) n FROM farm.unit_cycles c
 JOIN farm.production_units cu ON cu.unit_id=c.unit_id
 JOIN iot.stations cs ON cs.station_id=cu.station_id
 WHERE cu.status='ACTIVE' AND cs.status='ACTIVE' AND c.organization_id=%s AND c.unit_id=ANY(%s::uuid[]) AND (%s::uuid IS NULL OR cu.group_id=%s)
 AND c.state IN ('OPEN','CONFLICT') GROUP BY c.unit_id),
 events AS (SELECT DISTINCT l.unit_id,r.revision_id FROM farm.production_record_locations l
 JOIN farm.record_revisions r ON r.revision_id=l.revision_id
 JOIN farm.business_records b ON b.current_revision_id=r.revision_id
 WHERE l.organization_id=%s AND l.unit_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
 AND (r.occurred_at AT TIME ZONE 'Asia/Shanghai')::date=%s AND ({acl})
 AND (%s::uuid IS NULL OR ({event_group})=%s)),
 feeds AS (SELECT c.unit_id,sum(u.quantity_kg) kg,count(DISTINCT e.revision_id) feed_event_count FROM
 (SELECT revision_id,quantity_kg FROM farm.material_uses UNION ALL
  SELECT revision_id,quantity_kg FROM farm.feed_record_lines) u
 JOIN farm.production_events e USING(revision_id) JOIN farm.unit_cycles c ON c.cycle_id=e.primary_cycle_id
 JOIN farm.business_records b ON b.current_revision_id=e.revision_id
 JOIN farm.record_revisions r ON r.revision_id=e.revision_id
 WHERE e.organization_id=%s AND c.unit_id=ANY(%s::uuid[]) AND r.operation<>'VOID'
 AND (r.occurred_at AT TIME ZONE 'Asia/Shanghai')::date=%s AND ({acl})
 AND (%s::uuid IS NULL OR EXISTS(SELECT 1 FROM farm.production_event_lines gl
 WHERE gl.revision_id=e.revision_id AND gl.cycle_id=e.primary_cycle_id AND ({feed_group})=%s)) GROUP BY c.unit_id)
 SELECT u.unit_id,coalesce(c.n,0) active_cycle_count,coalesce(e.n,0) today_event_count,
 f.kg today_feed_kg,coalesce(f.feed_event_count,0) today_feed_event_count FROM units u LEFT JOIN cycles c USING(unit_id)
 LEFT JOIN (SELECT unit_id,count(*) n FROM events GROUP BY unit_id) e USING(unit_id) LEFT JOIN feeds f USING(unit_id)""",
        (
            unit_ids,
            tx.org,
            unit_ids,
            group_id,
            group_id,
            tx.org,
            unit_ids,
            day,
            *acl_params,
            group_id,
            group_id,
            tx.org,
            unit_ids,
            day,
            *acl_params,
            group_id,
            group_id,
        ),
    )
    return {str(row["unit_id"]): {k: v for k, v in row.items() if k != "unit_id"} for row in rows}


def _event_count(tx, unit_ids, day, group_id=None):
    acl, params = tx.visible_record_sql("b")
    group = _group_expression("l", "l.unit_id", "r.occurred_at")
    return tx.one(
        f"""SELECT count(DISTINCT r.revision_id) n FROM farm.record_revisions r
 JOIN farm.business_records b ON b.current_revision_id=r.revision_id JOIN farm.production_record_locations l USING(revision_id)
 WHERE r.organization_id=%s AND l.unit_id=ANY(%s::uuid[])
 AND r.operation<>'VOID' AND (r.occurred_at AT TIME ZONE 'Asia/Shanghai')::date=%s AND ({acl})
 AND (%s::uuid IS NULL OR ({group})=%s)""",
        (tx.org, unit_ids, day, *params, group_id, group_id),
    )["n"]


def _photos(tx, unit_ids, day, company, group_id=None):
    group = _group_expression("a", "a.unit_id", "pc.effective_capture_at")
    rows = tx.all(
        f"""SELECT a.unit_id,count(*) FILTER(WHERE fd.capture_local_date=%s) today_count,
 count(*) FILTER(WHERE a.state='UNASSIGNED') unarchived_count FROM farm.photo_records p
 JOIN farm.business_records b USING(record_id) JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
 JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
 JOIN farm.photo_content_revisions pc ON pc.revision_id=b.current_revision_id
 LEFT JOIN farm.photo_capture_date_revisions fd ON fd.capture_date_id=p.current_capture_date_id
 WHERE p.organization_id=%s AND r.operation<>'VOID' AND a.state<>'RETRACTED'
 AND (%s OR a.unit_id=ANY(%s::uuid[])) AND (%s::uuid IS NULL OR ({group})=%s)
 GROUP BY a.unit_id""",
        (day, tx.org, company, unit_ids, group_id, group_id),
    )
    return (
        {str(r["unit_id"]): r["today_count"] for r in rows},
        {
            "state": "AVAILABLE",
            "today_count": sum(r["today_count"] for r in rows),
            "aggregation_basis": "OCCURRENCE_GROUP"
            if group_id
            else "COMPANY_PHOTOS"
            if company
            else "SELECTED_UNITS",
            "unproven_group_excluded": bool(group_id),
            "unarchived_count": sum(r["unarchived_count"] for r in rows),
        },
    )


def _inventory(tx, permissions, whole_company, selected, selected_station):
    if "inventory.read" not in permissions:
        return unavailable(warehouse_count=None, quantity_kg=None)
    clause, params = tx.scope_sql("warehouse", "w")
    stations = [selected_station] if selected_station else list({u["station_id"] for u in selected})
    row = tx.one(
        f"""SELECT count(DISTINCT w.warehouse_id) warehouse_count,count(l.entry_id) entry_count,
 sum(l.quantity_delta_kg) quantity_kg FROM farm.warehouses w LEFT JOIN farm.inventory_ledger l USING(warehouse_id)
 WHERE w.organization_id=%s AND w.status='ACTIVE' AND ({clause}) AND (%s OR w.station_id=ANY(%s::uuid[]))""",
        [tx.org, *params, whole_company, stations],
    )
    return {
        "state": "AVAILABLE" if row["entry_count"] else "NO_DATA",
        "warehouse_count": row["warehouse_count"],
        "actual_scope": "AUTHORIZED_WAREHOUSES",
        "quantity_kg": row["quantity_kg"],
    }


def _review(tx, permissions, unit_ids, whole_company, station_ids, group_id=None):
    if not permissions & {"production.read", "inventory.read", "photos.read"}:
        return unavailable(pending_count=None, discrepancy_count=None)
    acl, params = tx.visible_record_sql("b")
    reviewer = "records.review" in permissions  # 有每日确认权限即可（不再有指定复核负责人）
    # VOID没有新的typed行，按保留的原修订关联原塘/仓，仍复验整条记录的现授权。
    selection = """(%s OR EXISTS(SELECT 1 FROM farm.production_record_locations sl
 JOIN farm.record_revisions sr ON sr.revision_id=sl.revision_id
 WHERE sr.record_id=b.record_id AND (sr.revision_id=b.current_revision_id OR r.operation='VOID')
 AND sl.unit_id=ANY(%s::uuid[]))
 OR EXISTS(SELECT 1 FROM farm.photo_records sp JOIN farm.photo_assignment_revisions sa ON sa.photo_id=sp.photo_id
 WHERE sp.record_id=b.record_id AND (sa.assignment_id=sp.current_assignment_id OR r.operation='VOID')
 AND (sa.unit_id=ANY(%s::uuid[]) OR sa.station_id=ANY(%s::uuid[])))
 OR EXISTS(SELECT 1 FROM farm.inventory_line_versions si
 JOIN farm.record_revisions sr ON sr.revision_id=si.revision_id
 WHERE sr.record_id=b.record_id AND (sr.revision_id=b.current_revision_id OR r.operation='VOID')
 AND (si.recipient_unit_id=ANY(%s::uuid[])
 OR EXISTS(SELECT 1 FROM farm.warehouses sw WHERE (sw.warehouse_id=si.from_warehouse_id OR sw.warehouse_id=si.to_warehouse_id)
  AND sw.station_id=ANY(%s::uuid[]))
 OR EXISTS(SELECT 1 FROM farm.management_groups sg WHERE sg.group_id=si.recipient_group_id AND sg.station_id=ANY(%s::uuid[]))))
 OR EXISTS(SELECT 1 FROM farm.material_allocations sm JOIN farm.record_revisions sr ON sr.revision_id=sm.revision_id
 WHERE sr.record_id=b.record_id AND (sr.revision_id=b.current_revision_id OR r.operation='VOID')
 AND sm.to_unit_id=ANY(%s::uuid[])))"""
    selection_params = [
        whole_company,
        unit_ids,
        unit_ids,
        station_ids,
        unit_ids,
        station_ids,
        station_ids,
        unit_ids,
    ]
    if group_id:
        production_group = _group_expression("sl", "sl.unit_id", "sr.occurred_at")
        photo_group = _group_expression("sa", "sa.unit_id", "pc.effective_capture_at")
        inventory_group = _group_expression(
            "si", "coalesce(ra.to_unit_id,ri.recipient_unit_id,si.recipient_unit_id)", "sr.occurred_at"
        )
        allocation_group = _group_expression("sm", "sm.to_unit_id", "sr.occurred_at")
        effective = "sr.revision_id=CASE WHEN r.operation='VOID' THEN r.supersedes_revision_id ELSE b.current_revision_id END"
        selection = f"""(EXISTS(SELECT 1 FROM farm.production_record_locations sl
 JOIN farm.record_revisions sr ON sr.revision_id=sl.revision_id
 WHERE sr.record_id=b.record_id AND ({effective}) AND sl.unit_id=ANY(%s::uuid[])
 AND ({production_group})=%s)
 OR EXISTS(SELECT 1 FROM farm.photo_records sp JOIN farm.photo_assignment_revisions sa ON sa.photo_id=sp.photo_id
 JOIN farm.photo_content_revisions pc ON pc.revision_id=b.current_revision_id
 WHERE sp.record_id=b.record_id AND sa.assignment_id=CASE WHEN r.operation='VOID' THEN
  (SELECT old.assignment_id FROM farm.photo_assignment_revisions old WHERE old.photo_id=sp.photo_id
   AND old.state<>'RETRACTED' ORDER BY old.assignment_version DESC LIMIT 1) ELSE sp.current_assignment_id END
 AND sa.unit_id=ANY(%s::uuid[]) AND ({photo_group})=%s)
 OR EXISTS(SELECT 1 FROM farm.inventory_line_versions si JOIN farm.record_revisions sr ON sr.revision_id=si.revision_id
 LEFT JOIN farm.inventory_line_versions ri ON ri.line_id=si.return_issue_line_id
  AND ri.revision_id=si.return_issue_revision_id AND ri.organization_id=si.organization_id
 LEFT JOIN farm.material_allocations ra ON ra.allocation_id=si.return_allocation_id
  AND ra.revision_id=si.return_allocation_revision_id AND ra.organization_id=si.organization_id
 WHERE sr.record_id=b.record_id AND ({effective})
 AND (si.recipient_unit_id=ANY(%s::uuid[]) OR si.recipient_group_id=%s
  OR (si.return_allocation_id IS NOT NULL AND ra.to_unit_id=ANY(%s::uuid[]))
  OR (si.return_allocation_id IS NULL AND (ri.recipient_unit_id=ANY(%s::uuid[]) OR ri.recipient_group_id=%s)))
 AND coalesce(si.recipient_group_id,
  CASE WHEN si.group_context_basis IS NULL AND si.return_allocation_id IS NULL THEN ri.recipient_group_id END,
  ({inventory_group}))=%s)
 OR EXISTS(SELECT 1 FROM farm.material_allocations sm JOIN farm.record_revisions sr ON sr.revision_id=sm.revision_id
 WHERE sr.record_id=b.record_id AND ({effective}) AND sm.to_unit_id=ANY(%s::uuid[])
 AND ({allocation_group})=%s))"""
        selection_params = [
            unit_ids,
            group_id,
            unit_ids,
            group_id,
            unit_ids,
            group_id,
            unit_ids,
            unit_ids,
            group_id,
            group_id,
            unit_ids,
            group_id,
        ]
    pending = None
    if "records.review" in permissions and reviewer:
        pending = tx.one(
            f"""SELECT count(*) n FROM farm.business_records b
 JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id WHERE b.organization_id=%s AND ({acl})
 AND r.review_requirement='REQUIRED' AND NOT EXISTS(SELECT 1 FROM farm.record_reviews v WHERE v.revision_id=r.revision_id) AND {selection}""",
            [tx.org, *params, *selection_params],
        )["n"]
    discrepancy = tx.one(
        f"""SELECT count(*) n FROM farm.record_discrepancies d JOIN farm.business_records b USING(record_id)
 JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
 WHERE d.organization_id=%s AND d.status='OPEN' AND (b.original_author_id=%s OR %s) AND ({acl}) AND {selection}""",
        [tx.org, tx.actor, reviewer, *params, *selection_params],
    )["n"]
    return {
        "state": "AVAILABLE",
        "pending_count": pending,
        "discrepancy_count": discrepancy,
        "visibility_scope": "AUTHORIZED_RECORDS" if reviewer else "OWN_RECORDS",
        "aggregation_basis": "OCCURRENCE_GROUP" if group_id else "SELECTED_RECORDS",
        "unproven_group_excluded": bool(group_id),
    }
