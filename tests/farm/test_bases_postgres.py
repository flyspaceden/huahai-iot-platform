"""基地列表和基地详情 GET /bases、/bases/{station_id}：能看到谁、养什么、盒子好不好。
前提：本地专用测试库。场景在 insurer_scene 的 ins（一家新公司，东平 / 西平两个基地）上补：
东平 1 号塘单独一个组、在养南美白对虾，盒子正常但探头没数据；荔枝一区的盒子正常；2 号塘的盒子取消了接入。"""

import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from field_scene import make_field, member_with
from insurer_scene import grant, ins, platform, scene  # noqa: F401
from people_scene import command, data, new_phone
from test_camera_registry_postgres import camera, make_box
from test_insurer_records_postgres import _stock
from test_koi_fast_series_045_postgres import gateway

from huahai_iot_farm import bases, device_board
from huahai_iot_farm import collection_models as cm
from huahai_iot_farm import collection_repository as collection_repo
from huahai_iot_farm import collection_service as collection
from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView
from huahai_iot_farm.repository import FarmError
from huahai_iot_farm.weather_points import MAX_POINTS


def by_id(body, station_id):
    return next(item for item in body["items"] if item["station_id"] == str(station_id))


def unit(body, name):
    return next(item for item in body["units"] if item["name"] == name)


def add_box(ins, unit_id, name, *, seen=True, cancelled=False):  # noqa: F811
    """一台登记装在 unit_id 的盒子；seen=刚联系过平台；cancelled=接入已取消且从没上报过。"""
    now = datetime.now(UTC)
    with platform() as c:
        point = str(uuid4())
        c.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, ins.station, name + "测点", ins.admin),
        )
        box, configs = gateway(c, None, ins.station, ins.admin, "b" + uuid4().hex[:6],
                               "base-" + uuid4().hex[:8], [(1, point, now - timedelta(days=3))])
        c.execute("UPDATE iot.gateways SET display_name=%s,last_seen_at=%s WHERE gateway_id=%s",
                  (name, now if seen else None, box))
        session = None
        if cancelled:
            session = str(uuid4())
            c.execute(
                "INSERT INTO iot.gateway_onboardings(id,gateway_id,station_id,actor_id,key_hash,phase)"
                " VALUES(%s,%s,%s,%s,%s,'CANCELLED')",
                (session, box, ins.station, ins.admin, secrets.token_hex(32)),
            )
        c.execute(
            "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,"
            "onboarding_id,recorded_at) VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (ins.org, ins.station, unit_id, box, ins.admin, session, now - timedelta(hours=3)),
        )
    return box, configs[1]["config"]


def register_probe(ins, box, config):  # noqa: F811
    """把盒子配置里的探头登记成实物；没有读数，所以它“从未收到数据”。"""
    def apply(tx):
        return collection.register(tx, cm.SensorRegistration(
            client_command_id=uuid4(), reason="测试登记",
            expected=collection_repo.expected(tx, {("GATEWAY", box)}),
            gateway_id=box, config_revision=1, technical_asset_id=config["devices"][0]["asset_id"],
            occurred_at=datetime.now(UTC) - timedelta(hours=2), name="溶氧探头"))

    ins.repository().run(UUID(ins.s.ids.people["超管"]), UUID(ins.org), apply)


class InsurerStandIn:
    """保险查看替身：带着授权读这家公司时的身份。保险人员本人没有公司会话，走不到路由里面。"""

    def __init__(self, ins):  # noqa: F811
        self.ins = ins
        grant(ins, [ins.pond_a], ["PROFILE", "DEVICES"])

    def get(self, url):
        ins = self.ins  # noqa: F811
        codes = CATEGORY_PERMISSIONS["PROFILE"] | CATEGORY_PERMISSIONS["DEVICES"]
        if url.endswith("/device-board"):
            read = device_board.devices
        else:
            tail = url.split("/bases", 1)[1].strip("/")
            read = (lambda tx: bases.detail(tx, tail)) if tail else bases.listing
        view = InsurerView(ins.insurer["insurer_id"], (ins.pond_a,), codes)
        try:
            ins.repository().run(ins.person, ins.org, read, insurer_view=view, read_only=True)
        except FarmError as error:
            return SimpleNamespace(status_code=error.status)
        return SimpleNamespace(status_code=200)


@pytest.fixture
def places(ins):  # noqa: F811
    s, foreign_org, foreign_station = ins.s, uuid4(), uuid4()
    with platform() as c:
        group = c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'单独一组')"
            " RETURNING group_id", (ins.org, ins.station)).fetchone()[0]
        empty_group = c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'空组')"
            " RETURNING group_id", (ins.org, ins.station)).fetchone()[0]
        # 换组要走留痕流程，这里直接在新组里建 1 号塘；原来的一口塘停用，不计数
        ins.pond_a = str(c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name)"
            " VALUES(%s,%s,%s,'POND','1号塘') RETURNING unit_id",
            (ins.org, ins.station, group)).fetchone()[0])
        c.execute("UPDATE farm.production_units SET name='2号塘' WHERE unit_id=%s", (ins.pond_b,))
        c.execute("UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s",
                  (s.ids.units["east"][0],))
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
                  (foreign_org, "别家公司" + foreign_org.hex[:6]))
        c.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)"
                  " VALUES(%s,%s,%s,'别家基地','AQUACULTURE')",
                  (foreign_station, foreign_org, "BASE-" + foreign_station.hex[:12]))
        crop = c.execute("SELECT crop_code FROM farm.crops WHERE name='荔枝'").fetchone()[0]
    field = make_field(ins, name="荔枝一区", crop=crop)
    _stock(ins)
    box, config = add_box(ins, ins.pond_a, "1号塘盒子")
    register_probe(ins, box, config)
    add_box(ins, field, "荔枝盒子")
    add_box(ins, ins.pond_b, "取消的盒子", seen=False, cancelled=True)
    s.person("组员", "FARMER", phone=new_phone(), scopes=[("group", str(group))])
    with platform() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
        c.execute(
            "INSERT INTO farm.alert_weather_sources(organization_id,station_id,version,observed_point_ids,"
            "location_proof,station_snapshot,record_id,updated_by) "
            "VALUES(%s,%s,1,%s::uuid[],'{}','{}',gen_random_uuid(),gen_random_uuid())",
            (ins.org, ins.station, [str(uuid4())]))
    s.person("全公司场长", "MANAGER", phone=new_phone(), scope_mode="ALL_COMPANY")
    s.person("空组组长", "MANAGER", phone=new_phone(), scopes=[("group", str(empty_group))])
    return SimpleNamespace(
        scene=s, path=s.path, owner=ins.farm, group_member=s.client("组员"),
        empty_group_member=s.client("空组组长"), whole_company=s.client("全公司场长"),
        platform=s.client("platform"),
        no_device=member_with(ins, ["production.read"], units=[ins.pond_a]),
        no_records=member_with(ins, ["iot.telemetry.read"], units=[ins.pond_a]),
        insurer=InsurerStandIn(ins), insurer_person=ins.client,
        station=ins.station, other_station=s.ids.west, foreign_station=str(foreign_station),
    )


def test_owner_sees_places_and_box_state(places):
    path = places.path
    base = by_id(data(places.owner.get(path("/bases"))), places.station)
    assert (base["pond_count"], base["field_count"]) == (2, 1)
    assert base["boxes"] == {"total": 2, "attention": 2}
    detail = data(places.owner.get(path(f"/bases/{places.station}")))
    assert unit(detail, "荔枝一区")["crop_name"] == "荔枝"
    assert unit(detail, "1号塘")["raising"] == "南美白对虾"
    assert unit(detail, "1号塘")["boxes"][0]["attention"] is True and detail["whole_station"] is True
    # 盒子自己正常、探头没数据：说的是探头的状态
    assert unit(detail, "1号塘")["boxes"][0]["label"] == "探头没数据"
    assert unit(detail, "1号塘")["boxes"][0]["state_text"] == "溶氧探头没有读数"
    assert unit(detail, "荔枝一区")["boxes"][0]["label"] == "待加探头"
    assert unit(detail, "2号塘")["boxes"] == []  # 取消接入的不列
    assert unit(detail, "1号塘")["cycle_open"] is True and unit(detail, "2号塘")["cycle_open"] is False
    assert detail["weather_sources"] == 1
    # 有塘的组和还没有塘的组都列
    assert {"单独一组", "空组"} <= {g["name"] for g in detail["groups"]}


@pytest.fixture
def weather_model(places):
    """把夹具里探头用的型号列进平台名单，用在气象。"""
    with platform() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过草稿和发布人外键
        c.execute("DELETE FROM iot.sensor_template_platform WHERE template_id='synthetic-collection'")
        c.execute(
            "INSERT INTO iot.sensor_template_platform(template_id,version,source_organization_id,"
            "manufacturer,model_name,protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
            "source_draft_id,published_by,published_at,display_name,use_kind,status,updated_by)"
            " VALUES('synthetic-collection',1,%s,'合成厂家','合成型号','MODBUS_RTU',"
            "(SELECT d.value->'template' FROM iot.sensor_configuration_versions v"
            " JOIN iot.stations s ON s.station_id=v.station_id AND s.organization_id=%s,"
            " jsonb_array_elements(v.canonical_payload::jsonb->'devices') d LIMIT 1),%s,'[]','[]',"
            "gen_random_uuid(),gen_random_uuid(),now(),'合成气象站','WEATHER','LISTED',gen_random_uuid())",
            (places.scene.ids.org, places.scene.ids.org, "a" * 64))
    yield
    with platform() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iot.sensor_template_platform WHERE template_id='synthetic-collection'")


def test_weather_probes_are_listed_with_their_box(places, weather_model):
    path = places.path
    url = path(f"/bases/{places.station}")
    detail = data(places.owner.get(url))
    box = unit(detail, "1号塘")["boxes"][0]
    station = detail["weather_stations"][0]
    assert len(detail["weather_stations"]) == 1  # 别的盒子没有登记探头
    assert (station["name"], station["state"], station["state_label"], station["attention"]) == (
        "溶氧探头", "NO_DATA", "没数据", True)
    assert (station["gateway_id"], station["gateway_name"]) == (box["gateway_id"], box["name"])
    assert (station["unit_id"], station["unit_name"]) == (unit(detail, "1号塘")["unit_id"], "1号塘")
    assert station["readings"][0]["value"] is None
    assert detail["weather_full"] is False
    # 在自己塘里的看得到；别的基地没有；没有看设备权限的是 null
    assert len(data(places.group_member.get(url))["weather_stations"]) == 1
    assert data(places.owner.get(path(f"/bases/{places.other_station}")))["weather_stations"] == []
    assert data(places.empty_group_member.get(url))["weather_stations"] == []
    assert data(places.no_device.get(url))["weather_stations"] is None


def test_probes_for_other_uses_are_not_weather_stations(places):
    assert data(places.owner.get(places.path(f"/bases/{places.station}")))["weather_stations"] == []


def test_full_weather_sources_are_told_to_people_who_can_see_weather(places):
    path = places.path
    url = path(f"/bases/{places.station}")
    box = unit(data(places.owner.get(url)), "1号塘")["boxes"][0]["gateway_id"]
    left_out, chosen = str(uuid4()), [str(uuid4()) for _ in range(MAX_POINTS)]
    with platform() as c:
        c.execute(
            "INSERT INTO farm.alert_weather_auto_points(organization_id,station_id,point_id,gateway_id,"
            "asset_id,state) VALUES(%s,%s,%s,%s,'probe-x','FULL')",
            (places.scene.ids.org, places.station, left_out, box))

    def full(points, person=places.owner, at=url):
        with platform() as c:
            c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
            c.execute("UPDATE farm.alert_weather_sources SET observed_point_ids=%s::uuid[]"
                      " WHERE station_id=%s", (points, places.station))
        return data(person.get(at))["weather_full"]

    assert full(chosen) is True
    assert full(chosen, at=path(f"/bases/{places.other_station}")) is False
    assert full(chosen, places.no_records) is False  # 没有看气象的权限
    # 登记行还写着 FULL：人把它换进去了，或者来源已经有空位，都不算满
    assert full([*chosen[1:], left_out]) is False
    assert full(chosen[1:]) is False


def test_device_board_agrees_with_the_base_list_and_page(places):
    path = places.path
    for person in (places.owner, places.group_member):
        board = {item["gateway_id"]: item for item in data(person.get(path("/device-board")))["items"]
                 if item["kind"] == "GATEWAY"}
        detail = data(person.get(path(f"/bases/{places.station}")))
        shown = {box["gateway_id"]: box for u in detail["units"] for box in u["boxes"]}
        placed = {key: item for key, item in board.items() if item["unit_id"]}
        assert shown and shown.keys() == placed.keys()  # 取消接入的盒子两边都没有
        for key, box in shown.items():
            assert (box["state"], box["label"], box["attention"]) == tuple(
                placed[key][field] for field in ("state", "state_label", "attention"))
        counted = {"total": len(placed), "attention": sum(item["attention"] for item in placed.values())}
        assert detail["boxes"] == counted
        assert by_id(data(person.get(path("/bases"))), places.station)["boxes"] == counted


def test_group_member_sees_only_own_ponds(places):
    path = places.path
    detail = data(places.group_member.get(path(f"/bases/{places.station}")))
    assert [u["name"] for u in detail["units"]] == ["1号塘"] and detail["whole_station"] is False
    assert [(g["name"], g["can_add"]) for g in detail["groups"]] == [("单独一组", True)]
    assert by_id(data(places.group_member.get(path("/bases"))), places.station)["boxes"]["total"] == 1


def test_member_of_an_empty_group_can_reach_it(places):
    path = places.path
    detail = data(places.empty_group_member.get(path(f"/bases/{places.station}")))
    assert [(g["name"], g["can_add"]) for g in detail["groups"]] == [("空组", True)] and detail["units"] == []
    listed = data(places.empty_group_member.get(path("/bases")))["items"]
    assert [(b["station_id"], b["pond_count"]) for b in listed] == [(places.station, 0)]


def test_only_whole_company_people_are_told_they_can_add_bases(places):
    told = {name: data(getattr(places, name).get(places.path("/bases")))["whole_company"]
            for name in ("owner", "whole_company", "platform", "group_member", "empty_group_member")}
    assert told == {"owner": True, "whole_company": True, "platform": True,
                    "group_member": False, "empty_group_member": False}


def test_stock_and_weather_need_their_own_permissions(places):
    detail = data(places.no_records.get(places.path(f"/bases/{places.station}")))
    assert (unit(detail, "1号塘")["raising"], unit(detail, "1号塘")["cycle_open"]) == (None, None)
    assert detail["weather_sources"] == 0


def test_unreachable_bases_are_not_found(places):
    path = places.path
    assert places.group_member.get(path(f"/bases/{places.other_station}")).status_code == 404
    assert places.owner.get(path(f"/bases/{places.foreign_station}")).status_code == 404
    assert places.insurer.get(path("/bases")).status_code == 404
    assert places.insurer.get(path("/device-board")).status_code == 404
    assert places.insurer.get(path(f"/bases/{places.station}")).status_code == 404
    # 保险人员本人没有公司会话：所有公司路由统一在进门处 403
    assert places.insurer_person.get(path("/bases")).status_code == 403


def test_member_without_device_permission_gets_no_box_state(places):
    path = places.path
    assert by_id(data(places.no_device.get(path("/bases"))), places.station)["boxes"] is None
    detail = data(places.no_device.get(path(f"/bases/{places.station}")))
    assert unit(detail, "1号塘")["boxes"] is None
    # 只分到一口塘：看得到塘所在的组，但不能在里面新建
    assert [(g["name"], g["can_add"]) for g in detail["groups"]] == [("单独一组", False)]


def test_cameras_are_counted_and_point_at_their_field(places):
    path, url = places.path, places.path(f"/bases/{places.station}")
    before = data(places.owner.get(url))
    assert before["cameras"] == 0 and not any(u["has_cameras"] for u in before["units"])
    field = unit(before, "荔枝一区")["unit_id"]
    cameras = path(f"/units/{field}/cameras")
    one = data(places.owner.post(cameras, json=camera(make_box(places.station))))
    assert data(places.owner.post(path(f"/units/{field}/camera-views"), json=command(
        camera_id=one["camera_id"], preset_no=None, purpose="PANORAMA", name="北全景")))["active"] is True
    after = data(places.owner.get(url))
    assert after["cameras"] == 1
    assert [u["name"] for u in after["units"] if u["has_cameras"]] == ["荔枝一区"]
    assert data(places.owner.get(path(f"/bases/{places.other_station}")))["cameras"] == 0
    # 只管一口塘的人看不到地块，也就没有摄像头
    only_pond = data(places.group_member.get(url))
    assert only_pond["cameras"] == 0 and [u["has_cameras"] for u in only_pond["units"]] == [False]
    # 删掉相机：不再算登记过，地块也不再标有摄像头
    data(places.owner.put(f"{cameras}/{one['camera_id']}", json=command(
        expected_version=1, model=one["model"], lan_address=one["lan_address"], status="REMOVED")))
    gone = data(places.owner.get(path(f"/bases/{places.station}")))
    assert gone["cameras"] == 0 and not any(u["has_cameras"] for u in gone["units"])
    # 别家公司的负责人看不到这个基地
    s, org = places.scene, uuid4()
    with platform() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'示例果园二')", (org,))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    mine, s.ids.org = s.ids.org, org
    s.person("别家负责人", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    stranger = s.client("别家负责人")
    assert stranger.get(s.path(f"/bases/{places.station}")).status_code == 404
    s.ids.org = mine
    assert stranger.get(url).status_code in (403, 404)
