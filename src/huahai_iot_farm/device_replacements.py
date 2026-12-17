"""换一台新盒子：把旧盒子名下的探头一次搬到新盒子上，旧盒子拆回或报废。

登记和存设置在两个数据库连接上，整件事分八步，每步一个或几个事务。换新单只记要做什么，做到哪由探头、盒子、
设置的实际状态算，所以断在哪里都能接着做，也不会和别人单独换盒、取下的结果对不上。
每段事务都先拿公司锁、再锁换新单，和换盒、存设置的次序一致。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from . import box_changes, device_board, device_facts, device_operations
from . import collection_models as cm
from . import collection_repository as repo
from . import collection_service as collection
from . import collection_timeline as timeline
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
    def create(tx):
        _authorize(tx, write=True)
        return tx.command("device-replacement", body, lambda: {"replacement_id": str(_create(tx, body))})

    made = device_operations._step(service, actor, org, create)
    return _advance(service, actor, org, made["replacement_id"])


def read(service, actor, org, replacement_id) -> dict:
    def look(tx):
        _authorize(tx)
        row = _row(tx, replacement_id)
        return _view(tx, row, _progress(tx, row))

    return device_operations._step(service, actor, org, look)


def resume(service, actor, org, replacement_id) -> dict:
    return _advance(service, actor, org, replacement_id)


def cancel(service, actor, org, replacement_id) -> dict:
    """只在探头开始搬之前。已经装上的新盒子、取下的探头不退回去。"""

    def stop(tx):
        _authorize(tx, write=True)
        row = _row(tx, replacement_id, lock=True)
        done = _progress(tx, row)
        if row["state"] == "DONE":
            fail("REPLACEMENT_NOT_POSSIBLE", "已经换好了，不能取消。", 409)
        if row["state"] == "OPEN":
            if done["moved"] or done["renamed"] or done["retired"]:
                fail("REPLACEMENT_NOT_POSSIBLE", "已经开始搬到新盒子，不能取消，请接着做完。", 409)
            row = _close(tx, row, "CANCELLED")
        return _view(tx, row, done)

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


def _create(tx, body):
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
    if gap["add"]:
        _refuse("有探头刚换到这台盒子、还没做完，先在这台点“再发一次”。")
    if any(probe.needs_review for probe in facts.probes.values() if str(probe.gateway_id) == old):
        _refuse("这台盒子上有探头的安装记录待核对，请先核对再换。")
    devices = [(sensor, device) for sensor, _, device in _movable(tx, old, config)]
    ports, buses = _ports(tx, new, config, devices, names)
    name = old_box.name.strip()[:MAX_NAME]
    now = datetime.now(UTC)
    row = tx.insert(
        "device_replacements",
        {
            "replacement_id": uuid4(),
            "organization_id": tx.org,
            "unit_id": place["unit_id"],
            "old_gateway_id": old,
            "new_gateway_id": new,
            "old_disposition": body.old_disposition,
            "order_id": body.order_id,
            "cleared_sensor_ids": cleared,
            "buses": Jsonb(buses),
            "ports": Jsonb(ports),
            "new_name": name,
            "old_name": name[: MAX_NAME - len(OLD_SUFFIX)] + OLD_SUFFIX,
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
    """[(探头, 现在的安装, 设置)]：登记在这台上、设置里也有的。设置里早就删掉的不跟着搬，免得又加回来。"""
    devices = {device["asset_id"]: device for device in config["devices"]}
    found = []
    for sensor in collection._probes_on(tx, gateway):
        installed = repo.current(tx, "SENSOR", sensor)
        if device := devices.get(installed["technical_asset_id"]):
            found.append((sensor, installed, device))
    return found


def _names(tx, box, facts):
    probes = [p for p in facts.probes.values() if p.installation and p.gateway_id == box.gateway_id]
    saved = device_board._saved_devices(tx, [box])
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

    def listed(sensors):
        return "、".join(f"“{names.get(sensor) or '探头'}”" for sensor in sensors)

    used = [source for source in sources if any(d["bus_id"] == source for _, d in devices)]
    kept, extra = used[: len(targets)], used[len(targets) :]
    if not extra:
        ports = dict(zip(kept, targets, strict=False))
        return ports, [serial[source] for source in kept]
    first = kept[0]
    differ = [s for s, d in devices if d["bus_id"] in extra and serial[d["bus_id"]] != serial[first]]
    if differ:
        _refuse(
            f"那台盒子少一路，{listed(differ)}的通信参数和第 {sources.index(first) + 1} 路的不一样，"
            "接不到一起，不能换成这台。"
        )
    taken = {}
    for sensor, device in devices:
        if device["bus_id"] == first or device["bus_id"] in extra:
            taken.setdefault(device["modbus_address"], []).append(sensor)
    clash = {address: sensors for address, sensors in taken.items() if len(sensors) > 1}
    if clash:
        what = "；".join(f"地址 {address} 有{listed(sensors)}" for address, sensors in sorted(clash.items()))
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
    # 旧盒子拆下来就不在塘里了，只管这口塘的人不该因此看不到自己刚换完的这一张
    tx.resource("unit", row["unit_id"])
    if repo.current(tx, "GATEWAY", row["old_gateway_id"]):
        repo.gateway_scope(tx, row["old_gateway_id"], write=lock)
    repo.gateway_scope(tx, row["new_gateway_id"], write=lock)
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


def _progress(tx, row):
    """每一步做完没有，加上 moved / renamed / retired 三个原始判断。"""
    old, new = str(row["old_gateway_id"]), str(row["new_gateway_id"])
    arrived = _arrived(tx, row)
    on_new = {str(sensor) for sensor in collection._probes_on(tx, new)}
    moved, place = bool(arrived), repo.current(tx, "GATEWAY", new)
    new_gap, old_gap = (collection.configuration_gap(tx, gateway) for gateway in (new, old))
    names = [repo.evidence(tx, gateway)["name"] for gateway in (old, new)]
    named = names == [row["old_name"], row["new_name"]]
    disposition = (collection.retirement(tx, old) or {}).get("disposition")
    retired = disposition is not None if row["old_disposition"] == "DETACHED" else disposition == "SCRAPPED"
    done = {
        # 探头搬过去以后，前三步不再看：新盒子之后怎么改都是人的意思
        "CLEAR_OLD_PROBES": moved or not on_new & {str(value) for value in row["cleared_sensor_ids"]},
        "PLACE": moved or bool(place) and str(place["unit_id"]) == str(row["unit_id"]),
        "BASE_SETTINGS": moved or not new_gap["remove"] and _same_ports(row, _config(tx, new, new_gap)),
        "MOVE_PROBES": not _movable(tx, old, _config(tx, old, old_gap)),
        "SAVE_NEW": not any(item["physical_asset_id"] in arrived for item in new_gap["add"]),
        "SAVE_OLD": not old_gap["remove"],
        "RENAME": named,
        "RETIRE_OLD": retired,
    }
    ready = True
    for code in STEPS:  # 前面的没做完，后面的就不算：没开始搬时“没有要存的”不等于存好了
        done[code] = row["state"] == "DONE" or ready and done[code]
        # 旧盒子多半坏了，它的设置存不上不挡后面
        ready = ready and (done[code] or code == "SAVE_OLD")
    return {"steps": done, "moved": moved, "renamed": named, "retired": retired}


def _same_ports(row, config):
    """新盒子每一路的通信参数是不是和要的一样；多出来的路不管。"""
    if len(config["buses"]) < len(row["buses"]) or not config["buses"]:
        return False
    return all(_serial(bus) == want for bus, want in zip(config["buses"], row["buses"], strict=False))


def _view(tx, row, progress, blocked=None):
    labels = {**STEPS, "RETIRE_OLD": "旧盒子报废" if row["old_disposition"] == "SCRAPPED" else "旧盒子拆回"}
    return {
        "replacement_id": str(row["replacement_id"]),
        "state": row["state"],
        "old_gateway_id": str(row["old_gateway_id"]),
        "new_gateway_id": str(row["new_gateway_id"]),
        "old_disposition": row["old_disposition"],
        "steps": [
            {"code": code, "label": label, "done": progress["steps"][code]} for code, label in labels.items()
        ],
        "blocked": blocked,
        "pending_reason": _pending(tx, row["new_gateway_id"]) if row["state"] == "DONE" else None,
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
    """从没做完的第一步往下做，直到换完或做不下去。做不下去时单子留着，blocked 说明原因。"""

    def look(blocked=None):
        def run(tx):
            _authorize(tx, write=True)
            row = _row(tx, replacement_id)
            progress = _progress(tx, row)
            return row, progress, _view(tx, row, progress, blocked)

        return device_operations._step(service, actor, org, run)

    tried, again = {}, 0
    while True:
        row, progress, view = look()
        if row["state"] != "OPEN":
            return view
        code = next(
            (c for c in STEPS if not progress["steps"][c] and not (c == "SAVE_OLD" and c in tried)), "CLOSE"
        )
        if code in tried:
            return look({"code": code, "text": tried[code]})[2]
        try:
            tried[code] = _do(service, actor, org, row, code) or NOT_YET
        except FarmError as error:
            if error.code in CHANGED and again < 3:
                again += 1
                continue
            text = BLOCKED.get(error.code, error.message)
            return look({"code": error.code, "text": text})[2]


def _do(service, actor, org, row, code):
    """做一步。没做成又不是报错的，返回原因。"""
    old, new = str(row["old_gateway_id"]), str(row["new_gateway_id"])

    def still_open(tx):
        _authorize(tx, write=True)
        fresh = _row(tx, row["replacement_id"], lock=True)
        if fresh["state"] != "OPEN":
            fail("VERSION_CONFLICT", "这次换新刚被取消或做完，请刷新后再看", 409)
        return fresh

    if code in {"BASE_SETTINGS", "SAVE_OLD"}:
        base = box_changes.BaseSettings(buses=tuple(row["buses"])) if code == "BASE_SETTINGS" else None
        gateway = new if code == "BASE_SETTINGS" else old
        return device_operations._save(service, actor, org, gateway, [], base)["pending_reason"]

    if code in {"MOVE_PROBES", "SAVE_NEW"}:

        def moves(tx):
            still_open(tx)
            if code == "SAVE_NEW":  # 登记过了，再走一遍只存设置
                here = {str(sensor) for sensor in collection._probes_on(tx, new)}
                arrived = sorted(_arrived(tx, row) & here)
                return [device_operations.Move(UUID(sensor), source_id=old) for sensor in arrived]
            return [
                device_operations.Move(sensor, bus_id=row["ports"][device["bus_id"]], source_id=old)
                for sensor, _, device in _movable(tx, old, _config(tx, old))
            ]

        planned = device_operations._step(service, actor, org, moves)
        if not planned:
            return None
        done = device_operations.relocate(service, actor, org, new, planned, reason=REASON, guard=still_open)
        return done["boxes"][0]["pending_reason"]

    def act(tx):
        fresh = still_open(tx)
        progress = _progress(tx, fresh)
        if code == "CLOSE":
            if all(done or step == "SAVE_OLD" for step, done in progress["steps"].items()):
                _close(tx, fresh, "DONE")
        elif progress["steps"][code]:
            return  # 别人刚做完
        elif code == "CLEAR_OLD_PROBES":
            here = {str(sensor) for sensor in collection._probes_on(tx, new)}
            for sensor in sorted(here & {str(value) for value in fresh["cleared_sensor_ids"]}):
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
