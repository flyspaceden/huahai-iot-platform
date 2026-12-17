"""还装着盒子的塘和地块不能停用；只在显式指定的临时审计库运行（与 test_collection_postgres 同夹具）。"""

import secrets
from datetime import timedelta
from uuid import uuid4

import pytest
from test_collection_postgres import AT, collection_scene  # noqa: F401
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import unit_profiles as profiles
from huahai_iot_farm.repository import FarmError


def status(c, unit):
    return c.sql("SELECT status FROM farm.production_units WHERE unit_id=%s", (c.s.ids[unit],))[0]["status"]


def deactivate(c, unit_id):
    version = c.sql("SELECT version FROM farm.production_units WHERE unit_id=%s", (unit_id,))[0]["version"]
    body = profiles.UnitPatch(client_command_id=uuid4(), expected_version=version, status="INACTIVE")
    return c.run(lambda tx: profiles.patch(tx, unit_id, body))


def planned_box(c, unit_id, *, phase, contact):
    """只登记了目标塘、没有部署记录的盒子；contact="now" 表示平台收到过它的联系。"""
    gateway, session = c.gateways[1], str(uuid4())
    actor = c.sql("SELECT created_by FROM iot.gateway_credentials WHERE gateway_id=%s", (gateway,))[0][
        "created_by"
    ]
    c.sql(
        "INSERT INTO iot.gateway_onboardings(id,gateway_id,station_id,actor_id,key_hash,phase)"
        " VALUES(%s,%s,%s,%s,%s,%s)",
        (session, gateway, c.s.ids["a"], actor, secrets.token_hex(32), phase),
    )
    c.sql(
        "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,"
        "onboarding_id) VALUES(%s,%s,%s,%s,%s,%s)",
        (c.s.ids["org"], c.s.ids["a"], unit_id, gateway, actor, session),
    )
    if contact == "now":
        c.sql(
            "INSERT INTO iot.sensor_control_state"
            "(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id)"
            " VALUES(%s,%s,1,'synthetic-nonce','synthetic-boot')",
            (gateway, "col-" + gateway),
        )


def test_unit_with_box_cannot_be_deactivated_until_box_leaves(collection_scene):  # noqa: F811
    c = collection_scene
    for code in ("collection.read", "collection.deploy"):
        c.s.grant(c.s.ids["user"], code, True)
    c.deploy(c.gateways[0], c.s.ids["ua"])
    with pytest.raises(FarmError) as refused:
        deactivate(c, c.s.ids["ua"])
    assert refused.value.code == "UNIT_BOX_INSTALLED" and refused.value.status == 409
    assert status(c, "ua") == "ACTIVE"
    c.deploy(c.gateways[0], c.s.ids["ua2"], AT + timedelta(days=1))
    assert deactivate(c, c.s.ids["ua"])["status"] == "INACTIVE"


def test_cancelled_box_that_never_reported_does_not_block(collection_scene):  # noqa: F811
    c = collection_scene
    planned_box(c, c.s.ids["ua"], phase="CANCELLED", contact=None)
    assert deactivate(c, c.s.ids["ua"])["status"] == "INACTIVE"


@pytest.mark.parametrize(("phase", "contact"), [("CANCELLED", "now"), ("WAITING_DEVICE", None)])
def test_other_planned_boxes_still_block(collection_scene, phase, contact):  # noqa: F811
    c = collection_scene
    for code in ("collection.read", "collection.deploy"):  # 没有设备权限的人一样会被挡住
        c.s.grant(c.s.ids["user"], code, False)
    planned_box(c, c.s.ids["ua"], phase=phase, contact=contact)
    with pytest.raises(FarmError) as refused:
        deactivate(c, c.s.ids["ua"])
    assert refused.value.code == "UNIT_BOX_INSTALLED" and status(c, "ua") == "ACTIVE"
