"""盒子页一次取齐：一台盒子的状态和提示、探头、维修单、发生过的事、程序和型号（只读）。

看得到谁、状态怎么算都与设备清单同一份（device_facts.load、device_board.devices）；看不到的一律 404。
按塘成员不给：技术资料（technical）、探头的 address_profile、expected、机身编号、人名、升级记录；记录只留发生在他可见的塘里的。
gateway_code、gateway_version、desired_revision 照给：网页换塘、改地址要用。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from . import collection_repository as collection_repo
from . import collection_timeline as timeline
from . import device_board, device_facts, device_state, network_settings
from .device_facts import when
from .repository import base_units, fail

ELSEWHERE = "别处"
MAX_RECORDS = 100
RETIRE_TEXT = {"DETACHED": "拆回", "SCRAPPED": "报废"}
UNIT_FIELDS = ("unit_id", "station_id", "code", "name", "status", "unit_type")
# 同一时刻的先后：先装盒子，再加探头，再有别的事
RECORD_ORDER = {"INSTALLED": 0, "PROBE_ADDED": 1}


@base_units
def detail(tx, gateway_id) -> dict:
    gateway_id, now = UUID(str(gateway_id)), datetime.now(UTC)
    device_facts.company_wide(tx)
    events = timeline.active_revisions(collection_repo.events(tx, {("GATEWAY", str(gateway_id))}))
    # 换走的探头记在对方盒子上：要知道这台还有没有没发出去的换动，得把对方也取来，不用取全公司的
    others = {
        UUID(event["payload"][side]) for event in events if event["change_kind"] == "TRANSFER"
        for side in ("source_gateway_id", "target_gateway_id")
    }
    facts = device_facts.load(tx, sorted({gateway_id, *others}))
    items = device_board.devices(tx, now=now, include_scrapped=True, facts=facts)["items"]
    row = next((i for i in items if i["kind"] == "GATEWAY" and i["device_id"] == str(gateway_id)), None)
    if row is None:  # 看不到的，或取消了接入、从没联系过的
        fail()
    box = facts.boxes[gateway_id]
    more = tx.one("SELECT farm.device_box_records(%s) AS value", (gateway_id,))["value"]
    probes = [
        _probe(facts.probes[UUID(i["device_id"])], i, more["calibrations"])
        for i in items if i["kind"] == "SENSOR" and i["attached"] and i["gateway_id"] == str(gateway_id)
    ]
    _fill_models(tx, probes, facts)
    orders = _orders(tx, gateway_id, probes, row["notices"])
    expiry = device_state.credential_notice(
        box, [facts.probes[UUID(probe["device_id"])] for probe in probes], now)
    app, unit = more["app"], None
    network, network_events = network_settings.read(tx, gateway_id)
    if network and network["desired"] and not facts.company_wide:
        network["desired"]["updated_by_name"] = None
    if box.unit:
        unit = {**{key: box.unit[key] for key in UNIT_FIELDS}, "organization_id": tx.org}
    return {
        "scope": "COMPANY" if facts.company_wide else "PONDS",
        "box": {
            **row,
            "readings": [reading for probe in probes for reading in probe["readings"]],
            "gateway_code": more["gateway_code"],
            "gateway_version": box.version,
            "desired_revision": box.desired_revision or None,
            "replacement_id": next(
                (notice["replacement_id"] for notice in row["notices"] if notice["code"] == "REPLACEMENT_OPEN"), None),
        },
        "unit": unit,
        "station": box.station,
        "notices": [*row["notices"], *([expiry] if expiry else [])],
        "probes": probes,
        "orders": device_board.order_views(tx, orders, facts),
        "records": _records(tx, facts, box, events, probes, orders, more["app_history"], network_events, now),
        "settings": {
            "hardware": more["hardware"],
            "app": {key: app[key] for key in ("active_version", "status", "desired_version")}
            if app else None,
            # 盒子最新一条 hello 报的 WiFi 名称（UTF-8 小写 hex，库里已校验）；没报过、没升级的为 null。
            # 用 get：新后端可能先于迁移 150 上线，135 版函数没有这个键
            "wifi_ssid_hex": more.get("wifi_ssid_hex"),
            # 联网方式；迁移 157 还没执行时为 null
            "network": network,
        },
        "technical": {
            "serial_no": box.serial_no,
            "gateway_code": more["gateway_code"],
            "auth_status": box.auth_status,
            "credential_state": box.credential_state,
            "credential_expires_at": box.credential_expires_at,
            "buses": (box.config or {}).get("buses") or [],
            "desired_revision": box.desired_revision or None,
            "reported_revision": box.reported_revision,
        } if facts.company_wide else None,
    }


def _probe(probe, row, calibrations):
    from .alert_settings import _metric_lookup  # 与 device_state.probe_readings 同样的循环引用

    device = probe.device or {}
    template, metrics = device.get("template") or {}, _metric_lookup()
    outputs = {output["channel_key"]: int(output["metric_code"]) for output in template.get("outputs") or []}
    channels = [
        {
            "channel_id": channel["channel_id"],
            "metric_code": code,
            "label": device_state.REFERENCE_LABELS.get(code)
            or metrics.get(code, {}).get("name") or str(code),
            "enabled": channel.get("enabled", True),
        }
        for channel in device.get("channels") or []
        if (code := outputs.get(channel.get("channel_key"))) is not None
    ]
    own = {channel["channel_id"] for channel in channels}
    return {
        **row,
        "asset_id": probe.asset_id,
        "template_id": template.get("template_id"),
        "template_version": template.get("version"),
        "channels": channels,
        # 同一通道换过探头时，接上以前登记的校准是上一只的。看登记时间：出厂校准做的日期本来就在安装以前
        "calibrations": [
            {key: item[key] for key in ("channel_id", "performed_at", "due_at", "outcome")}
            for item in calibrations if item["channel_id"] in own
            and (probe.attached_at is None or when(item["created_at"]) >= probe.attached_at)
        ],
    }


def _fill_models(tx, probes, facts):
    templates = {
        probe["device_id"]: (facts.probes[UUID(probe["device_id"])].device or {}).get("template") or {}
        for probe in probes
    }
    names = device_board.template_model_names(tx, [t.get("template_id") for t in templates.values()], {})
    for probe in probes:
        probe["model"] = device_board.resolve_model(templates[probe["device_id"]], names) or "型号未知"


def _orders(tx, gateway_id, probes, notices):
    """这台盒子的、现在接着的探头的，以及探头还接在这台上时报的维修单。提示里提到的一定在里面。"""
    ids = [gateway_id, *(UUID(probe["device_id"]) for probe in probes)]
    rows = device_board.order_rows(
        tx,
        "o.device_id=ANY(%s::uuid[]) OR EXISTS(SELECT 1 FROM farm.sensor_installation_periods p"
        " JOIN farm.collection_resources r ON r.organization_id=p.organization_id AND r.kind='SENSOR'"
        "  AND r.id=p.physical_asset_id AND r.timeline_version=p.version"
        " WHERE p.organization_id=o.organization_id AND p.gateway_id=%s AND p.physical_asset_id=o.device_id"
        "  AND p.valid_from<=o.created_at AND (p.valid_until IS NULL OR p.valid_until>o.created_at))",
        (ids, gateway_id),
    )
    missing = {n["order_id"] for n in notices if "order_id" in n} - {str(row["order_id"]) for row in rows}
    if missing:
        rows += device_board.order_rows(tx, "o.order_id=ANY(%s::uuid[])", (sorted(missing),))
    return rows


def _records(tx, facts, box, events, probes, orders, upgrades, network_events, now):
    gateway = str(box.gateway_id)
    moves = sorted(
        (e for e in events if e["change_kind"] in {"DEPLOY", "RETIRE"}), key=lambda e: e["occurred_at"]
    )
    probe_events = [e for e in events if e["change_kind"] in {"REGISTER", "TRANSFER", "REMOVE"}]
    first = _first_plan(tx, gateway, moves, now)
    # [(从什么时候起, 在哪口塘 | None)]
    places = ([(when(first["valid_from"]), str(first["unit_id"]))] if first else []) + [
        (e["occurred_at"], str(e["payload"]["target_unit_id"]) if e["change_kind"] == "DEPLOY" else None)
        for e in moves
    ]
    units = _unit_names(tx, {unit for _, unit in places if unit})
    people = _people(tx, events, orders) if facts.company_wide else {}
    found = []

    def add(at, kind, text, actor=None, name=None):
        found.append({"at": at, "kind": kind, "text": text,
                      "actor_name": (name or people.get(str(actor))) if facts.company_wide else None})

    def visible(at):
        unit = next((unit for start, unit in reversed(places) if start <= at), None)
        return facts.company_wide or unit in units

    if first and (facts.company_wide or str(first["unit_id"]) in units):
        add(when(first["valid_from"]), "INSTALLED", f"装到{units.get(str(first['unit_id']), ELSEWHERE)}",
            name=box.session.actor_name if box.session and box.ever_ready else None)
    before = str(first["unit_id"]) if first else None
    for event in moves:
        after = str(event["payload"]["target_unit_id"]) if event["change_kind"] == "DEPLOY" else None
        source, target = units.get(before, ELSEWHERE), units.get(after, ELSEWHERE)
        if facts.company_wide or before in units or after in units:
            if after is None:
                done = RETIRE_TEXT[event["payload"]["disposition"]]
                text = f"从{source}{done}" if before else done
                add(event["occurred_at"], "RETIRED", text, event["original_author_id"])
            elif before and before != after:
                add(event["occurred_at"], "MOVED", f"从{source}搬到{target}", event["original_author_id"])
            else:
                add(event["occurred_at"], "INSTALLED", f"装到{target}", event["original_author_id"])
        before = after

    names, added = _probe_history(tx, facts, gateway, probe_events, probes)
    for sensor, at in added.items():
        if visible(at):
            add(at, "PROBE_ADDED", f"加上{names[sensor]}")  # 随设置登记的，没记是谁加的
    for event in probe_events:
        payload, at = event["payload"], event["occurred_at"]
        if not visible(at):
            continue
        name, author = names[str(payload["physical_asset_id"])], event["original_author_id"]
        if event["change_kind"] == "REGISTER":
            add(at, "PROBE_ADDED", f"加上{name}", author)
        elif event["change_kind"] == "REMOVE":
            add(at, "PROBE_REMOVED", f"取下{name}", author)
        else:
            source, target = str(payload["source_gateway_id"]), str(payload["target_gateway_id"])
            if source == target:
                text = f"{name}改了接口或地址"
            elif source == gateway:
                text = f"{name}换到{_box_name(facts, target)}"
            else:
                text = f"{name}从{_box_name(facts, source)}换过来"
            add(at, "PROBE_MOVED", text, author)

    for order in orders:
        add(order["created_at"], "REPORTED", f"报修：{order['title']}", order["created_by"])
        if order["status"] == "DONE":
            result = device_board.RESOLUTION_LABELS[order["resolution"]]
            add(order["closed_at"], "REPAIRED", f"{result}：{order['title']}", order["updated_by"])
    if facts.company_wide:
        for item in upgrades:
            if item["status"] == "HEALTHY":
                add(when(item["updated_at"]), "UPGRADED",
                    f"程序{'退回' if item['rollback'] else '升级'}到 {item['version']}")
    for event in network_events:
        at, text = when(event["at"]), network_settings.event_text(event)
        if text and visible(at):
            add(at, "NETWORK", text, name=event["actor_name"])
    found.sort(key=lambda r: (r["at"], RECORD_ORDER.get(r["kind"], 2)), reverse=True)
    return found[:MAX_RECORDS]


def _first_plan(tx, gateway, moves, now):
    """装机向导登记的第一口塘：不在登记记录里，单独取。"""
    if moves and (plan := moves[0]["payload"].get("closed_plan")):
        return plan
    at = moves[0]["occurred_at"] - timedelta(microseconds=1) if moves else now
    initial = collection_repo.initial_binding(tx, "GATEWAY", gateway, at)
    return timeline.at([initial], at) if initial else None


def _unit_names(tx, unit_ids):
    """{塘编号: 名称}，只有本人看得到的。"""
    if not unit_ids:
        return {}
    scope, params = tx.scope_sql("unit", "r")
    return {
        str(row["unit_id"]): row["name"] for row in tx.all(
            "SELECT r.unit_id,r.name FROM farm.production_units r WHERE r.organization_id=%s"
            f" AND r.unit_id=ANY(%s::uuid[]) AND ({scope})", (tx.org, sorted(unit_ids), *params))
    }


def _people(tx, events, orders):
    ids = {e["original_author_id"] for e in events}
    ids |= {order[key] for order in orders for key in ("created_by", "updated_by")}
    return {
        str(row["user_id"]): row["display_name"] for row in tx.all(
            "SELECT user_id,display_name FROM farm.business_users WHERE user_id=ANY(%s::uuid[])",
            (list(ids),))
    }


def _box_name(facts, gateway):
    box = facts.boxes.get(UUID(gateway))
    return f"“{box.name}”" if box else ELSEWHERE


def _probe_history(tx, facts, gateway, events, probes):
    """({探头: 名称}, {探头: 什么时候接上的})；后者只有随盒子设置登记、没有单独登记过“加上”的那些。"""
    names = {probe["device_id"]: probe["name"] for probe in probes}
    added = {}
    for probe in probes:
        fact = facts.probes[UUID(probe["device_id"])]
        if not fact.installation.get("basis_change_id") and fact.attached_at:
            added[probe["device_id"]] = fact.attached_at
    wiring = {}
    for event in events:
        payload, sensor = event["payload"], str(event["payload"]["physical_asset_id"])
        wiring.setdefault(sensor, payload["installation"])
        if event["change_kind"] == "REMOVE":
            plan = payload.get("closed_plan")
        elif event["change_kind"] == "TRANSFER" and str(payload["source_gateway_id"]) == gateway:
            plan = payload["source_installation"]
            plan = None if plan.get("basis_change_id") else plan
        else:
            continue
        if plan and (at := when(plan["valid_from"])):
            added[sensor] = min(at, added.get(sensor, at))
    rows = tx.all(
        "SELECT physical_asset_id::text AS id,name,registered_at,origin_gateway_id::text AS origin,"
        "origin_technical_asset_id AS technical_id FROM farm.physical_sensor_assets"
        " WHERE organization_id=%s AND physical_asset_id=ANY(%s::uuid[])", (tx.org, sorted(wiring)),
    ) if wiring else []
    for row in rows:
        names.setdefault(row["id"], device_board.sensor_display_name(
            row["name"], technical_id=row["technical_id"], physical_id=row["id"],
            address=wiring[row["id"]].get("modbus_address")))
        # 按塘登记的每存一版设置计划时间就变一次，第一次登记的更早
        if row["id"] in added and row["origin"] == gateway:
            added[row["id"]] = min(added[row["id"]], row["registered_at"])
    return names, added
