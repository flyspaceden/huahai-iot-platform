"""设备系统重做：一张设备清单（盒子+探头）、系统算出的数据状态、报修工单。

建在已上线的采集设备数据之上（盒子所在塘、探头所在盒子），不另建并行台账。

两种看法：
- 设备负责人（collection.read）：全公司设备清单、全部报修单（后台设备中心）。
- 普通成员（iot.telemetry.read，按塘范围）：只看装在自己可见塘里的设备，只给这些设备报修，
  只看这些塘的报修单（小程序“我的塘 / 设备”）。开始维修 / 完成仍需 collection.deploy。
- 报修（建报修单）另需 repairs.report（权限清单“设备 · 报修”），能看设备不等于能报修。
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta


from . import collection_repository as collection_repo
from . import collection_service as collection
from . import pond_map_service as collection_identity
from .repository import FarmError, fail

COMPANY_VIEW = "collection.read"
POND_VIEW = "iot.telemetry.read"  # 能看这口塘数据的人，就能看塘里的设备
REPORT = "repairs.report"  # 报修
DEVICE_NOT_FOUND = "设备不存在或已不在本公司"
DEVICE_NOT_INSTALLED = "设备还没有装到塘里，请联系设备负责人报修"
POND_ONLY = "只能给自己可见的塘里的设备报修"

DELAYED_AFTER = timedelta(minutes=30)
OFFLINE_AFTER = timedelta(hours=6)
STATUS_ORDER = {"OFFLINE": 0, "NO_DATA": 1, "DELAYED": 2, "NOT_INSTALLED": 3, "NORMAL": 4}
STATUS_LABELS = {
    "NORMAL": "正常", "DELAYED": "数据延迟", "OFFLINE": "离线", "NO_DATA": "从未收到数据", "NOT_INSTALLED": "未安装",
}
# 没有探头、也从没有过读数的盒子：{link_state: (行上的文字, 归到哪个数据状态)}；状态卡、筛选、概况、排序都按后者
LINK_STATES = {
    "NOT_SET_UP": ("还没装好", "NOT_INSTALLED"),
    "ONLINE": ("已上线，待加探头", "NORMAL"),
    "CONTACT_LOST": ("联系中断", "DELAYED"),
    "OFFLINE": ("离线", "OFFLINE"),
}
RESOLUTION_LABELS = {"FIXED": "修好了", "REPLACED": "换了新设备", "RETIRED": "报废", "NO_FAULT": "检查没问题"}


def _data_status(installed, last, now):
    if not installed:
        return "NOT_INSTALLED"
    if last is None:
        return "NO_DATA"
    age = now - last
    return "NORMAL" if age <= DELAYED_AFTER else "DELAYED" if age <= OFFLINE_AFTER else "OFFLINE"


def _link_state(phase, contact, now):
    """没有探头、也从没有过读数的盒子现在到哪一步。
    phase 是最近一次接入会话的阶段，contact 是平台最近收到它联系的时间。
    会话没到 READY 一律算没装好：装机证明没通过的盒子也会留下联系时间，不能当成已上线。
    装好了（或没有接入会话的老盒子）却从没联系过为 None：照旧是“从未收到数据”。"""
    if phase and phase != "READY":
        return "NOT_SET_UP"
    if contact is None:
        return None
    age = now - contact
    return "ONLINE" if age <= DELAYED_AFTER else "CONTACT_LOST" if age <= OFFLINE_AFTER else "OFFLINE"


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def sensor_display_name(name, *, technical_id=None, model=None, address=None, physical_id=None):
    """探头显示名：用户起的名称 > 型号 + 地址 > 短编号。登记时没起名会存成技术编号/UUID，这种不直接给人看。"""
    text = (name or "").strip()
    if text and text != technical_id and not _UUID.search(text):
        return text
    parts = [model] if model else []
    if address is not None:
        parts.append(f"地址{address}")
    if parts:
        return " · ".join(parts if model else ["探头", *parts])
    return "探头 #" + str(physical_id or technical_id or "")[:6].replace("-", "")


_TRAILING_COUNT = re.compile(r"\s*[(（]\d+[)）]\s*$")


def clean_model_name(text):
    """型号名展示整理：去掉“使用说明书”、结尾的“(数字)”/“（数字）”与首尾空格（模板常取自说明书文件名）。"""
    value = _TRAILING_COUNT.sub("", str(text or "").replace("使用说明书", "")).strip()
    return value or None


def template_model_names(tx, template_ids, cache):
    """{template_id: 整理后的型号名 | None}：只查 cache 里还没有的，一次查询（farm.sensor_template_model_names，
    取最新版本）。查询失败按“没查到”处理（savepoint 内），不拖垮调用方。"""
    missing = sorted({str(t) for t in template_ids if t} - cache.keys())
    if missing:
        found = {}
        try:
            with tx.connection.transaction():
                found = {
                    r["template_id"]: clean_model_name(r["model_name"])
                    for r in tx.all("SELECT * FROM farm.sensor_template_model_names(%s::text[])", (missing,))
                }
        except Exception:  # 型号名只是展示：任何错误都按“没查到”处理
            pass
        for t in missing:
            cache[t] = found.get(t)
    return cache


def resolve_model(template, cache):
    """型号：配置里的 model_name > 目录里该 template_id 的最新型号名 > 无（调用方退到“地址N”，不把 template_id 原样给人看）。"""
    template = template or {}
    name = clean_model_name(template.get("model_name"))
    if name:
        return name
    tid = template.get("template_id")
    return cache.get(str(tid)) if tid else None


def _sensor_name(tx, row, models):
    installation = row.get("current_installation") or {}
    technical = installation.get("technical_asset_id")
    name = (row.get("name") or "").strip()
    if name and name != technical and not _UUID.search(name):
        return name
    gateway = str(installation.get("gateway_id") or "")
    if gateway and gateway not in models:
        try:
            config = collection_repo.evidence(tx, gateway).get("config") or {}
        except FarmError:  # 配置读不到时退回地址/短编号，不让清单整体失败
            config = {}
        devices = {d.get("asset_id"): d.get("template") or {} for d in config.get("devices", [])}
        cache = models.setdefault("_catalog", {})
        template_model_names(tx, [t.get("template_id") for t in devices.values() if not t.get("model_name")], cache)
        models[gateway] = {asset: resolve_model(t, cache) for asset, t in devices.items()}
    return sensor_display_name(
        name,
        technical_id=technical,
        model=models.get(gateway, {}).get(technical),
        address=installation.get("modbus_address"),
        physical_id=row.get("physical_asset_id"),
    )


def _company_wide(tx):
    """True = 设备负责人（全公司）；False = 按塘范围的普通成员；两者都不是 → 403。"""
    permissions = tx.permissions()
    if COMPANY_VIEW in permissions:
        return True
    tx.require(POND_VIEW)
    return False


def _pond_equipment(tx, kind):
    """按塘范围：只要当前装在本人可见塘里的盒子 / 探头（范围由采集归属与 tx.resource 判定）。"""
    collection_identity.member(tx)
    if kind == "GATEWAY":
        ids = tx.all(
            "SELECT (e.value->>'gateway_id')::uuid AS equipment_id"
            " FROM farm.collection_gateway_catalog() e(value) ORDER BY 1"
        )
        scope = collection_repo.gateway_scope
    else:
        ids = tx.all(
            "SELECT physical_asset_id AS equipment_id FROM farm.physical_sensor_assets"
            " WHERE organization_id=%s ORDER BY 1",
            (tx.org,),
        )
        scope = collection_repo.sensor_scope
    rows = []
    for row in ids:
        identifier = row["equipment_id"]
        if not collection_repo.can_scope(lambda identifier=identifier: scope(tx, identifier)):
            continue
        item = collection._equipment_row(tx, kind, identifier)
        if (item.get("current_deployment") or {}).get("unit_id"):
            rows.append(item)
    return rows


def _desired_assets(tx, gateway_ids):
    """{gateway_id: {asset_id,...} | None}：各盒子当前待下发配置（desired_revision）里的设备编号，一条查询取齐。
    读不到（已不在本公司等）为 None：无法判断，不报待同步。只取 asset_id，不取整份配置。"""
    ids = sorted({str(g) for g in gateway_ids if g})
    if not ids:
        return {}
    rows = tx.all(
        """SELECT x.gateway_id::text AS gateway_id, (d.proof IS NOT NULL) AS found,
 coalesce((SELECT jsonb_agg(dev->>'asset_id') FROM jsonb_array_elements(d.proof->'config'->'devices') dev),
          '[]'::jsonb) AS assets
 FROM unnest(%s::uuid[]) AS x(gateway_id)
 CROSS JOIN LATERAL (SELECT farm.collection_gateway_evidence(x.gateway_id) AS e) cur
 CROSS JOIN LATERAL (SELECT CASE
   WHEN cur.e IS NULL THEN NULL
   WHEN coalesce((cur.e->>'desired_revision')::bigint,0) > 0
        AND (cur.e->>'desired_revision') IS DISTINCT FROM (cur.e->>'config_revision')
     THEN farm.collection_gateway_evidence(x.gateway_id,(cur.e->>'desired_revision')::bigint)
   ELSE cur.e END AS proof) d""",
        (ids,),
    )
    return {r["gateway_id"]: (set(r["assets"] or []) if r["found"] else None) for r in rows}


def _pending_changes(tx, sensors):
    """探头换盒（TRANSFER）登记后、采集配置计划还没导入的那一侧：
    {change_id: [{change_id, plan: SOURCE|TARGET, gateway_id}]}。

    只看各探头“当前安装所依据的那次换盒”（计划仍有效：是该登记的最新版本、未作废、安装已核实），
    按盒子当前待下发的配置判断：SOURCE = 源盒子配置里还有这只探头；TARGET = 目标盒子配置里还没有计划里的探头。
    只返回编号与方向，不返回配置内容。查询次数固定（换盒登记 1 次 + 涉及的盒子配置 1 次），与探头数无关。"""
    bases = []
    for row in sensors:
        installation = row.get("current_installation") or {}
        change_id = installation.get("basis_change_id")
        if change_id and installation.get("resolution_state", "RESOLVED") == "RESOLVED":
            bases.append(str(change_id))
    bases = sorted(set(bases))
    pending = {change_id: [] for change_id in bases}
    if not bases:
        return pending
    changes = tx.all(
        """SELECT c.change_id::text AS change_id,c.payload FROM farm.collection_changes c
 WHERE c.organization_id=%s AND c.change_id=ANY(%s::uuid[]) AND c.change_kind='TRANSFER' AND c.operation<>'VOID'
 AND c.revision=(SELECT max(h.revision) FROM farm.collection_changes h
                 WHERE h.organization_id=c.organization_id AND h.record_id=c.record_id)""",
        (tx.org, bases),
    )
    plans = []
    for change in changes:
        payload = change["payload"] or {}
        plans.append((
            change["change_id"],
            payload.get("source_gateway_id"),
            payload.get("target_gateway_id"),
            (payload.get("source_installation") or {}).get("technical_asset_id"),
            ((payload.get("configuration_plan") or {}).get("target_device") or {}).get("asset_id"),
        ))
    assets = _desired_assets(tx, [g for plan in plans for g in plan[1:3]])
    for change_id, source_gateway, target_gateway, source_ref, planned in plans:
        target_devices = assets.get(str(target_gateway)) if target_gateway else None
        source_devices = assets.get(str(source_gateway)) if source_gateway else None
        target_done = target_devices is not None and planned in target_devices
        items = []
        if source_devices is not None and source_ref in source_devices and not (
            str(source_gateway) == str(target_gateway) and source_ref == planned and target_done
        ):
            items.append({"change_id": change_id, "plan": "SOURCE", "gateway_id": str(source_gateway)})
        if target_devices is not None and not target_done:
            items.append({"change_id": change_id, "plan": "TARGET", "gateway_id": str(target_gateway)})
        pending[change_id] = items
    return pending


def _pending_view(row, pending, all_pending, visible_gateways=None):
    """visible_gateways：按塘成员视图里本人看得见的盒子；看不见的塘里的盒子不在 pending_changes 里出现（F5-M3），
    但 config_pending 仍按全部待同步项给 true（标记照常显示）。设备负责人视图为 None，不过滤。"""
    if row["kind"] == "SENSOR":
        basis = (row.get("current_installation") or {}).get("basis_change_id")
        items = list(pending.get(str(basis), [])) if basis else []
    else:
        items = [item for item in all_pending if item["gateway_id"] == str(row["equipment_id"])]
    shown = items if visible_gateways is None else [i for i in items if i["gateway_id"] in visible_gateways]
    return {"config_pending": bool(items), "pending_changes": shown}


def _probe_address(row):
    installation = (row.get("current_installation") or {}) if row["kind"] == "SENSOR" else {}
    address, bus = installation.get("modbus_address"), installation.get("bus_id")
    return {
        "address": int(address) if isinstance(address, int | str) and str(address).isdigit() else None,
        "bus_id": str(bus) if bus not in (None, "") else None,
    }


def _same_id(value):
    """实物编号归一：按 UUID 比较（大小写、花括号、连字符写法都算同一个）；不是 UUID 的按小写原文。"""
    text = str(value).strip()
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return text.lower()


def _when(value):
    """时间归一为带时区的 datetime；空值或解析不了为 None。"""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(UTC)


def _probe_last_data(tx, sensors):
    """{(gateway_id, technical_asset_id): [(physical_asset_id | None, last_observed_at)]}：
    各探头当前所在盒子上的最后数据时间，一条查询取齐（只查装了探头的盒子）。
    数据按“盒子 + 配置里的设备编号”分组，并带读数里冻结的已解析实物探头编号。"""
    gateway_ids = sorted({
        str((row.get("current_installation") or {}).get("gateway_id"))
        for row in sensors if (row.get("current_installation") or {}).get("gateway_id")
    })
    if not gateway_ids:
        return {}
    result = {}
    for r in tx.all("SELECT * FROM farm.device_probe_last_data(%s::uuid[])", (gateway_ids,)):
        key = (str(r["gateway_id"]), str(r["technical_asset_id"]))
        physical = _same_id(r["physical_asset_id"]) if r.get("physical_asset_id") else None
        result.setdefault(key, []).append((physical, _when(r["last_observed_at"])))
    return result


def _probe_last(row, probe_last):
    """这只探头自己的最后数据时间：必须是它当前所在盒子 + 当前技术编号上的数据；
    读数里带了实物编号时还要是这只探头；并且不早于这次安装与盒子这次部署（换塘）的开始时间——
    换探头、拆下再装回、盒子换塘之前的读数都不算到现在的位置上。
    没有任何数据为 None（不回退到盒子的心跳 / 最后数据时间：盒子在线不代表这只探头有数）。
    函数按组给最大时间：组内最新一条早于开始时间就整组不算（读数时间单调，足够）。"""
    installation = row.get("current_installation") or {}
    gateway, technical = installation.get("gateway_id"), installation.get("technical_asset_id")
    if not gateway or not technical:
        return None
    physical = _same_id(row["equipment_id"])
    starts = [
        _when(installation.get("valid_from")),
        _when((row.get("current_deployment") or {}).get("valid_from")),
    ]
    since = max((at for at in starts if at is not None), default=None)
    times = [
        at for owner, at in probe_last.get((str(gateway), str(technical)), [])
        if at is not None and (owner is None or owner == physical) and (since is None or at >= since)
    ]
    return max(times, default=None)


def devices(tx, *, now=None, unit_id=None, include_scrapped=False):
    company_wide = _company_wide(tx)
    can_report = REPORT in tx.permissions()
    now = now or datetime.now(UTC)
    if unit_id is not None:
        tx.resource("unit", unit_id)
    if company_wide:
        gateways = collection.equipment(tx, "GATEWAY")["items"]
        sensors = collection.equipment(tx, "SENSOR")["items"]
    else:
        gateways, sensors = _pond_equipment(tx, "GATEWAY"), _pond_equipment(tx, "SENSOR")
    # 已报废的盒子（及仍记在它名下的探头）默认不列；include_scrapped=True 时列出并灰显，但不计入概况数字
    scrapped = {
        str(g["gateway_id"]) for g in gateways if (g.get("retirement") or {}).get("disposition") == "SCRAPPED"
    }
    scrapped_count = len(scrapped)
    if not include_scrapped:
        gateways = [g for g in gateways if str(g["gateway_id"]) not in scrapped]
        sensors = [x for x in sensors if str(x["gateway_id"]) not in scrapped]
    # 按塘成员看得见的全部盒子（在按单塘筛选之前取）：待同步项只列这些盒子
    visible_gateways = None if company_wide else {str(g["equipment_id"]) for g in gateways}
    all_sensors = sensors  # 盒子的待同步项可能来自别的塘里的探头：按全部可见探头算
    if unit_id is not None:
        def here(row):
            return str((row.get("current_deployment") or {}).get("unit_id")) == str(unit_id)

        gateways, sensors = [g for g in gateways if here(g)], [x for x in sensors if here(x)]
    ids = list({row["gateway_id"] for row in gateways})  # 盒子行用盒子的最后数据时间；探头另算
    last = {
        str(r["gateway_id"]): r
        for r in (tx.all("SELECT * FROM farm.device_last_data(%s::uuid[])", (ids,)) if ids else [])
    }
    with_probes = {
        str(s["gateway_id"]) for s in all_sensors if s.get("current_installation")  # 安装待核实的也算有探头
    }
    # 在塘里、没有探头、也从没有过读数的盒子：另查装到哪一步、最近什么时候联系过平台
    bare = [
        str(g["gateway_id"]) for g in gateways
        if g.get("current_deployment") and str(g["gateway_id"]) not in scrapped | with_probes
        and not any(last.get(str(g["gateway_id"]), {}).get(k) for k in ("last_observed_at", "last_seen_at"))
    ]
    links = {
        str(r["gateway_id"]): r
        for r in (tx.all("SELECT * FROM farm.device_gateway_link(%s::uuid[])", (bare,)) if bare else [])
    }
    # 探头按自己的通道算（盒子上其他探头有数、盒子在线都不算这只探头有数）
    probe_last = _probe_last_data(tx, sensors)
    orders = {
        str(r["device_id"]): r["n"]
        for r in tx.all(
            """SELECT device_id,count(*) n FROM farm.device_work_orders
            WHERE organization_id=%s AND status<>'DONE' GROUP BY device_id""",
            (tx.org,),
        )
    }
    items = []
    models = {}
    pending = _pending_changes(tx, all_sensors)
    all_pending = [item for items in pending.values() for item in items]
    for row in gateways + sensors:
        deployment = row.get("current_deployment") or {}
        installed = bool(deployment) if row["kind"] == "GATEWAY" else bool(row.get("current_installation") and deployment)
        if row["kind"] == "GATEWAY":
            seen = last.get(str(row["gateway_id"]), {})
            last_data = seen.get("last_observed_at") or seen.get("last_seen_at")
        else:
            last_data = _probe_last(row, probe_last)
        status = _data_status(installed, last_data, now)
        link = links.get(str(row["gateway_id"]), {}) if row["kind"] == "GATEWAY" else {}
        link_state = _link_state(link.get("onboarding_phase"), link.get("last_contact_at"), now)
        link_label, board_status = LINK_STATES.get(link_state, (None, status))
        retired = row.get("retirement") if row["kind"] == "GATEWAY" else None
        items.append({
            "kind": row["kind"],
            "kind_label": "盒子" if row["kind"] == "GATEWAY" else "探头",
            "device_id": row["equipment_id"],
            "gateway_id": row["gateway_id"],
            "name": row["name"] if row["kind"] == "GATEWAY" else _sensor_name(tx, row, models),
            "unit_id": deployment.get("unit_id"),
            "unit_name": deployment.get("unit_name"),
            # 不在塘里的盒子给它所属的基地（装到塘时只列这个基地的塘）
            "station_id": deployment.get("station_id")
            or (row.get("home_station_id") if row["kind"] == "GATEWAY" else None),
            "installed": installed,
            "last_data_at": last_data,
            "data_status": status,
            "data_status_label": STATUS_LABELS[status],
            # 没有探头、也从没有过读数的盒子：装到哪一步、最近联系时间；其他设备为空（data_status 照旧给小程序用）
            "link_state": link_state,
            "link_state_label": link_label,
            "last_contact_at": link.get("last_contact_at"),
            # 归到哪个数据状态（状态卡、筛选、概况、排序）；没有 link_state 时就是 data_status
            "board_status": board_status,
            "needs_review": (row.get("discrepancy") or {}).get("state") == "NEEDS_REVIEW",
            "open_orders": orders.get(row["equipment_id"], 0),
            "can_move": company_wide and row["kind"] == "GATEWAY"
            and "DEPLOY" in (row.get("allowed_actions") or []),
            # 拆回 / 报废：与换塘同一权限；已报废的盒子没有这两个动作
            "can_retire": company_wide and row["kind"] == "GATEWAY"
            and "RETIRE" in (row.get("allowed_actions") or []),
            # 拆回 / 报废状态 {disposition: DETACHED|SCRAPPED, label, occurred_at}；在塘或从没拆过为空
            "retirement": {k: retired[k] for k in ("disposition", "label", "occurred_at")}
            if retired else None,
            "scrapped": str(row["gateway_id"]) in scrapped,
            # 换塘时原样带回，服务端据此拒绝基于过期信息的操作（按塘范围的成员不能换塘，不给）。
            "expected": row.get("expected") if company_wide else None,
            "can_report": can_report and (company_wide or installed),
            # 探头当前接在盒子哪条总线、哪个 485 地址（与显示名里的“地址N”同源），换塘时预填；盒子为空
            **_probe_address(row),
            # 采集配置待同步：探头看自己当前依据的换盒登记；盒子看涉及它的那一侧
            **_pending_view(row, pending, all_pending, visible_gateways),
        })
    items.sort(key=lambda i: (
        i["scrapped"], STATUS_ORDER[i["board_status"]] if i["installed"] else 3, -i["open_orders"], i["kind"],
        i["name"] or "",
    ))
    counted = [i for i in items if not i["scrapped"]]
    summary = {key: sum(1 for i in counted if i["board_status"] == key) for key in STATUS_LABELS}
    summary["open_orders"] = sum(i["open_orders"] for i in counted)
    summary["scrapped"] = scrapped_count
    return {
        "items": items,
        "summary": summary,
        "status_labels": STATUS_LABELS,
        "scope": "COMPANY" if company_wide else "PONDS",
    }


# 按塘成员看报修单只给这些字段（M8）：维修方的内部记录（处理说明、指派人、改动人等）不给。
POND_ORDER_FIELDS = (
    "order_id", "device_kind", "device_id", "unit_id", "title", "detail", "photo_ids",
    "status", "status_label", "resolution", "resolution_label", "created_at", "closed_at",
)


def _order_view(row, *, company_wide=True, actor=None, can_update=False):
    view = {
        **row,
        "photo_ids": [str(p) for p in (row.get("photo_ids") or [])],
        "status_label": {"OPEN": "待处理", "IN_PROGRESS": "维修中", "DONE": "已完成"}[row["status"]],
        "resolution_label": RESOLUTION_LABELS.get(row["resolution"]) if row.get("resolution") else None,
    }
    if company_wide:
        return view
    trimmed = {key: view.get(key) for key in POND_ORDER_FIELDS}
    trimmed["created_by_me"] = actor is not None and str(row.get("created_by")) == str(actor)
    if can_update:
        # 有 collection.deploy（能开始 / 完成维修）的按塘用户还需要版本号才能更新这张单
        trimmed["version"] = row.get("version")
    return trimmed


def _ensure_exists(tx, kind, device_id):
    """设备是否属于本公司（不看范围）：不存在 / 已解绑 与“没有权限”分开报。"""
    if kind == "GATEWAY":
        found = tx.one("SELECT farm.collection_gateway_evidence(%s) AS value", (device_id,))["value"]
    else:
        found = tx.one(
            "SELECT 1 AS x FROM farm.physical_sensor_assets"
            " WHERE organization_id=%s AND physical_asset_id=%s",
            (tx.org, device_id),
        )
    if not found:
        fail("DEVICE_NOT_FOUND", DEVICE_NOT_FOUND, 404)


def _device_unit(tx, kind, device_id, *, company_wide=True):
    """报修时确认设备属于本公司且当前账号可见，并带出所在塘。
    按塘范围的成员：设备必须当前装在他可见的塘里。"""
    _ensure_exists(tx, kind, device_id)
    if company_wide:
        row = (
            collection.gateway_detail(tx, device_id) if kind == "GATEWAY" else collection.sensor_detail(tx, device_id)
        )
        return (row.get("current_deployment") or {}).get("unit_id")
    collection_identity.member(tx)
    scope = collection_repo.gateway_scope if kind == "GATEWAY" else collection_repo.sensor_scope
    if not collection_repo.can_scope(lambda: scope(tx, device_id)):
        fail("SCOPE_FORBIDDEN", POND_ONLY, 403)
    row = collection._equipment_row(tx, kind, device_id)
    unit_id = (row.get("current_deployment") or {}).get("unit_id")
    if not unit_id:
        fail("DEVICE_NOT_INSTALLED", DEVICE_NOT_INSTALLED, 409)
    tx.resource("unit", unit_id)
    return unit_id


def photos_for_unit(tx, photo_ids, unit_id, purpose):
    """凭证照片：去重；必须可见、未作废、且归在同一口塘（没有塘时只能用同样没归塘的照片）。"""
    seen = list(dict.fromkeys(str(p) for p in photo_ids))
    for photo_id in seen:
        try:
            photo = tx.photo(photo_id)
        except FarmError as error:
            if error.status in {403, 404}:
                fail("PHOTO_INVALID", "照片不存在或当前账号不能查看", 422)
            raise
        photo_unit = photo.get("unit_id")
        if unit_id is not None and photo_unit is None:
            # 没有归到塘的照片证明不了是这口塘拍的（两端上传凭证照片时都带了塘）
            fail("PHOTO_INVALID", f"照片没有归到这口塘，不能作为{purpose}", 422)
        if photo_unit is not None and str(photo_unit) != str(unit_id):
            fail("PHOTO_INVALID", f"照片属于其他塘，不能作为{purpose}", 422)
        if photo.get("operation") == "VOID":
            fail("PHOTO_INVALID", f"照片已作废，不能作为{purpose}", 422)
    return seen


def list_orders(tx, *, status=None, device_id=None, unit_id=None):
    company_wide = _company_wide(tx)
    can_update = "collection.deploy" in tx.permissions()
    clauses, params = ["o.organization_id=%s"], [tx.org]
    if not company_wide:
        # 按塘范围：只看自己可见塘里的报修单
        scope, scope_params = tx.scope_sql("unit", "u")
        clauses.append(f"u.unit_id IS NOT NULL AND ({scope})")
        params += scope_params
    if status == "ACTIVE":
        clauses.append("o.status<>'DONE'")
    elif status:
        clauses.append("o.status=%s")
        params.append(status)
    if device_id:
        clauses.append("o.device_id=%s")
        params.append(device_id)
    if unit_id:
        tx.resource("unit", unit_id)
        clauses.append("o.unit_id=%s")
        params.append(unit_id)
    rows = tx.all(
        "SELECT o.* FROM farm.device_work_orders o LEFT JOIN farm.production_units u"
        " ON u.organization_id=o.organization_id AND u.unit_id=o.unit_id WHERE " + " AND ".join(clauses)
        + " ORDER BY (o.status='DONE'),o.created_at DESC LIMIT 200",
        params,
    )
    return {
        "items": [_order_view(r, company_wide=company_wide, actor=tx.actor, can_update=can_update) for r in rows],
        "scope": "COMPANY" if company_wide else "PONDS",
    }


def create_order_row(tx, device_kind, device_id, title, detail, photo_ids=()):
    """建报修单（不含幂等包装），供报修接口与“预警处理时同时报修”共用。
    设备负责人可给全公司设备报修；普通成员只能给装在自己可见塘里的设备报修。"""
    tx.require(REPORT)
    company_wide = _company_wide(tx)
    unit_id = _device_unit(tx, device_kind, device_id, company_wide=company_wide)
    photos = photos_for_unit(tx, photo_ids, unit_id, "报修照片") if photo_ids else []
    row = tx.insert("device_work_orders", {
        "organization_id": tx.org, "device_kind": device_kind, "device_id": device_id,
        "unit_id": unit_id, "title": title, "detail": detail, "photo_ids": photos or None,
        "created_by": tx.actor, "updated_by": tx.actor,
    })
    return _order_view(
        row, company_wide=company_wide, actor=tx.actor, can_update="collection.deploy" in tx.permissions()
    )


def create_order(tx, body):
    return tx.command(
        "device-work-orders", body,
        lambda: create_order_row(
            tx, body.device_kind, body.device_id, body.title, body.detail, body.photo_ids
        ),
    )


def update_order(tx, order_id, body):
    def apply():
        tx.require("collection.deploy")
        row = tx.one(
            "SELECT * FROM farm.device_work_orders WHERE organization_id=%s AND order_id=%s FOR UPDATE",
            (tx.org, order_id),
        )
        if not row:
            fail()
        company_wide = COMPANY_VIEW in tx.permissions()
        if not company_wide:
            # 没有全公司设备查看权（只有 collection.deploy）的人：只能处理自己可见塘里的报修单
            if row["unit_id"] is None:
                fail()
            tx.resource("unit", row["unit_id"])
        if row["version"] != body.expected_version:
            fail("VERSION_CONFLICT", "这张报修单刚被别人处理过，已为你刷新", 409)
        if row["status"] == "DONE":
            fail("VALIDATION_FAILED", "这张报修单已经完成", 409)
        if body.action == "START":
            if row["status"] != "OPEN":
                fail("VALIDATION_FAILED", "这张报修单已经在维修中", 409)
            changes = {"status": "IN_PROGRESS", "assignee_id": tx.actor}
        else:
            changes = {"status": "DONE", "resolution": body.resolution, "resolution_note": body.note,
                       "closed_at": datetime.now(UTC), "assignee_id": row["assignee_id"] or tx.actor}
        updated = tx.one(
            "UPDATE farm.device_work_orders SET " + ",".join(f"{k}=%s" for k in changes)
            + ",updated_by=%s,updated_at=clock_timestamp(),version=version+1"
            " WHERE organization_id=%s AND order_id=%s AND version=%s RETURNING *",
            (*changes.values(), tx.actor, tx.org, order_id, body.expected_version),
        )
        if not updated:
            fail("VERSION_CONFLICT", "这张报修单刚被别人处理过，已为你刷新", 409)
        return _order_view(updated, company_wide=company_wide, actor=tx.actor, can_update=True)

    return tx.command(f"device-work-order:{order_id}", body, apply)
