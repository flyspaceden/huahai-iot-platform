"""取下探头、换到另一台盒子，一步做完：登记 + 两台盒子的设置，断在哪里都能接着做。

只在显式指定的本机审计库运行；接口、登录、存设置都是真的，夹具见 test_box_configuration_gap_143_postgres。"""
# ruff: noqa: F401,F811

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from test_box_configuration_gap_143_postgres import FARM, Person, b
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_sensor_initialization_postgres import data

from huahai_iot_farm import box_changes, device_operations
from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm.repository import FarmError

DO = 41206


class Crash(Exception):
    pass


def online(b, *gateways):
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.gateways SET last_seen_at=now() WHERE gateway_id=ANY(%s::uuid[])", (list(gateways),)
        )


def request(b, sensor, target=None, **values):
    """点一次的请求内容。target 不给就是取下。"""
    source = b.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"]
    devices = {("SENSOR", sensor), ("GATEWAY", str(source))}
    if target:
        devices.add(("GATEWAY", target))
        values["target_gateway_id"] = target
    else:
        values["reason_code"] = "BROKEN"
    expected = b.run(lambda tx: repo.expected(tx, devices))
    return {"client_command_id": str(uuid4()), "reason": "一步做完", "expected": expected, **values}


def send(b, sensor, body, person=None):
    kind = "relocations" if "target_gateway_id" in body else "removals"
    return (person or b.boss).send("POST", f"{FARM}{b.org}/collection/sensor-assets/{sensor}/{kind}", body)


def changes(b, *sensors):
    """登记过几次换盒或取下。"""
    return b.sql(
        "SELECT count(*) AS n FROM farm.collection_changes WHERE change_kind IN('TRANSFER','REMOVE') "
        "AND payload->>'physical_asset_id'=ANY(%s)",
        (list(sensors),),
    )[0]["n"]


def crash_once(b, monkeypatch, nth):
    """第 nth 次存设置之前断掉，之后恢复正常。返回每次存的盒子。"""
    boxes = b.s.service.box_changes
    real, seen = boxes.sync, []

    def sync(actor, org, gateway_id, *args):
        seen.append(str(gateway_id))
        if len(seen) == nth:
            raise Crash
        return real(actor, org, gateway_id, *args)

    monkeypatch.setattr(boxes, "sync", sync)
    return seen


def refused(response, code, status=409):
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["reason_code"] == code and "总线" not in error["message"], error
    return error["message"]


def by_address(b, gateway):
    return sorted(b.config(gateway)["devices"], key=lambda device: device["modbus_address"])


def two_ports(b, *addresses):
    """一台两路的盒子，addresses：[(第几路, 地址)]。"""
    gateway = b.add(hardware="ED2-V1")
    devices = [b.probe(b.ua, address, bus_id=f"rs485-{port}") for port, address in addresses]
    data(b.save(gateway, devices, buses=[{"bus_id": "rs485-1"}, {"bus_id": "rs485-2"}]))
    online(b, gateway)
    return gateway


def test_one_click_moves_the_probe_and_saves_both_boxes(b, monkeypatch):
    """原来那台一直没联系过，也照样换好。"""
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    online(b, target)
    seen = crash_once(b, monkeypatch, 0)
    body = request(b, first, target)
    done = data(send(b, first, body), 201)
    assert seen == [target, source]
    assert done["boxes"] == [
        {"gateway_id": box, "saved": True, "pending_reason": None} for box in (target, source)
    ]
    assert b.config(target)["revision"] == b.config(source)["revision"] == 2
    assert b.sides(source) == b.sides(target) == ([], [])
    moved = b.run(lambda tx: repo.current(tx, "SENSOR", first))
    assert (str(moved["gateway_id"]), moved["bus_id"], moved["modbus_address"]) == (target, "rs485-1", 1)
    assert str(moved["basis_change_id"]) == done["change_id"]
    assert set(b.owners(target).values()) == set(b.owners(source).values()) == {b.ua}
    # 再点一次：还是那一次，不多登记也不多存
    assert data(send(b, first, body), 201) == done
    assert changes(b, first) == 1 and b.config(target)["revision"] == 2
    refused(send(b, first, {**body, "reason": "换了内容"}), "COMMAND_PAYLOAD_CONFLICT")


@pytest.mark.parametrize("nth", [1, 2])
def test_interrupted_move_is_finished_by_clicking_again(b, monkeypatch, nth):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    online(b, target)
    crash_once(b, monkeypatch, nth)
    body = request(b, first, target)
    with pytest.raises(Crash):
        send(b, first, body)
    assert changes(b, first) == 1 and b.config(source)["revision"] == 1
    assert b.config(target)["revision"] == nth
    with b.owner() as c:  # 已经登记了，盒子这时离线也接着做完
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.gateways SET last_seen_at=NULL WHERE gateway_id=%s", (target,))
    done = data(send(b, first, body), 201)
    assert [box["saved"] for box in done["boxes"]] == [True, True]
    assert changes(b, first) == 1 and b.config(target)["revision"] == b.config(source)["revision"] == 2


def busy_box(b, monkeypatch, gateway):
    """这台盒子的设置一直存不上；放开以后恢复正常。"""
    boxes = b.s.service.box_changes
    real = boxes.sync

    def sync(actor, org, gateway_id, *args):
        if str(gateway_id) == gateway:
            return {"saved": False, "revision": 1, "pending_reason": box_changes.BUSY}
        return real(actor, org, gateway_id, *args)

    monkeypatch.setattr(boxes, "sync", sync)
    return lambda: monkeypatch.setattr(boxes, "sync", real)


def test_the_old_box_keeps_the_probe_until_the_new_one_has_it(b, monkeypatch):
    """目标盒子存不上：登记不撤销，原盒子的设置先不动，撤销换盒就能原样接着读。"""
    source, [first] = b.filled(1)
    target, [other] = b.filled(5)
    online(b, target)
    free = busy_box(b, monkeypatch, target)
    body = request(b, first, target)
    done = data(send(b, first, body), 201)
    assert [box["saved"] for box in done["boxes"]] == [False, False]
    assert [box["pending_reason"] for box in done["boxes"]] == [box_changes.BUSY, device_operations.HELD]
    assert b.sides(target) == ([], [first]) and b.sides(source) == ([first], [])
    assert b.config(source)["revision"] == 1
    assert set(b.owners(source).values()) == {None}  # 原盒子还在读，但已经不归塘：不会算成两份
    free()
    # 去目标盒子点“再发一次”：两台一起做完
    sent = data(b.resend(target), 201)
    assert sent["boxes"] == [
        {"gateway_id": box, "saved": True, "pending_reason": None} for box in (target, source)
    ]
    assert b.sides(source) == b.sides(target) == ([], []) and b.assets(source) == set()
    assert set(b.owners(target).values()) == {b.ua}

    free = busy_box(b, monkeypatch, target)
    back, [third] = b.filled(3)
    change = data(send(b, third, request(b, third, target)), 201)["change_id"]
    b.change("void", change, ("SENSOR", third), ("GATEWAY", back), ("GATEWAY", target))
    assert b.sides(back) == ([], []) and set(b.owners(back).values()) == {b.ua}


def test_unfinished_move_says_where_to_finish_it(b, monkeypatch):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    third, _ = b.filled(6)
    online(b, source, target, third)
    busy_box(b, monkeypatch, target)
    data(send(b, first, request(b, first, target)), 201)
    name = b.sql("SELECT gateway_code FROM iot.gateways WHERE gateway_id=%s", (target,))[0]["gateway_code"]
    for box in (third, source, target):
        text = refused(send(b, first, request(b, first, box)), "COLLECTION_MOVE_UNFINISHED")
        assert name in text and "再发一次" in text
    # 那台盒子在他看不到的塘：不给盒子名
    outsider = Person(b, unit=b.ua2, codes=["collection.read", "collection.transfer"], shadow=True)
    response = send(b, first, request(b, first, third), outsider)
    assert response.status_code == 404 and name not in response.text


def test_address_taken_while_waiting_is_explained_everywhere(b, monkeypatch):
    source, [first, second] = b.filled(1, 2)
    target, _ = b.filled(5)
    online(b, target)
    free = busy_box(b, monkeypatch, target)
    data(send(b, first, request(b, first, target)), 201)
    free()
    data(b.save(target, [*b.config(target)["devices"], b.probe(b.ua, 1)]))
    text = box_changes.address_taken(1)
    assert "地址 1 " in text
    box = data(b.resend(target), 201)["boxes"][0]
    assert (box["saved"], box["pending_reason"]) == (False, text)
    assert "地址 1 " in refused(send(b, second, request(b, second, target)), "MODBUS_ADDRESS_CONFLICT")
    # 照着做：取下这只，就都好了
    data(send(b, first, request(b, first)), 201)
    data(send(b, second, request(b, second, target)), 201)
    assert b.sides(target) == ([], [])


@pytest.mark.parametrize(
    "broken,code,words",
    [
        ("registry_status='DEPRECATED'", "CONFIG_METRIC_UNAVAILABLE", "已经停用"),
        ("unit='g/L'", "CONFIG_METRIC_UNIT_MISMATCH", "单位"),
    ],
)
def test_metric_the_platform_no_longer_takes_is_refused_before_registering(b, broken, code, words):
    source, [first] = b.filled(1)
    resting = b.add()
    data(b.save(resting, [b.probe(b.ua, 2, enabled=False)]))
    idle = b.physical(resting, b.config(resting)["devices"][0]["asset_id"])
    target, _ = b.filled(5)
    online(b, target)
    [before] = b.sql("SELECT registry_status,unit FROM iot.metric_definitions WHERE code=%s", (DO,))

    def metric(values):
        with b.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(f"UPDATE iot.metric_definitions SET {values} WHERE code={DO}")

    metric(broken)
    try:
        text = refused(send(b, first, request(b, first, target)), code)
        assert "这只探头" in text and "溶解氧" in text and words in text
        assert changes(b, first) == 0
        assert b.config(source)["revision"] == b.config(target)["revision"] == 1
        # 换过去的这只停用着，有问题的是目标盒子上原有的那只
        text = refused(send(b, idle, request(b, idle, target)), code)
        assert "那台盒子上地址 5 的探头" in text and changes(b, idle) == 0
    finally:
        metric(f"registry_status='{before['registry_status']}',unit='{before['unit']}'")


def test_target_that_is_too_busy_reading_is_refused_before_registering(b, monkeypatch):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    online(b, target)
    verified = b.s.service.box_changes.configurations.verified
    tight = verified.profile.model_copy(update={"max_bus_utilization": 0.004})
    monkeypatch.setattr(verified, "profile", tight)
    refused(send(b, first, request(b, first, target)), "BUS_CAPACITY_EXCEEDED")
    assert changes(b, first) == 0


def test_busy_box_says_busy(b, monkeypatch):
    """目标盒子上地址 1 的探头已经取下、设置还没发，这时盒子正忙：不能说成地址被占。"""
    source, [first] = b.filled(1)
    target, [old, _] = b.filled(1, 5)
    online(b, target)
    b.remove(old, target)
    free = busy_box(b, monkeypatch, target)
    text = refused(send(b, first, request(b, first, target)), "COLLECTION_TARGET_BUSY")
    assert "正忙" in text and "过一会儿再试" in text
    assert changes(b, first) == 0
    free()
    data(send(b, first, request(b, first, target)), 201)


def test_impossible_moves_are_refused_before_anything_is_registered(b):
    source, [first] = b.filled(1)
    offline, _ = b.filled(5)
    far, _ = b.filled(5)
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.gateways SET station_id=%s WHERE gateway_id=%s", (b.s.ids["b"], far))
        c.execute(
            "UPDATE farm.gateway_pond_targets SET station_id=%s,unit_id=%s WHERE gateway_id=%s",
            (b.s.ids["b"], b.s.ids["ub"], far),
        )
    full = b.add()
    data(b.save(full, [b.probe(b.ua, n, interval_seconds=3600) for n in range(2, 18)]))
    other = b.add()
    buses = [{"bus_id": "rs485-1", "baudrate": 4800}]
    data(b.save(other, [b.probe(b.ua, 5)], buses=buses))
    online(b, far, full, other)
    for target, code in (
        (offline, "COLLECTION_TARGET_OFFLINE"),
        (far, "COLLECTION_OTHER_BASE"),
        (full, "DEVICE_CAPACITY_EXCEEDED"),
        (other, "COLLECTION_BUS_SETTINGS_DIFFER"),
    ):
        refused(send(b, first, request(b, first, target)), code)
    assert changes(b, first) == 0
    assert all(b.config(box)["revision"] == 1 for box in (source, offline, far, full, other))


def test_free_port_is_picked_and_taken_address_is_explained(b):
    source, [first, second] = b.filled(1, 2)
    target = two_ports(b, (1, 1), (2, 2))
    data(send(b, first, request(b, first, target)), 201)
    place = b.run(lambda tx: repo.current(tx, "SENSOR", first))
    assert (place["bus_id"], place["modbus_address"]) == ("rs485-2", 1)  # 地址不变，第 1 路占了就放第 2 路
    full = two_ports(b, (1, 2), (2, 2))
    body = request(b, second, full)
    assert "地址 2" in refused(send(b, second, body), "COLLECTION_ADDRESS_CONFLICT")
    body = request(b, second, full, target_bus_id="rs485-2", target_modbus_address=9)
    data(send(b, second, body), 201)
    place = b.run(lambda tx: repo.current(tx, "SENSOR", second))
    assert (place["bus_id"], place["modbus_address"]) == ("rs485-2", 9)


def test_new_box_takes_over_the_port_settings_and_a_removed_probe_frees_its_address(b):
    source = b.add()
    buses = [{"bus_id": "rs485-1", "baudrate": 4800, "parity": "E"}]
    data(b.save(source, [b.probe(b.ua, 1), b.probe(b.ua, 2)], buses=buses))
    first = b.physical(source, by_address(b, source)[0]["asset_id"])
    blank = b.add(hardware="ED1-V2")
    online(b, blank)
    data(send(b, first, request(b, first, blank)), 201)
    config = b.config(blank)
    assert (config["buses"][0]["baudrate"], config["buses"][0]["parity"]) == (4800, "E")
    assert config["revision"] == 2 and len(config["devices"]) == 1
    # 地址 1 那只取下了、设置还没发：先去掉它，再换过来一只地址 1 的
    b.remove(first, blank)
    third_box = b.add()
    data(b.save(third_box, [b.probe(b.ua, 1)], buses=buses))
    third = b.physical(third_box, b.config(third_box)["devices"][0]["asset_id"])
    data(send(b, third, request(b, third, blank)), 201)
    assert [d["modbus_address"] for d in b.config(blank)["devices"]] == [1]
    assert b.sides(blank) == ([], [])


def test_removed_probe_is_gone_from_the_settings_even_after_an_interruption(b, monkeypatch):
    source, [first, second] = b.filled(1, 2)
    crash_once(b, monkeypatch, 1)
    body = request(b, first)
    with pytest.raises(Crash):
        send(b, first, body)
    assert len(b.assets(source)) == 2
    done = data(send(b, first, body), 201)
    assert done["boxes"] == [{"gateway_id": source, "saved": True, "pending_reason": None}]
    assert changes(b, first) == 1 and len(b.assets(source)) == 1
    assert b.sides(source) == ([], []) and set(b.owners(source).values()) == {b.ua}


def test_only_one_of_two_people_moves_the_probe(b):
    source, [first] = b.filled(1)
    targets = [b.filled(5)[0] for _ in range(2)]
    online(b, *targets)
    other = Person(b, "COMPANY_ADMIN", codes=["collection.read", "collection.transfer"])
    jobs = [(b.boss, request(b, first, targets[0])), (other, request(b, first, targets[1]))]
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda job: send(b, first, job[1], job[0]), jobs))
    assert sorted(a.status_code for a in answers) == [201, 409], [a.text for a in answers]
    lost = next(a for a in answers if a.status_code == 409)
    assert lost.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    assert changes(b, first) == 1


def test_several_probes_move_together_and_can_be_continued(b, monkeypatch):
    """给“换一台新盒子”用的：不带操作编号，做到哪由实际状态看。"""
    source, probes = b.filled(1, 2, 3)
    target = b.add(hardware="ED1-V2")
    online(b, target)

    @b.app.post(FARM + "{organization_id}/collection/batch/{gateway_id}/relocations")
    def batch(request: Request, organization_id: UUID, gateway_id: UUID, body: dict):
        actor = b.s.service.context(request, organization_id, True)
        return device_operations.relocate(
            b.s.service,
            actor,
            organization_id,
            gateway_id,
            [device_operations.Move(UUID(sensor)) for sensor in body["sensors"]],
            reason="换一台新盒子",
            base=box_changes.BaseSettings(buses=({"baudrate": 9600},)),
        )

    def go(*sensors):
        response = b.boss.send(
            "POST", f"{FARM}{b.org}/collection/batch/{target}/relocations", {"sensors": sensors}
        )
        assert response.status_code == 200, response.text
        return response.json()

    go(probes[0])
    crash_once(b, monkeypatch, 1)
    with pytest.raises(Crash):
        go(*probes)
    assert changes(b, *probes) == 3 and len(b.assets(target)) == 1
    done = go(*probes)
    assert [box["gateway_id"] for box in done["boxes"]] == [target, source]
    assert all(box["saved"] for box in done["boxes"]) and all(done["change_ids"][p] for p in probes)
    assert len(b.assets(target)) == 3 and b.assets(source) == set()
    assert set(b.owners(target).values()) == {b.ua}
    revisions = b.config(target)["revision"], b.config(source)["revision"]
    assert go(*probes) == done and changes(b, *probes) == 3
    assert (b.config(target)["revision"], b.config(source)["revision"]) == revisions


def test_permission_and_range(b):
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    online(b, target)
    codes = ["collection.read", "collection.transfer", "sensor:move"]
    mover = Person(b, unit=b.ua, codes=codes, shadow=True)
    reader = Person(b, unit=b.ua, codes=["collection.read"], shadow=True)
    elsewhere = Person(b, unit=b.ua2, codes=codes, shadow=True)
    move, off = request(b, first, target), request(b, first)
    for body in (move, off):
        assert send(b, first, body, reader).status_code == 403
        assert send(b, first, body, elsewhere).status_code == 404
    data(send(b, first, move, mover), 201)

    def insurer_run(actor, org, callback):
        return callback(SimpleNamespace(membership=lambda: {"role_code": "INSURER_VIEWER"}))

    with pytest.raises(FarmError) as error:
        device_operations.remove(SimpleNamespace(run=insurer_run), {}, b.org, first, None)
    assert error.value.status == 404


# ── 提醒和基地气象 ─────────────────────────────────────────────────────────────


def alert(b, gateway, kind):
    return b.sql(
        "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,severity,metric_code,gateway_id)"
        " VALUES(%s,%s,%s,%s,'WARNING',%s,%s) RETURNING alert_id",
        (b.org, b.ua, b.s.ids["a"], kind, DO if kind == "WATER" else None, gateway),
    )[0]["alert_id"]


def closed(b, identifier):
    return b.sql("SELECT closed_reason FROM farm.alerts WHERE alert_id=%s", (identifier,))[0]["closed_reason"]


def test_last_probe_closes_the_offline_alert_and_stopped_probes_do_not_keep_water_alerts(b):
    gateway, [first, second] = b.filled(1, 2)
    other, _ = b.filled(5)
    devices = b.config(other)["devices"]
    devices[0]["enabled"] = False  # 塘里剩下的这只已停用，不算还在测
    data(b.save(other, devices))
    water, offline = alert(b, gateway, "WATER"), alert(b, gateway, "DEVICE")
    data(send(b, first, request(b, first)), 201)
    assert closed(b, water) is closed(b, offline) is None
    data(send(b, second, request(b, second)), 201)
    assert closed(b, water) == closed(b, offline) == "PROBE_REMOVED"


def test_moving_within_the_pond_keeps_water_alerts_and_frees_the_empty_box(b):
    source, [first] = b.filled(1)
    target = b.add(hardware="ED1-V2")
    online(b, target)
    water, offline = alert(b, source, "WATER"), alert(b, source, "DEVICE")
    data(send(b, first, request(b, first, target)), 201)
    assert closed(b, water) is None and closed(b, offline) == "PROBE_REMOVED"


@pytest.mark.parametrize("how", ["relocate", "remove", "detach", "scrap", "settings"])
def test_weather_points_go_with_the_probe(b, how):
    gateway, [first, second] = b.filled(1, 2)
    points = [d["point_id"] for d in by_address(b, gateway)]
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO farm.alert_weather_sources(organization_id,station_id,observed_point_ids,version,"
            "updated_by,location_proof,station_snapshot,record_id) VALUES(%s,%s,%s::uuid[],1,%s,'{}','{}',"
            "gen_random_uuid())",
            (b.org, b.s.ids["a"], points, b.boss.business),
        )
    if how == "relocate":
        target, _ = b.filled(5)
        online(b, target)
        data(send(b, first, request(b, first, target)), 201)
    elif how == "remove":
        data(send(b, first, request(b, first)), 201)
    elif how == "settings":
        data(b.save(gateway, [d for d in b.config(gateway)["devices"] if d["point_id"] != points[0]]))
    else:
        body = b.command(m.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=datetime.now(UTC))
        b.run(lambda tx: getattr(service, how)(tx, gateway, body))
    rows = b.sql(
        "SELECT point_id::text AS p,state FROM farm.alert_weather_auto_points WHERE gateway_id=%s", (gateway,)
    )
    gone = points if how in {"detach", "scrap"} else points[:1]
    assert {row["p"]: row["state"] for row in rows} == dict.fromkeys(gone, "ENDING")


def test_box_retirement_settles_in_the_same_order_as_the_alert_engine(b, monkeypatch):
    gateway, _ = b.filled(1)
    order = []
    for owner, name in (
        (service, "_close_water_alerts"),
        (service, "_close_device_alerts"),
        (service.weather_points, "probe_gone"),
    ):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *a, real=real, name=name: (order.append(name), real(*a))[1])
    body = b.command(m.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=datetime.now(UTC))
    b.run(lambda tx: service.detach(tx, gateway, body))
    assert order == ["_close_water_alerts", "_close_device_alerts", "probe_gone"]


def test_taking_off_a_probe_whose_move_was_never_saved_also_clears_the_old_box(b, monkeypatch):
    """换盒没存上就取下：原来那台的设置里也一起去掉，不用人再去那台点一次。"""
    source, [first] = b.filled(1)
    target, _ = b.filled(5)
    online(b, target)
    free = busy_box(b, monkeypatch, target)
    data(send(b, first, request(b, first, target)), 201)
    free()
    body = request(b, first)
    seen = crash_once(b, monkeypatch, 2)  # 断在存原来那台之前，同一个操作编号再来一次接着做完
    with pytest.raises(Crash):
        send(b, first, body)
    done = data(send(b, first, body), 201)
    assert [box["gateway_id"] for box in done["boxes"]] == [target, source] == seen[:2]
    assert all(box["saved"] for box in done["boxes"])
    assert b.sides(source) == b.sides(target) == ([], []) and b.assets(source) == set()
