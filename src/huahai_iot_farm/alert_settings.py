"""预警重做：提醒设置（公司默认值 / 塘提醒项 / 接收人）。

版本规则（乐观锁 expected_version）：
- 默认值 / 塘提醒项：取该范围内各行 version 的最大值（没有行为 0）。每次保存把所有提交的行升到“旧最大值+1”，
  且保存列表至少 1 项，所以保存后最大值必然前进，不会出现“删光后回到 0”的 ABA。
- 接收人：只有手动名单，没有版本列；版本 = 手动名单内容的指纹（48 位整数）。名单没变指纹就不变，
  有人加减则指纹变化，等价于按内容比较并交换。
"""

from __future__ import annotations

import hashlib
import logging
from decimal import Decimal

import psycopg

from . import koi_manual, pond_alerts, soil_alert_rules
from .overview import visible_units
from .repository import fail
from .task_scopes import human_member_sql

log = logging.getLogger(__name__)

READ = "iot.alerts.read"
CONFIGURE = "iot.alerts.configure"
# 默认值与提醒项的展示顺序：先 5 个常用指标，其余按指标编号。
DEFAULT_ORDER = [41206, 41201, 41202, 41207, 41208]
LEVEL_KEYS = ("warn_low", "warn_high", "crit_low", "crit_high")
# 锦鲤通道新增的指标编码：只在锦鲤公司的提醒设置里可选（水产养殖公司的界面与改动前一致）
KOI_ONLY_METRICS = koi_manual.KOI_ONLY_METRICS


def _rank(code):
    return (DEFAULT_ORDER.index(code), code) if code in DEFAULT_ORDER else (len(DEFAULT_ORDER), code)


def _num(value):
    if value is None:
        return None
    value = Decimal(value)
    return format(value.normalize() if value != 0 else Decimal(0), "f")


def metric_options():
    return [
        {"code": int(o["code"]), "name": o["label"], "unit": o.get("unit")}
        for o in pond_alerts.metric_options()
    ]


def _metric_lookup():
    return {o["code"]: o for o in metric_options()}


def _company_metric_lookup(tx):
    """本公司提醒设置可选的指标：非锦鲤公司去掉锦鲤专用编码。"""
    known = _metric_lookup()
    if koi_manual.is_koi(tx):
        return known
    return {code: o for code, o in known.items() if code not in KOI_ONLY_METRICS}


def _field_metric_lookup():
    """地块可选的土壤四项（名字和单位取指标目录）。"""
    known = _metric_lookup()
    return {code: known[code] for code in soil_alert_rules.SOIL_METRICS if code in known}


def _unit_type(tx, unit_id):
    row = tx.one(
        "SELECT unit_type FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
        (tx.org, unit_id),
    )
    return (row or {}).get("unit_type")


def _place(unit_type):
    """提示里的单元称呼：地块写“这块地”，塘口照旧“这口塘”。"""
    return "这块地" if unit_type == "FIELD" else "这口塘"


def _field_profile(tx, unit_id):
    return tx.one(
        """SELECT u.unit_id,u.created_at,p.soil_texture,p.field_capacity_pct,p.updated_at
 FROM farm.production_units u LEFT JOIN farm.field_profiles p
 ON p.organization_id=u.organization_id AND p.unit_id=u.unit_id
 WHERE u.organization_id=%s AND u.unit_id=%s""",
        (tx.org, unit_id),
    )


def _field_defaults(tx, unit_id):
    """地块此刻的国标默认项（见 soil_alert_rules）。"""
    row = _field_profile(tx, unit_id) or {}
    profile = row if row.get("updated_at") is not None else None
    return soil_alert_rules.default_items({**row, "organization_id": tx.org}, profile)


def _require_known_metrics(tx, items, known=None):
    known = _company_metric_lookup(tx) if known is None else known
    for item in items:
        if item.metric_code not in known:
            fail("UNKNOWN_METRIC", f"不支持的指标：{item.metric_code}", 422)
    return known


def _item_view(row, known, *, enabled=None, configured=True):
    meta = known.get(row["metric_code"], {})
    return {
        "metric_code": row["metric_code"],
        "name": meta.get("name") or str(row["metric_code"]),
        "unit": meta.get("unit"),
        "enabled": row["enabled"] if enabled is None else enabled,
        "configured": configured,
        **{key: _num(row[key]) for key in LEVEL_KEYS},
        "sustain_minutes": row["sustain_minutes"],
    }


# ---------------------------------------------------------------- 公司默认值

def _ensure_defaults(tx):
    """新公司不会自动有默认值；第一次读取时补齐（已有则不动）。"""
    if not tx.one("SELECT 1 AS x FROM farm.alert_defaults WHERE organization_id=%s LIMIT 1", (tx.org,)):
        tx.execute("SELECT farm.alert_seed_defaults(%s)", (tx.org,))


def _default_rows(tx):
    rows = tx.all("SELECT * FROM farm.alert_defaults WHERE organization_id=%s", (tx.org,))
    return sorted(rows, key=lambda r: _rank(r["metric_code"]))


def defaults(tx):
    tx.require(READ)
    _ensure_defaults(tx)
    known = _company_metric_lookup(tx)
    rows = _default_rows(tx)
    return {
        "version": max((r["version"] for r in rows), default=0),
        "items": [_item_view(r, known, enabled=True) for r in rows],
        "metric_options": list(known.values()),
    }


def save_defaults(tx, body):
    def apply():
        tx.require(CONFIGURE)
        _require_known_metrics(tx, body.items)
        tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-defaults:{tx.org}",))
        _ensure_defaults(tx)
        current = tx.one(
            "SELECT coalesce(max(version),0) AS v FROM farm.alert_defaults WHERE organization_id=%s", (tx.org,)
        )["v"]
        if current != body.expected_version:
            fail("VERSION_CONFLICT", "公司默认值刚被别人改过，已为你刷新", 409)
        for item in body.items:
            tx.execute(
                """INSERT INTO farm.alert_defaults(organization_id,metric_code,warn_low,warn_high,crit_low,crit_high,
 sustain_minutes,version,updated_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
 ON CONFLICT (organization_id,metric_code) DO UPDATE SET warn_low=excluded.warn_low,warn_high=excluded.warn_high,
 crit_low=excluded.crit_low,crit_high=excluded.crit_high,sustain_minutes=excluded.sustain_minutes,
 version=excluded.version,updated_by=excluded.updated_by,updated_at=clock_timestamp()""",
                (tx.org, item.metric_code, *(getattr(item, k) for k in LEVEL_KEYS), item.sustain_minutes,
                 current + 1, tx.actor),
            )
        return defaults(tx)

    return tx.command("alert-defaults", body, apply)


# ---------------------------------------------------------------- 探头读数

def _latest_readings(tx, unit_ids, codes):
    """{(unit_id, metric_code): [reading,...]}；读数函数出错不影响设置页。"""
    if not unit_ids or not codes:
        return {}
    try:
        with tx.connection.transaction():
            facts = tx.one(
                "SELECT farm.overview_iot(%s::uuid[], '{}'::uuid[], %s::int[]) AS facts",
                (list(unit_ids), list(codes)),
            )["facts"]
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
        raise
    except psycopg.Error as error:
        log.warning("alert settings: reading query failed (%s)", type(error).__name__)
        return {}
    grouped = {}
    for reading in facts.get("readings") or []:
        # 只看设备读数（与旧预警一致）；无来源标记的空读数不算数据。
        if reading.get("source_type") not in (None, "DEVICE"):
            continue
        grouped.setdefault((str(reading.get("unit_id")), reading.get("metric_code")), []).append(reading)
    return grouped


def _probe(readings):
    """返回 (probe_state, last_value, last_observed_at)。"""
    if not readings:
        return "NO_DATA", None, None
    resolved = [r for r in readings if (r.get("collection_provenance") or {}).get("resolution_state") == "RESOLVED"]
    trusted = [r for r in resolved if r.get("quality") == "GOOD"]
    if not resolved:
        state, pool = "UNBOUND", readings
    elif trusted:
        state, pool = "OK", trusted
    else:
        state, pool = "NO_DATA", resolved  # 探头已绑定，但没有质量合格的读数
    pool = sorted(pool, key=lambda r: str(r.get("observed_at") or ""), reverse=True)
    return state, pool[0].get("value_text"), pool[0].get("observed_at")


# ---------------------------------------------------------------- 接收人

def _access_map(tx, wanted):
    """{key: 能收这口塘预警的人}；wanted = {key: (塘行, [user_id])}。

    能收的人：本公司在职（账号与成员关系都 ACTIVE）、对该塘有范围、且能看预警的人；公司最高负责人始终可以，
    但同样要求账号 ACTIVE（不再只靠负责人判定函数）。系统任务账号不算。注意：只有“最高负责人”可越过塘范围，
    持有配置权的普通成员不行。不论多少口塘、多少人，固定 4 次查询（原先每人 1 次负责人判定、每塘 2 次）。"""
    from .effective_permissions import member_permissions

    everyone = list(dict.fromkeys(str(u) for _, ids in wanted.values() for u in ids))
    result = {key: set() for key in wanted}
    if not everyone:
        return result
    owners = {
        str(r["user_id"])
        for r in tx.all(
            """SELECT b.user_id FROM farm.business_users b
 WHERE b.user_id=ANY(%s::uuid[]) AND b.status='ACTIVE'
 AND farm.business_user_is_company_permission_owner(b.user_id,%s::uuid)""",
            (everyone, tx.org),
        )
    }
    members = tx.all(
        f"""SELECT m.user_id,m.membership_id,m.role_code,m.scope_mode FROM farm.company_memberships m
 JOIN farm.business_users b ON b.user_id=m.user_id
 WHERE m.organization_id=%s AND m.user_id=ANY(%s::uuid[]) AND m.status='ACTIVE' AND b.status='ACTIVE'
 AND {human_member_sql(tx)}""",
        (tx.org, everyone),
    )
    ids = [m["membership_id"] for m in members]
    scopes, overrides = {}, {}
    if ids:
        for row in tx.all(
            """SELECT membership_id,unit_id,station_id,group_id FROM farm.member_scopes
 WHERE organization_id=%s AND membership_id=ANY(%s::uuid[])
 AND valid_from<=now() AND (valid_until IS NULL OR valid_until>now())""",
            (tx.org, ids),
        ):
            scopes.setdefault(row["membership_id"], []).append(row)
        for row in tx.all(
            """SELECT membership_id,permission_code,allowed FROM farm.member_permission_overrides
 WHERE organization_id=%s AND membership_id=ANY(%s::uuid[])""",
            (tx.org, ids),
        ):
            overrides.setdefault(row["membership_id"], []).append(row)
    readers = {}
    for member in members:
        perms = member_permissions(tx, member, overrides.get(member["membership_id"], []), is_owner=False)
        if READ in perms:
            readers.setdefault(str(member["user_id"]), []).append(member)

    def covers(member, unit):
        if member["scope_mode"] == "ALL_COMPANY":
            return True
        return any(
            (s["unit_id"] is not None and str(s["unit_id"]) == str(unit["unit_id"]))
            or (s["station_id"] is not None and str(s["station_id"]) == str(unit["station_id"]))
            or (s["group_id"] is not None and str(s["group_id"]) == str(unit["group_id"]))
            for s in scopes.get(member["membership_id"], [])
        )

    for key, (unit, user_ids) in wanted.items():
        for user_id in dict.fromkeys(str(u) for u in user_ids):
            if user_id in owners or any(covers(m, unit) for m in readers.get(user_id, [])):
                result[key].add(user_id)
    return result


def _access_set(tx, unit, user_ids):
    """这些人里，哪些能收这口塘的预警（口径见 _access_map）。"""
    return _access_map(tx, {"unit": (unit, user_ids)})["unit"]


def _recipient_sets(tx, unit_ids):
    """{unit_id: {"responsible": [user_id], "manual": [user_id]}}；只含此刻仍在职且对该塘有权限的人。"""
    unit_ids = [str(u) for u in unit_ids]
    result = {u: {"responsible": [], "manual": []} for u in unit_ids}
    if not unit_ids:
        return result
    for row in tx.all(
        """SELECT DISTINCT u.unit_id::text AS unit_id, m.user_id
 FROM farm.member_responsibilities r
 JOIN farm.company_memberships m ON m.organization_id=r.organization_id AND m.membership_id=r.membership_id
 JOIN farm.business_users b ON b.user_id=m.user_id
 CROSS JOIN LATERAL unnest(r.unit_ids) AS u(unit_id)
 WHERE r.organization_id=%s AND u.unit_id=ANY(%s::uuid[]) AND m.status='ACTIVE' AND b.status='ACTIVE'""",
        (tx.org, unit_ids),
    ):
        result[row["unit_id"]]["responsible"].append(row["user_id"])
    for row in tx.all(
        """SELECT ar.unit_id::text AS unit_id, ar.user_id FROM farm.alert_recipients ar
 JOIN farm.business_users b ON b.user_id=ar.user_id AND b.status='ACTIVE'
 WHERE ar.organization_id=%s AND ar.unit_id=ANY(%s::uuid[]) AND ar.source='MANUAL'""",
        (tx.org, unit_ids),
    ):
        result[row["unit_id"]]["manual"].append(row["user_id"])
    units = {
        str(r["unit_id"]): r
        for r in tx.all(
            "SELECT unit_id,station_id,group_id FROM farm.production_units WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
            (tx.org, unit_ids),
        )
    }
    wanted = {
        key: (units[key], [*found["responsible"], *found["manual"]])
        for key, found in result.items()
        if key in units and (found["responsible"] or found["manual"])
    }
    access = _access_map(tx, wanted)
    for key, found in result.items():
        ok = access.get(key, set())
        found["responsible"] = [u for u in found["responsible"] if str(u) in ok]
        found["manual"] = [u for u in found["manual"] if str(u) in ok]
    return result


def _managers(tx):
    return [r["alert_company_managers"] for r in tx.all("SELECT farm.alert_company_managers()")]


def _fallback_managers_many(tx, unit_ids):
    """{unit_id: 没有人负责时的公司负责人}；只保留对该塘有权限的人（最高负责人始终在内）。
    批量，查询次数固定。"""
    keys = [str(u) for u in unit_ids]
    if not keys:
        return {}
    units = {
        str(r["unit_id"]): r
        for r in tx.all(
            "SELECT unit_id,station_id,group_id FROM farm.production_units WHERE organization_id=%s"
            " AND unit_id=ANY(%s::uuid[])",
            (tx.org, keys),
        )
    }
    managers = list(dict.fromkeys(_managers(tx))) if units else []
    access = _access_map(tx, {key: (unit, managers) for key, unit in units.items()})
    return {key: [u for u in managers if str(u) in access.get(key, set())] for key in keys}


def _fallback_managers(tx, unit_id):
    """没有人负责时的公司负责人；只保留对这口塘有权限的人（最高负责人始终在内）。"""
    return _fallback_managers_many(tx, [unit_id])[str(unit_id)]


def resolve_recipients(tx, unit_id):
    """实际要通知的人：手动 ∪ 塘负责人；都没有时是公司负责人。给评价器/通知用，不做调用者权限检查。"""
    found = _recipient_sets(tx, [unit_id])[str(unit_id)]
    people = list(dict.fromkeys([*found["responsible"], *found["manual"]]))
    return people or _fallback_managers(tx, unit_id)


def _manual_version(tx, unit_id):
    rows = tx.all(
        "SELECT user_id FROM farm.alert_recipients WHERE organization_id=%s AND unit_id=%s AND source='MANUAL'",
        (tx.org, unit_id),
    )
    digest = hashlib.sha256(",".join(sorted(str(r["user_id"]) for r in rows)).encode()).digest()
    return int.from_bytes(digest[:6], "big")


def subscription_remaining(tx, user_ids, appid=None, template_id=None):
    """{user_id: 小程序剩余订阅次数}。订阅表只许本人读：有配置权的人经定义者权限计数函数看别人的次数，
    其他人只能看到自己的（别人的记 0）。"""
    ids = [str(u) for u in user_ids]
    if not ids:
        return {}
    if CONFIGURE in tx.permissions():
        rows = tx.all(
            "SELECT user_id,remaining FROM farm.alert_subscription_remaining(%s::uuid[],%s,%s)",
            (ids, appid, template_id),
        )
        return {r["user_id"]: r["remaining"] for r in rows}
    from .alert_notifications import GRANT_NOT_SUPERSEDED

    rows = tx.all(
        "SELECT s.user_id,count(*)::int AS n FROM farm.pond_alert_subscriptions s WHERE s.organization_id=%s "
        "AND s.user_id=ANY(%s::uuid[]) AND s.result='accept' AND s.available "
        "AND (%s::text IS NULL OR s.appid=%s) AND (%s::text IS NULL OR s.template_id=%s) "
        f"AND {GRANT_NOT_SUPERSEDED} GROUP BY s.user_id",
        (tx.org, ids, appid, appid, template_id, template_id),
    )
    return {r["user_id"]: r["n"] for r in rows}


def _channels(tx, user_ids):
    ids = list(user_ids)
    if not ids:
        return {}
    quota = subscription_remaining(tx, ids)
    # 服务号绑定只认当前配置的服务号 AppID（openid 换了服务号就发不出去）；未开通 / 未配置一律 False。
    # 未记 AppID 的旧行与发送侧口径一致，照认。tx.oa_binding 由 API 注入（见 api.run）。
    oa = getattr(tx, "oa_binding", None)
    app_id = oa.app_id if oa is not None and oa.enabled else None
    bound = {}
    if app_id:
        bound = {
            r["user_id"]: r["subscribed"]
            for r in tx.all(
                """SELECT user_id,subscribed FROM farm.alert_channel_bindings
 WHERE organization_id=%s AND user_id=ANY(%s::uuid[]) AND channel='WECHAT_OA'
 AND (appid IS NULL OR appid=%s)""",
                (tx.org, ids, app_id),
            )
        }
    sms = {
        r["user_id"]
        for r in tx.all(
            "SELECT user_id FROM farm.business_users WHERE user_id=ANY(%s::uuid[]) AND phone_verified_at IS NOT NULL",
            (ids,),
        )
    }
    return {
        u: {
            "miniapp_remaining": quota.get(u, 0),
            "oa_bound": u in bound,
            "oa_subscribed": bound.get(u),  # 绑定时 / 发送遇“未关注”时记下；查不到或未绑定为 null
            "sms": u in sms,
        }
        for u in ids
    }


def _recipient_views(tx, found):
    manager_fallback = not (found["responsible"] or found["manual"])
    people = (
        [(u, "MANAGER") for u in _fallback_managers(tx, found["unit_id"])]
        if manager_fallback
        else [(u, "RESPONSIBLE") for u in found["responsible"]]
        + [(u, "MANUAL") for u in found["manual"] if u not in found["responsible"]]
    )
    people = list(dict.fromkeys(people))
    ids = [u for u, _ in people]
    names = (
        {r["user_id"]: r["display_name"]
         for r in tx.all("SELECT user_id,display_name FROM farm.business_users WHERE user_id=ANY(%s::uuid[])", (ids,))}
        if ids else {}
    )
    channels = _channels(tx, ids)
    return manager_fallback, [
        {"user_id": u, "name": names.get(u), "source": source, "channels": channels[u]} for u, source in people
    ]


# ---------------------------------------------------------------- 塘设置

def _unit_rows(tx, unit_id):
    return tx.all("SELECT * FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s", (tx.org, unit_id))


def unit_settings(tx, unit_id):
    tx.require(READ)
    tx.resource("unit", unit_id)
    return _unit_settings(tx, unit_id)


def _field_items(tx, unit_id, rows, known):
    """地块的设置项：自设行（CUSTOM / 停用为 null）、没自设时的国标默认项（STANDARD，附说明）、
    其余土壤指标以“未开启”预填（null）。"""
    items = {}
    for code, row in rows.items():
        items[code] = {**_item_view(row, known), "source": "CUSTOM" if row["enabled"] else None}
    for code, row in _field_defaults(tx, unit_id).items():
        if code not in items:
            items[code] = {
                **_item_view(row, known, configured=False),
                "source": "STANDARD",
                "standard_text": soil_alert_rules.standard_text(row),
            }
    blank = {"enabled": False, **dict.fromkeys(LEVEL_KEYS),
             "sustain_minutes": soil_alert_rules.std.SOIL_ALERT_SUSTAIN_MINUTES}
    for code in known:
        if code not in items:
            view = _item_view({**blank, "metric_code": code}, known, configured=False)
            items[code] = {**view, "source": None}
    return items


def _unit_settings(tx, unit_id):
    _ensure_defaults(tx)
    rows = {r["metric_code"]: r for r in _unit_rows(tx, unit_id)}
    if _unit_type(tx, unit_id) == "FIELD":
        known = _field_metric_lookup()
        items = _field_items(tx, unit_id, rows, known)
    else:
        known = _company_metric_lookup(tx)
        items = {
            code: {**_item_view(row, known), "source": "CUSTOM" if row["enabled"] else None}
            for code, row in rows.items()
        }
        # 默认值里还没配过的指标，以“未开启”的状态预填，方便在页面上直接打开。
        for row in _default_rows(tx):
            if row["metric_code"] not in items:
                view = _item_view(row, known, enabled=False, configured=False)
                items[row["metric_code"]] = {**view, "source": None}
    readings = _latest_readings(tx, [unit_id], list(items))
    can_see_values = "iot.telemetry.read" in tx.permissions()
    for code, item in items.items():
        item["probe_state"], item["last_value"], item["last_observed_at"] = _probe(
            readings.get((str(unit_id), code), [])
        )
        if not can_see_values:
            item["last_value"] = item["last_observed_at"] = None
    found = {**_recipient_sets(tx, [unit_id])[str(unit_id)], "unit_id": unit_id}
    fallback, recipients = _recipient_views(tx, found)
    return {
        "unit_id": unit_id,
        "version": max((r["version"] for r in rows.values()), default=0),
        "items": [items[code] for code in sorted(items, key=_rank)],
        "recipients": recipients,
        "recipients_fallback": fallback,
        "recipients_version": _manual_version(tx, unit_id),
        "metric_options": list(known.values()),
    }


def save_unit_items(tx, unit_id, body):
    def apply():
        tx.require(CONFIGURE)
        tx.resource("unit", unit_id)
        # 地块只接受土壤四项；塘口照旧（本公司可选的水质指标）
        unit_type = _unit_type(tx, unit_id)
        field = unit_type == "FIELD"
        _require_known_metrics(tx, body.items, _field_metric_lookup() if field else None)
        tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-items:{tx.org}:{unit_id}",))
        current = tx.one(
            "SELECT coalesce(max(version),0) AS v FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s",
            (tx.org, unit_id),
        )["v"]
        if current != body.expected_version:
            fail("VERSION_CONFLICT", f"{_place(unit_type)}的提醒设置刚被别人改过，已为你刷新", 409)
        for item in body.items:
            tx.execute(
                """INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,enabled,warn_low,warn_high,
 crit_low,crit_high,sustain_minutes,version,updated_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
 ON CONFLICT (organization_id,unit_id,metric_code) DO UPDATE SET enabled=excluded.enabled,
 warn_low=excluded.warn_low,warn_high=excluded.warn_high,crit_low=excluded.crit_low,crit_high=excluded.crit_high,
 sustain_minutes=excluded.sustain_minutes,version=excluded.version,updated_by=excluded.updated_by,
 updated_at=clock_timestamp()""",
                (tx.org, unit_id, item.metric_code, item.enabled, *(getattr(item, k) for k in LEVEL_KEYS),
                 item.sustain_minutes, current + 1, tx.actor),
            )
        tx.execute(
            """DELETE FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s AND metric_code<>ALL(%s::int[])""",
            (tx.org, unit_id, [i.metric_code for i in body.items]),
        )
        return _unit_settings(tx, unit_id)

    return tx.command(f"alert-items:{unit_id}", body, apply)


# ---------------------------------------------------------------- 接收人保存

def save_unit_recipients(tx, unit_id, body):
    def apply():
        tx.require(CONFIGURE)
        unit = tx.resource("unit", unit_id)
        tx.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"alert-recipients:{tx.org}:{unit_id}",)
        )
        place = _place(_unit_type(tx, unit_id))
        if _manual_version(tx, unit_id) != body.expected_version:
            fail("VERSION_CONFLICT", f"{place}的接收人刚被别人改过，已为你刷新", 409)
        wanted = [str(u) for u in body.user_ids]
        responsible = {str(u) for u in _recipient_sets(tx, [unit_id])[str(unit_id)]["responsible"]}
        manual = [u for u in wanted if u not in responsible]  # 负责人自动接收，不重复登记也不再校验
        if set(manual) - _access_set(tx, unit, manual):
            fail("RECIPIENT_NO_ACCESS", f"只能选择有{place}查看权限的在职成员", 422)
        tx.execute(
            """DELETE FROM farm.alert_recipients WHERE organization_id=%s AND unit_id=%s AND source='MANUAL'
 AND user_id<>ALL(%s::uuid[])""",
            (tx.org, unit_id, manual),
        )
        for user_id in manual:
            tx.execute(
                """INSERT INTO farm.alert_recipients(organization_id,unit_id,user_id,source,created_by)
 VALUES(%s,%s,%s,'MANUAL',%s) ON CONFLICT (organization_id,unit_id,user_id) DO UPDATE SET source='MANUAL'""",
                (tx.org, unit_id, user_id, tx.actor),
            )
        return _unit_settings(tx, unit_id)

    return tx.command(f"alert-recipients:{unit_id}", body, apply)


# ---------------------------------------------------------------- 总览

def _add_field_defaults(tx, units, items):
    """地块：把还没自设的国标默认项当作开启项计入 items（{unit_id: [行]}），
    总览不再误报“还没有开启任何提醒”。"""
    fields = [u for u in units if u.get("unit_type") == "FIELD"]
    if not fields:
        return
    rows = {
        str(r["unit_id"]): r
        for r in tx.all(
            """SELECT u.unit_id,u.created_at,p.soil_texture,p.field_capacity_pct,p.updated_at
 FROM farm.production_units u LEFT JOIN farm.field_profiles p
 ON p.organization_id=u.organization_id AND p.unit_id=u.unit_id
 WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[])""",
            (tx.org, [u["unit_id"] for u in fields]),
        )
    }
    for unit in fields:
        key = str(unit["unit_id"])
        row = rows.get(key) or {}
        profile = row if row.get("updated_at") is not None else None
        configured = {r["metric_code"] for r in items.get(key, [])}
        defaults = soil_alert_rules.default_items({**row, "organization_id": tx.org}, profile)
        for code in defaults:
            if code not in configured:
                standard = {"unit_id": unit["unit_id"], "metric_code": code, "enabled": True}
                items.setdefault(key, []).append(standard)


def overview(tx):
    """提醒设置左侧列表：每口塘开了几项、几个人收、有什么问题。"""
    tx.require(READ)
    units = visible_units(tx)
    ids = [u["unit_id"] for u in units]
    if not ids:
        return {"units": []}
    items = {}
    for row in tx.all(
        "SELECT unit_id,metric_code,enabled FROM farm.alert_items WHERE organization_id=%s AND unit_id=ANY(%s::uuid[])",
        (tx.org, ids),
    ):
        items.setdefault(str(row["unit_id"]), []).append(row)
    stations = {
        r["station_id"]: r["name"]
        for r in tx.all("SELECT station_id,name FROM iot.stations WHERE organization_id=%s", (tx.org,))
    }
    known = _metric_lookup()
    _add_field_defaults(tx, units, items)
    found = _recipient_sets(tx, ids)
    fallback = _fallback_managers_many(
        tx, [u for u in ids if not (found[str(u)]["responsible"] or found[str(u)]["manual"])]
    )
    enabled_units = [u for u in ids if any(r["enabled"] for r in items.get(str(u), []))]
    codes = sorted({r["metric_code"] for u in enabled_units for r in items[str(u)] if r["enabled"]})
    readings = _latest_readings(tx, enabled_units, codes)
    result = []
    for unit in units:
        key = str(unit["unit_id"])
        enabled = [r for r in items.get(key, []) if r["enabled"]]
        people = set(found[key]["responsible"]) | set(found[key]["manual"])
        if not people:
            people = set(fallback.get(key, []))
        problems = []
        if not enabled:
            problems.append("还没有开启任何提醒")
        if not people:
            problems.append("没有人会收到提醒")
        for row in sorted(enabled, key=lambda r: _rank(r["metric_code"])):
            state = _probe(readings.get((key, row["metric_code"]), []))[0]
            name = known.get(row["metric_code"], {}).get("name") or str(row["metric_code"])
            place = "本地块" if unit.get("unit_type") == "FIELD" else "本塘"
            if state == "UNBOUND":
                problems.append(f"{place}{name}探头未绑定")
            elif state == "NO_DATA":
                problems.append(f"{place}{name}没有收到可用数据")
        result.append({
            "unit_id": unit["unit_id"],
            "name": unit["name"],
            "code": unit["code"],
            "station_name": stations.get(unit["station_id"]),
            "enabled_count": len(enabled),
            "recipient_count": len(people),
            "problems": problems,
        })
    return {"units": result}
