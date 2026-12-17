"""盒子只能在同一个基地里换地方；实际时间不能写到将来。真实仓储 / SQL，只连一次性审计库。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_collection_postgres import AT, collection_scene  # noqa: F401
from test_pond_maps_postgres import PREFIX, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm.repository import FarmError


def _move_across(c, gateway, when):
    """造一条以前就有的跨基地历史：只绕开同基地检查这一个函数。"""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "_require_same_base", lambda *_: None)
        return c.deploy(gateway, c.s.ids["ub"], when)


def _refused(callback, code="COLLECTION_OTHER_BASE"):
    with pytest.raises(FarmError) as error:
        callback()
    assert (error.value.status, error.value.code) == (409, code)


def _unit(c, gateway):
    return (c.run(lambda tx: repo.current(tx, "GATEWAY", gateway)) or {}).get("unit_id")


def _transfer(c, sensor, occurred_at):
    body = c.command(
        m.SensorTransfer,
        [("SENSOR", sensor), *(("GATEWAY", g) for g in c.gateways)],
        target_gateway_id=c.gateways[1],
        target_bus_id="rs485-1",
        target_modbus_address=7,
        source_config_revision=1,
        target_config_revision=1,
        occurred_at=occurred_at,
    )
    return c.run(lambda tx: service.transfer(tx, sensor, body))


def test_move_to_other_base_rejected(collection_scene):  # noqa: F811
    c = collection_scene
    gateway = c.gateways[0]
    _refused(lambda: c.deploy(gateway, c.s.ids["ub"]))  # 第一次装，也只能装在它登记的基地
    c.deploy(gateway)
    _refused(lambda: c.deploy(gateway, c.s.ids["ub"], AT + timedelta(days=1)))
    assert _unit(c, gateway) == c.s.ids["ua"]
    c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=1))
    assert _unit(c, gateway) == c.s.ids["ua2"]


def test_reinstall_detached_box_only_in_same_base(collection_scene):  # noqa: F811
    c = collection_scene
    gateway, crossed = c.gateways

    def detach(identifier, when):
        body = c.command(m.GatewayRetirement, [("GATEWAY", identifier)], occurred_at=when)
        c.run(lambda tx: service.detach(tx, identifier, body))

    c.deploy(gateway)
    detach(gateway, AT + timedelta(days=1))
    _refused(lambda: c.deploy(gateway, c.s.ids["ub"], AT + timedelta(days=2)))
    c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=2))
    assert _unit(c, gateway) == c.s.ids["ua2"]
    # 以前跨过基地的盒子：在塘里只认那口塘的基地；拆回后，最后那口塘的基地和登记的基地都能装
    _move_across(c, crossed, AT)
    _refused(lambda: c.deploy(crossed, c.s.ids["ua"], AT + timedelta(days=1)))
    detach(crossed, AT + timedelta(days=1))
    for station in ("a", "b"):
        c.run(lambda tx, station=station: service._require_same_base(tx, crossed, c.s.ids[station]))


def test_transfer_probe_to_box_of_other_base_rejected(collection_scene):  # noqa: F811
    c = collection_scene
    c.deploy(c.gateways[0])
    _move_across(c, c.gateways[1], AT)
    sensor = c.register()["physical_asset_id"]
    _refused(lambda: _transfer(c, sensor, AT + timedelta(days=1)))
    assert c.run(lambda tx: repo.current(tx, "SENSOR", sensor))["gateway_id"] == c.gateways[0]


def test_correction_cannot_point_to_other_base(collection_scene):  # noqa: F811
    c = collection_scene
    gateway, crossed = c.gateways

    def correct(identifier, change, **values):
        body = c.command(m.ChangeCorrection, [("GATEWAY", identifier)], **values)
        return c.run(lambda tx: service.correct(tx, change["change_id"], body))

    c.deploy(gateway)
    moved = c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=1))
    later = AT + timedelta(days=2)
    _refused(lambda: correct(gateway, moved, target_unit_id=c.s.ids["ub"], occurred_at=later))
    assert _unit(c, gateway) == c.s.ids["ua2"]
    # 以前的跨基地记录：可以只改时间，也可以改回搬之前的基地
    c.deploy(crossed)
    old = _move_across(c, crossed, AT + timedelta(days=1))
    fixed = correct(crossed, old, occurred_at=later)
    assert _unit(c, crossed) == c.s.ids["ub"]
    correct(crossed, fixed, target_unit_id=c.s.ids["ua2"], occurred_at=later)
    assert _unit(c, crossed) == c.s.ids["ua2"]


def test_options_list_only_same_base(collection_scene):  # noqa: F811
    c = collection_scene
    gateway, crossed = c.gateways
    c.deploy(gateway)
    sensor = c.register()["physical_asset_id"]
    _move_across(c, crossed, AT)
    moves = c.run(lambda tx: service.options(tx, "DEPLOY", gateway))
    assert {str(u["unit_id"]) for u in moves["units"]} == {c.s.ids["ua"], c.s.ids["ua2"]}
    transfers = c.run(lambda tx: service.options(tx, "TRANSFER", sensor))
    assert {str(g["gateway_id"]) for g in transfers["gateways"]} == {gateway}


def test_future_time_rejected(collection_scene):  # noqa: F811
    c = collection_scene
    gateway = c.gateways[0]
    response = c.s.client().post(
        f"{PREFIX}/organizations/{c.s.ids['org']}/collection/gateways/{gateway}/deployment-moves",
        json={
            "client_command_id": str(uuid4()),
            "reason": "时间写到了将来",
            "expected": [
                {"kind": e["kind"], "id": str(e["id"]), "version": e["version"]}
                for e in c.expected(("GATEWAY", gateway))
            ],
            "target_unit_id": c.s.ids["ua"],
            "occurred_at": (datetime.now(UTC) + timedelta(minutes=6)).isoformat(),
        },
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["reason_code"] == "COLLECTION_FUTURE_TIME"


def test_void_back_into_stopped_unit_rejected(collection_scene):  # noqa: F811
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    moved = c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=1))

    def void():
        body = c.command(m.ChangeVoid, [("GATEWAY", gateway)])
        return c.run(lambda tx: service.void(tx, moved["change_id"], body))

    status = "UPDATE farm.production_units SET status=%s WHERE unit_id=%s"
    c.sql(status, ("INACTIVE", c.s.ids["ua"]))
    _refused(void, "COLLECTION_TARGET_UNIT_INACTIVE")
    assert _unit(c, gateway) == c.s.ids["ua2"]
    c.sql(status, ("ACTIVE", c.s.ids["ua"]))
    void()
    assert _unit(c, gateway) == c.s.ids["ua"]


def test_box_whose_registered_base_is_stopped_cannot_be_installed(collection_scene):  # noqa: F811
    c = collection_scene
    gateway, crossed = c.gateways
    _move_across(c, crossed, AT)  # 登记在 a、现在在 b：b 还启用，也一样收不到数据
    c.deploy(gateway)
    moved = c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=1))
    b2 = str(uuid4())
    c.sql(
        "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
        "VALUES(%s,%s,%s,%s,'POND','日期测试塘b2')",
        (b2, c.s.ids["org"], c.s.ids["b"], c.s.ids["gb"]),
    )
    c.sql("UPDATE iot.stations SET status='INACTIVE' WHERE station_id=%s", (c.s.ids["a"],))
    stopped = "COLLECTION_REGISTERED_BASE_INACTIVE"
    _refused(lambda: c.deploy(crossed, b2, AT + timedelta(days=1)), stopped)
    body = c.command(
        m.ChangeCorrection,
        [("GATEWAY", gateway)],
        target_unit_id=c.s.ids["ua"],
        occurred_at=AT + timedelta(days=2),
    )
    _refused(lambda: c.run(lambda tx: service.correct(tx, moved["change_id"], body)), stopped)
    assert c.run(lambda tx: service.options(tx, "DEPLOY", crossed))["units"] == []
    assert c.run(lambda tx: service.options(tx, "DEPLOY"))["sources"] == []
