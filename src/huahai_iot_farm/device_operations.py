"""取下探头、把探头换到另一台盒子，一步做完：登记 + 两台盒子的设置。

登记和存设置在两个数据库连接上，做不成一个事务，所以分几段，每段重新读；断在哪里，再做一次就从那里接着做。
登记之前把能查的都查掉（在线、同基地、接口、地址、容量、指标），不行就不留下登记；登记以后设置没存上
不回滚，只说明原因，之后可以“再发一次”。目标盒子存好以前不动原来那台：登记以后原来那台的读数已经不归塘，
留着不会重复；撤销换盒时它还能原样接着读。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from . import box_changes, device_facts, device_state
from . import collection_models as m
from . import collection_repository as repo
from . import collection_service as collection
from .box_changes import BaseSettings
from .repository import FarmError, fail

ONLINE = {"NORMAL", "PROBE_NO_DATA", "NO_PROBE", "NEEDS_REVIEW"}  # 和网页列出来能换过去的盒子一致
HELD = "另一台盒子的设置还没存好，存好以后这台再去掉这只探头。"
SERIAL = {"baudrate": 9600, "data_bits": 8, "parity": "N", "stop_bits": 1}


@dataclass(frozen=True)
class Move:
    """一只要换过去的探头。不给哪一路、哪个地址：保持原地址，挑通信参数一样又空着的一路。
    给了 source_id：探头已经不在那台盒子上（被别人换到了别处）就不换，重新看过再说。"""

    sensor_id: UUID
    bus_id: str | None = None
    address: int | None = None
    source_id: str | None = None


@dataclass(frozen=True)
class _Choice:
    sensor_id: str
    source_id: str
    source_revision: int
    bus_id: str
    address: int
    device: dict = field(compare=False)  # 只用来试算


@dataclass(frozen=True)
class _Plan:
    revision: int = 0  # 目标盒子现在的设置版本
    choices: tuple[_Choice, ...] = ()  # 还没换过去的
    prepare: bool = False  # 目标盒子要先存一版设置，才好挑哪一路
    base: BaseSettings | None = field(default=None, compare=False)


class _Changed(Exception):
    """试算以后盒子的设置或探头的位置又变了：整笔撤销，重新来过。"""


def remove(service, actor, org, sensor_id, body: m.SensorRemoval) -> dict:
    """取下一只探头。同一个操作编号再来一次，会接着把设置存完。"""
    done = _step(service, actor, org, lambda tx: collection.remove(tx, sensor_id, body))
    gateway_id = next(item["id"] for item in done["resources"] if item["kind"] == "GATEWAY")

    def left_behind(tx):
        # 上次换盒没存上，原来那台的设置里还留着它：取下以后没人会再去那台点，这里一起去掉
        payload = repo.change(tx, done["change_id"], latest=False)["payload"]
        basis = payload["installation"].get("basis_change_id")
        came = repo.change(tx, basis, latest=False) if basis else None
        if not came or came["change_kind"] != "TRANSFER":
            return []
        source_id = str(came["payload"]["source_gateway_id"])
        gone = {item["physical_asset_id"] for item in collection.configuration_gap(tx, source_id)["remove"]}
        return [source_id] if str(sensor_id) in gone else []

    boxes = [gateway_id, *_step(service, actor, org, left_behind)]
    saved = [_save(service, actor, org, box, []) for box in boxes]
    return {"change_id": str(done["change_id"]), "boxes": saved}


def relocate(
    service,
    actor,
    org,
    target_id,
    moves: list[Move],
    *,
    reason: str,
    command: m.SensorRelocation | None = None,
    base: BaseSettings | None = None,
    guard=None,
) -> dict:
    """把几只探头换到同一台盒子。返回 {change_ids: {探头: 登记编号 | None}, boxes: [目标盒子, 原来的盒子…]}。

    做到哪一步由实际状态看，重复调用安全：已经在目标盒子上的不再登记，只把设置存完。
    几只的登记在一个事务里，要么都换、要么都不换。
    command：人点的那一次（moves 只有一只）。核对他看到的版本；同一个操作编号再来，接着做完。
    base：目标盒子没有设置、或设置里一只探头都不剩时，先按它存通信参数。不给时，没有设置的盒子照第一只探头
    原来那台盒子的，有设置的不动。
    guard：和登记在同一个事务里先做的核对，不行就抛。
    """
    prepared = None  # 先存的那一版：None 还没存，空串存好了，其余是没存上的原因
    for _ in range(4):
        found = _step(
            service,
            actor,
            org,
            lambda tx, prepared=prepared: (
                None
                if command and _answered(tx, command)
                else _plan(tx, target_id, moves, command, base, prepared)
            ),
        )
        if found is None or not (found.prepare or found.choices):
            break
        if found.prepare:
            prepared = _save(service, actor, org, target_id, [], found.base)["pending_reason"] or ""
            continue
        service.box_changes.check(actor, org, target_id, [choice.device for choice in found.choices])
        try:
            _step(
                service,
                actor,
                org,
                lambda tx, found=found: _register(tx, target_id, moves, command, reason, found, guard),
            )
            break
        except _Changed:
            continue
    else:
        fail("VERSION_CONFLICT", "这台盒子刚被改过，请刷新后再试", 409)

    arrived = _step(service, actor, org, lambda tx: _arrived(tx, target_id, moves, command))
    saved = _save(service, actor, org, target_id, [change_id for change_id, _ in arrived.values()])
    boxes = [saved, *_release(service, actor, org, {source for _, source in arrived.values()}, saved)]
    change_ids = {str(move.sensor_id): arrived.get(str(move.sensor_id), (None, None))[0] for move in moves}
    return {"change_ids": change_ids, "boxes": boxes}


def resend(service, actor, org, gateway_id) -> dict:
    """“再发一次”：这台盒子差的全部存上；里面有换过来没做完的，原来那台一起做完。"""

    def waiting(tx):
        repo.gateway_scope(tx, gateway_id, write=True)
        changes = [item["change_id"] for item in collection.configuration_gap(tx, gateway_id)["add"]]
        payloads = [repo.change(tx, change_id, latest=False)["payload"] for change_id in changes]
        return {payload.get("source_gateway_id") for payload in payloads} - {None, str(gateway_id)}

    sources = _step(service, actor, org, waiting)
    done = service.box_changes.resend(actor, org, gateway_id)
    saved = {"gateway_id": str(gateway_id), "saved": done["saved"], "pending_reason": done["pending_reason"]}
    return {"change_id": None, "boxes": [saved, *_release(service, actor, org, sources, saved)]}


def _release(service, actor, org, source_ids, target):
    """目标盒子存好了才从原来的盒子上去掉。"""
    if target["saved"]:
        return [_save(service, actor, org, source_id, []) for source_id in sorted(source_ids)]
    return [{"gateway_id": box, "saved": False, "pending_reason": HELD} for box in sorted(source_ids)]


def _step(service, actor, org, callback):
    """一段一个事务，每段重新核权限。"""

    def run(tx):
        tx.iam_organizations = actor.get("iam_organizations")
        if tx.membership().get("role_code") == "INSURER_VIEWER":
            fail()
        repo.authorize(tx, "transfer", write=True)
        return tx.with_base_units(callback)

    return service.run(actor, org, run)


def _save(service, actor, org, gateway_id, change_ids, base=None):
    """存一台盒子的设置。登记已经提交，存不上只说明原因。"""
    try:
        done = service.box_changes.sync(actor, org, gateway_id, change_ids, base)
        saved, reason = done["saved"], done["pending_reason"]
    except FarmError as error:
        saved, reason = False, box_changes.NO_RIGHT if error.status in {403, 404} else box_changes.FAILED
    if not change_ids and reason == box_changes.UNPROVEN:
        saved, reason = True, None  # 没有要存的了，只是盒子上另有探头待核对，和这次无关
    return {"gateway_id": str(gateway_id), "saved": saved, "pending_reason": reason}


def _answered(tx, command):
    return tx.one(
        "SELECT 1 AS found FROM farm.command_receipts WHERE organization_id=%s AND actor_id=%s"
        " AND client_command_id=%s",
        (tx.org, tx.actor, command.client_command_id),
    )


def _plan(tx, target_id, moves, command, base, prepared):
    """查条件，给每只还没换过去的探头挑一路。只读，不行就抛。"""
    now = datetime.now(UTC)
    target_id = str(target_id)
    repo.gateway_scope(tx, target_id, write=True)
    waiting = []
    for move in moves:
        repo.sensor_scope(tx, move.sensor_id, write=True)
        installed = repo.current(tx, "SENSOR", move.sensor_id, now)
        if not installed:
            fail("COLLECTION_PROBE_REMOVED", "这只探头已经不在盒子上", 409)
        if installed.get("resolution_state") == "UNPROVEN":
            fail("COLLECTION_INSTALLATION_UNPROVEN", "这只探头的安装记录待核对，请先核对再换", 409)
        source_id = str(installed["gateway_id"])
        if move.source_id and source_id not in {move.source_id, target_id}:
            fail("VERSION_CONFLICT", "这只探头刚被换到别的盒子，请刷新后再看", 409)
        if command:
            boxes = [("GATEWAY", source_id), ("GATEWAY", target_id)]
            _compare(tx, command.expected, [("SENSOR", move.sensor_id), *boxes])
        if command or source_id != target_id:
            _require_finished(tx, move.sensor_id, source_id)
        if source_id != target_id:
            waiting.append((move, installed, source_id))
        elif command:
            fail("VALIDATION_FAILED", "探头已经接在这台盒子上", 422)
    if not waiting:
        return _Plan()
    _require_ready(tx, target_id, {source_id for _, _, source_id in waiting})

    sources = []
    for move, installed, source_id in waiting:
        collection.reject_just_registered(tx, move.sensor_id, now, "换")
        proof = repo.asset_evidence(tx, move.sensor_id, now)
        device = collection._device(proof, installed["technical_asset_id"])
        sources.append((move, source_id, proof, device))
    place = repo.current(tx, "GATEWAY", target_id, now)
    collection.require_base_weather(tx, place["unit_id"], [device for *_, device in sources])

    gap = collection.configuration_gap(tx, target_id)
    revision = gap["expected_revision"]
    config = repo.evidence(tx, target_id, revision).get("config") or {"buses": [], "devices": []}
    gone = {item["asset_id"] for item in gap["remove"]}
    empty = all(device["asset_id"] in gone for device in config["devices"])
    if prepared is None and (not revision or gone or base is not None and empty):
        # 已经取下的还占着地址，先去掉；全新的盒子要先有一版设置才能登记换盒
        if not revision and base is None:
            base = _like(sources[0][2], sources[0][3], len(gap["bus_ids"]))
        return _Plan(revision=revision, prepare=True, base=base)
    if prepared and (gone or not revision):
        if prepared == box_changes.BUSY:
            fail("COLLECTION_TARGET_BUSY", box_changes.TARGET_BUSY, 409)
        fail("COLLECTION_BUS_UNPROVEN", prepared, 409)
    if not revision:
        fail("COLLECTION_BUS_UNPROVEN", "那台盒子还没有收到过设置，请稍后再试。", 409)

    used = {(device["bus_id"], device["modbus_address"]) for device in config["devices"]}
    used |= {(i["target_device"]["bus_id"], i["target_device"]["modbus_address"]) for i in gap["add"]}
    choices = []
    for move, source_id, proof, device in sources:
        bus_id, address = _pick(move, device, _serial(proof, device["bus_id"]), config["buses"], used)
        used.add((bus_id, address))
        moved = as_moved(device, bus_id, address)
        choices.append(
            _Choice(str(move.sensor_id), source_id, proof["config_revision"], bus_id, address, moved)
        )
    return _Plan(revision=revision, choices=tuple(choices))


def as_moved(device, bus_id, address):
    """换到另一台盒子以后的样子，只用来试算。"""
    return {
        **deepcopy(device),
        "asset_id": "asset-" + uuid4().hex,
        "point_id": str(uuid4()),
        "bus_id": bus_id,
        "modbus_address": address,
        "channels": [
            {**channel, "channel_id": "ch-" + uuid4().hex, "binding_revision": 1}
            for channel in device["channels"]
        ],
    }


def _compare(tx, supplied, resources):
    """人看到的还是不是最新的。在写任何东西之前先比一遍，登记时锁住再比一次。"""
    if any(repo.state(tx, item.kind, item.id)["version"] != item.version for item in supplied):
        fail("VERSION_CONFLICT", "设备归属已有新版本，请重新读取后核对", 409)
    if {(item.kind, str(item.id)) for item in supplied} != {(kind, str(value)) for kind, value in resources}:
        fail("COLLECTION_EXPECTED_RESOURCES_REQUIRED", "请重新读取全部源、目标设备版本", 409)


def _require_finished(tx, sensor_id, gateway_id):
    """上一次换盒只登记了、设置没存上：探头还没有能照搬的设置，要先把那次做完。"""
    waiting = {item["physical_asset_id"] for item in collection.configuration_gap(tx, gateway_id)["add"]}
    if str(sensor_id) not in waiting:
        return
    # 看不到那台盒子的人也看不到这只探头，到不了这里
    box = device_facts.load(tx, [UUID(gateway_id)]).boxes.get(UUID(gateway_id)) or fail()
    text = f"上次换到“{box.name}”还没做完，先到那台盒子点“再发一次”。"
    fail("COLLECTION_MOVE_UNFINISHED", text, 409)


def _require_ready(tx, target_id, source_ids):
    """目标盒子现在能不能接探头：装在用着的塘里、同一个基地、在线。"""
    collection._reject_retired(tx, target_id)
    position = repo.current(tx, "GATEWAY", target_id)
    if not position:
        fail("COLLECTION_DEPLOYMENT_UNPROVEN", "目标盒子还没有登记所在的塘或地块", 409)
    if tx.resource("unit", position["unit_id"])["status"] != "ACTIVE":
        fail("COLLECTION_TARGET_UNIT_INACTIVE", "那台盒子所在的塘或地块已经停用", 409)
    for source_id in sorted(source_ids):
        repo.gateway_scope(tx, source_id, write=True)
        collection._require_same_base(tx, source_id, position["station_id"])
    collection._require_registered_base_active(tx, target_id)
    facts = device_facts.load(tx, [UUID(target_id)])
    box = facts.boxes.get(UUID(target_id)) or fail()
    probes = [probe for probe in facts.probes.values() if probe.gateway_id == box.gateway_id]
    state = device_state.box_state(box, probes, datetime.now(UTC), shown_notices=[])
    if state["state"] not in ONLINE:
        fail("COLLECTION_TARGET_OFFLINE", "那台盒子现在不在线，恢复以后再换", 409)


def _serial(proof, bus_id):
    bus = next((bus for bus in proof["config"]["buses"] if bus["bus_id"] == bus_id), {})
    return {key: bus.get(key, usual) for key, usual in SERIAL.items()}


def _like(proof, device, count):
    """全新的盒子照探头原来那台盒子的通信参数；路数少了、轮不到探头那一路的，第 1 路给它。"""
    names = [bus["bus_id"] for bus in proof["config"]["buses"]]
    if device["bus_id"] in names[count:]:
        names = [device["bus_id"]]
    return BaseSettings(buses=tuple(_serial(proof, name) for name in names))


def _pick(move, device, serial, buses, used):
    address = move.address or device["modbus_address"]
    if move.bus_id and all(bus["bus_id"] != move.bus_id for bus in buses):
        fail("COLLECTION_BUS_UNPROVEN", "那台盒子没有这一路", 409)
    same = [
        bus["bus_id"]
        for bus in buses
        if move.bus_id in {None, bus["bus_id"]}
        and {key: bus.get(key, v) for key, v in SERIAL.items()} == serial
    ]
    if not same:
        fail("COLLECTION_BUS_SETTINGS_DIFFER", "那台盒子的通信参数和这只探头不一样，不能换过去", 409)
    free = [bus_id for bus_id in same if (bus_id, address) not in used]
    if not free:
        fail("COLLECTION_ADDRESS_CONFLICT", f"那台盒子上已经有地址 {address} 的探头，请先改探头地址", 409)
    return (device["bus_id"] if device["bus_id"] in free else free[0]), address


def _register(tx, target_id, moves, command, reason, seen, guard=None):
    if guard:
        guard(tx)

    def bodies():
        # 一只登记完，盒子的版本就变了，所以轮到哪只再读哪只的
        for choice in seen.choices:
            boxes = {("SENSOR", choice.sensor_id), ("GATEWAY", choice.source_id), ("GATEWAY", str(target_id))}
            yield (
                choice.sensor_id,
                m.SensorTransfer(
                    client_command_id=uuid4(),
                    reason=reason,
                    expected=command.expected if command else repo.expected(tx, boxes),
                    occurred_at=datetime.now(UTC),
                    target_gateway_id=target_id,
                    target_bus_id=choice.bus_id,
                    target_modbus_address=choice.address,
                    source_config_revision=choice.source_revision,
                    target_config_revision=seen.revision,
                ),
            )

    def apply():
        if _plan(tx, target_id, moves, command, None, "") != seen:
            raise _Changed
        return collection.register_transfers(tx, bodies())[0]

    return collection._command(tx, _route(moves), command, apply) if command else apply()


def _route(moves):
    return f"collection:relocate:{moves[0].sensor_id}"


def _arrived(tx, target_id, moves, command):
    """每只探头是哪一条登记换到目标盒子的、从哪台换来的：{探头: (登记编号, 原盒子)}。"""
    changes = {}
    if command:
        # 已经登记过，取回那一条；操作编号相同、内容不同的在这里被拒绝
        done = collection._command(tx, _route(moves), command, fail)
        changes[str(moves[0].sensor_id)] = done["change_id"]
    else:
        for move in moves:
            installed = repo.current(tx, "SENSOR", move.sensor_id) or {}
            if str(installed.get("gateway_id")) == str(target_id) and installed.get("basis_change_id"):
                changes[str(move.sensor_id)] = installed["basis_change_id"]
    rows = {sensor_id: repo.change(tx, change_id, latest=False) for sensor_id, change_id in changes.items()}
    return {
        sensor_id: (str(row["change_id"]), str(row["payload"]["source_gateway_id"]))
        for sensor_id, row in rows.items()
        if row["change_kind"] == "TRANSFER"
    }
