"""迁移 145：气象站单独一台盒子，直接装在基地上。

这种盒子放在一个默认看不到的“基地自身”单元里：列塘、列地块的地方都不能有它，设备和基地页要有它。
前提：本机专用测试库（已执行到 next/145）；后台接入和换新走审计库的真实 HTTP。"""
# ruff: noqa: F401,F811

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from field_scene import member_with
from insurer_scene import as_platform, grant, ins, platform, scene
from people_scene import OWNER_DSN, RUNTIME_DSN, command, data, new_phone, owner
from psycopg.types.json import Jsonb
from test_bases_postgres import InsurerStandIn, add_box, by_id, places, register_probe, unit, weather_model
from test_box_configuration_gap_143_postgres import Person, b
from test_device_operations_postgres import changes, online, refused, request, send
from test_device_replacements_postgres import finished, fresh, start, take_back
from test_koi_fast_series_045_postgres import store
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_weather_auto_points_140_postgres import LAG, Box, evaluate, models, points, read, state
from weather_scene import weather_metrics

from huahai_iot_admin.api import AdminSettings
from huahai_iot_admin.billing_units import list_company_units
from huahai_iot_farm import collection_models as cm
from huahai_iot_farm import collection_repository as repo
from huahai_iot_farm import collection_service as collection

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
NAME = "基地气象站"
FARM = "/api/iot/farm/v1/organizations/"
ONBOARDING = "/api/iot/admin/v1/gateway-onboardings"


@pytest.fixture(autouse=True)
def onboarding_on(monkeypatch):
    """b 的后台默认不开加盒子，这里开上。"""
    import test_box_configuration_gap_143_postgres as scene_143

    monkeypatch.setattr(scene_143, "AdminSettings", partial(AdminSettings, gateway_onboarding_enabled=True))
    codes = [code for code in ("gateway:create", "gateway:read") if code not in scene_143.BACKEND]
    monkeypatch.setattr(scene_143, "BACKEND", [*scene_143.BACKEND, *codes])


def ensure(station, c=None):
    if c is not None:
        return str(c.execute("SELECT farm.ensure_station_unit(%s)", (station,)).fetchone()[0])
    with platform() as own:
        return ensure(station, own)


def hidden_units(station):
    with platform() as c:
        return [str(row[0]) for row in c.execute(
            "SELECT unit_id FROM farm.production_units WHERE station_id=%s AND unit_type='STATION'", (station,))]


@pytest.fixture
def base(places, weather_model, ins):
    """东平基地上装着一台只带气象站的盒子；塘和地块里原来的盒子不动。"""
    places.hidden = ensure(places.station)
    places.box, config = add_box(ins, places.hidden, "气象盒子")
    register_probe_at_base(ins, places.box, config)
    places.ins = ins
    s = places.scene
    s.person("整基地", "MANAGER", phone=new_phone(), scopes=[("station", places.station)])
    with platform() as c:
        group = c.execute("SELECT group_id FROM farm.production_units WHERE unit_id=%s", (places.hidden,)).fetchone()[0]
    s.person("默认组组长", "MANAGER", phone=new_phone(), scopes=[("group", str(group))])
    places.whole_base, places.same_group = s.client("整基地"), s.client("默认组组长")
    return places


def register_probe_at_base(ins, box, config, ago=timedelta()):
    from huahai_iot_farm import collection_models as cm
    from huahai_iot_farm import collection_repository as repo

    def apply(tx):
        return collection.register(tx, cm.SensorRegistration(
            client_command_id=uuid4(), reason="测试登记", expected=repo.expected(tx, {("GATEWAY", box)}),
            gateway_id=box, config_revision=1, technical_asset_id=config["devices"][0]["asset_id"],
            occurred_at=datetime.now(UTC) - ago, name="小气象站"))

    ins.repository().run(UUID(ins.s.ids.people["超管"]), UUID(ins.org), lambda tx: tx.with_base_units(apply))


def board(base, person, box=None):
    items = data(person.get(base.path("/device-board?include_scrapped=true")))["items"]
    return next((i for i in items if i["device_id"] == str(box or base.box)), None)


# ---- 看不到 ----

LISTS = (
    "/bootstrap", "/overview", "/overview-settings", "/responsibility-resources", "/permission-resources",
    "/production/feed-unit-options", "/production/supplement-unit-options", "/photo-assignment-units",
    "/inventory/operation-options?operation=ISSUE&kind=units", "/pond-board", "/pond-board/unreconciled-feeds",
    "/alert-settings", "/alerts", "/pond-maps/options", "/quality-report-options",
    "/weather/stations", "/me/member-authority", "/bases",
)


def test_no_list_of_ponds_and_fields_contains_it(base):
    """带着塘或地块的列表全都照常，只是没有它。"""
    checked = 0
    for path in LISTS:
        for person in (base.owner, base.platform, base.same_group):
            response = person.get(base.path(path))
            assert response.status_code in {200, 403, 404, 422}, (path, response.text)
            checked += response.status_code == 200
            assert base.hidden not in response.text and NAME not in response.text, path
        assert base.owner.get(base.path(path)).status_code == 200, path
    assert checked > len(LISTS)
    assert base.owner.get(base.path(f"/units/{base.hidden}")).status_code == 404
    org = str(base.scene.ids.org)
    rows = list_company_units(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip()), org)
    assert rows and base.hidden not in {row["unit_id"] for row in rows}
    shown = data(base.owner.get(base.path(f"/bases/{base.station}")))
    assert base.hidden not in {u["unit_id"] for u in shown["units"]}


def test_insurer_never_sees_it(base):
    ins = base.ins
    options = as_platform(ins, "SELECT admin_rpc.insurer_grant_options(%s)", (ins.org,))
    grant(ins, [ins.station], ["PROFILE", "READINGS", "DEVICES", "WEATHER"], mode="STATIONS")
    granted = ins.client.get("/api/iot/farm/v1/insurer/units")
    assert granted.status_code == 200 and ins.pond_a in granted.text
    matrix = as_platform(ins, "SELECT admin_rpc.insurer_unit_matrix(%s)", (ins.insurer["insurer_id"],))
    with platform() as c:
        rows = c.execute("SELECT unit_id::text FROM farm.insurer_grant_unit_rows(%s)",
                         (ins.insurer["insurer_id"],)).fetchall()
    assert ins.pond_a in str(options) and ins.pond_a in str(matrix) and rows
    for shown in (str(options), granted.text, str(matrix), str(rows)):
        assert base.hidden not in shown and NAME not in shown
    from huahai_iot_farm.insurer_access import InsurerView

    view = InsurerView(ins.insurer["insurer_id"], (ins.pond_a,), frozenset({"iot.telemetry.read"}))
    assert ins.repository().run(
        ins.person, ins.org, lambda tx: tx.one("SELECT farm.insurer_can_read_unit(%s) AS ok", (base.hidden,))["ok"],
        insurer_view=view) is False


# ---- 看得到 ----

def test_devices_box_page_base_page_and_orders_show_it(base):
    path = base.path
    row = board(base, base.owner)
    assert (row["unit_id"], row["unit_name"], row["place"], row["installed"], row["station_id"]) == (
        None, NAME, "STATION", True, base.station)
    page = data(base.owner.get(path(f"/device-board/{base.box}")))
    assert (page["box"]["unit_id"], page["box"]["unit_name"], page["box"]["place"]) == (None, NAME, "STATION")
    # 后台的设置、读数接口要带着单元编号，只有盒子页给
    assert (page["unit"]["unit_id"], page["unit"]["unit_type"], page["unit"]["name"]) == (
        base.hidden, "STATION", NAME)
    assert f"装到{NAME}" in {record["text"] for record in page["records"]}

    for person in (base.owner, base.whole_base):
        detail = data(person.get(path(f"/bases/{base.station}")))
        assert [box["gateway_id"] for box in detail["station_boxes"]] == [str(base.box)]
        station = next(w for w in detail["weather_stations"] if w["gateway_id"] == str(base.box))
        assert (station["unit_id"], station["unit_name"], station["name"]) == (None, NAME, "小气象站")
        assert detail["boxes"]["total"] == 3 and (detail["pond_count"], detail["field_count"]) == (2, 1)
        assert by_id(data(person.get(path("/bases"))), base.station)["boxes"] == detail["boxes"]
        assert board(base, person) is not None
    assert data(base.owner.get(path(f"/bases/{base.other_station}")))["station_boxes"] == []
    for person, whole in ((base.whole_base, True), (base.same_group, False)):
        assert by_id(data(person.get(path("/bases"))), base.station)["whole_station"] is whole

    order = data(base.owner.post(path("/device-work-orders"), json=command(
        device_kind="GATEWAY", device_id=str(base.box), title="支架歪了")), 201)
    assert (order["unit_id"], order["place"]) == (None, "STATION")
    listed = data(base.owner.get(path("/device-work-orders")))["items"]
    assert [(o["order_id"], o["unit_id"], o["place"]) for o in listed] == [(order["order_id"], None, "STATION")]
    done = data(base.owner.post(path(f"/device-work-orders/{order['order_id']}/updates"), json=command(
        expected_version=order["version"], action="START")))
    assert (done["status"], done["unit_id"]) == ("IN_PROGRESS", None)


def test_only_people_with_the_whole_base_see_it(base):
    base.owner.post(base.path("/device-work-orders"), json=command(
        device_kind="GATEWAY", device_id=str(base.box), title="支架歪了"))
    for person in (base.group_member, base.same_group):
        assert board(base, person) is None
        assert person.get(base.path(f"/device-board/{base.box}")).status_code == 404
        assert data(person.get(base.path("/device-work-orders")))["items"] == []
        detail = data(person.get(base.path(f"/bases/{base.station}")))
        assert detail["station_boxes"] == []
        assert str(base.box) not in str(detail["weather_stations"])
    assert data(base.no_device.get(base.path(f"/bases/{base.station}")))["station_boxes"] is None
    for path in ("/device-board", f"/device-board/{base.box}", f"/bases/{base.station}"):
        if path.count("/") == 1 or path.startswith("/bases"):
            assert base.insurer.get(base.path(path)).status_code == 404


def test_base_without_ponds_reads_its_weather(ins, models, weather_metrics):
    station = uuid4()
    with platform() as c:
        c.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)"
                  " VALUES(%s,%s,%s,'空基地','AQUACULTURE')", (station, ins.org, "T145-" + station.hex[:12]))
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    hidden = ensure(station)
    box = Box(ins, models, station)
    with platform() as c:
        c.execute("INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,recorded_by,"
                  "recorded_at) VALUES(%s,%s,%s,%s,%s,now()-interval '1 hour')",
                  (ins.org, station, hidden, box.id, ins.admin))
    probe = box.probe()
    box.save()
    with owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 读数要晚于设置
        c.execute("UPDATE iot.sensor_configuration_versions SET created_at=now()-interval '1 minute'"
                  " WHERE gateway_id=%s", (box.id,))
    register_probe_at_base(ins, box.id, {"devices": [box.devices[probe.asset]]}, timedelta(seconds=30))
    read(probe)
    with platform() as c:
        c.execute("INSERT INTO farm.site_settings(organization_id,station_id,business_timezone,farm_enabled_at)"
                  " VALUES(%s,%s,'Asia/Shanghai',now()) ON CONFLICT DO NOTHING", (ins.org, station))
    evaluate(ins)
    assert (state(probe), points(ins, str(station))) == ("ADDED", [probe.point])
    shown = data(ins.farm.get(ins.s.path(f"/stations/{station}/weather-observed")))
    assert "21.5" in str(shown), shown
    with platform() as c:
        assert c.execute("SELECT name FROM farm.management_groups WHERE station_id=%s",
                         (station,)).fetchall() == [("默认分组",)]

    # 拆回时去掉，装回来、有了读数又算；全程真的登记、读数和评价任务
    actor, org = UUID(ins.s.ids.people["超管"]), UUID(ins.org)

    def go(action, model, **values):
        def apply(tx):
            return action(tx, UUID(box.id), model(
                client_command_id=uuid4(), reason="拿去修", expected=repo.expected(tx, {("GATEWAY", box.id)}),
                occurred_at=datetime.now(UTC), **values))

        ins.repository().run(actor, org, lambda tx: tx.with_base_units(apply))

    go(collection.detach, cm.GatewayRetirement)
    evaluate(ins)
    assert (state(probe), points(ins, str(station))) == ("ENDED", [])
    go(collection.deploy, cm.DeploymentMove, target_station_id=station)
    assert state(probe) == "PENDING"
    time.sleep(LAG.total_seconds() + 1)  # read() 给的读数时间往前推了几秒，要落在装回以后
    read(probe)
    evaluate(ins)
    assert (state(probe), points(ins, str(station))) == ("ADDED", [probe.point])


# ---- 建 ----

def test_ensure_makes_one_even_at_the_same_time(scene):
    s = scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    station, actor = s.ids.west, s.ids.people["超管"]
    from insurer_scene import repository

    def one(_):
        return str(repository().run(UUID(actor), s.ids.org, lambda tx: tx.one(
            "SELECT farm.ensure_station_unit(%s) AS id", (station,))["id"]))

    with ThreadPoolExecutor(4) as pool:
        made = set(pool.map(one, range(4)))
    assert made == set(hidden_units(station)) and len(made) == 1
    # 别家公司的基地建不出来
    foreign = uuid4()
    with platform() as c:
        org = c.execute("INSERT INTO iot.organizations(name) VALUES(%s) RETURNING organization_id",
                        ("别家" + uuid4().hex[:6],)).fetchone()[0]
        c.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,status)"
                  " VALUES(%s,%s,%s,'别家基地','AQUACULTURE','INACTIVE')", (foreign, org, "T145-" + foreign.hex[:12]))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (foreign,))
    from huahai_iot_farm.repository import FarmError

    with pytest.raises((FarmError, psycopg.Error)):
        repository().run(UUID(actor), s.ids.org, lambda tx: tx.one(
            "SELECT farm.ensure_station_unit(%s) AS id", (str(foreign),)))
    assert hidden_units(foreign) == []


# ---- 换地方、拆回、报废 ----

def move(base, person, box, **target):
    row = board(base, base.owner, box)
    return person.post(base.path(f"/collection/gateways/{box}/deployment-moves"), json=command(
        occurred_at=datetime.now(UTC).isoformat(), reason="换地方", expected=row["expected"], **target))


def test_box_moves_to_a_pond_and_back_to_the_base(base):
    ins = base.ins
    options = data(base.owner.get(base.path(f"/collection/options?kind=DEPLOY&source_id={base.box}")))
    assert base.hidden not in {str(u["unit_id"]) for u in options["units"]}
    assert options["base_target"] is None  # 已经在基地上
    data(move(base, base.owner, base.box, target_unit_id=ins.pond_b), 201)
    assert (board(base, base.owner)["place"], board(base, base.owner)["unit_id"]) == ("UNIT", ins.pond_b)

    options = data(base.owner.get(base.path(f"/collection/options?kind=DEPLOY&source_id={base.box}")))
    assert options["base_target"]["station_id"] == base.station
    assert move(base, base.owner, base.box, target_station_id=base.other_station).status_code == 409
    assert hidden_units(base.other_station) == []  # 没换成，也不留下单元
    assert move(base, base.owner, base.box).status_code == 422
    assert move(base, base.owner, base.box, target_unit_id=ins.pond_b,
                target_station_id=base.station).status_code == 422
    data(move(base, base.owner, base.box, target_station_id=base.station), 201)
    row = board(base, base.owner)
    assert (row["place"], row["unit_id"], row["unit_name"]) == ("STATION", None, NAME)
    texts = [r["text"] for r in data(base.owner.get(base.path(f"/device-board/{base.box}")))["records"]]
    assert f"从2号塘搬到{NAME}" in texts and f"从{NAME}搬到2号塘" in texts
    assert hidden_units(base.station) == [base.hidden]


def test_moving_to_the_base_needs_the_whole_base(base):
    """管得了盒子和塘、但只管一个分组的人，不能把盒子挪到基地上。"""
    ins = base.ins
    person = member_with(ins, ["collection.read", "collection.deploy", "iot.telemetry.read"], units=[ins.pond_b])
    data(move(base, base.owner, base.box, target_unit_id=ins.pond_b), 201)
    assert move(base, person, base.box, target_station_id=base.station).status_code == 404
    options = data(person.get(base.path(f"/collection/options?kind=DEPLOY&source_id={base.box}")))
    assert options["base_target"] is None


@pytest.mark.parametrize("kind", ["detachments", "scraps"])
def test_box_on_the_base_can_be_taken_back_or_scrapped(base, kind):
    row = board(base, base.owner)
    data(base.owner.post(base.path(f"/collection/gateways/{base.box}/{kind}"), json=command(
        occurred_at=datetime.now(UTC).isoformat(), reason="拿走", expected=row["expected"])), 201)
    row = board(base, base.owner)
    assert (row["installed"], row["place"], row["unit_name"]) == (False, None, None)
    assert data(base.owner.get(base.path(f"/bases/{base.station}")))["station_boxes"] == []


# ---- 后台接入、换新 ----

def test_onboarding_puts_a_new_box_on_the_base(b):
    station = str(b.s.ids["a"])
    narrow = Person(b, unit=b.ua)
    for path, body in (("/station-place", {}), ("", {"place": "STATION", "name": "气象盒子"})):
        refused = narrow.send("POST", ONBOARDING + path, {"station_id": station, **body})
        assert refused.status_code in {403, 404}, refused.text
    assert b.sql("SELECT 1 FROM farm.production_units WHERE station_id=%s AND unit_type='STATION'", (station,)) == []

    place = data(b.boss.send("POST", ONBOARDING + "/station-place", {"station_id": station}))
    again = data(b.boss.send("POST", ONBOARDING + "/station-place", {"station_id": station}))
    made = data(b.boss.send("POST", ONBOARDING, {"station_id": station, "place": "STATION", "name": "气象盒子"}), 201)
    assert place["unit_id"] == again["unit_id"] == made["unit_id"]
    ponds = b.boss.http.get(f"/api/iot/admin/v1/ponds?station_id={station}")
    assert b.ua in ponds.text and place["unit_id"] not in ponds.text
    # 之后带着这个编号走现有接口
    look = b.boss.send("POST", f"{ONBOARDING}/lookup?unit_id={place['unit_id']}",
                       {"uid": "ab" * 12, "model": "ED1"})
    assert data(look) == {"state": "NEW"}
    rows = b.boss.http.get(f"{ONBOARDING}?station_id={station}&unit_id={place['unit_id']}&initial=true")
    assert [row["id"] for row in data(rows)] == [made["id"]]
    # 改 WiFi 时核对“插着的是不是这台”读的是普通列表
    rows = b.boss.http.get(f"{ONBOARDING}?station_id={station}&unit_id={place['unit_id']}")
    assert [(row["id"], row["gateway_id"]) for row in data(rows)] == [(made["id"], made["gateway_id"])]
    assert narrow.http.get(f"{ONBOARDING}?station_id={station}&unit_id={place['unit_id']}&initial=true"
                           ).status_code in {403, 404}
    for wrong in ({"place": "STATION", "gateway_id": made["gateway_id"], "name": "x"},
                  {"place": "STATION", "station_id": station, "unit_id": b.ua, "name": "x"},
                  {"station_id": station, "name": "x"}):
        assert b.boss.send("POST", ONBOARDING, wrong).status_code == 422, wrong


def test_replacing_a_box_on_the_base_puts_the_new_one_there(b, weather):
    hidden, old, sensor = on_base(b, weather)
    new = fresh(b)
    take_back(b, new)
    finished(data(start(b, old, new), 201))
    place = b.sql("SELECT farm.collection_pond_assignment(%s,clock_timestamp())->>'unit_id' AS unit", (new,))
    assert place[0]["unit"] == hidden
    page = data(b.boss.http.get(f"/api/iot/farm/v1/organizations/{b.org}/device-board/{new}"))
    assert (page["box"]["place"], len(page["probes"])) == ("STATION", 1)


# ---- 基地上的盒子只接气象站 ----

REFUSED = "水质和土壤探头要装在塘或地块的盒子上"


@pytest.fixture
def weather(b):
    """一种平台名单里用在气象的型号，本公司也有。"""
    from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256

    model = b.template.model_copy(update={"template_id": "weather-145-" + uuid4().hex[:8]})
    template = canonical_template(model)
    shared = ("template_id,version,manufacturer,model_name,protocol_type,canonical_template,template_hash,"
              "evidence_snapshot,sample_frames_snapshot,source_draft_id,published_by,published_at")
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过草稿和发布人外键
        c.execute(f"INSERT INTO iot.sensor_template_versions(organization_id,{shared})"
                  " VALUES(%s,%s,%s,'合成厂家','合成气象','MODBUS_RTU',%s,%s,'[]','[]',gen_random_uuid(),%s,now())",
                  (b.org, template["template_id"], template["version"], Jsonb(template), template_sha256(model),
                   b.boss.user))
        c.execute(f"INSERT INTO iot.sensor_template_platform({shared},source_organization_id,display_name,use_kind,"
                  f"updated_by) SELECT {shared},organization_id,'合成气象站','WEATHER',published_by"
                  " FROM iot.sensor_template_versions WHERE template_id=%s", (template["template_id"],))
    yield template
    forget(b, template)


def forget(b, template):
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("DELETE FROM iot.sensor_template_platform WHERE template_id=%s", (template["template_id"],))


def on_base(b, template, address=1):
    """(基地自身单元, 装在基地上的盒子, 上面的气象探头)"""
    with b.owner() as c:
        hidden = ensure(str(b.s.ids["a"]), c)
    box = b.add(hidden)
    device = b.probe(hidden, address, template=template)
    data(b.save(box, [device], hidden))
    return hidden, box, b.physical(box, device["asset_id"])


def deploy(b, box, when=None, **target):
    expected = b.run(lambda tx: tx.with_base_units(lambda tx: repo.expected(tx, {("GATEWAY", box)})))
    return b.boss.send("POST", f"{FARM}{b.org}/collection/gateways/{box}/deployment-moves", {
        "client_command_id": str(uuid4()), "reason": "换地方", "expected": expected,
        "occurred_at": (when or datetime.now(UTC)).isoformat(), **target})


def turned_down(response):
    refused(response, "BASE_BOX_WEATHER_ONLY")
    assert response.json()["error"]["message"] == REFUSED


def unit_of(b, box):
    return b.sql("SELECT farm.collection_pond_assignment(%s,clock_timestamp())->>'unit_id' AS u", (box,))[0]["u"]


def test_box_with_other_probes_cannot_go_to_the_base(b, weather):
    station = str(b.s.ids["a"])
    hidden, _, _ = on_base(b, weather)
    water, _ = b.filled(1)
    turned_down(deploy(b, water, target_station_id=station))
    turned_down(deploy(b, water, target_unit_id=hidden))
    assert unit_of(b, water) == b.ua
    take_back(b, water)  # 加盒子页的“装回”用单元编号
    turned_down(deploy(b, water, target_unit_id=hidden))
    assert unit_of(b, water) is None

    # 登记在塘里，再把这条登记改成基地
    other, _ = b.filled(2)
    moved = data(deploy(b, other, target_unit_id=b.ua2), 201)
    expected = b.run(lambda tx: repo.expected(tx, {("GATEWAY", other)}))
    turned_down(b.boss.send("POST", f"{FARM}{b.org}/collection/changes/{moved['change_id']}/corrections", {
        "client_command_id": str(uuid4()), "reason": "改地方", "expected": expected,
        "occurred_at": datetime.now(UTC).isoformat(), "target_unit_id": hidden}))

    empty = b.add()
    data(deploy(b, empty, target_station_id=station), 201)
    sun = b.add()
    data(b.save(sun, [b.probe(b.ua, 3, template=weather)]))
    data(deploy(b, sun, target_station_id=station), 201)
    assert unit_of(b, empty) == unit_of(b, sun) == hidden


def platform_staff(b):
    person = Person(b)
    with b.owner() as c:
        c.execute("INSERT INTO iam.permissions(permission_code,resource,action) VALUES('surface.backend.access',"
                  "'surface.backend','access') ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO iam.roles(role_code,name) VALUES('PLATFORM_SUPER_ADMIN','平台超级管理员')"
                  " ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id"
                  " FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN'"
                  " AND p.permission_code IN ('surface.backend.access','sensor:read') ON CONFLICT DO NOTHING")
        c.execute("INSERT INTO iam.user_roles(user_id,role_id) SELECT %s,role_id FROM iam.roles"
                  " WHERE role_code='PLATFORM_SUPER_ADMIN'", (person.user,))
    return person


def test_old_version_without_maker_counts_as_weather_once_listed(b):
    """在用的旧版气象探头，厂家没填：加到名单时当场填好，探头不用换版就认成气象站，盒子能装到基地。"""
    from huahai_iot_admin.sensor_catalog import canonical_template, template_sha256

    model = b.template.model_copy(update={"template_id": "weather-145-" + uuid4().hex[:8]})
    template = canonical_template(model)
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过外键
        c.execute("INSERT INTO iot.sensor_template_versions(organization_id,template_id,version,manufacturer,model_name,"
                  "protocol_type,canonical_template,template_hash,evidence_snapshot,sample_frames_snapshot,"
                  "source_draft_id,published_by) SELECT organization_id,%s,%s,'待人工确认','合成气象',protocol_type,%s,%s,"
                  "evidence_snapshot,sample_frames_snapshot,source_draft_id,published_by"
                  " FROM iot.sensor_template_versions WHERE organization_id=%s AND template_id=%s",
                  (template["template_id"], template["version"], Jsonb(template), template_sha256(model),
                   b.org, b.template.template_id))
    box = b.add()
    device = b.probe(b.ua, 1, template=template)
    data(b.save(box, [device]))
    sensor = b.physical(box, device["asset_id"])

    def kind():
        return next(i for i in data(b.boss.send("GET", f"{FARM}{b.org}/device-board"))["items"]
                    if i["device_id"] == str(sensor))["use_kind"]

    station = str(b.s.ids["a"])
    assert kind() is None
    turned_down(deploy(b, box, target_station_id=station))
    staff = platform_staff(b)
    data(staff.send("POST", "/api/iot/admin/v1/device-platform/sensor-models", {
        "organization_id": b.org, "template_id": template["template_id"], "version": template["version"],
        "display_name": "气象站", "use_kind": "WEATHER", "manufacturer": "填好的厂家"}), 201)
    try:
        assert kind() == "WEATHER"
        data(deploy(b, box, target_station_id=station), 201)
        with b.owner() as c:
            assert unit_of(b, box) == ensure(station, c)
    finally:
        forget(b, template)


def test_undoing_a_move_cannot_bring_other_probes_to_the_base(b, weather):
    hidden, box, _ = on_base(b, weather)
    moved = data(deploy(b, box, target_unit_id=b.ua2), 201)
    data(b.save(box, [*b.config(box)["devices"], b.probe(b.ua2, 5)], b.ua2))
    expected = b.run(lambda tx: repo.expected(tx, {("GATEWAY", box)}))
    turned_down(b.boss.send("POST", f"{FARM}{b.org}/collection/changes/{moved['change_id']}/voids", {
        "client_command_id": str(uuid4()), "reason": "撤销", "expected": expected}))
    assert unit_of(b, box) == b.ua2


def change(b, operation, change_id, resources, **values):
    expected = b.run(lambda tx: tx.with_base_units(lambda tx: repo.expected(tx, set(resources))))
    return b.boss.send("POST", f"{FARM}{b.org}/collection/changes/{change_id}/{operation}", {
        "client_command_id": str(uuid4()), "reason": "改以前的登记", "expected": expected, **values})


def hours_ago(hours):
    return datetime.now(UTC) - timedelta(hours=hours)


def add_water(b, box, unit):
    data(b.save(box, [*b.config(box)["devices"], b.probe(unit, 7)], unit))


def sun_box_on_base(b, weather):
    """三小时前从塘里挪到基地的气象盒子。返回 (盒子, 那条登记)。"""
    box = b.add()
    data(b.save(box, [b.probe(b.ua, 1, template=weather)]))
    return box, data(deploy(b, box, hours_ago(3), target_station_id=str(b.s.ids["a"])), 201)["change_id"]


def test_time_of_an_old_stay_on_the_base_can_be_corrected(b, weather):
    box, stay = sun_box_on_base(b, weather)
    data(deploy(b, box, hours_ago(2), target_unit_id=b.ua2), 201)
    add_water(b, box, b.ua2)
    data(change(b, "corrections", stay, [("GATEWAY", box)], occurred_at=hours_ago(2.5).isoformat()), 201)
    assert unit_of(b, box) == b.ua2


def test_move_between_the_base_and_now_can_be_undone(b, weather):
    box, _ = sun_box_on_base(b, weather)
    middle = data(deploy(b, box, hours_ago(2), target_unit_id=b.ua2), 201)["change_id"]
    data(deploy(b, box, hours_ago(1), target_unit_id=b.ua), 201)
    add_water(b, box, b.ua)
    data(change(b, "voids", middle, [("GATEWAY", box)]), 201)
    assert unit_of(b, box) == b.ua


def test_time_of_an_old_probe_move_to_the_base_can_be_corrected(b, weather):
    _, target, _ = on_base(b, weather)
    source = b.add()
    device = b.probe(b.ua, 3, template=weather)
    data(b.save(source, [device]))
    online(b, source, target)
    sensor, before = b.physical(source, device["asset_id"]), datetime.now(UTC)
    done = data(send(b, sensor, request(b, sensor, target)), 201)
    data(deploy(b, target, target_unit_id=b.ua2), 201)
    other, [water] = b.filled(7)
    online(b, other, target)
    data(send(b, water, request(b, water, target)), 201)
    data(change(b, "corrections", done["change_id"],
                [("SENSOR", sensor), ("GATEWAY", source), ("GATEWAY", target)], occurred_at=before.isoformat()), 201)


def test_old_stay_in_a_pond_cannot_be_corrected_to_the_base(b, weather):
    hidden, _, _ = on_base(b, weather)
    box, _ = b.filled(1)
    stay = data(deploy(b, box, hours_ago(3), target_unit_id=b.ua2), 201)["change_id"]
    data(deploy(b, box, hours_ago(2), target_unit_id=b.ua), 201)
    turned_down(change(b, "corrections", stay, [("GATEWAY", box)], occurred_at=hours_ago(3).isoformat(),
                       target_unit_id=hidden))


def test_only_weather_probes_move_to_the_box_on_the_base(b, weather):
    _, target, _ = on_base(b, weather)
    source, [water] = b.filled(2)
    online(b, source, target)
    before = b.config(target)["revision"]
    turned_down(send(b, water, request(b, water, target)))
    plain = {**request(b, water, target), "occurred_at": datetime.now(UTC).isoformat(), "target_bus_id": "rs485-1",
             "target_modbus_address": 2, "source_config_revision": 1, "target_config_revision": before}
    turned_down(b.boss.send("POST", f"{FARM}{b.org}/collection/sensor-assets/{water}/transfers", plain))
    assert changes(b, water) == 0 and b.config(target)["revision"] == before

    sun = b.add()
    device = b.probe(b.ua, 3, template=weather)
    data(b.save(sun, [device]))
    online(b, sun)
    done = data(send(b, b.physical(sun, device["asset_id"]), request(b, b.physical(sun, device["asset_id"]), target)), 201)
    assert all(box["saved"] for box in done["boxes"]) and len(b.config(target)["devices"]) == 2


def test_settings_of_the_box_on_the_base_take_only_weather_probes(b, weather):
    hidden, box, _ = on_base(b, weather)
    now = b.config(box)["devices"]
    turned_down(b.save(box, [*now, b.probe(hidden, 7)], hidden))
    data(b.save(box, [{**now[0], "interval_seconds": 60}], hidden))
    data(b.save(box, [*b.config(box)["devices"], b.probe(hidden, 8, template=weather)], hidden))
    # 型号名单里认不出来的：已经在上面的还能改、能去掉，不能再加
    forget(b, weather)
    kept = b.config(box)["devices"]
    data(b.save(box, [{**kept[0], "interval_seconds": 90}], hidden))


def test_replacing_refuses_probes_it_cannot_tell(b, weather):
    _, old, _ = on_base(b, weather)
    forget(b, weather)
    new = fresh(b)
    take_back(b, new)
    turned_down(start(b, old, new))
    assert unit_of(b, new) is None and b.sql(
        "SELECT 1 FROM farm.device_replacements WHERE old_gateway_id=%s", (old,)) == []


def test_result_of_a_move_to_the_base_can_be_looked_up(base):
    data(move(base, base.owner, base.box, target_unit_id=base.ins.pond_b), 201)
    row = board(base, base.owner)
    body = command(occurred_at=datetime.now(UTC).isoformat(), reason="换地方", expected=row["expected"],
                   target_station_id=base.station)
    done = data(base.owner.post(base.path(f"/collection/gateways/{base.box}/deployment-moves"), json=body), 201)
    found = base.owner.get(base.path(f"/sync/receipts/{body['client_command_id']}"))
    assert data(found)["change_id"] == done["change_id"]


# ---- 迁移 ----

def apply_file(c, name):
    c.execute((NEXT / name).read_text().replace("BEGIN;", "", 1).replace("COMMIT;", ""))


def test_migration_repeats_and_rollback_refuses_while_used(places):
    names = """SELECT to_regprocedure('farm.ensure_station_unit(uuid)') IS NOT NULL,
      EXISTS(SELECT 1 FROM pg_policies WHERE policyname='station_unit_hidden'),
      pg_get_functiondef('farm.pond_admin_unit(uuid,uuid)'::regprocedure) LIKE '%STATION%',
      EXISTS(SELECT 1 FROM pg_trigger WHERE tgname='base_box_weather_only')
        AND to_regprocedure('farm.base_box_refuses(uuid,jsonb)') IS NOT NULL,
      pg_get_functiondef('farm.insurer_can_read_unit(uuid)'::regprocedure) LIKE '%''STATION''%'"""
    with psycopg.connect(OWNER_DSN.read_text().strip()) as c:
        ensure(places.station, c)
        with pytest.raises(psycopg.Error, match="145 回退被拒绝：已有"):
            apply_file(c, "rollback/145_station_level_box_down.sql")
        c.rollback()
        c.execute("SET LOCAL session_replication_role=replica")  # 只在这个事务里清掉，最后整个撤销
        c.execute("DELETE FROM farm.production_units WHERE unit_type='STATION'")
        for file, there in (("rollback/145_station_level_box_down.sql", False),
                            ("rollback/145_station_level_box_down.sql", False),
                            ("145_station_level_box.sql", True), ("145_station_level_box.sql", True)):
            apply_file(c, file)
            assert c.execute(names).fetchone() == (there,) * 5
            c.execute("DROP TABLE _m145_contract")
        c.rollback()
