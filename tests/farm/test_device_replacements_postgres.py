"""换一台新盒子：探头一次搬过去、旧盒子拆回或报废，断在哪一步都能接着做（迁移 144）。

只在显式指定的本机审计库运行；接口、登录、存设置都是真的，夹具见 test_box_configuration_gap_143_postgres。"""
# ruff: noqa: F401,F811

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_box_configuration_gap_143_postgres import FARM, NEXT, Person, b
from test_device_operations_postgres import (
    DO,
    Crash,
    alert,
    OLD_SENSORS,
    busy_box,
    by_address,
    closed,
    crash_once,
    old_sensor,
    online,
    request,
    send,
    two_ports,
)
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_sensor_initialization_postgres import data

from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm import device_operations, device_replacements
from huahai_iot_farm.repository import FarmError

STEPS = [
    "CLEAR_OLD_PROBES",
    "PLACE",
    "BASE_SETTINGS",
    "MOVE_PROBES",
    "SAVE_NEW",
    "SAVE_OLD",
    "RENAME",
    "RETIRE_OLD",
]


def post(b, path, body=None, person=None):
    return (person or b.boss).send(
        "POST",
        f"{FARM}{b.org}/device-replacements{path}",
        {"client_command_id": str(uuid4()), **(body or {})},
    )


def start(b, old, new, disposition="DETACHED", person=None, **values):
    return post(
        b,
        "",
        {"old_gateway_id": old, "new_gateway_id": new, "old_disposition": disposition, **values},
        person,
    )


def read(b, replacement, person=None):
    return (person or b.boss).http.get(f"{FARM}{b.org}/device-replacements/{replacement}")


def refused(response, code, status=409):
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["reason_code"] == code and "总线" not in error["message"], error
    return error["message"]


def finished(done):
    assert done["state"] == "DONE" and done["blocked"] is None, done
    assert [step["code"] for step in done["steps"]] == STEPS and all(step["done"] for step in done["steps"])
    return done


def stopped(half, *words):
    """接不下去：单子还开着，说清原因，可以取消。"""
    assert half["state"] == "OPEN" and half["can_cancel"] is True, half
    assert all(word in half["pending_reason"] for word in words), half["pending_reason"]
    assert "总线" not in half["pending_reason"]
    return half


def offline(b, gateway):
    with b.owner() as c:  # 联系过，但现在不在线
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.gateways SET last_seen_at=now()-interval '2 days' WHERE gateway_id=%s", (gateway,)
        )


def waiting(b, old=None):
    """新盒子不在线，停在搬探头之前。返回 (旧盒子, 探头, 新盒子, 单子)。"""
    old, sensors = (old, []) if old else b.filled(1, 2)
    new = fresh(b)
    offline(b, new)
    half = data(start(b, old, new), 201)
    assert half["state"] == "OPEN" and half["can_cancel"] and "不在线" in half["blocked"]["text"]
    return old, sensors, new, half["replacement_id"]


def put(b, gateway, unit):
    body = b.command(
        m.DeploymentMove, [("GATEWAY", gateway)], occurred_at=datetime.now(UTC), target_unit_id=unit
    )
    b.run(lambda tx: service.deploy(tx, gateway, body))


def unit_name(b, unit):
    return b.sql("SELECT name FROM farm.production_units WHERE unit_id=%s", (unit,))[0]["name"]


def post_sync(b, gateway):
    """盒子页“再发一次”。"""
    path = f"{FARM}{b.org}/collection/gateways/{gateway}/configuration-syncs"
    return b.boss.send("POST", path, {"client_command_id": str(uuid4())})


def carry_on(b, replacement, person=None):
    return data(post(b, f"/{replacement}/continue", None, person))


def opened(b, old):
    return b.sql(
        "SELECT replacement_id::text AS id FROM farm.device_replacements WHERE old_gateway_id=%s", (old,)
    )[0]["id"]


class disabled:
    """测的指标在平台上停用。"""

    def __init__(self, b):
        self.b = b

    def _set(self, status):
        with self.b.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute("UPDATE iot.metric_definitions SET registry_status=%s WHERE code=%s", (status, DO))

    def __enter__(self):
        self._set("DEPRECATED")

    def __exit__(self, *_):
        self._set("ACTIVE")


def name(b, gateway):
    return b.sql("SELECT display_name FROM iot.gateways WHERE gateway_id=%s", (gateway,))[0]["display_name"]


def titled(b, gateway, text):
    with b.owner() as c:
        c.execute("UPDATE iot.gateways SET display_name=%s WHERE gateway_id=%s", (text, gateway))


def where(b, sensor):
    place = b.run(lambda tx: repo.current(tx, "SENSOR", sensor))
    return place and (str(place["gateway_id"]), place["bus_id"], place["modbus_address"])


def pond(b, gateway):
    place = b.run(lambda tx: repo.current(tx, "GATEWAY", gateway))
    return place and str(place["unit_id"])


def retired(b, gateway):
    return (b.run(lambda tx: service.retirement(tx, gateway)) or {}).get("disposition")


def take_back(b, gateway):
    body = b.command(m.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=datetime.now(UTC))
    b.run(lambda tx: service.detach(tx, gateway, body))


def fresh(b, hardware="ED1-V2"):
    """刚装好、在线、没有探头的新盒子。"""
    gateway = b.add(hardware=hardware)
    online(b, gateway)
    return gateway


def owner_at(b, gateway, asset, at):
    """这台盒子上这只探头某一刻的读数归哪口塘。"""
    [row] = b.sql(
        "SELECT farm.resolve_collection_source(v.gateway_id,1,v.revision,v.payload_hash::text,d->>'asset_id',"
        "c->>'channel_id',(c->>'binding_revision')::bigint,%s,41206) AS a"
        " FROM iot.sensor_configuration_versions v,"
        "jsonb_array_elements(v.canonical_payload::jsonb->'devices') d,jsonb_array_elements(d->'channels') c "
        "WHERE v.gateway_id=%s AND v.revision=1 AND d->>'asset_id'=%s",
        (at, gateway, asset),
    )
    return row["a"].get("unit_id") if row["a"]["resolution_state"] == "RESOLVED" else None


# ── 整件事做完 ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "hardware,disposition", [("ED1-V2", "DETACHED"), ("ED1-V2", "SCRAPPED"), ("ED2-V1", "DETACHED")]
)
def test_probes_settings_and_name_go_to_the_new_box(b, hardware, disposition):
    """旧盒子从没联系过平台（离线），也照样做完。"""
    old = b.add()
    buses = [{"bus_id": "rs485-1", "baudrate": 4800, "parity": "E"}]
    data(b.save(old, [b.probe(b.ua, 1, interval_seconds=60), b.probe(b.ua, 2, enabled=False)], buses=buses))
    assets = [device["asset_id"] for device in by_address(b, old)]
    sensors = [b.physical(old, asset) for asset in assets]
    titled(b, old, "三号塘盒子" + "长" * 115)
    new = fresh(b, hardware)
    offline, water, before = alert(b, old, "DEVICE"), alert(b, old, "WATER"), datetime.now(UTC)
    assert owner_at(b, old, assets[0], before) == b.ua

    done = finished(data(start(b, old, new, disposition), 201))
    assert (done["old_gateway_id"], done["new_gateway_id"], done["old_disposition"]) == (
        old,
        new,
        disposition,
    )
    assert done["pending_reason"] and "总线" not in done["pending_reason"]
    assert [where(b, sensor) for sensor in sensors] == [(new, "rs485-1", 1), (new, "rs485-1", 2)]
    config = b.config(new)
    assert (config["buses"][0]["baudrate"], config["buses"][0]["parity"]) == (4800, "E")
    assert [(d["interval_seconds"], d["enabled"]) for d in by_address(b, new)] == [(60, True), (30, False)]
    assert config["revision"] == 2  # 先一版没有探头的，再一版全部探头
    assert b.config(old)["devices"] == [] and set(b.owners(new).values()) == {b.ua}
    assert name(b, new) == "三号塘盒子" + "长" * 115
    assert len(name(b, old)) == 120 and name(b, old).endswith("（旧）")
    assert retired(b, old) == disposition and pond(b, old) is None and pond(b, new) == b.ua
    # 以前的读数还算那口塘的；同一口塘里还有探头在测，水质预警留着，旧盒子的离线预警关掉
    assert owner_at(b, old, assets[0], before) == b.ua
    assert closed(b, water) is None and closed(b, offline) is not None
    # 页面重开又交了一次：还是那一张
    assert finished(data(start(b, old, new, disposition), 201))["replacement_id"] == done["replacement_id"]
    b.answered(new, "APPLIED")
    assert data(read(b, done["replacement_id"]))["pending_reason"] is None


@pytest.mark.parametrize("status", ["QUARANTINED", "REVOKED"])
def test_box_whose_access_is_stopped_can_still_be_replaced(b, status):
    old, [first] = b.filled(1)
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.gateways SET auth_status=%s WHERE gateway_id=%s", (status, old))
    new = fresh(b)
    finished(data(start(b, old, new, "SCRAPPED"), 201))
    assert where(b, first)[0] == new and retired(b, old) == "SCRAPPED"


def test_old_box_settings_that_cannot_be_saved_do_not_stop_the_rest(b, monkeypatch):
    old, [first] = b.filled(1)
    new = fresh(b)
    busy_box(b, monkeypatch, old)
    finished(data(start(b, old, new), 201))
    assert where(b, first)[0] == new and retired(b, old) == "DETACHED"


def test_a_taken_back_box_drops_its_own_probes_first(b):
    old, [first] = b.filled(1)
    spare, [was_there, another] = b.filled(1, 7, unit=b.ua2)
    online(b, spare)
    take_back(b, spare)
    finished(data(start(b, old, spare), 201))
    assert where(b, was_there) is where(b, another) is None
    assert where(b, first) == (spare, "rs485-1", 1) and pond(b, spare) == b.ua
    assert len(b.assets(spare)) == 1 and b.sides(spare) == ([], [])


# ── 断了接着做 ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("step", STEPS)
def test_interrupted_before_any_step_it_can_be_continued(b, monkeypatch, step):
    old, [first, second] = b.filled(1, 2)
    spare, [was_there] = b.filled(1, unit=b.ua2)
    online(b, spare)
    take_back(b, spare)
    real, broken = device_replacements._do, []

    def do(service, actor, org, row, code):
        if code == step and not broken:
            broken.append(code)
            raise Crash
        return real(service, actor, org, row, code)

    if step in {"SAVE_NEW", "SAVE_OLD"}:  # 换过去以后紧接着就存两台，断在存之前
        order = [spare, spare, old]  # 没有探头的一版、满的一版、旧盒子
        seen = crash_once(b, monkeypatch, 2 if step == "SAVE_NEW" else 3)
    else:
        monkeypatch.setattr(device_replacements, "_do", do)
    body = {
        "old_gateway_id": old,
        "new_gateway_id": spare,
        "old_disposition": "DETACHED",
        "client_command_id": str(uuid4()),
    }
    with pytest.raises(Crash):
        post(b, "", body)
    if step in {"SAVE_NEW", "SAVE_OLD"}:
        assert seen == order[: len(seen)]
    [row] = b.sql(
        "SELECT replacement_id::text AS id FROM farm.device_replacements WHERE old_gateway_id=%s", (old,)
    )
    half = data(read(b, row["id"]))
    assert half["state"] == "OPEN"
    assert [s["code"] for s in half["steps"] if not s["done"]][0] == step
    # 盒子页两边都能看到，用它打开接着做
    for box in (old, spare):
        page = data(b.boss.http.get(f"{FARM}{b.org}/device-board/{box}"))
        assert page["box"]["replacement_id"] == row["id"]
        [notice] = [n for n in page["notices"] if n["code"] == "REPLACEMENT_OPEN"]
        assert (notice["action"], notice["replacement_id"]) == ("CONTINUE_REPLACEMENT", row["id"])
    again = post(b, "", body) if step == "PLACE" else post(b, f"/{row['id']}/continue")
    assert finished(data(again, again.status_code))["replacement_id"] == row["id"]
    assert {where(b, sensor)[0] for sensor in (first, second)} == {spare} and where(b, was_there) is None
    assert len(b.assets(spare)) == 2 and b.assets(old) == set() and set(b.owners(spare).values()) == {b.ua}
    moves = b.sql(
        "SELECT change_kind,count(*) AS n FROM farm.collection_changes"
        " WHERE payload->>'physical_asset_id'=ANY(%s) GROUP BY 1",
        ([first, second, was_there],),
    )
    assert {row["change_kind"]: row["n"] for row in moves} == {"TRANSFER": 2, "REMOVE": 1}
    page = data(b.boss.http.get(f"{FARM}{b.org}/device-board/{spare}"))
    assert page["box"]["replacement_id"] is None


def test_new_box_offline_waits_and_can_be_cancelled_until_probes_move(b):
    old, [first] = b.filled(1)
    new = fresh(b)
    with b.owner() as c:  # 联系过，但现在不在线
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.gateways SET last_seen_at=now()-interval '2 days' WHERE gateway_id=%s", (new,))
    half = data(start(b, old, new), 201)
    assert half["state"] == "OPEN" and "不在线" in half["blocked"]["text"]
    assert [s["code"] for s in half["steps"] if not s["done"]][0] == "MOVE_PROBES"
    assert data(post(b, f"/{half['replacement_id']}/cancel"))["state"] == "CANCELLED"
    assert where(b, first)[0] == old and pond(b, old) == b.ua
    assert data(post(b, f"/{half['replacement_id']}/continue"))["state"] == "CANCELLED"  # 取消了的不再做
    online(b, new)
    finished(data(start(b, old, new), 201))


def test_it_cannot_be_cancelled_after_probes_moved(b, monkeypatch):
    old, [first] = b.filled(1)
    new = fresh(b)
    free = busy_box(b, monkeypatch, new)
    # 没有探头的那一版存不上就不往下走；先存好它，再让满的那一版存不上
    half = data(start(b, old, new), 201)
    assert half["blocked"]["text"] and where(b, first)[0] == old
    free()
    crash_once(b, monkeypatch, 2)
    with pytest.raises(Crash):
        post(b, f"/{half['replacement_id']}/continue")
    assert where(b, first)[0] == new
    assert "不能取消" in refused(post(b, f"/{half['replacement_id']}/cancel"), "REPLACEMENT_NOT_POSSIBLE")
    finished(data(post(b, f"/{half['replacement_id']}/continue")))
    refused(post(b, f"/{half['replacement_id']}/cancel"), "REPLACEMENT_NOT_POSSIBLE")


# ── 开始前拒绝 ───────────────────────────────────────────────────────────────


def test_two_ports_into_one_only_when_everything_fits(b):
    new = fresh(b)
    clash = two_ports(b, (1, 3), (2, 3), (2, 4))
    text = refused(start(b, clash, new), "REPLACEMENT_NOT_POSSIBLE")
    assert "地址 3" in text and text.count("地址3") == 2 and "地址4" not in text
    differ = b.add(hardware="ED2-V1")
    devices = [b.probe(b.ua, 5), b.probe(b.ua, 6, bus_id="rs485-2")]
    data(b.save(differ, devices, buses=[{"bus_id": "rs485-1"}, {"bus_id": "rs485-2", "baudrate": 4800}]))
    text = refused(start(b, differ, new), "REPLACEMENT_NOT_POSSIBLE")
    assert "地址6" in text and "通信参数" in text
    assert (
        b.config(new) is None
        and b.sql("SELECT 1 FROM farm.device_replacements WHERE new_gateway_id=%s", (new,)) == []
    )
    fits = two_ports(b, (1, 1), (2, 2))
    sensors = [b.physical(fits, device["asset_id"]) for device in by_address(b, fits)]
    finished(data(start(b, fits, new), 201))
    assert [where(b, sensor) for sensor in sensors] == [(new, "rs485-1", 1), (new, "rs485-1", 2)]


def test_boxes_that_cannot_take_over_are_refused_before_anything_is_written(b):
    old, [first] = b.filled(1)
    busy, _ = b.filled(5)
    online(b, busy)
    elsewhere = b.add(unit=b.ua2)
    online(b, elsewhere)
    stray, _ = b.unregistered(9)
    for gone, target, words in (
        (old, b.add(), "没有上过线"),
        (old, busy, "还有探头"),
        (old, elsewhere, "别的塘"),
        (old, old, "同一台"),
        (stray, fresh(b), "没有登记"),
    ):
        assert words in refused(start(b, gone, target), "REPLACEMENT_NOT_POSSIBLE")
    assert start(b, old, str(uuid4())).status_code == 404
    assert start(b, old, fresh(b), order_id=str(uuid4())).status_code == 404
    assert b.sql("SELECT 1 FROM farm.device_replacements WHERE organization_id=%s", (b.org,)) == []
    assert where(b, first)[0] == old


def test_one_open_replacement_per_box(b, monkeypatch):
    old, _ = b.filled(1)
    other, _ = b.filled(2)
    new, third = fresh(b), fresh(b)
    free = busy_box(b, monkeypatch, new)
    half = data(start(b, old, new), 201)
    assert half["state"] == "OPEN"
    for pair in ((old, third), (other, new), (new, third), (other, old)):
        refused(start(b, *pair), "REPLACEMENT_OPEN")
    refused(start(b, old, new, "SCRAPPED"), "REPLACEMENT_OPEN")
    free()
    # 同样两台再点一次：接着那一张做，不另建
    assert finished(data(start(b, old, new), 201))["replacement_id"] == half["replacement_id"]


def test_settings_that_cannot_be_saved_are_refused_before_anything_is_touched(b, monkeypatch):
    """指标停用、读得太勤：拆回的盒子还没装到塘里也先试，它原来的探头一只都不取下。"""
    old, [first] = b.filled(1)
    spare, [was_there] = b.filled(7, unit=b.ua2)
    online(b, spare)
    take_back(b, spare)
    before = where(b, was_there)
    with disabled(b):
        response = start(b, old, spare)
        assert "停用" in refused(response, "CONFIG_METRIC_UNAVAILABLE")
    profiles = b.s.service.box_changes.configurations.verified
    with monkeypatch.context() as tight:
        tight.setattr(
            profiles, "profile", profiles.profile.model_copy(update={"max_bus_utilization": 0.0001})
        )
        assert "太勤" in refused(start(b, old, spare), "BUS_CAPACITY_EXCEEDED")
    assert b.sql("SELECT 1 FROM farm.device_replacements WHERE old_gateway_id=%s", (old,)) == []
    assert where(b, was_there) == before and pond(b, spare) is None and where(b, first)[0] == old
    assert b.config(spare)["revision"] == 1
    finished(data(start(b, old, spare), 201))


# ── 停着的时候别人动过 ───────────────────────────────────────────────────────


def test_new_box_put_to_use_in_another_pond_is_left_alone(b):
    old, sensors, new, half = waiting(b)
    put(b, new, b.ua2)
    online(b, new)
    data(b.save(new, [b.probe(b.ua2, 9)], unit=b.ua2))
    [asset] = b.assets(new)
    other = b.physical(new, asset)
    stopped(carry_on(b, half), "新盒子已经装到", unit_name(b, b.ua2), "接不下去")
    # 只看得到这口塘的人：照样知道为什么停，但不给别的塘名
    codes = ["collection.read", "collection.transfer", "sensor:move", "collection.deploy", "gateway:create"]
    near = Person(b, unit=b.ua, codes=codes, shadow=True)
    text = stopped(carry_on(b, half, near), "别的塘")["pending_reason"]
    assert unit_name(b, b.ua2) not in text
    assert pond(b, new) == b.ua2 and where(b, other)[0] == new and b.owners(new)[asset] == b.ua2
    assert {where(b, sensor)[0] for sensor in sensors} == {old} and pond(b, old) == b.ua
    assert set(b.owners(old).values()) == {b.ua}
    # 装回来、那只探头取下以后，接着做得完
    b.remove(other, new)
    put(b, new, b.ua)
    finished(carry_on(b, half))


def test_old_box_moved_to_another_pond_keeps_its_probes(b):
    old, sensors, new, half = waiting(b)
    put(b, old, b.ua2)
    online(b, new)
    stopped(carry_on(b, half), "旧盒子已经装到", "接不下去")
    assert pond(b, old) == b.ua2 and {where(b, sensor)[0] for sensor in sensors} == {old}
    assert set(b.owners(old).values()) == {b.ua2}
    put(b, old, b.ua)
    finished(carry_on(b, half))


def test_spare_box_put_back_to_work_keeps_its_probes(b, monkeypatch):
    from huahai_iot_farm import device_replacements

    old, [first] = b.filled(1)
    spare, [was_there] = b.filled(7, unit=b.ua2)
    online(b, spare)
    take_back(b, spare)
    with monkeypatch.context() as broken:
        broken.setattr(device_replacements, "_do", lambda *_: (_ for _ in ()).throw(Crash))
        with pytest.raises(Crash):
            start(b, old, spare)
    put(b, spare, b.ua2)
    half = opened(b, old)
    stopped(carry_on(b, half), "新盒子已经装到")
    assert where(b, was_there)[0] == spare and pond(b, spare) == b.ua2
    assert set(b.owners(spare).values()) == {b.ua2} and where(b, first)[0] == old
    # 装到这口塘接着用也一样：它的探头有人在用，不取下
    put(b, spare, b.ua)
    stopped(carry_on(b, half), "新盒子上有别的探头")
    assert where(b, was_there)[0] == spare


@pytest.mark.parametrize("how", ["DETACHED", "SCRAPPED"])
def test_new_box_gone_after_the_probes_were_registered_on_it(b, monkeypatch, how):
    """探头登记过去了、设置没存，新盒子又拆回或报废：不算换好，旧盒子不动，有出路。"""
    old, sensors = b.filled(1, 2)
    new = fresh(b)
    crash_once(b, monkeypatch, 2)
    with pytest.raises(Crash):
        start(b, old, new)
    body = b.command(m.GatewayRetirement, [("GATEWAY", new)], occurred_at=datetime.now(UTC))
    b.run(lambda tx: (service.detach if how == "DETACHED" else service.scrap)(tx, new, body))
    half = stopped(carry_on(b, opened(b, old)), "新盒子已经" + ("拆回" if how == "DETACHED" else "报废"))
    assert not {s["code"] for s in half["steps"] if s["done"]} & {"SAVE_NEW", "SAVE_OLD", "RETIRE_OLD"}
    assert len(half["probes"]["new"]) == 2 and half["probes"]["old"] == []
    assert len(b.assets(old)) == 2 and pond(b, old) == b.ua
    if how == "DETACHED":
        put(b, new, b.ua)
        finished(carry_on(b, half["replacement_id"]))
        return
    assert data(post(b, f"/{half['replacement_id']}/cancel"))["state"] == "CANCELLED"
    assert {where(b, sensor)[0] for sensor in sensors} == {new}  # 取消不动探头
    for sensor in sensors:  # 报废的盒子上照样能取下，旧盒子的设置一起清掉
        done = data(send(b, sensor, request(b, sensor)), 201)
        assert all(box["saved"] for box in done["boxes"])
    assert b.assets(old) == set()


def test_a_probe_brought_to_the_old_box_meanwhile_is_not_left_behind(b, monkeypatch):
    old, sensors, new, half = waiting(b)
    source, [late] = b.filled(8)
    online(b, old)
    free = busy_box(b, monkeypatch, old)
    data(send(b, late, request(b, late, old)), 201)
    free()
    online(b, new)
    stopped(carry_on(b, half), "再发一次")
    assert pond(b, old) == b.ua and where(b, late)[0] == old
    data(post_sync(b, old), 201)
    finished(carry_on(b, half))
    assert {where(b, sensor)[0] for sensor in [*sensors, late]} == {new} and len(b.assets(new)) == 3


def test_a_probe_added_on_the_unused_port_goes_along_or_says_why(b):
    old, _, new, half = waiting(b, old=two_ports(b, (1, 1)))
    data(b.save(old, [*b.config(old)["devices"], b.probe(b.ua, 1, bus_id="rs485-2")]))
    online(b, new)
    stopped(carry_on(b, half), "地址 1")
    late = next(d["asset_id"] for d in b.config(old)["devices"] if d["bus_id"] == "rs485-2")
    b.remove(b.physical(old, late), old)
    data(post_sync(b, old), 201)
    data(b.save(old, [*b.config(old)["devices"], b.probe(b.ua, 2, bus_id="rs485-2")]))
    finished(carry_on(b, half))
    assert [d["modbus_address"] for d in by_address(b, new)] == [1, 2]


def test_old_settings_changed_meanwhile_says_cancel_and_start_again(b):
    old, _, new, half = waiting(b)
    devices = b.config(old)["devices"]
    for device in devices:
        for channel in device["channels"]:
            channel["binding_revision"] += 1
    data(b.save(old, devices, buses=[{"bus_id": "rs485-1", "baudrate": 4800}]))
    online(b, new)
    stopped(carry_on(b, half), "通信参数", "取消")
    cancelled = data(post(b, f"/{half}/cancel"))
    assert cancelled["pending_reason"] is None
    assert cancelled["new_place"] == unit_name(b, b.ua)  # 新盒子留在这口塘
    finished(data(start(b, old, new), 201))


def test_names_do_not_pile_up_and_a_new_name_is_kept(b):
    for before, after in (("一号（旧）", "一号"), ("长" * 117 + "（旧）", "长" * 117)):
        old, _ = b.filled(1)
        titled(b, old, before)
        new = fresh(b)
        finished(data(start(b, old, new), 201))
        assert (name(b, new), name(b, old)) == (after, after + "（旧）")
    old, _ = b.filled(1)
    titled(b, old, "三号")
    new = fresh(b)
    offline(b, new)
    half = data(start(b, old, new), 201)["replacement_id"]
    titled(b, old, "人手改的新名")
    online(b, new)
    finished(carry_on(b, half))
    assert name(b, old) == "人手改的新名" and name(b, new) == "三号"


def half_moved(b, monkeypatch):
    """探头登记到新盒子了，设置还没存就断了。返回 (旧盒子, 探头, 新盒子, 单子)。"""
    old, sensors = b.filled(1, 2)
    new = fresh(b)
    crash_once(b, monkeypatch, 2)
    with pytest.raises(Crash):
        start(b, old, new)
    assert {where(b, sensor)[0] for sensor in sensors} == {new}
    return old, sensors, new, opened(b, old)


def take_off(b, sensor):
    return data(send(b, sensor, request(b, sensor)), 201)


def leave(b, gateway, how="DETACHED"):
    body = b.command(m.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=datetime.now(UTC))
    b.run(lambda tx: (service.detach if how == "DETACHED" else service.scrap)(tx, gateway, body))


@pytest.mark.parametrize("when", ["BEFORE_MOVE", "BEFORE_SAVE", "BEFORE_RETIRE"])
def test_taking_one_probe_off_does_not_stop_the_rest(b, monkeypatch, when):
    from huahai_iot_farm import collection_service

    if when == "BEFORE_MOVE":
        old, [first, second], new, half = waiting(b)
        online(b, new)
    elif when == "BEFORE_SAVE":
        old, [first, second], new, half = half_moved(b, monkeypatch)
    else:
        old, [first, second] = b.filled(1, 2)
        new = fresh(b)

        def early(*_):
            raise FarmError("COLLECTION_RETIRE_TOO_EARLY", "太早", 409)

        with monkeypatch.context() as held:
            held.setattr(collection_service, "detach", early)
            blocked = data(start(b, old, new), 201)
        assert "旧盒子刚登记过" in blocked["blocked"]["text"]
        assert [s["code"] for s in blocked["steps"] if not s["done"]] == ["RETIRE_OLD"]
        half = blocked["replacement_id"]
    take_off(b, first)
    finished(carry_on(b, half))
    assert where(b, second)[0] == new and len(b.assets(new)) == 1 and b.assets(old) == set()
    assert retired(b, old)


def test_taking_off_the_probe_whose_address_is_taken_lets_it_go_on(b, monkeypatch):
    old, [first, second], new, half = half_moved(b, monkeypatch)
    data(b.save(new, [b.probe(b.ua, 1)]))
    text = carry_on(b, half)["blocked"]["text"]
    assert "地址 1" in text and "取下" in text
    take_off(b, first)
    finished(carry_on(b, half))
    assert where(b, second)[0] == new and len(b.assets(new)) == 2


@pytest.mark.parametrize("how", ["DETACHED", "SCRAPPED"])
def test_old_box_gone_while_the_new_one_is_offline_can_be_cancelled(b, how):
    old, sensors, new, half = waiting(b)
    leave(b, old, how)
    stopped_at = carry_on(b, half)
    text = stopped_at["blocked"]["text"]
    assert "旧盒子已经" + ("拆回" if how == "DETACHED" else "报废") in text and "不在线" in text
    assert stopped_at["can_cancel"] and data(read(b, half))["can_cancel"]
    assert data(post(b, f"/{half}/cancel"))["state"] == "CANCELLED"
    assert {where(b, sensor)[0] for sensor in sensors} == {old}


def test_whatever_cannot_go_on_right_now_can_be_cancelled(b, monkeypatch):
    """探头搬过去了，可是指标停用、设置存不上：当下接不下去，就能取消；能接着做了又不能。"""
    old, sensors, new, half = half_moved(b, monkeypatch)
    assert data(read(b, half))["can_cancel"] is False
    with disabled(b):
        blocked = carry_on(b, half)
        assert blocked["state"] == "OPEN" and blocked["blocked"]["text"] and blocked["can_cancel"]
        assert data(read(b, half))["can_cancel"]  # 关掉再打开也一样
        assert data(post(b, f"/{half}/cancel"))["state"] == "CANCELLED"
    assert {where(b, sensor)[0] for sensor in sensors} == {new} and pond(b, old) == b.ua
    data(post_sync(b, new), 201)  # 到新盒子再发一次，两台都存好
    assert len(b.assets(new)) == 2 and b.assets(old) == set()


def test_probes_on_a_scrapped_box_can_be_taken_off_and_added_elsewhere(b, monkeypatch):
    """盒子页靠这两样放开“取下”：报废的盒子照样列出探头，带着取下要用的版本。"""
    old, sensors, new, half = half_moved(b, monkeypatch)
    leave(b, new, "SCRAPPED")
    page = data(b.boss.http.get(f"{FARM}{b.org}/device-board/{new}"))
    assert page["box"]["state"] == "SCRAPPED" and all(p["expected"] for p in page["probes"])
    assert len(page["probes"]) == 2
    for sensor in sensors:
        take_off(b, sensor)
    third = fresh(b)
    data(b.save(third, [b.probe(b.ua, 1), b.probe(b.ua, 2)]))
    assert len(b.assets(third)) == 2


# ── 同时做 ───────────────────────────────────────────────────────────────────


def test_moving_one_probe_away_at_the_same_time_leaves_nothing_half_done(b):
    old, [first, second] = b.filled(1, 2)
    new, aside = fresh(b), b.filled(9)[0]
    online(b, aside)
    other = Person(b, "COMPANY_ADMIN", codes=["collection.read", "collection.transfer"])
    body = request(b, first, aside)
    with ThreadPoolExecutor(2) as pool:
        swap = pool.submit(start, b, old, new)
        single = pool.submit(send, b, first, body, other)
        swap, single = swap.result(60), single.result(60)
    assert single.status_code in {201, 409}, single.text
    assert swap.status_code in {201, 409}, swap.text
    if swap.status_code == 409:
        swap = start(b, old, new)
    done = data(swap, 201)
    if done["state"] == "OPEN":
        done = data(post(b, f"/{done['replacement_id']}/continue"))
    finished(done)  # 一只被换走了，另一只照搬
    assert where(b, second)[0] == new
    assert where(b, first)[0] == (aside if single.status_code == 201 else new)
    for box in (new, aside):
        assert b.sides(box) == ([], [])


def test_a_probe_taken_elsewhere_in_between_only_leaves_itself_out(b, monkeypatch):
    """算好要搬哪几只以后，别人先把其中一只换走了：不抢回来，其余照搬。"""
    old, [first, second] = b.filled(1, 2)
    new, aside = fresh(b), b.filled(9)[0]
    online(b, aside)
    real, taken = device_operations.relocate, []

    def relocate(service, actor, org, target, moves, **values):
        if str(target) == new and not taken:
            taken.append(data(send(b, first, request(b, first, aside)), 201))
        return real(service, actor, org, target, moves, **values)

    monkeypatch.setattr(device_operations, "relocate", relocate)
    finished(data(start(b, old, new), 201))
    assert where(b, first)[0] == aside and where(b, second)[0] == new


def test_two_people_continue_and_one_cancels_at_once(b, monkeypatch):
    old, [first] = b.filled(1)
    new = fresh(b)
    free = busy_box(b, monkeypatch, new)
    half = data(start(b, old, new), 201)["replacement_id"]
    free()
    other = Person(b, "COMPANY_ADMIN", codes=["collection.read", "collection.transfer", "collection.deploy"])
    with ThreadPoolExecutor(3) as pool:
        jobs = [
            pool.submit(post, b, f"/{half}/{what}", None, who)
            for what, who in (("continue", b.boss), ("continue", other), ("cancel", other))
        ]
        answers = [job.result(60) for job in jobs]
    assert [a.status_code for a in answers[:2]] == [200, 200], [a.text for a in answers]
    assert answers[2].status_code in {200, 409}, answers[2].text
    state = data(read(b, half))["state"]
    if state == "OPEN":
        state = data(post(b, f"/{half}/continue"))["state"]
    assert (state, where(b, first)[0]) in {("DONE", new), ("CANCELLED", old)}
    assert (answers[2].status_code == 200) == (state == "CANCELLED")


# ── 权限 ─────────────────────────────────────────────────────────────────────


def test_three_permissions_and_range(b, monkeypatch):
    old, _ = b.filled(1)
    new = fresh(b)
    codes = ["collection.read", "collection.transfer", "sensor:move", "collection.deploy", "gateway:create"]
    people = [
        Person(b, unit=b.ua, codes=[c for c in codes if c not in missing], shadow=True)
        for missing in (("gateway:create",), ("collection.transfer", "sensor:move"), ("collection.deploy",))
    ]
    elsewhere = Person(b, unit=b.ua2, codes=codes, shadow=True)
    allowed = Person(b, unit=b.ua, codes=codes, shadow=True)
    for person in people:
        assert start(b, old, new, person=person).status_code == 403
    assert start(b, old, new, person=elsewhere).status_code == 404
    free = busy_box(b, monkeypatch, new)
    half = data(start(b, old, new, person=allowed), 201)["replacement_id"]
    free()
    for person, status in ((people[0], 403), (people[1], 403), (people[2], 403), (elsewhere, 404)):
        assert read(b, half, person).status_code == status
        assert post(b, f"/{half}/continue", None, person).status_code == status
        assert post(b, f"/{half}/cancel", None, person).status_code == status
    assert read(b, str(uuid4()), allowed).status_code == 404
    finished(data(post(b, f"/{half}/continue", None, allowed)))

    def insurer_run(actor, org, callback):
        return callback(SimpleNamespace(membership=lambda: {"role_code": "INSURER_VIEWER"}))

    with pytest.raises(FarmError) as error:
        device_replacements.read(SimpleNamespace(run=insurer_run), {}, b.org, uuid4())
    assert error.value.status == 404


def test_migration_refuses_to_go_back_while_one_is_open(b, monkeypatch):
    old, _ = b.filled(1)
    new = fresh(b)
    free = busy_box(b, monkeypatch, new)
    half = data(start(b, old, new), 201)["replacement_id"]
    free()
    down = (NEXT / "rollback/144_device_replacements_down.sql").read_text()
    with b.owner() as c, pytest.raises(psycopg.errors.RaiseException, match="144 rollback blocked"):
        c.execute(down)
    data(post(b, f"/{half}/cancel"))


def test_scrapping_the_old_box_with_old_sensors_says_why(b):
    """最后一步报废不了：要说原因，单子留着；平台处理完再点一次就做完。"""
    old, [sensor] = b.filled(1)
    new = fresh(b)
    old_sensor(b, old)
    half = data(start(b, old, new, "SCRAPPED"), 201)
    for _ in range(2):
        assert half["blocked"] == {"code": "GATEWAY_ACTIVE_SENSORS_PRESENT", "text": OLD_SENSORS}
        assert (half["state"], half["steps"][-1]["done"]) == ("OPEN", False)
        half = carry_on(b, half["replacement_id"])
    assert where(b, sensor)[0] == new and retired(b, old) is None
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.sensors SET status='INACTIVE' WHERE gateway_id=%s", (old,))
    finished(carry_on(b, half["replacement_id"]))
    assert retired(b, old) == "SCRAPPED"
