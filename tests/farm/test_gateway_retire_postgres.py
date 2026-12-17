"""盒子拆回 / 报废（RETIRE）主流程与权限。

只在显式指定的临时审计库运行（与 test_collection_postgres 同夹具）。"""

from datetime import UTC, datetime, timedelta

import pytest
from test_collection_postgres import AT, collection_scene  # noqa: F401
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as service
from huahai_iot_farm.repository import FarmError


@pytest.fixture(autouse=True)
def _box_manager(collection_scene):  # noqa: F811
    """用户系统（013+）之后夹具账号不再默认带设备权限：本组用例显式给“设备负责人”同等权限（与换塘相同）。"""
    s = collection_scene.s
    for code in ("collection.read", "collection.deploy", "collection.correct", "collection.void"):
        s.grant(s.ids["user"], code, True)


def _retire(c, gateway, when, action=service.detach, user=None):
    body = c.command(m.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=when)
    return c.run(lambda tx: action(tx, gateway, body), user=user)


def _position(c, gateway, when):
    return c.run(lambda tx: repo.current(tx, "GATEWAY", gateway, when))


def test_detach_closes_the_deployment_keeps_history_and_reinstall_uses_deploy(collection_scene):  # noqa: F811
    c = collection_scene
    gateway = c.gateways[0]
    c.deploy(gateway)
    detached = _retire(c, gateway, AT + timedelta(days=2))
    assert detached["disposition"] == "DETACHED" and detached["quarantined"] is False
    assert _position(c, gateway, AT + timedelta(days=1))["unit_id"] == c.s.ids["ua"]  # 拆回前仍归原塘
    assert _position(c, gateway, AT + timedelta(days=3)) is None  # 拆回后不在任何塘
    row = c.run(lambda tx: service._equipment_row(tx, "GATEWAY", gateway))
    assert row["retirement"]["disposition"] == "DETACHED"
    assert {"DEPLOY", "RETIRE"} <= set(row["allowed_actions"])
    assert (
        c.sql("SELECT auth_status FROM iot.gateways WHERE gateway_id=%s", (gateway,))[0]["auth_status"]
        == "ACTIVE"
    )
    # 历史从拆回时刻起整段重算
    since = int((AT + timedelta(days=2)).timestamp() * 1000)
    assert c.sql(
        "SELECT 1 FROM farm.history_projection_tasks WHERE gateway_id=%s AND since_ms=%s", (gateway, since)
    )
    with pytest.raises(FarmError) as error:  # 已不在塘里，不能再拆回
        _retire(c, gateway, AT + timedelta(days=3))
    assert error.value.code == "COLLECTION_GATEWAY_NOT_INSTALLED"
    c.s.grant(c.s.ids["user"], "collection.register", True)
    with pytest.raises(FarmError) as error:  # 拆回的盒子不能加探头，先装到塘
        c.register(AT + timedelta(days=3))
    assert error.value.code == "COLLECTION_GATEWAY_RETIRED"
    c.deploy(gateway, c.s.ids["ua2"], AT + timedelta(days=4))  # 装到塘 = 现有换塘
    assert _position(c, gateway, AT + timedelta(days=5))["unit_id"] == c.s.ids["ua2"]
    assert c.run(lambda tx: service._equipment_row(tx, "GATEWAY", gateway))["retirement"] is None


def test_scrap_of_a_plan_only_box_closes_plan_alert_and_quarantines(collection_scene):  # noqa: F811
    c = collection_scene
    gateway, s = c.gateways[1], c.s
    planned_at = datetime.now(UTC) - timedelta(days=2)
    admin = c.sql("SELECT user_id FROM iam.admin_users ORDER BY created_at DESC LIMIT 1")[0]["user_id"]
    c.sql(
        "INSERT INTO farm.gateway_pond_targets"
        "(organization_id,station_id,unit_id,gateway_id,recorded_by,recorded_at)"
        " VALUES(%s,%s,%s,%s,%s,%s)",
        (s.ids["org"], s.ids["a"], s.ids["ua"], gateway, admin, planned_at),
    )
    alert = c.sql(
        "INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,severity,gateway_id)"
        " VALUES(%s,%s,%s,'DEVICE','WARNING',%s) RETURNING alert_id",
        (s.ids["org"], s.ids["ua"], s.ids["a"], gateway),
    )[0]["alert_id"]
    when = datetime.now(UTC) - timedelta(hours=1)
    assert _position(c, gateway, when)["unit_id"] == s.ids["ua"]  # 登记计划生效中
    scrapped = _retire(c, gateway, when, service.scrap)
    assert scrapped["quarantined"] is True and scrapped["closed_alerts"] == 1
    assert (
        c.sql("SELECT auth_status FROM iot.gateways WHERE gateway_id=%s", (gateway,))[0]["auth_status"]
        == "QUARANTINED"
    )
    closed = c.sql("SELECT condition,closed_reason FROM farm.alerts WHERE alert_id=%s", (alert,))[0]
    assert closed == {"condition": "CLOSED", "closed_reason": "DEVICE_RETIRED"}
    assert c.sql("SELECT 1 FROM farm.alert_logs WHERE alert_id=%s AND kind='CLOSED'", (alert,))
    # 计划在拆回前那段写成封口部署期；之后不归任何塘（数据库归属函数同样判定）
    assert _position(c, gateway, datetime.now(UTC)) is None
    assert _position(c, gateway, when - timedelta(hours=1))["unit_id"] == s.ids["ua"]
    assigned = c.sql(
        "SELECT farm.collection_pond_assignment(%s,%s) AS a", (gateway, when - timedelta(hours=1))
    )[0]["a"]
    assert assigned["unit_id"] == s.ids["ua"] and assigned["basis"] == "ACTUAL_DEPLOYMENT"
    assert c.sql("SELECT farm.collection_pond_assignment(%s,now()) AS a", (gateway,))[0]["a"] is None
    row = c.run(lambda tx: service._equipment_row(tx, "GATEWAY", gateway))
    assert row["retirement"]["disposition"] == "SCRAPPED" and not {"DEPLOY", "RETIRE"} & set(
        row["allowed_actions"]
    )
    for attempt in (
        lambda: c.deploy(gateway, s.ids["ua2"], datetime.now(UTC)),
        lambda: _retire(c, gateway, datetime.now(UTC), service.scrap),
    ):
        with pytest.raises(FarmError) as error:
            attempt()
        assert error.value.code == "COLLECTION_GATEWAY_SCRAPPED"


def test_retire_needs_the_same_permission_as_moving_a_box(collection_scene):  # noqa: F811
    c = collection_scene
    s = c.s
    c.deploy(c.gateways[0])
    for action in (service.detach, service.scrap):
        with pytest.raises(FarmError) as error:
            _retire(c, c.gateways[0], AT + timedelta(days=1), action, user=s.ids["peer"])
        assert error.value.status == 403
    with pytest.raises(FarmError) as error:  # 别的公司 / 不存在的盒子
        _retire(c, "00000000-0000-4000-8000-0000000000ff", AT + timedelta(days=1))
    assert error.value.status in {403, 404, 409}
    assert (
        c.sql("SELECT auth_status FROM iot.gateways WHERE gateway_id=%s", (c.gateways[0],))[0]["auth_status"]
        == "ACTIVE"
    )


def test_device_board_shows_detached_and_hides_scrapped_by_default(collection_scene):  # noqa: F811
    from huahai_iot_farm import device_board

    c = collection_scene
    detached, scrapped = c.gateways
    for gateway in c.gateways:
        c.deploy(gateway)
    _retire(c, detached, AT + timedelta(days=1))
    _retire(c, scrapped, AT + timedelta(days=1), service.scrap)

    def item(result, gateway):
        return next((i for i in result["items"] if i["device_id"] == str(gateway)), None)

    default = c.run(lambda tx: device_board.devices(tx))
    shown = item(default, detached)
    assert shown["retirement"]["label"] == "已拆回" and shown["installed"] is False
    assert shown["can_move"] is True and shown["can_retire"] is True and shown["scrapped"] is False
    assert shown["station_id"] == c.s.ids["a"] and shown["unit_id"] is None  # 装到塘只列所属基地的塘
    assert item(default, scrapped) is None and default["summary"]["scrapped"] == 1
    everything = c.run(lambda tx: device_board.devices(tx, include_scrapped=True))
    hidden = item(everything, scrapped)
    assert hidden["scrapped"] and hidden["retirement"]["label"] == "已报废"
    assert hidden["can_move"] is False and hidden["can_retire"] is False
    assert everything["items"][-1]["device_id"] == str(scrapped)  # 报废的排最后
    assert everything["summary"]["NOT_INSTALLED"] == default["summary"]["NOT_INSTALLED"]  # 不计入概况


def test_a_move_followed_by_retire_cannot_be_voided_or_corrected(collection_scene):  # noqa: F811
    c = collection_scene
    gateway = c.gateways[0]
    moved = c.deploy(gateway)
    _retire(c, gateway, AT + timedelta(days=2))
    attempts = (
        lambda: c.run(
            lambda tx: service.void(tx, moved["change_id"], c.command(m.ChangeVoid, [("GATEWAY", gateway)]))
        ),
        lambda: c.run(
            lambda tx: service.correct(
                tx,
                moved["change_id"],
                c.command(m.ChangeCorrection, [("GATEWAY", gateway)], occurred_at=AT + timedelta(days=3)),
            )
        ),
    )
    for attempt in attempts:
        with pytest.raises(FarmError) as error:
            attempt()
        assert error.value.status == 409 and error.value.code == "COLLECTION_RETIRED_AFTER"
    assert _position(c, gateway, AT + timedelta(days=3)) is None  # 仍不在任何塘
