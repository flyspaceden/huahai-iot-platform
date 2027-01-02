"""果园摄像头第 1 期 Task 5：登记相机、视角、样本树和拍照计划（真 HTTP + 运行账号）。
前提：本机专用测试库已执行迁移 120。每次新建公司，互不干扰。"""

import hashlib
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from people_scene import command, data, error, new_phone, owner
from people_scene import scene as base_scene  # noqa: F401
from psycopg.types.json import Jsonb
from test_alert_nginx_routes import api_routes, nginx_line

CAMERA_ROUTES = (
    ("GET", "cameras"),
    ("GET", "camera-photos"),
    ("POST", "cameras"),
    ("PUT", "cameras/{camera_id}"),
    ("POST", "camera-views"),
    ("POST", "sample-trees"),
    ("PUT", "sample-trees/{tree_id}"),
    ("PUT", "camera-boxes/{gateway_id}/schedule"),
    ("POST", "camera-ptz"),
    ("GET", "camera-ptz/{request_id}"),
)


def make_box(station):
    """一台在用盒子，返回 gateway_id 字符串。"""
    tag = uuid4().hex[:12]
    with owner() as c:
        gateway = c.execute(
            "INSERT INTO iot.gateways(station_id,gateway_code,node_id,serial_no,display_name) "
            "VALUES(%s,%s,%s,%s,'中间杆盒子') RETURNING gateway_id",
            (station, "test-node-" + tag, "test-node-" + tag, "test-serial-" + tag),
        ).fetchone()["gateway_id"]
        c.execute(
            "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version) "
            "VALUES(%s,1,%s,'test')",
            (gateway, uuid4().hex * 2),
        )
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
    return str(gateway)


def other_company_box():
    org, station = uuid4(), uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)",
            (org, "示例果园" + org.hex[:6]),
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'示例基地','CROP')",
            (station, org, "CAM-" + station.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    return make_box(station)


@pytest.fixture
def s(base_scene):  # noqa: F811
    b = base_scene
    b.person("东平场长", "MANAGER", phone=new_phone(), scopes=[("station", b.ids.east)])
    b.person("东平养殖员", "FARMER", phone=new_phone(), scopes=[("station", b.ids.east)])
    field = make_field(b, name="龙眼园")

    def url(path, unit=field):
        return b.path(f"/units/{unit}/{path}")

    return SimpleNamespace(
        s=b, ids=b.ids, url=url, field=field, pond=b.ids.units["east"][0], box=make_box(b.ids.east),
        manager=b.client("东平场长"), farmer=b.client("东平养殖员"),
    )


def camera(box, **values):
    return command(**{
        "gateway_id": box, "slot_no": 1, "kind": "BULLET", "model": "示例型号",
        "lan_address": "192.168.1.101", **values,
    })


def schedule(**values):
    return command(**{
        "expected_version": 0, "capture_hours": [9, 7, 11], "ai_hours": [11],
        "night_start": "19:00", "night_end": "06:00", **values,
    })


def test_manager_registers_camera_view_tree_and_schedule(s):
    m = s.manager
    first = camera(s.box)
    cam = data(m.post(s.url("cameras"), json=first))
    assert cam == {
        "camera_id": cam["camera_id"], "slot_no": 1, "kind": "BULLET", "model": "示例型号",
        "lan_address": "192.168.1.101", "status": "ACTIVE", "version": 1,
    }
    assert data(m.post(s.url("cameras"), json=first)) == cam  # 同一命令重放
    assert error(m.post(s.url("cameras"), json=camera(s.box)), 409) == "CAMERA_SLOT_TAKEN"

    # 样本树，位置照片走真实上传
    content = b"\xff\xd8\xff" + uuid4().bytes
    sha = hashlib.sha256(content).hexdigest()
    ticket = data(m.post(s.s.path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "content_type": "image/jpeg", "byte_size": len(content),
        "sha256": sha, "purpose": "SAMPLE_TREE_PHOTO"}), 201)
    asset = ticket["asset_id"]
    new_tree = {"code": "S01", "name": "一号树", "note": "", "location_asset_id": asset}
    assert error(m.post(s.url("sample-trees"), json=command(**new_tree)), 422) == "SAMPLE_TREE_PHOTO_INVALID"
    uploaded = m.put(ticket["upload_url"], content=content, headers=ticket["headers"])
    assert uploaded.status_code < 300, uploaded.text
    data(m.post(s.s.path(f"/media/{asset}/complete"), json=command(sha256=sha)))
    tree = data(m.post(s.url("sample-trees"), json=command(**new_tree)))
    assert tree == {"tree_id": tree["tree_id"], **new_tree, "status": "ACTIVE", "version": 1}
    assert error(m.post(s.url("sample-trees"), json=command(**new_tree)), 409) == "SAMPLE_TREE_CODE_TAKEN"

    new_view = {"camera_id": cam["camera_id"], "preset_no": None, "purpose": "TREE",
                "sample_tree_id": tree["tree_id"], "name": "S01 特写", "active": True}
    view = data(m.post(s.url("camera-views"), json=command(**new_view)))
    assert view == {"view_id": view["view_id"], "camera_no": 1, **new_view}
    bad = command(**{**new_view, "preset_no": 1})  # 枪机没有预置位：触发器拒绝
    assert error(m.post(s.url("camera-views"), json=bad), 422) == "CAMERA_VIEW_PRESET_INVALID"

    plan = s.url(f"camera-boxes/{s.box}/schedule")
    assert data(m.put(plan, json=schedule())) == {
        "capture_hours": [7, 9, 11], "ai_hours": [11], "capture_minutes": [420, 540, 660], "ai_minutes": [660],
        "night_start": "19:00", "night_end": "06:00", "version": 1, "at_sunrise": False, "at_sunset": False,
    }
    assert error(m.put(plan, json=schedule()), 409) == "VERSION_CONFLICT"
    assert data(m.put(plan, json=schedule(expected_version=1, ai_hours=[])))["version"] == 2

    tree_url = s.url(f"sample-trees/{tree['tree_id']}")
    change = {"name": "一号老树", "note": "东边", "location_asset_id": None, "status": "INACTIVE"}
    assert data(m.put(tree_url, json=command(expected_version=1, **change))) == {
        "tree_id": tree["tree_id"], "code": "S01", **change, "version": 2}
    assert error(m.post(s.url("camera-views"), json=command(**new_view)), 422) == "CAMERA_VIEW_TREE_INVALID"

    # 拆除后不能改回在用，编号可以给新相机
    cam_url = s.url(f"cameras/{cam['camera_id']}")
    edit = {"model": "示例型号二", "lan_address": "192.168.1.102"}
    removed = data(m.put(cam_url, json=command(expected_version=1, status="REMOVED", **edit)))
    assert (removed["status"], removed["model"], removed["version"]) == ("REMOVED", "示例型号二", 2)
    back = command(expected_version=2, status="ACTIVE", **edit)
    assert error(m.put(cam_url, json=back), 422) == "CAMERA_REMOVED"
    assert data(m.post(s.url("cameras"), json=camera(s.box)))["camera_id"] != cam["camera_id"]


def test_permissions_and_scope(s):
    m = s.manager
    assert s.farmer.post(s.url("cameras"), json=camera(s.box)).status_code == 403
    assert error(m.post(s.url("cameras"), json=camera(other_company_box())), 404) == "RESOURCE_NOT_FOUND"
    assert error(m.post(s.url("cameras", s.pond), json=camera(s.box)), 422) == "VALIDATION_FAILED"
    # 不收相机密码；型号去空格后不能为空
    for extra in ({"password": "x"}, {"model": "  "}):
        assert error(m.post(s.url("cameras"), json=camera(s.box, **extra)), 422) == "VALIDATION_FAILED"
    plan = s.url(f"camera-boxes/{s.box}/schedule")
    assert error(m.put(plan, json=schedule(ai_hours=[15])), 422) == "VALIDATION_FAILED"
    # 别的基地的相机改不了
    s.s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    boss, west = s.s.client("超管"), make_field(s.s, name="西平地块", station=s.ids.west)
    cam = data(boss.post(s.url("cameras", west), json=camera(make_box(s.ids.west))))
    change = command(expected_version=1, model="改", lan_address="192.168.1.9", status="ACTIVE")
    assert m.put(s.url(f"cameras/{cam['camera_id']}"), json=change).status_code == 404


def test_camera_routes_are_in_the_farm_route_map_example():
    example = Path(__file__).resolve().parents[2] / "deploy/farm/nginx-farm-route-map.conf.example"
    first_map = example.read_text().split("$huahai_farm_route_allowed {", 1)[1].split("\n}", 1)[0]
    routes = api_routes()
    for method, tail in CAMERA_ROUTES:
        path = "/organizations/{organization_id}/units/{unit_id}/" + tail
        assert (method, path) in routes and nginx_line(method, path) in first_map, (method, path)


def test_view_of_an_unseen_field_cannot_be_taken_over(s):
    """同基地两块地：只管乙地的人不能把对着甲地的预置位改走或停掉，两块都管的人可以。"""
    other = make_field(s.s, name="乙地")
    s.s.person("乙地场长", "MANAGER", phone=new_phone(), scopes=[("unit", other)])
    cam = data(s.manager.post(s.url("cameras"), json=camera(s.box, slot_no=4, kind="PTZ")))
    view = {"camera_id": cam["camera_id"], "preset_no": 3, "purpose": "PANORAMA", "name": "全景"}
    data(s.manager.post(s.url("camera-views"), json=command(**view)))
    limited = s.s.client("乙地场长")
    for active in (True, False):
        refused = limited.post(s.url("camera-views", other), json=command(**view, active=active))
        assert error(refused, 409) == "CAMERA_VIEW_TAKEN"
        assert s.field not in refused.text and "龙眼园" not in refused.text
    data(limited.post(s.url("camera-views", other), json=command(**{**view, "preset_no": 4})))
    data(s.manager.post(s.url("camera-views", other), json=command(**view)))


def test_schedule_accepts_24_hours(s):
    """迁移 150：一天最多 24 轮（每个钟点都拍），库里照存 24 个。"""
    data(s.manager.post(s.url("cameras"), json=camera(s.box)))
    every = list(range(24))
    saved = data(s.manager.put(s.url(f"camera-boxes/{s.box}/schedule"), json=schedule(capture_hours=every)))
    assert saved["capture_hours"] == every
    with owner() as c:
        stored = c.execute("SELECT capture_hours FROM farm.camera_schedules WHERE gateway_id=%s", (s.box,))
        assert stored.fetchone()["capture_hours"] == every


def test_schedule_still_rejects_empty_and_out_of_range(s):
    data(s.manager.post(s.url("cameras"), json=camera(s.box)))
    plan = s.url(f"camera-boxes/{s.box}/schedule")
    for hours in ([], [24], [-1]):
        refused = s.manager.put(plan, json=schedule(capture_hours=hours, ai_hours=[]))
        assert error(refused, 422) == "VALIDATION_FAILED", hours


def hello(box, **capabilities):
    """这台盒子刚报到过：在线，程序支持的能力照给的写。"""
    with owner() as c:
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (box,)).fetchone()["node_id"]
        c.execute(
            "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id,last_hello_at)"
            " VALUES(%s,%s,1,'nonce-1','boot-1',clock_timestamp()) ON CONFLICT (gateway_id) DO UPDATE"
            " SET last_hello_at=clock_timestamp()", (box, node))
        c.execute(
            "INSERT INTO iot.sensor_control_hello_events(gateway_id,node_id,control_epoch,boot_nonce,boot_id,"
            "capabilities,received_at) VALUES(%s,%s,1,'nonce-1','boot-1',%s,clock_timestamp())",
            (box, node, Jsonb(capabilities)))
    return node


def minutes(version=0, **values):
    return command(**{"expected_version": version, "capture_minutes": [880, 495, 540], "ai_minutes": [495],
                      "night_start": "19:00", "night_end": "06:00", **values})


def test_minute_times_need_a_box_that_supports_them(s):
    plan, m = s.url(f"camera-boxes/{s.box}/schedule"), s.manager
    data(m.post(s.url("cameras"), json=camera(s.box)))
    hello(s.box, camera_ptz_v1=True)
    assert error(m.put(plan, json=minutes()), 409) == "CAMERA_TIMES_NOT_SUPPORTED"
    hello(s.box, camera_times_v1=True)
    saved = data(m.put(plan, json=minutes()))
    assert (saved["capture_minutes"], saved["ai_minutes"]) == ([495, 540, 880], [495])
    assert (saved["capture_hours"], saved["ai_hours"]) == ([9], [])  # 没升级的盒子只拍整点那几次
    shown = next(b for b in data(m.get(s.url("cameras")))["boxes"] if b["gateway_id"] == s.box)
    assert shown["times"] == {"online": True, "supported": True} and shown["schedule"] == saved
    for bad in ([495, 504], [1435, 0], [1440], [], [n * 20 for n in range(49)]):
        refused = m.put(plan, json=minutes(1, capture_minutes=bad, ai_minutes=[]))
        assert error(refused, 422) == "VALIDATION_FAILED", bad
    # 旧网页：改的是整点，分钟原样带回；整点照它的，8:15 和 14:40 留着
    old_page = {**saved, "capture_hours": [7, 9], "ai_hours": [7]}
    del old_page["version"]
    assert data(m.put(plan, json=command(expected_version=1, **old_page)))["capture_minutes"] == [420, 495, 540, 880]
    assert data(m.put(plan, json=schedule(expected_version=2)))["capture_minutes"] == [420, 540, 660]


def test_sunrise_and_sunset_follow_the_base_location(s):
    plan, m = s.url(f"camera-boxes/{s.box}/schedule"), s.manager
    data(m.post(s.url("cameras"), json=camera(s.box)))

    def place(latitude, longitude):
        with owner() as c:
            c.execute("UPDATE iot.stations SET latitude=%s,longitude=%s WHERE station_id="
                      "(SELECT station_id FROM iot.gateways WHERE gateway_id=%s)", (latitude, longitude, s.box))

    def shown():
        return next(b for b in data(m.get(s.url("cameras")))["boxes"] if b["gateway_id"] == s.box)

    place(None, None)
    hello(s.box, camera_ptz_v1=True)
    assert error(m.put(plan, json=minutes(at_sunrise=True)), 409) == "CAMERA_TIMES_NOT_SUPPORTED"
    hello(s.box, camera_times_v1=True)
    assert error(m.put(plan, json=minutes(at_sunrise=True)), 422) == "CAMERA_SUN_NO_LOCATION"
    place(21.9, 110.8)
    only_sun = minutes(capture_minutes=[], ai_minutes=[], at_sunrise=True, at_sunset=True)
    assert data(m.put(plan, json=only_sun))["capture_minutes"] == []
    box = shown()
    sun = box["sun"]
    assert 350 <= sun["sunrise"] <= 440 and 1060 <= sun["sunset"] <= 1165
    assert box["day_minutes"] == [sun["sunrise"], sun["sunset"]]
    # 旧网页不带这两项：留着；离手动时间不到 10 分钟时只拍手动的
    near = sun["sunset"] - 5
    saved = data(m.put(plan, json=minutes(1, capture_minutes=[near], ai_minutes=[])))
    assert (saved["at_sunrise"], saved["at_sunset"]) == (True, True)
    assert shown()["day_minutes"] == [sun["sunrise"], near]
    with owner() as c:  # 盒子取到的就是当天全部时刻
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (s.box,)).fetchone()["node_id"]
        got = c.execute("SELECT farm.camera_intake_plan(%s,%s) AS plan", (node, uuid4().hex)).fetchone()["plan"]
    assert got["schedule"]["capture_minutes"] == [sun["sunrise"], near]
    assert error(m.put(plan, json=minutes(2, capture_minutes=[], at_sunrise=False, at_sunset=False)), 422)
    data(m.put(plan, json=schedule(expected_version=2)))  # 改回整点，别挡住 160 的回退用例


def test_capture_now_reaches_the_box_once(s):
    plan, m = s.url(f"camera-boxes/{s.box}/schedule"), s.manager
    now = {"capture_now": True}
    assert s.farmer.put(plan, json=command(**now)).status_code == 403
    other = s.url(f"camera-boxes/{other_company_box()}/schedule")
    assert error(m.put(other, json=command(**now)), 404) == "RESOURCE_NOT_FOUND"
    assert error(m.put(plan, json=command(**now)), 409) == "CAMERA_CAPTURE_BOX_OFFLINE"
    hello(s.box, camera_ptz_v1=True)
    assert error(m.put(plan, json=command(**now)), 409) == "CAMERA_TIMES_NOT_SUPPORTED"
    node = hello(s.box, camera_times_v1=True)
    assert error(m.put(plan, json=command(**now)), 422) == "CAMERA_CAPTURE_NO_VIEW"
    cam = data(m.post(s.url("cameras"), json=camera(s.box)))
    data(m.post(s.url("camera-views"), json=command(camera_id=cam["camera_id"], preset_no=None,
                                                    purpose="PANORAMA", name="全景")))
    with owner() as c:  # 视角刚加，这一分钟开头还没有它
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE farm.cameras SET activated_at=activated_at-interval '1 hour' WHERE gateway_id=%s", (s.box,))
        c.execute("UPDATE farm.camera_views SET created_at=created_at-interval '1 hour' WHERE camera_id=%s",
                  (cam["camera_id"],))
    first = command(**now)
    asked = data(m.put(plan, json=first))
    assert data(m.put(plan, json=first)) == asked  # 同一命令重放，不多拍
    assert error(m.put(plan, json=command(**now)), 409) == "CAMERA_CAPTURE_TOO_SOON"
    shown = next(b for b in data(m.get(s.url("cameras")))["boxes"] if b["gateway_id"] == s.box)
    with owner() as c:
        def waiting():
            return c.execute("SELECT service_rpc.camera_plan_waiting(%s) AS w", (node,)).fetchone()["w"]

        assert waiting() is True
        sent = c.execute("SELECT farm.camera_intake_plan(%s,%s) AS p", (node, uuid4().hex)).fetchone()["p"]
        assert waiting() is False  # 盒子来取过了，不再催
    at = datetime.fromisoformat(asked["scheduled_at"])
    assert sent["schedule"]["capture_now"] == at.timestamp() and at.second == 0
    assert [r["state"] for r in shown["rounds_today"]
            if datetime.fromisoformat(r["scheduled_at"]) == at] in (["WAITING"], [])  # 正好跨到下一分钟时还没列出来
