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
    Crash,
    alert,
    busy_box,
    by_address,
    closed,
    crash_once,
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
    done = data(swap, 201)
    if done["state"] == "OPEN":
        done = data(post(b, f"/{done['replacement_id']}/continue"))
    finished(done)
    assert where(b, first)[0] == (aside if single.status_code == 201 else new)
    assert where(b, second)[0] == new
    for box in (new, aside):
        assert b.sides(box) == ([], [])
    assert len(b.assets(new)) + len(b.assets(aside)) == 3


def test_a_probe_taken_elsewhere_in_between_is_not_pulled_back(b, monkeypatch):
    """算好要搬哪几只以后，别人先把其中一只换走了：不抢回来。"""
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
