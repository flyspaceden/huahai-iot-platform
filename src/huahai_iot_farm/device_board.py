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
from datetime import UTC, datetime, timedelta, timezone

from . import collection_repository as collection_repo
from . import collection_service as collection
from . import device_facts, device_state
from . import pond_map_service as collection_identity
from .device_facts import COMPANY_VIEW, POND_VIEW  # noqa: F401  别处按 device_board.* 取
from .device_facts import company_wide as _company_wide
from .device_state import DELAYED_AFTER, OFFLINE_AFTER
from .effective_permissions import is_company_wide
from .koi_board import _natural_key
from .repository import FarmError, base_units, fail

REPORT = "repairs.report"  # 报修
DEVICE_NOT_FOUND = "设备不存在或已不在本公司"
FOLLOW_UP_SINCE = datetime(2026, 12, 17, tzinfo=timezone(timedelta(hours=8)))  # 以前关的单不翻出来提示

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


# 登记时自动起的技术编号：UUID，或首次配置任务的 probe-加 32 位（没有横线）
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|^probe-[0-9a-f]{32}$", re.I)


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


def _saved_devices(tx, boxes):
    """{(盒子, 设备号): 平台最新保存的设置里的那只}。只取盒子还没跟上最新一版的；其余的 Probe.device 就是最新。"""
    behind = [b.gateway_id for b in boxes if b.desired_revision and b.config_revision != b.desired_revision]
    if not behind:
        return {}
    rows = tx.all(
        "SELECT x.id AS gateway_id,farm.collection_gateway_evidence(x.id,x.revision)->'config' AS config"
        " FROM unnest(%s::uuid[],%s::bigint[]) AS x(id,revision)",
        (behind, [b.desired_revision for b in boxes if b.gateway_id in behind]),
    )
    return {
        (row["gateway_id"], device["asset_id"]): device
        for row in rows for device in (row["config"] or {}).get("devices", [])
    }


def _probe_names(tx, probes, places):
    """{探头编号: 给人看的名称}；型号名目录最多查一次。"""
    templates = {p.device_id: (p.device or {}).get("template") or {} for p in probes}
    unnamed = [
        p for p in probes
        if not (p.name or "").strip() or p.name.strip() == p.asset_id or _UUID.search(p.name)
    ]
    models = template_model_names(
        tx,
        [templates[p.device_id].get("template_id") for p in unnamed
         if not templates[p.device_id].get("model_name")],
        {},
    )
    return {
        p.device_id: sensor_display_name(
            p.name,
            technical_id=p.asset_id,
            model=resolve_model(templates[p.device_id], models),
            address=places[p.device_id]["address"],
            physical_id=p.device_id,
        )
        for p in probes
    }


def _pending_changes(tx, gateway_ids, probe_ids):
    """盒子设置和实际接线的差额（farm.collection_box_configuration_gap），一条查询取齐；
    差额只会来自换盒、取下和它们的更正撤销，没有这种登记的盒子不算（一台要二十多毫秒）：
    [{change_id, plan: SOURCE|TARGET, gateway_id, device_id}]。探头换走的那台盒子不在 gateway_ids 里也一并看。

    change_id 只在旧网页的“同步配置”还能用那次换盒时才有；更正、撤销、取下的为空。"""
    rows = tx.all(
        """SELECT x.gateway_id::text AS gateway_id, CASE WHEN farm.collection_gateway_evidence(x.gateway_id) IS NOT NULL
 THEN farm.collection_box_configuration_gap(x.gateway_id) END AS gap
 FROM (SELECT unnest(%s::uuid[]) AS gateway_id UNION SELECT c.gateway_id FROM farm.sensor_channel_instances c
  WHERE c.organization_id=%s AND c.physical_asset_id=ANY(%s::uuid[])) x
 WHERE x.gateway_id::text IN (SELECT r->>'id'
  FROM farm.collection_changes c, jsonb_array_elements(c.resources) r WHERE c.organization_id=%s AND c.change_kind IN ('TRANSFER','REMOVE') AND r->>'kind'='GATEWAY') ORDER BY 1""",
        ([str(g) for g in gateway_ids], tx.org, [str(p) for p in probe_ids], tx.org),
    )
    return [
        {"change_id": item["plan_change_id"], "plan": side, "gateway_id": row["gateway_id"],
         "device_id": item["physical_asset_id"]}
        for row in rows if row["gap"]
        for side, key in (("SOURCE", "remove"), ("TARGET", "add"))
        for item in row["gap"][key]
    ]


def _pending_view(items, visible_gateways=None):
    """visible_gateways：按塘成员视图里本人看得见的盒子；看不见的塘里的盒子不在 pending_changes 里出现（F5-M3），
    但 config_pending 仍按全部待同步项给 true（标记照常显示）。设备负责人视图为 None，不过滤。"""
    shown = [
        {key: i[key] for key in ("change_id", "plan", "gateway_id")} for i in items
        if i["change_id"] and (visible_gateways is None or i["gateway_id"] in visible_gateways)
    ]
    return {"config_pending": bool(items), "pending_changes": shown}


def _probe_address(probe, saved):
    # 安装记录里是登记那时的地址；后来改过地址的以平台最新保存的设置为准，不等盒子来取
    device = saved.get((probe.gateway_id, probe.asset_id)) or probe.device or {}
    now = {**(probe.installation or {}), **{k: v for k, v in device.items() if v not in (None, "")}}
    address, bus = now.get("modbus_address"), now.get("bus_id")
    return {
        "address": int(address) if isinstance(address, int | str) and str(address).isdigit() else None,
        "bus_id": str(bus) if bus not in (None, "") else None,
    }


def _platform_models(tx, probes):
    """{探头编号: 平台型号（use_kind、address_profile）}，编号、版本、内容都要对上；不在平台型号名单里的不给。
    公司自己的型号可能编号版本相同、内容不同，按平台的方式改地址会写坏探头。
    名单里已不列出的型号也算：在用的探头还要认。"""
    if not probes:
        return {}
    models = {
        (row["template_id"], row["version"]): row
        for row in tx.all(
            "SELECT template_id,version,use_kind,address_profile,canonical_template"
            " FROM farm.sensor_platform_models()")
    }
    found = {}
    for probe in probes:
        template = (probe.device or {}).get("template") or {}
        model = models.get((template.get("template_id"), template.get("version")))
        found[probe.device_id] = model if model and model["canonical_template"] == template else {}
    return found


def order_follow_ups(orders, boxes, probes, since, *, kept, names=None) -> list[dict]:
    """维修单写了报废或换新，设备上还没有对应的动作。每台设备只看最近关的一张：后来又修好了的不提示。
    boxes、probes 是 Facts 里的两个字典；不在里面的（看不到、已取下）不提示。
    kept：关单时就装着、之后没取下或拆回过的设备编号。names：{探头编号: 名称}。"""
    latest = {}
    for order in sorted((o for o in orders if o["status"] == "DONE"), key=lambda o: o["closed_at"]):
        latest[order["device_id"]] = order
    found = []
    for device_id, order in latest.items():
        resolution, closed = order["resolution"], order["closed_at"]
        if resolution not in {"RETIRED", "REPLACED"} or closed < since:
            continue
        wrote = "维修单写了报废，" if resolution == "RETIRED" else "维修单写了换新的，"
        notice = {"code": "ORDER_FOLLOW_UP", "order_id": str(order["order_id"])}
        if order["device_kind"] == "GATEWAY":
            box = boxes.get(device_id)
            if box is None:
                continue
            if resolution == "RETIRED":
                if (box.retirement or {}).get("disposition") != "SCRAPPED":
                    found.append({**notice, "text": wrote + "这台盒子还没报废", "action": "RETIRE_BOX"})
            elif box.deployment and str(device_id) in kept:
                found.append({**notice, "text": wrote + "这台盒子还没换", "action": "REPLACE_BOX"})
            continue
        probe = probes.get(device_id)
        if probe is None or not probe.installation or str(device_id) not in kept:
            continue
        name = (names or {}).get(device_id)
        found.append({
            **notice, "text": wrote + (f"“{name}”还没取下" if name else "这只探头还没取下"),
            "action": "REMOVE_PROBE", "device_id": str(device_id),
        })
    return found


def _open_replacements(tx):
    """{盒子编号: 提示}：还没换完的，新旧两台都提示。"""
    found = {}
    for row in tx.all(
        "SELECT replacement_id,old_gateway_id,new_gateway_id FROM farm.device_replacements"
        " WHERE organization_id=%s AND state='OPEN'",
        (tx.org,),
    ):
        notice = {"code": "REPLACEMENT_OPEN", "action": "CONTINUE_REPLACEMENT",
                  "replacement_id": str(row["replacement_id"])}
        found[str(row["old_gateway_id"])] = {**notice, "text": "这台盒子正在换新，还没换完"}
        found[str(row["new_gateway_id"])] = {**notice, "text": "这台盒子正在换上，还没换完"}
    return found


def _follow_ups(tx, facts, names):
    """{盒子编号: [提示]}；探头的提示挂在它现在接的盒子上。"""
    scope, params = _order_scope(tx, checked=True)
    closed = tx.all(
        "SELECT DISTINCT ON (o.device_id) o.order_id,o.device_kind,o.device_id,o.status,o.resolution,o.closed_at"
        f" FROM {ORDERS_FROM} WHERE o.organization_id=%s AND o.status='DONE' AND o.closed_at>=%s AND ({scope})"
        " ORDER BY o.device_id,o.closed_at DESC",
        (tx.org, FOLLOW_UP_SINCE, *params),
    )
    box_of = {str(order["order_id"]): order["device_id"] for order in closed}
    found = {}
    # 只看手上有的设备：已经不在本公司的盒子，库里查它的位置会直接报错
    undone = [order for order in closed if order["resolution"] in {"RETIRED", "REPLACED"}
              and (order["device_id"] in facts.boxes or order["device_id"] in facts.probes)]
    kept = set()
    for kind in ("GATEWAY", "SENSOR"):
        kept |= device_facts.never_taken_off(
            tx, kind, [(o["device_id"], o["closed_at"]) for o in undone if o["device_kind"] == kind])
    for notice in order_follow_ups(
        closed, facts.boxes, facts.probes, FOLLOW_UP_SINCE, kept=kept, names=names
    ):
        device_id = box_of[notice["order_id"]]
        probe = facts.probes.get(device_id)
        found.setdefault(probe.gateway_id if probe else device_id, []).append(notice)
    return found


@base_units
def devices(tx, *, now=None, unit_id=None, include_scrapped=False, facts=None):
    """facts：盒子页只取了几台时带进来，算法和整张清单一样。"""
    facts = facts or device_facts.load(tx)
    company_wide = facts.company_wide
    permissions = tx.permissions()
    # 按钮跟着权限和范围走，不看是不是设备负责人：接口只核对 collection.deploy 和盒子、目标塘在不在范围里
    can_report, can_deploy = REPORT in permissions, "collection.deploy" in permissions
    whole_range = COMPANY_VIEW in permissions
    now = now or datetime.now(UTC)
    if unit_id is not None:
        tx.resource("unit", unit_id)
    # 取消了接入、又从没联系过的盒子等于没装过，只在“接入排查”里能查到
    boxes = [b for b in facts.boxes.values() if not facts.cancelled(b.gateway_id)]
    shown = {b.gateway_id for b in boxes}
    probes = [p for p in facts.probes.values() if p.gateway_id in shown]
    # 已报废的盒子（及仍记在它名下的探头）默认不列；include_scrapped=True 时列出并灰显，但不计入概况数字
    scrapped = {b.gateway_id for b in boxes if (b.retirement or {}).get("disposition") == "SCRAPPED"}
    if not include_scrapped:
        boxes = [b for b in boxes if b.gateway_id not in scrapped]
        probes = [p for p in probes if p.gateway_id not in scrapped]
    # 按塘成员看得见的全部盒子（在按单塘筛选之前取）：待同步项只列这些盒子
    visible_gateways = None if company_wide else {str(b.gateway_id) for b in boxes}
    # 按单塘筛选之前取：盒子的待同步项可能来自已经换到别的塘的探头
    pending = _pending_changes(tx, [b.gateway_id for b in boxes], [p.device_id for p in probes])
    with_probes = {p.gateway_id for p in probes if p.installation}  # 安装待核实的也算有探头
    saved = _saved_devices(tx, boxes)
    places = {p.device_id: _probe_address(p, saved) for p in probes}
    names = _probe_names(tx, probes, places)
    # 盒子的状态要看它上面的全部探头（待核对的没有塘），所以在按塘筛选之前分好
    on_box = {}
    for probe in sorted((p for p in probes if p.installation), key=lambda p: names[p.device_id]):
        on_box.setdefault(probe.gateway_id, []).append(probe)
    if unit_id is not None:
        boxes = [b for b in boxes if str((b.deployment or {}).get("unit_id")) == str(unit_id)]
        probes = [p for p in probes if str((p.deployment or {}).get("unit_id")) == str(unit_id)]
    models = _platform_models(tx, probes)
    follow_ups = _follow_ups(tx, facts, names)
    replacing = _open_replacements(tx)
    orders = {
        str(r["device_id"]): r["n"]
        for r in tx.all(
            """SELECT device_id,count(*) n FROM farm.device_work_orders
            WHERE organization_id=%s AND status<>'DONE' GROUP BY device_id""",
            (tx.org,),
        )
    }

    def item(kind, device_id, source, installed, last_data, **own):
        deployment = source.deployment or {}
        status = _data_status(installed, last_data, now)
        station = facts.boxes[source.gateway_id].station
        at_base = bool(source.unit and source.unit["unit_type"] == "STATION")  # 直接装在基地上，不在塘里
        return {
            "kind": kind,
            "kind_label": "盒子" if kind == "GATEWAY" else "探头",
            "device_id": str(device_id),
            "gateway_id": str(source.gateway_id),
            "unit_id": None if at_base else deployment.get("unit_id"),
            "unit_name": source.unit["name"] if source.unit else None,
            "station_id": deployment.get("station_id"),
            "station_name": station["name"] if station else None,
            "place": "STATION" if at_base else "UNIT" if deployment else None,
            "installed": installed,
            "last_data_at": last_data,
            "data_status": status,
            "data_status_label": STATUS_LABELS[status],
            # 没有探头、也从没有过读数的盒子：装到哪一步；其他设备为空（data_status 照旧给小程序用）
            "link_state": None,
            "link_state_label": None,
            "last_contact_at": None,  # 只有盒子有：读数、心跳、上线三个时间取最新
            "serial_no": None,
            "attached": None,
            "interval_seconds": None,
            "use_kind": None,
            "address_profile": None,
            "onboarding": None,
            "notices": [],
            # 归到哪个数据状态（状态卡、筛选、概况、排序）；没有 link_state 时就是 data_status
            "board_status": status,
            "needs_review": False,
            "open_orders": orders.get(str(device_id), 0),
            "can_move": False,
            "can_retire": False,
            "retirement": None,
            "scrapped": source.gateway_id in scrapped,
            # 换塘时原样带回，服务端据此拒绝基于过期信息的操作（按塘范围的成员不能换塘，不给）。
            "expected": source.expected,
            "can_report": can_report and (whole_range or installed),
            # 探头当前接在盒子哪条总线、哪个 485 地址（与显示名里的“地址N”同源），换塘时预填；盒子为空
            "address": None,
            "bus_id": None,
            **own,
        }

    items = []
    for box in boxes:
        # 已报废的盒子不再有换塘、拆回、报废这些动作
        can_change = can_deploy and box.gateway_id not in scrapped
        waiting = [i for i in pending if i["gateway_id"] == str(box.gateway_id)]
        attached = on_box.get(box.gateway_id, [])
        notices = device_state.notices(box, attached, now, unsaved=bool(waiting))
        if box.gateway_id not in scrapped:  # 报废了的盒子上什么都不用再做
            if replacement := replacing.get(str(box.gateway_id)):  # 正在换新：单子上要做的就是这件事，不另催
                notices += [replacement, *(n for n in follow_ups.get(box.gateway_id, [])
                                           if n["action"] not in {"REPLACE_BOX", "RETIRE_BOX"})]
            else:
                notices += follow_ups.get(box.gateway_id, [])
        own = {
            "name": box.name,
            **device_state.box_state(box, attached, now, names=names, shown_notices=notices),
            "notices": notices,
            "last_contact_at": box.last_contact_at,
            "serial_no": box.serial_no,
            "readings": device_state.headline_readings(attached, now),
            "onboarding": device_state.onboarding(box, now),
            # 不在塘里的盒子给它所属的基地（装到塘时只列这个基地的塘）
            "station_id": (box.deployment or {}).get("station_id") or box.home_station_id,
            "can_move": can_change,
            "can_retire": can_change,
            # 拆回 / 报废状态 {disposition: DETACHED|SCRAPPED, label, occurred_at}；在塘或从没拆过为空
            "retirement": {k: box.retirement[k] for k in ("disposition", "label", "occurred_at")}
            if box.retirement else None,
            # 采集配置待同步：盒子看涉及它的那一侧
            **_pending_view(waiting, visible_gateways),
        }
        last_data = box.last_observed_at or box.last_seen_at
        # 在塘里、没有探头、也从没有过读数的盒子：看装到哪一步、最近什么时候联系过平台
        if box.deployment and not last_data and box.gateway_id not in scrapped | with_probes:
            link_state = _link_state(box.session.phase if box.session else None, box.last_hello_at, now)
            own["link_state"] = link_state
            if link_state:
                own["link_state_label"], own["board_status"] = LINK_STATES[link_state]
        items.append(item("GATEWAY", box.gateway_id, box, bool(box.deployment), last_data, **own))
    for probe in probes:
        items.append(item(
            "SENSOR", probe.device_id, probe, probe.installed, probe.last_data_at,
            name=names[probe.device_id],
            needs_review=probe.needs_review,
            # 现在还接在盒子上（盒子拆回了也算）；只剩历史的为 False，不参与盒子的状态和提示
            attached=probe.installation is not None,
            **device_state.probe_state(probe, now, facts.boxes[probe.gateway_id]),
            readings=device_state.probe_readings(probe),
            interval_seconds=probe.interval_seconds,
            use_kind=models[probe.device_id].get("use_kind"),
            # 能用哪种方式改地址，属于技术资料；平台收起了型号，在用的探头照样能改
            address_profile=models[probe.device_id].get("address_profile") if company_wide else None,
            **places[probe.device_id],
            # 采集配置待同步：探头看自己涉及的两侧
            **_pending_view([i for i in pending if i["device_id"] == str(probe.device_id)], visible_gateways),
        ))
    items.sort(key=lambda i: (
        i["scrapped"], STATUS_ORDER[i["board_status"]] if i["installed"] else 3, -i["open_orders"], i["kind"],
        _natural_key(i["name"]), i["name"] or "",
    ))
    counted = [i for i in items if not i["scrapped"]]
    summary = {key: sum(1 for i in counted if i["board_status"] == key) for key in STATUS_LABELS}
    summary["open_orders"] = sum(i["open_orders"] for i in counted)
    summary["scrapped"] = len(scrapped)
    return {
        "items": items,
        "summary": summary,
        "status_labels": STATUS_LABELS,
        "scope": "COMPANY" if company_wide else "PONDS",
    }


# 按塘成员看报修单只给这些字段（M8）：维修方的内部记录（处理说明、指派人、改动人等）不给。
POND_ORDER_FIELDS = (
    "order_id", "device_kind", "device_id", "device_name", "device_state", "gateway_id",
    "unit_id", "place", "title", "detail", "photo_ids",
    "status", "status_label", "resolution", "resolution_label", "created_at", "closed_at",
)

ORDERS_FROM = (
    "farm.device_work_orders o LEFT JOIN farm.production_units u"
    " ON u.organization_id=o.organization_id AND u.unit_id=o.unit_id"
)


def _order_scope(tx, *, checked=False):
    """(本人看得到哪些维修单, 参数)，配 ORDERS_FROM 用。只管过滤，给不给内部字段看 _company_wide。
    checked：已经取过设备资料的，身份不用再核一遍。"""
    if not checked:
        _company_wide(tx)
        collection_identity.member(tx)  # 后台账号可看的基地在这里取好，scope_sql 才算得进去
    units, params = tx.scope_sql("unit", "u")
    if not device_facts.sees_range(tx):
        return f"u.unit_id IS NOT NULL AND ({units})", params
    if units == "TRUE":
        return "TRUE", []
    # 范围内的基地里还没装的也看得到（探头按当初登记它的那台盒子算）；
    # 设备已经不在本公司的旧单说不清是哪个基地的，只给全公司范围的人
    stations, more = tx.scope_sql("station", "s")
    return (
        f"(u.unit_id IS NOT NULL AND ({units})) OR (o.unit_id IS NULL AND EXISTS(SELECT 1 FROM"
        " (SELECT farm.collection_gateway_evidence(coalesce((SELECT a.origin_gateway_id"
        " FROM farm.physical_sensor_assets a WHERE a.organization_id=o.organization_id"
        " AND a.physical_asset_id=o.device_id),o.device_id))->>'station_id' AS station_id) d"
        " LEFT JOIN iot.stations s ON s.organization_id=o.organization_id AND s.station_id::text=d.station_id"
        f" WHERE (%s AND d.station_id IS NULL) OR ({stations})))",
        [*params, is_company_wide(tx), *more],
    )


def order_rows(tx, where="TRUE", params=(), *, limit=200, offset=0):
    """本人看得到的维修单原始行：没处理完的在前，处理过的按关单时间倒序。"""
    scope, scope_params = _order_scope(tx)
    return tx.all(
        f"SELECT o.* FROM {ORDERS_FROM} WHERE o.organization_id=%s AND ({scope}) AND ({where})"
        " ORDER BY (o.status='DONE'),coalesce(o.closed_at,o.created_at) DESC,o.order_id LIMIT %s OFFSET %s",
        (tx.org, *scope_params, *params, limit, offset),
    )


def order_total(tx, where="TRUE", params=()):
    scope, scope_params = _order_scope(tx)
    return tx.one(
        f"SELECT count(*) AS n FROM {ORDERS_FROM} WHERE o.organization_id=%s AND ({scope}) AND ({where})",
        (tx.org, *scope_params, *params),
    )["n"]


def _taken_off_names(tx, probe_ids):
    """{探头编号: 名称}：已取下的，没起过名的用它最后一次接线时的型号和地址，和取下前看到的一样。"""
    rows = tx.all(
        "SELECT a.physical_asset_id,a.name,a.origin_technical_asset_id,c.semantic->>'address' AS address,"
        " coalesce((SELECT d->'template' FROM jsonb_array_elements(farm.collection_gateway_evidence("
        "c.gateway_id,c.config_revision)#>'{config,devices}') d WHERE d->>'asset_id'=c.technical_asset_id LIMIT 1),"
        " jsonb_build_object('template_id',c.semantic->'template_id')) AS template"
        " FROM farm.physical_sensor_assets a LEFT JOIN LATERAL (SELECT i.* FROM farm.sensor_channel_instances i"
        " WHERE i.organization_id=a.organization_id AND i.physical_asset_id=a.physical_asset_id"
        " ORDER BY i.created_at DESC,i.config_revision DESC LIMIT 1) c ON true"
        " WHERE a.organization_id=%s AND a.physical_asset_id=ANY(%s::uuid[])", (tx.org, probe_ids))
    models = template_model_names(
        tx, [r["template"].get("template_id") for r in rows if not r["template"].get("model_name")], {})
    return {
        str(r["physical_asset_id"]): sensor_display_name(
            r["name"], technical_id=r["origin_technical_asset_id"], model=resolve_model(r["template"], models),
            address=r["address"], physical_id=r["physical_asset_id"])
        for r in rows
    }


def _order_devices(tx, rows, facts=None):
    """{设备编号: device_name, device_state, gateway_id}：设备现在叫什么、什么状态、在哪台盒子上。
    已取下的探头、本人看不到的设备只给登记的名称。"""
    probes_wanted = {str(r["device_id"]) for r in rows if r["device_kind"] == "SENSOR"}
    boxes_wanted = {str(r["device_id"]) for r in rows} - probes_wanted
    if facts is None or not {r["device_id"] for r in rows} <= facts.boxes.keys() | facts.probes.keys():
        on = device_facts.sensor_gateways(tx, sorted(probes_wanted))
        facts = device_facts.load(tx, sorted(boxes_wanted | {g for g in on.values() if g}))
    now = datetime.now(UTC)
    attached = [p for p in facts.probes.values() if p.installation]
    # 名称里的“地址N”要和设备列表、盒子页一致：都看平台最新保存的设置
    on = {p.gateway_id for p in attached}
    saved = _saved_devices(tx, [b for b in facts.boxes.values() if b.gateway_id in on])
    names, found = _probe_names(tx, attached, {p.device_id: _probe_address(p, saved) for p in attached}), {}
    for probe in attached:
        found[str(probe.device_id)] = {
            "device_name": names[probe.device_id],
            "device_state": device_state.probe_state(probe, now, facts.boxes.get(probe.gateway_id))["state"],
            "gateway_id": str(probe.gateway_id),
        }
    for box in facts.boxes.values():
        own = [p for p in attached if p.gateway_id == box.gateway_id]
        found[str(box.gateway_id)] = {
            "device_name": box.name, "device_state": device_state.box_state(box, own, now)["state"],
            "gateway_id": str(box.gateway_id),
        }
    if missing := sorted(probes_wanted - found.keys()):
        found |= {key: {"device_name": name} for key, name in _taken_off_names(tx, missing).items()}
    if missing := sorted(boxes_wanted - found.keys()):
        for row in tx.all(
            "SELECT x.id::text AS id,farm.collection_gateway_evidence(x.id)->>'name' AS name"
            " FROM unnest(%s::uuid[]) x(id)", (missing,),
        ):
            found[row["id"]] = {"device_name": row["name"]}
    return found


def order_views(tx, rows, facts=None):
    """给网页和小程序看的维修单；范围不是全公司的按塘成员白名单裁。"""
    if not rows:
        return []
    whole = _company_wide(tx)
    can_update = "collection.deploy" in tx.permissions()
    known = _order_devices(tx, rows, facts)
    blank = {"device_name": "盒子", "device_state": None, "gateway_id": None}
    on_base = _station_units(tx, {row["unit_id"] for row in rows if row["unit_id"]})
    return [
        _order_view(
            {**row, **blank, **known.get(str(row["device_id"]), {}), **_order_place(row["unit_id"], on_base)},
            company_wide=whole, actor=tx.actor, can_update=can_update,
        )
        for row in rows
    ]


def _station_units(tx, unit_ids):
    """这些单元里哪几个是基地自身。"""
    if not unit_ids:
        return set()
    return {row["unit_id"] for row in tx.all(
        "SELECT unit_id FROM farm.production_units WHERE organization_id=%s AND unit_type='STATION'"
        " AND unit_id=ANY(%s::uuid[])", (tx.org, sorted(unit_ids)))}


def _order_place(unit_id, on_base):
    if unit_id in on_base:
        return {"unit_id": None, "place": "STATION"}
    return {"place": "UNIT" if unit_id else None}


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


def _device_unit(tx, kind, device_id):
    """报修时确认设备属于本公司且当前账号可见，并带出所在塘。
    看不到的（按塘范围的成员：没装在他可见的塘里的）和不存在的一样回 404，不让人试出来有没有这台。"""
    _ensure_exists(tx, kind, device_id)
    collection_identity.member(tx)
    scope = collection_repo.gateway_scope if kind == "GATEWAY" else collection_repo.sensor_scope
    if not collection_repo.can_scope(lambda: scope(tx, device_id)):
        fail("DEVICE_NOT_FOUND", DEVICE_NOT_FOUND, 404)
    position = None
    if kind == "GATEWAY":
        position = collection_repo.current(tx, kind, device_id)
    elif (here := collection_repo.current(tx, kind, device_id)) and here.get("resolution_state") != "UNPROVEN":
        position = collection_repo.current(tx, "GATEWAY", here["gateway_id"])
    unit_id = (position or {}).get("unit_id")
    if device_facts.sees_range(tx):
        return unit_id
    if not unit_id:
        fail("DEVICE_NOT_FOUND", DEVICE_NOT_FOUND, 404)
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
            fail("PHOTO_INVALID", f"照片没有归到这个塘或地块，不能作为{purpose}", 422)
        if photo_unit is not None and str(photo_unit) != str(unit_id):
            fail("PHOTO_INVALID", f"照片属于别的塘或地块，不能作为{purpose}", 422)
        if photo.get("operation") == "VOID":
            fail("PHOTO_INVALID", f"照片已作废，不能作为{purpose}", 422)
    return seen


@base_units
def list_orders(tx, *, status=None, device_id=None, unit_id=None, limit=200, offset=None):
    """offset 给了就从第几张往后取，附总数；不给照旧只取最前面的 limit 张。"""
    clauses, params = [], []
    if status == "ACTIVE":
        clauses.append("o.status<>'DONE'")
    elif status:
        clauses.append("o.status=%s")
        params.append(status)
    if device_id:
        clauses.append("o.device_id=%s")
        params.append(device_id)
    whole = _company_wide(tx)
    if unit_id:
        tx.resource("unit", unit_id)
        clauses.append("o.unit_id=%s")
        params.append(unit_id)
    where = " AND ".join(clauses) or "TRUE"
    rows = order_rows(tx, where, params, limit=limit, offset=offset or 0)
    result = {"items": order_views(tx, rows), "scope": "COMPANY" if whole else "PONDS"}
    if offset is None:
        return result
    return {**result, "total": order_total(tx, where, params)}


@base_units
def create_order_row(tx, device_kind, device_id, title, detail, photo_ids=()):
    """建报修单（不含幂等包装），供报修接口与“预警处理时同时报修”共用。
    设备负责人可给全公司设备报修；普通成员只能给装在自己可见塘里的设备报修。"""
    _company_wide(tx)  # 保险查看在这里就是 404，排在“没有报修权限”前面
    tx.require(REPORT)
    unit_id = _device_unit(tx, device_kind, device_id)
    # 装在基地上的没有塘，照片也不归塘
    pond = None if unit_id and _station_units(tx, {unit_id}) else unit_id
    photos = photos_for_unit(tx, photo_ids, pond, "报修照片") if photo_ids else []
    row = tx.insert("device_work_orders", {
        "organization_id": tx.org, "device_kind": device_kind, "device_id": device_id,
        "unit_id": unit_id, "title": title, "detail": detail, "photo_ids": photos or None,
        "created_by": tx.actor, "updated_by": tx.actor,
    })
    return order_views(tx, [row])[0]


def create_order(tx, body):
    return tx.command(
        "device-work-orders", body,
        lambda: create_order_row(
            tx, body.device_kind, body.device_id, body.title, body.detail, body.photo_ids
        ),
    )


@base_units
def update_order(tx, order_id, body):
    def apply():
        scope, params = _order_scope(tx)
        tx.require("collection.deploy")
        row = tx.one(
            f"SELECT o.* FROM {ORDERS_FROM} WHERE o.organization_id=%s AND o.order_id=%s AND ({scope})"
            " FOR UPDATE OF o",
            (tx.org, order_id, *params),
        )
        if not row:
            fail()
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
        return order_views(tx, [updated])[0]

    return tx.command(f"device-work-order:{order_id}", body, apply)
