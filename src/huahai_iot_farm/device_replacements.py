"""换一台新盒子：把旧盒子名下的探头一次搬到新盒子上，旧盒子拆回或报废。

登记和存设置在两个数据库连接上，整件事分八步，每步一个或几个事务。换新单只记要做什么，做到哪由探头、盒子、
设置的实际状态算，所以断在哪里都能接着做，也不会和别人单独换盒、取下的结果对不上。
每段事务都先拿公司锁、再锁换新单，和换盒、存设置的次序一致。

单子停着的时候两台盒子都可能被人挪走、拆回、换了探头。每段写入之前都在锁里把实际情况和单子再对一遍（_stuck），
对不上就停下说明，不照旧单子做；这样的单子什么时候都能取消。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from . import box_changes, device_board, device_facts, device_operations
from . import collection_models as cm
from . import collection_repository as repo
from . import collection_service as collection
from . import collection_timeline as timeline
from . import pond_map_service as identity
from .models import Command
from .repository import FarmError, fail

REASON = "换一台新盒子"
OLD_SUFFIX = "（旧）"
MAX_NAME = 120
STEPS = {
    "CLEAR_OLD_PROBES": "取下新盒子上原来的探头",
    "PLACE": "装上新盒子",
    "BASE_SETTINGS": "存新盒子的通信参数",
    "MOVE_PROBES": "探头换到新盒子",
    "SAVE_NEW": "存新盒子的探头设置",
    "SAVE_OLD": "去掉旧盒子的探头设置",
    "RENAME": "改两台盒子的名称",
    "RETIRE_OLD": "旧盒子拆回",
}
NOT_YET = "还没做好，请过几分钟再接着做。"
# 同样的原因，换新的时候要换个说法
BLOCKED = {
    "COLLECTION_TARGET_OFFLINE": "新盒子现在不在线，通电联网以后再接着做。",
    "COLLECTION_RETIRE_TOO_EARLY": "旧盒子刚登记过，请过几分钟再接着做。",
    "COLLECTION_TARGET_BUSY": "新盒子正忙，请过一会儿再接着做。",
}
CHANGED = {"VERSION_CONFLICT", "COLLECTION_PROBE_REMOVED"}  # 别人刚动过这两台：重新看一遍再做


class ReplacementCreate(Command):
    old_gateway_id: UUID
    new_gateway_id: UUID
    old_disposition: Literal["DETACHED", "SCRAPPED"]
    order_id: UUID | None = None


# ── 接口 ─────────────────────────────────────────────────────────────────────


def start(service, actor, org, body: ReplacementCreate) -> dict:
    def look(tx):
        _authorize(tx, write=True)
        if device_operations._answered(tx, body):
            return None
        planned = _plan(tx, body)
        return planned if isinstance(planned, SimpleNamespace) else None

    # 动手之前先在新盒子上把全部探头试存一遍；不行就什么都不写
    planned = device_operations._step(service, actor, org, look)
    if planned:
        _rehearse(service, actor, org, planned)

    def create(tx):
        _authorize(tx, write=True)
        return tx.command(
            "device-replacement", body, lambda: {"replacement_id": str(_create(tx, body, planned))}
        )

    made = device_operations._step(service, actor, org, create)
    return _advance(service, actor, org, made["replacement_id"])


def read(service, actor, org, replacement_id) -> dict:
    def look(tx):
        _authorize(tx)
        row = _row(tx, replacement_id)
        return _view(tx, row, _look(tx, row))

    return device_operations._step(service, actor, org, look)


def resume(service, actor, org, replacement_id) -> dict:
    return _advance(service, actor, org, replacement_id)


def cancel(service, actor, org, replacement_id) -> dict:
    """探头开始搬之前，或者当下接不下去的时候才行。已经装上的新盒子、取下和搬过的探头都不动。"""

    def stop(tx):
        _authorize(tx, write=True)
        row = _row(tx, replacement_id, lock=True)
        seen = _look(tx, row)
        if row["state"] == "DONE":
            fail("REPLACEMENT_NOT_POSSIBLE", "已经换好了，不能取消。", 409)
        if row["state"] == "OPEN":
            if not seen.can_cancel:
                fail("REPLACEMENT_NOT_POSSIBLE", "已经开始搬到新盒子，不能取消，请接着做完。", 409)
            row = _close(tx, row, "CANCELLED")
        return _view(tx, row, seen)

    return device_operations._step(service, actor, org, stop)


# ── 建单 ─────────────────────────────────────────────────────────────────────


def _authorize(tx, *, write=False):
    """“探头换盒”由 device_operations._step 核过，这里核另外两样。"""
    repo.authorize(tx, "deploy", write=write)
    if not tx.one("SELECT farm.device_replacement_allowed() AS allowed")["allowed"]:
        fail("SCOPE_FORBIDDEN", "没有加盒子的权限，不能换新盒子", 403)


def _lock(tx):
    tx.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"farm-collection:{tx.org}",))


def _refuse(text):
    fail("REPLACEMENT_NOT_POSSIBLE", text, 409)


def _plan(tx, body):
    """查条件，算出单子的内容；同样的单子已经有了就返回它的编号。不写东西。"""
    _lock(tx)
    old, new = str(body.old_gateway_id), str(body.new_gateway_id)
    for gateway in (old, new):
        repo.gateway_scope(tx, gateway, write=True)
    if old == new:
        _refuse("新旧盒子是同一台，请另选一台。")
    for row in tx.all(
        "SELECT * FROM farm.device_replacements WHERE organization_id=%s AND state='OPEN'"
        " AND (old_gateway_id=ANY(%s::uuid[]) OR new_gateway_id=ANY(%s::uuid[]))",
        (tx.org, [old, new], [old, new]),
    ):
        pair = str(row["old_gateway_id"]), str(row["new_gateway_id"]), row["old_disposition"]
        if pair == (old, new, body.old_disposition):
            return row["replacement_id"]  # 页面重开以后又点了一次：接着那一张
        fail("REPLACEMENT_OPEN", "这台盒子正在换新，先把那一次做完或取消。", 409)
    if not repo.current(tx, "GATEWAY", old):
        finished = tx.one(
            "SELECT replacement_id FROM farm.device_replacements WHERE organization_id=%s AND state='DONE'"
            " AND old_gateway_id=%s AND new_gateway_id=%s AND old_disposition=%s"
            " ORDER BY created_at DESC LIMIT 1",
            (tx.org, old, new, body.old_disposition),
        )
        if finished:
            return finished["replacement_id"]  # 换完以后页面重开又交了一次
    if body.order_id and not device_board.order_rows(
        tx, "o.order_id=%s AND o.device_id=%s", (body.order_id, old)
    ):
        fail()

    facts = device_facts.load(tx, [UUID(old), UUID(new)])
    old_box = facts.boxes.get(UUID(old)) or fail()
    new_box = facts.boxes.get(UUID(new)) or fail()
    place = repo.current(tx, "GATEWAY", old)
    if not place or collection.retirement(tx, old):
        _refuse("这台盒子没有装在塘或地块上，不用换。")
    if tx.resource("unit", place["unit_id"])["status"] != "ACTIVE":
        fail("COLLECTION_TARGET_UNIT_INACTIVE", "这口塘或地块已经停用，请先恢复再换", 409)
    cleared = _check_new(tx, new_box, place)

    gap = collection.configuration_gap(tx, old)
    config = _config(tx, old, gap)
    names = _names(tx, old_box, facts)
    _check_known(tx, old, config, "这台盒子")
    if any(probe.needs_review for probe in facts.probes.values() if str(probe.gateway_id) == old):
        _refuse("这台盒子上有探头的安装记录待核对，请先核对再换。")
    movable = _movable(tx, old, config)
    if left := _left_out(tx, old, gap, movable, names):
        _refuse(left)
    collection.require_base_weather(tx, place["unit_id"], [device for *_, device in movable])
    ports, buses = _ports(tx, new, config, [(sensor, device) for sensor, _, device in movable], names)
    name = _plain(old_box.name)
    return SimpleNamespace(
        values={
            "unit_id": place["unit_id"],
            "old_gateway_id": old,
            "new_gateway_id": new,
            "old_disposition": body.old_disposition,
            "order_id": body.order_id,
            "cleared_sensor_ids": cleared,
            "buses": buses,
            "ports": ports,
            "new_name": name,
            "old_name": name[: MAX_NAME - len(OLD_SUFFIX)] + OLD_SUFFIX,
            "new_was": new_box.name,
            "old_was": old_box.name,
        },
        devices=[(device, ports[device["bus_id"]]) for _, _, device in movable],
    )


def _plain(name):
    """去掉以前换新时加的“（旧）”，免得越加越长，或者两台最后叫一样的。"""
    plain = name.strip()
    while plain.endswith(OLD_SUFFIX) and plain != OLD_SUFFIX:
        plain = plain[: -len(OLD_SUFFIX)].rstrip()
    return plain[:MAX_NAME]


def _rehearse(service, actor, org, plan):
    """全部探头在新盒子上试存一遍：指标、间隔、占用率、容量、地址。"""
    devices = [
        device_operations.as_moved(device, port, device["modbus_address"]) for device, port in plan.devices
    ]
    if devices:
        base = box_changes.BaseSettings(buses=tuple(plan.values["buses"]))
        service.box_changes.check(
            actor, org, plan.values["new_gateway_id"], devices, unit_id=plan.values["unit_id"], base=base
        )


def _create(tx, body, seen):
    plan = _plan(tx, body)
    if not isinstance(plan, SimpleNamespace):
        return plan
    if plan != seen:  # 试存以后又有人动过
        fail("VERSION_CONFLICT", "这两台盒子刚被改过，请刷新后再试", 409)
    now = datetime.now(UTC)
    row = tx.insert(
        "device_replacements",
        {
            **plan.values,
            "buses": Jsonb(plan.values["buses"]),
            "ports": Jsonb(plan.values["ports"]),
            "replacement_id": uuid4(),
            "organization_id": tx.org,
            "since_revision": tx.one(
                "SELECT coalesce(max(attribution_revision),0) AS n FROM farm.collection_changes"
                " WHERE organization_id=%s",
                (tx.org,),
            )["n"],
            "created_by": tx.actor,
            "created_at": now,
            "updated_by": tx.actor,
            "updated_at": now,
        },
    )
    return row["replacement_id"]


def _check_new(tx, box, place):
    """新盒子能不能顶上；返回它名下要先取下的探头。没装的可以带着以前的探头，装着的不行：那些还在用。"""
    gateway = str(box.gateway_id)
    if (box.retirement or {}).get("disposition") == "SCRAPPED":
        _refuse("那台盒子已经报废，请另选一台。")
    if box.auth_status in {"QUARANTINED", "REVOKED"} or box.credential_state in {"EXPIRED", "REVOKED"}:
        _refuse("平台现在不收那台盒子的数据，请先处理好再来换，或者另选一台。")
    if box.last_contact_at is None:
        _refuse("那台盒子还没有上过线，装好、上线以后再换。")
    on_it = collection._probes_on(tx, gateway)
    here = repo.current(tx, "GATEWAY", gateway)
    if here and str(here["unit_id"]) != str(place["unit_id"]):
        _refuse("那台盒子装在别的塘或地块上，请先拆回，或者另选一台。")
    if here and on_it:
        _refuse("那台盒子上还有探头在用，请先取下或换走，或者另选一台。")
    if not here:
        collection._require_same_base(tx, gateway, place["station_id"])
        collection._require_registered_base_active(tx, gateway)
        collection._require_unfinished_at_home(tx, gateway, place["unit_id"])
    for sensor in on_it:
        if repo.current(tx, "SENSOR", sensor).get("resolution_state") == "UNPROVEN":
            _refuse("那台盒子上有探头的安装记录待核对，请先核对再换。")
    _check_known(tx, gateway, _config(tx, gateway), "那台盒子")
    return on_it


def _config(tx, gateway, gap=None):
    """平台最新保存的那一版设置，不管盒子收到没有。"""
    revision = (gap or collection.configuration_gap(tx, gateway))["expected_revision"]
    return (repo.evidence(tx, gateway, revision).get("config") if revision else None) or {
        "buses": [],
        "devices": [],
    }


def _check_known(tx, gateway, config, whose):
    """设置里有、平台上没登记过的探头搬不走：不能让它跟着旧盒子悄悄没了。"""
    known = {
        row["id"]
        for row in tx.all(
            "SELECT origin_technical_asset_id AS id FROM farm.physical_sensor_assets"
            " WHERE organization_id=%s AND origin_gateway_id=%s UNION SELECT technical_asset_id"
            " FROM farm.sensor_channel_instances WHERE organization_id=%s AND gateway_id=%s",
            (tx.org, gateway, tx.org, gateway),
        )
    }
    strays = [str(d["modbus_address"]) for d in config["devices"] if d["asset_id"] not in known]
    if strays:
        _refuse(f"{whose}上地址 {'、'.join(strays)} 的探头没有登记，请先联系平台处理。")


def _movable(tx, gateway, config):
    """[(探头, 这台的设置, 设置里的这一只)]：登记在这台上、设置里也有的。"""
    devices = {device["asset_id"]: device for device in config["devices"]}
    found = []
    for sensor in collection._probes_on(tx, gateway):
        installed = repo.current(tx, "SENSOR", sensor)
        if device := devices.get(installed["technical_asset_id"]):
            found.append((sensor, config, device))
    return found


def _left_out(tx, gateway, gap, movable, names):
    """登记在旧盒子上、设置里却没有的探头搬不了，也不能留在拆回的旧盒子上：有就说明怎么办。"""
    left = {str(v) for v in collection._probes_on(tx, gateway)} - {str(sensor) for sensor, _, _ in movable}
    if not left:
        return None
    if left & {item["physical_asset_id"] for item in gap["add"]}:
        return "有探头刚换到旧盒子、还没做完，先在旧盒子那里点“再发一次”。"
    return f"旧盒子的设置里没有{_listed(left, names)}，先在旧盒子那里取下，再换。"


def _listed(sensors, names):
    return "、".join(f"“{names.get(UUID(str(sensor))) or '探头'}”" for sensor in sorted(sensors, key=str))


def _names(tx, box, facts):
    """{探头: 给人看的名称}；box 不给就是资料里的全部。"""
    boxes = [box] if box else list(facts.boxes.values())
    wanted = {item.gateway_id for item in boxes}
    probes = [p for p in facts.probes.values() if p.installation and p.gateway_id in wanted]
    saved = device_board._saved_devices(tx, boxes)
    places = {probe.device_id: device_board._probe_address(probe, saved) for probe in probes}
    return device_board._probe_names(tx, probes, places)


def _serial(bus):
    return {key: bus.get(key, usual) for key, usual in device_operations.SERIAL.items()}


def _ports(tx, new, config, devices, names):
    """旧盒子每一路接到新盒子的哪一路、新盒子每一路的通信参数。
    路数够的照原来的次序；两路并一路时，参数要一样、地址不能重。"""
    targets = collection.configuration_gap(tx, new)["bus_ids"]
    sources = [bus["bus_id"] for bus in config["buses"]]
    serial = {bus["bus_id"]: _serial(bus) for bus in config["buses"]}
    if len(sources) <= len(targets):
        ports = dict(zip(sources, targets, strict=False))
        return ports, [serial[source] for source in sources]

    used = [source for source in sources if any(d["bus_id"] == source for _, d in devices)]
    kept, extra = used[: len(targets)], used[len(targets) :]
    if not extra:
        ports = dict(zip(kept, targets, strict=False))
        return ports, [serial[source] for source in kept]
    first = kept[0]
    differ = [s for s, d in devices if d["bus_id"] in extra and serial[d["bus_id"]] != serial[first]]
    if differ:
        _refuse(
            f"那台盒子少一路，{_listed(differ, names)}的通信参数和第 {sources.index(first) + 1} 路的不一样，"
            "接不到一起，不能换成这台。"
        )
    taken = {}
    for sensor, device in devices:
        if device["bus_id"] == first or device["bus_id"] in extra:
            taken.setdefault(device["modbus_address"], []).append(sensor)
    clash = {address: sensors for address, sensors in taken.items() if len(sensors) > 1}
    if clash:
        what = "；".join(
            f"地址 {address} 有{_listed(sensors, names)}" for address, sensors in sorted(clash.items())
        )
        _refuse(f"那台盒子少一路，探头接到一起地址会重：{what}。先改其中一只的地址，再来换。")
    ports = {**dict(zip(kept, targets, strict=False)), **dict.fromkeys(extra, targets[0])}
    return ports, [serial[source] for source in kept]


# ── 做到哪了 ─────────────────────────────────────────────────────────────────


def _row(tx, replacement_id, *, lock=False):
    if lock:
        _lock(tx)
    row = (
        tx.one(
            "SELECT * FROM farm.device_replacements WHERE organization_id=%s AND replacement_id=%s"
            + (" FOR UPDATE" if lock else ""),
            (tx.org, replacement_id),
        )
        or fail()
    )
    # 只看这口塘：两台盒子中途可能被挪到这个人看不到的地方，单子还是要看得到、停得下
    unit = tx.resource("unit", row["unit_id"])
    if lock:
        identity.station(tx, unit["station_id"], write=True)
    return row


def _arrived(tx, row):
    """这张单里已经从旧盒子换到新盒子的探头；撤销了的不算。"""
    old, new = str(row["old_gateway_id"]), str(row["new_gateway_id"])
    return {
        str(event["payload"]["physical_asset_id"])
        for event in timeline.active_revisions(repo.events(tx, {("GATEWAY", old)}))
        if event["change_kind"] == "TRANSFER"
        and event["attribution_revision"] > row["since_revision"]
        and (event["payload"]["source_gateway_id"], event["payload"]["target_gateway_id"]) == (old, new)
    }


def _look(tx, row):
    """现在的实际情况：每一步做完没有（steps），单子还接不接得下去（stuck 是原因），能不能取消。"""
    old, new, unit = str(row["old_gateway_id"]), str(row["new_gateway_id"]), str(row["unit_id"])
    arrived = _arrived(tx, row)
    on_old, on_new = ({str(v) for v in collection._probes_on(tx, gateway)} for gateway in (old, new))
    old_gap, new_gap = (collection.configuration_gap(tx, gateway) for gateway in (old, new))
    old_place, new_place = (repo.current(tx, "GATEWAY", gateway) for gateway in (old, new))
    old_config, new_config = _config(tx, old, old_gap), _config(tx, new, new_gap)
    movable = _movable(tx, old, old_config)
    cleared = on_new & {str(value) for value in row["cleared_sensor_ids"]} - arrived
    # 名字中途有人改过的不再动；两台也不能叫一样的
    old_name, new_name = (repo.evidence(tx, gateway)["name"] for gateway in (old, new))
    old_named = old_name != row["old_was"] or old_name == row["old_name"]
    new_named = new_name != row["new_was"] or new_name == row["new_name"] or old_name == row["new_name"]
    disposition = (collection.retirement(tx, old) or {}).get("disposition")
    retired = disposition is not None if row["old_disposition"] == "DETACHED" else disposition == "SCRAPPED"
    moved = bool(arrived)
    seen = SimpleNamespace(
        arrived=arrived,
        on_old=on_old,
        on_new=on_new,
        cleared=cleared,
        moved=moved,
        movable=movable,
        old_gap=old_gap,
        new_gap=new_gap,
        new_config=new_config,
        old_place=old_place,
        new_place=new_place,
        routes={},
        stuck=None,
    )
    here = bool(new_place) and str(new_place["unit_id"]) == unit
    done = {
        # 探头搬过去以后，通信参数不再看：之后怎么改都是人的意思
        "CLEAR_OLD_PROBES": not cleared,
        "PLACE": here,
        "BASE_SETTINGS": moved or not new_gap["remove"] and _same_ports(row, new_config),
        "MOVE_PROBES": not on_old,
        # 没装在塘里的盒子没有差额，不等于存好了
        "SAVE_NEW": here and not any(item["physical_asset_id"] in arrived for item in new_gap["add"]),
        "SAVE_OLD": not old_gap["remove"],
        "RENAME": old_named and new_named,
        "RETIRE_OLD": retired,
    }
    ready = True
    for code in STEPS:  # 前面的没做完，后面的就不算：没开始搬时“没有要存的”不等于存好了
        done[code] = row["state"] == "DONE" or ready and done[code]
        # 旧盒子多半坏了，它的设置存不上不挡后面
        ready = ready and (done[code] or code == "SAVE_OLD")
    seen.steps = done
    if row["state"] == "OPEN":
        seen.stuck = _stuck(tx, row, seen)
    # 搬了一半的，能接着做就接着做；对不上的、上次没做下去的，都能取消
    started = moved or done["RENAME"]
    seen.can_cancel = row["state"] == "OPEN" and (bool(seen.stuck) or row["blocked"] or not started)
    return seen


def _stuck(tx, row, seen):
    """单子上写的和现在对不上、接着做会做错的，返回原因；顺便给还在旧盒子上的探头定好接哪一路（routes）。"""
    old, new, unit = (
        str(row["old_gateway_id"]),
        str(row["new_gateway_id"]),
        tx.resource("unit", row["unit_id"]),
    )
    back = f"装回“{unit['name']}”以后再接着做，或者取消这次换新。"
    ends = "这次换新接不下去。"
    if unit["status"] != "ACTIVE":
        return f"“{unit['name']}”已经停用，{ends}恢复以后再接着做，或者取消。"
    left = collection.retirement(tx, new)
    if (left or {}).get("disposition") == "SCRAPPED":
        text = f"新盒子已经报废，{ends}请取消，再换另一台。"
        if seen.on_new & seen.arrived:
            text += "已经换过去的探头，先到新盒子那里取下，再加到另一台上。"
        return text
    if seen.new_place and str(seen.new_place["unit_id"]) != str(unit["unit_id"]):
        return f"新盒子已经装到{_place_name(tx, seen.new_place)}，{ends}{back}"
    # 建单时就没装的不算；建单以后动过、现在又没装着，是有人拆回去了
    if not seen.new_place and (seen.moved or _placed_since(tx, row, new)):
        return f"新盒子已经拆回，{ends}{back}"
    if seen.old_place and str(seen.old_place["unit_id"]) != str(unit["unit_id"]):
        return f"旧盒子已经装到{_place_name(tx, seen.old_place)}，{ends}{back}"
    if not seen.moved and seen.on_new - (set() if seen.new_place else seen.cleared):
        return f"新盒子上有别的探头在用，{ends}先把它们取下或换走再接着做，或者取消这次换新。"
    if not seen.on_old:
        return None
    names = _probe_names(tx, row)
    if why := _left_out(tx, old, seen.old_gap, seen.movable, names):
        return f"{ends}{why}"
    return _route(row, seen, names)


def _route(row, seen, names):
    """还在旧盒子上的每一只接新盒子哪一路：建单时定好的照旧，后来加在别的路上的，挑参数一样又空着的一路。"""
    targets = seen.new_gap["bus_ids"]
    buses = seen.new_config["buses"] if seen.moved else row["buses"]
    serial = {bus_id: _serial(bus) for bus_id, bus in zip(targets, buses, strict=False)}
    gone = {item["asset_id"] for item in seen.new_gap["remove"]}
    used = set()
    if seen.moved:
        used = {
            (d["bus_id"], d["modbus_address"])
            for d in seen.new_config["devices"]
            if d["asset_id"] not in gone
        } | {
            (item["target_device"]["bus_id"], item["target_device"]["modbus_address"])
            for item in seen.new_gap["add"]
        }
    for sensor, proof, device in sorted(seen.movable, key=lambda item: item[2]["bus_id"] not in row["ports"]):
        own = next((_serial(bus) for bus in proof["buses"] if bus["bus_id"] == device["bus_id"]), None)
        planned = row["ports"].get(device["bus_id"])
        same = [bus_id for bus_id in serial if planned in (None, bus_id) and serial[bus_id] == own]
        if not same:
            whose = _listed([sensor], names)
            # 搬过几只以后，取消了也不能重新换到这台，只能先处理这一只
            way = "先在旧盒子那里取下它再接着做，或者取消这次换新。" if seen.moved else "请取消后重新换。"
            return f"{whose}的通信参数和开始换新时的不一样，这次换新接不下去。{way}"
        free = [bus_id for bus_id in same if (bus_id, device["modbus_address"]) not in used]
        if not free:
            return (
                f"新盒子上已经有地址 {device['modbus_address']} 的探头，{_listed([sensor], names)}换不过去。"
                "先改其中一只的地址或者取下一只，再接着做，或者取消这次换新。"
            )
        used.add((free[0], device["modbus_address"]))
        seen.routes[str(sensor)] = free[0]
    return None


def _placed_since(tx, row, gateway):
    """建单以后这台盒子有没有装过、拆过。"""
    return any(
        event["change_kind"] in {"DEPLOY", "RETIRE"} and event["attribution_revision"] > row["since_revision"]
        for event in timeline.active_revisions(repo.events(tx, {("GATEWAY", gateway)}))
    )


def _place_name(tx, place):
    try:
        return f"“{tx.resource('unit', place['unit_id'])['name']}”"
    except FarmError:
        return "别的塘或地块"  # 这个人看不到那里，不说名字


def _probe_names(tx, row):
    facts = device_facts.load(tx, [row["old_gateway_id"], row["new_gateway_id"]])
    return _names(tx, None, facts)


def _same_ports(row, config):
    """新盒子每一路的通信参数是不是和要的一样；多出来的路不管。"""
    if len(config["buses"]) < len(row["buses"]) or not config["buses"]:
        return False
    return all(_serial(bus) == want for bus, want in zip(config["buses"], row["buses"], strict=False))


def _view(tx, row, seen, blocked=None):
    labels = {**STEPS, "RETIRE_OLD": "旧盒子报废" if row["old_disposition"] == "SCRAPPED" else "旧盒子拆回"}
    names = _probe_names(tx, row) if row["state"] != "DONE" else {}

    def named(sensors):
        return sorted(names.get(UUID(sensor)) or "探头" for sensor in sensors)

    pending = seen.stuck if row["state"] == "OPEN" else None
    if row["state"] == "DONE":
        pending = _pending(tx, row["new_gateway_id"])
    place = None
    if seen.new_place:
        try:
            place = tx.resource("unit", seen.new_place["unit_id"])["name"]
        except FarmError:
            place = None
    return {
        "replacement_id": str(row["replacement_id"]),
        "state": row["state"],
        "old_gateway_id": str(row["old_gateway_id"]),
        "new_gateway_id": str(row["new_gateway_id"]),
        "old_disposition": row["old_disposition"],
        "steps": [{"code": code, "label": label, "done": seen.steps[code]} for code, label in labels.items()],
        "blocked": None if seen.stuck else blocked,
        "pending_reason": pending,
        "can_cancel": row["state"] == "OPEN" and seen.can_cancel,
        # 取消之前要说清：哪几只已经在新盒子上，哪几只还在旧盒子上
        "probes": {"new": named(seen.arrived & seen.on_new), "old": named(seen.on_old)}
        if row["state"] != "DONE"
        else {"new": [], "old": []},
        "new_place": place,
    }


def _pending(tx, gateway):
    """换好了，新盒子收到最新设置没有。旧盒子已经不用了，不管它。"""
    proof = repo.evidence(tx, gateway)
    if proof["sync_status"] == "FAILED":
        return "新盒子没有接受最新设置，请到它的页面再发一次。"
    if proof["reported_revision"] != proof["desired_revision"]:
        return "新盒子还没收到新设置，联网后会自己收到。"
    return None


# ── 往下做 ───────────────────────────────────────────────────────────────────


def _advance(service, actor, org, replacement_id):
    """从没做完的第一步往下做，直到换完或做不下去。做不下去时单子留着，说明原因。"""

    def look(blocked=None):
        def run(tx):
            _authorize(tx, write=True)
            row = _row(tx, replacement_id, lock=True)
            if row["state"] == "OPEN" and row["blocked"] != bool(blocked):
                tx.execute(
                    "UPDATE farm.device_replacements SET blocked=%s"
                    " WHERE organization_id=%s AND replacement_id=%s",
                    (bool(blocked), tx.org, replacement_id),
                )
                row = {**row, "blocked": bool(blocked)}
            seen = _look(tx, row)
            why = blocked
            if blocked and seen.on_old and (left := collection.retirement(tx, row["old_gateway_id"])):
                gone = "报废" if left["disposition"] == "SCRAPPED" else "拆回"
                why = {**blocked, "text": f"旧盒子已经{gone}，探头还没换到新盒子。{blocked['text']}"}
            return row, seen, _view(tx, row, seen, why)

        return device_operations._step(service, actor, org, run)

    tried, again = {}, 0
    while True:
        row, seen, view = look()
        if row["state"] != "OPEN" or seen.stuck:
            return view
        code = next((c for c in STEPS if not seen.steps[c] and not (c == "SAVE_OLD" and c in tried)), "CLOSE")
        if len(tried.get(code, ())) > 1:  # 做了两遍还没做好；中途有人加探头的，第二遍就带上了
            return look({"code": code, "text": tried[code][-1]})[2]
        try:
            reason = _do(service, actor, org, row, code) or NOT_YET
        except FarmError as error:
            if error.code in CHANGED and again < 3:
                again += 1
                continue
            text = BLOCKED.get(error.code, error.message)
            return look({"code": error.code, "text": text})[2]
        tried.setdefault(code, []).append(reason)
        if code == "MOVE_PROBES":
            tried.pop("SAVE_OLD", None)  # 又搬走了几只，旧盒子的设置要再去一次


def _do(service, actor, org, row, code):
    """做一步。没做成又不是报错的，返回原因。"""
    old, new = str(row["old_gateway_id"]), str(row["new_gateway_id"])

    def still_right(tx):
        """写之前在锁里再对一遍：单子还开着、和实际对得上、正好轮到这一步。不对就什么都不写，重新看过。"""
        _authorize(tx, write=True)
        fresh = _row(tx, row["replacement_id"], lock=True)
        seen = _look(tx, fresh)
        before = [c for c in STEPS if c != "SAVE_OLD"]
        before = before[: before.index(code)] if code in before else before if code == "CLOSE" else []
        if fresh["state"] != "OPEN" or seen.stuck or not all(seen.steps[c] for c in before):
            fail("VERSION_CONFLICT", "这两台盒子刚被改过，请刷新后再看", 409)
        return fresh, seen

    if code in {"CLEAR_OLD_PROBES", "PLACE", "BASE_SETTINGS"}:
        # 取下不能撤销：停了一阵再接着做的，动手之前也再试一遍
        fresh, seen = device_operations._step(service, actor, org, still_right)
        devices = [(device, seen.routes[str(sensor)]) for sensor, _, device in seen.movable]
        _rehearse(service, actor, org, SimpleNamespace(values=fresh, devices=devices))

    if code in {"BASE_SETTINGS", "SAVE_OLD"}:
        device_operations._step(service, actor, org, still_right)
        base = box_changes.BaseSettings(buses=tuple(row["buses"])) if code == "BASE_SETTINGS" else None
        gateway = new if code == "BASE_SETTINGS" else old
        return device_operations._save(service, actor, org, gateway, [], base)["pending_reason"]

    if code in {"MOVE_PROBES", "SAVE_NEW"}:

        def moves(tx):
            _, seen = still_right(tx)
            if code == "SAVE_NEW":  # 登记过了，再走一遍只存设置
                arrived = sorted(seen.arrived & seen.on_new)
                return [device_operations.Move(UUID(sensor), source_id=old) for sensor in arrived]
            return [
                device_operations.Move(sensor, bus_id=seen.routes[str(sensor)], source_id=old)
                for sensor, _, _ in seen.movable
            ]

        planned = device_operations._step(service, actor, org, moves)
        done = device_operations.relocate(service, actor, org, new, planned, reason=REASON, guard=still_right)
        return done["boxes"][0]["pending_reason"]

    def act(tx):
        fresh, seen = still_right(tx)
        if code == "CLOSE":
            _close(tx, fresh, "DONE")
        elif seen.steps[code]:
            return  # 别人刚做完
        elif code == "CLEAR_OLD_PROBES":
            for sensor in sorted(seen.cleared):
                boxes = {("SENSOR", sensor), ("GATEWAY", new)}
                body = _command(tx, cm.SensorRemoval, boxes, reason_code="UNUSED")
                collection.remove(tx, UUID(sensor), body)
        elif code == "PLACE":
            place = _command(
                tx,
                cm.DeploymentMove,
                {("GATEWAY", new)},
                occurred_at=datetime.now(UTC),
                target_unit_id=fresh["unit_id"],
            )
            collection.deploy(tx, UUID(new), place)
        elif code == "RENAME":
            tx.execute("SELECT farm.device_replacement_rename(%s)", (fresh["replacement_id"],))
        elif code == "RETIRE_OLD":
            leave = collection.scrap if fresh["old_disposition"] == "SCRAPPED" else collection.detach
            body = _command(tx, cm.GatewayRetirement, {("GATEWAY", old)}, occurred_at=datetime.now(UTC))
            leave(tx, UUID(old), body)

    return device_operations._step(service, actor, org, act)


def _command(tx, model, resources, **values):
    return model(client_command_id=uuid4(), reason=REASON, expected=repo.expected(tx, resources), **values)


def _close(tx, row, state):
    return tx.one(
        "UPDATE farm.device_replacements SET state=%s,updated_by=%s,updated_at=clock_timestamp(),"
        "closed_at=clock_timestamp() WHERE organization_id=%s AND replacement_id=%s RETURNING *",
        (state, tx.actor, tx.org, row["replacement_id"]),
    )
