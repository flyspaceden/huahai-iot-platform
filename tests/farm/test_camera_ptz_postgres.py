"""调球机 Task 2：农事接口下指令、查结果、预览图权限、视角调整记录（真 HTTP + 运行账号）。

前提：本机专用测试库已执行 149。相机、视角经公司接口登记；盒子 hello、盒子回报、预览图用属主连接直接写
（产品里只有下发服务和收图函数能写）。只测主流程和权限安全。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from insurer_scene import grant, ins, scene  # noqa: F401
from people_scene import PREFIX, command, data, error, new_phone, owner
from psycopg.types.json import Jsonb
from test_camera_registry_postgres import camera, make_box
from test_camera_section_postgres import at, insert

INS = f"{PREFIX}/insurer"


@pytest.fixture
def p(ins, tmp_path):  # noqa: F811
    b = ins.s
    root = tmp_path / "camera"
    root.mkdir(mode=0o750)
    b.app.state.farm_service.camera_storage_root = root
    b.person("东平场长", "MANAGER", phone=new_phone(), scopes=[("station", ins.station)])
    b.person("东平养殖员", "FARMER", phone=new_phone(), scopes=[("station", ins.station)])
    field, box = make_field(ins, name="龙眼园"), make_box(ins.station)

    def url(path, unit=field):
        return b.path(f"/units/{unit}/{path}")

    def add(slot, kind="PTZ"):
        body = camera(box, slot_no=slot, kind=kind, lan_address=f"192.168.50.{10 + slot}")
        return data(ins.farm.post(url("cameras"), json=body))["camera_id"]

    def view(camera_id, preset=1, name="全景", **extra):
        return data(ins.farm.post(url("camera-views"), json=command(
            camera_id=camera_id, preset_no=preset, purpose="PANORAMA", name=name, **extra)))

    ptz = add(1)
    yield SimpleNamespace(
        ins=ins, s=b, root=root, field=field, box=box, url=url, add=add, view=view, ptz=ptz,
        first=view(ptz), editor=ins.farm, manager=b.client("东平场长"), farmer=b.client("东平养殖员"),
    )
    # 共用测试库：149 的用例按“全库没有待发指令、两张表为空、没有预览图资产”演练下发和回退，
    # 用完删掉本公司的预览行、预览图资产和指令（视角表只追加，留着）
    with owner() as c:
        c.execute("DELETE FROM farm.camera_ptz_previews WHERE organization_id=%s", (b.ids.org,))
        c.execute("DELETE FROM farm.media_assets WHERE organization_id=%s "
                  "AND upload_purpose='CAMERA_PREVIEW'", (b.ids.org,))
        c.execute("DELETE FROM farm.camera_ptz_commands WHERE organization_id=%s", (b.ids.org,))


def hello(box, capable=True):
    """盒子刚发过 hello；capable=False 时 hello 里没有调球机能力（旧程序）。"""
    with owner() as c:
        node = c.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (box,)).fetchone()["node_id"]
        c.execute(
            "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,"
            "boot_id,last_hello_at) VALUES(%s,%s,1,'nonce-1','boot-1',now()) "
            "ON CONFLICT (gateway_id) DO UPDATE SET last_hello_at=now()",
            (box, node),
        )
        c.execute(
            "INSERT INTO iot.sensor_control_hello_events(gateway_id,node_id,control_epoch,boot_nonce,boot_id,"
            "capabilities) VALUES(%s,%s,1,'nonce-1','boot-1',%s)",
            (box, node, Jsonb({"camera_ptz_v1": True} if capable else {})),
        )


def quiet(box):
    """盒子的 hello 过期：同一个库上跑着的下发服务不会再领走这台盒子的待发指令，
    用例读到的一直是自己写的状态。"""
    with owner() as c:
        c.execute("UPDATE iot.sensor_control_state SET last_hello_at=now()-interval '2 minutes' "
                  "WHERE gateway_id=%s", (box,))  # fmt: skip


def finish(request_id, status="OK", pan=120, tilt=-10, zoom=2):
    """模拟下发服务收到盒子回报（属主身份改状态，产品里是 camera_ptz_record）。"""
    with owner() as c:
        c.execute("SET ROLE huahai_owner")
        c.execute(
            "UPDATE farm.camera_ptz_commands SET status=%s,pan_deg=%s,tilt_deg=%s,zoom=%s,"
            "completed_at=clock_timestamp() WHERE request_id=%s",
            (status, pan, tilt, zoom, request_id),
        )


def ptz(camera_id, action="GOTO", preset=1, **extra):
    return command(camera_id=camera_id, preset_no=preset, action=action, **extra)


def count(request_id=None):
    with owner() as c:
        return c.execute(
            "SELECT count(*) AS n FROM farm.camera_ptz_commands WHERE %s::uuid IS NULL OR request_id=%s",
            (request_id, request_id),
        ).fetchone()["n"]


def test_editor_creates_goto_and_reads_it(p):
    hello(p.box)
    body = ptz(p.ptz)
    made = data(p.editor.post(p.url("camera-ptz"), json=body))
    quiet(p.box)
    assert made["request_id"] == body["client_command_id"]
    assert (made["action"], made["status"], made["error_code"], made["position"], made["preview"]) == (
        "GOTO", "PENDING", None, None, None)
    read = data(p.editor.get(p.url(f"camera-ptz/{made['request_id']}")))
    assert read == made
    assert data(p.editor.post(p.url("camera-ptz"), json=body)) == made  # 同一命令重放
    assert count(made["request_id"]) == 1
    # 只有 STEP 带方向和步子
    wrong = ptz(p.ptz, direction="LEFT", step="SMALL")
    assert error(p.editor.post(p.url("camera-ptz"), json=wrong), 422) == "VALIDATION_FAILED"
    # 到点后读到 EXPIRED（只是显示，库里不写）；不改状态时触发器不管时间列
    with owner() as c:
        c.execute("UPDATE farm.camera_ptz_commands SET created_at=now()-interval '100 seconds',"
                  "expires_at=now()-interval '10 seconds' WHERE request_id=%s", (made["request_id"],))
    assert data(p.editor.get(p.url(f"camera-ptz/{made['request_id']}")))["status"] == "EXPIRED"

    def stored():
        with owner() as c:
            return c.execute("SELECT status FROM farm.camera_ptz_commands WHERE request_id=%s",
                             (made["request_id"],)).fetchone()["status"]

    assert stored() == "PENDING"
    # 已发出的指令到点后还有 10 秒等回报：仍显示 SENT；过了宽限才显示 EXPIRED
    with owner() as c:
        c.execute("SET ROLE huahai_owner")
        c.execute("UPDATE farm.camera_ptz_commands SET status='SENT',expires_at=now()-interval '3 seconds' "
                  "WHERE request_id=%s", (made["request_id"],))
    assert data(p.editor.get(p.url(f"camera-ptz/{made['request_id']}")))["status"] == "SENT"
    with owner() as c:
        c.execute("SET ROLE huahai_owner")
        c.execute("UPDATE farm.camera_ptz_commands SET expires_at=now()-interval '11 seconds' "
                  "WHERE request_id=%s", (made["request_id"],))
    assert data(p.editor.get(p.url(f"camera-ptz/{made['request_id']}")))["status"] == "EXPIRED"
    assert stored() == "SENT"
    # 下一条指令先把到点的清成 EXPIRED，盒子不算忙
    hello(p.box)
    assert data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)))["status"] == "PENDING"
    assert stored() == "EXPIRED"
    # 盒子挪到别家公司、相机行还在：当作不在线，不是 500
    with owner() as c:
        station = c.execute(
            "INSERT INTO iot.stations(organization_id,station_code,name,station_type) "
            "SELECT organization_id,%s,'示例基地二','CROP' FROM iot.organizations "
            "WHERE organization_id<>%s AND status='ACTIVE' LIMIT 1 RETURNING station_id",
            ("CAM-" + uuid4().hex[:12], p.s.ids.org)).fetchone()["station_id"]
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        c.execute("UPDATE iot.gateways SET station_id=%s WHERE gateway_id=%s", (station, p.box))
    assert error(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)), 409) == "CAMERA_PTZ_BOX_OFFLINE"


def test_member_without_edit_or_insurer_is_refused(p):
    hello(p.box)
    grant(p.ins, [p.field], ["PROFILE", "CAMERA"])
    # 只读成员不算能不能调（不查盒子状态），编辑的人才算
    assert [v["ptz_adjust"] for v in data(p.farmer.get(p.url("cameras")))["views"]] == [None]
    assert [v["ptz_adjust"] for v in data(p.editor.get(p.url("cameras")))["views"]] == ["READY"]
    for client in (p.farmer, p.ins.client):
        body = ptz(p.ptz)
        assert client.post(p.url("camera-ptz"), json=body).status_code in (403, 404)
        assert count(body["client_command_id"]) == 0
    made = data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)))
    assert p.ins.client.get(p.url(f"camera-ptz/{made['request_id']}")).status_code in (403, 404)


def test_refuses_early_when_box_not_ready(p):
    assert error(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)), 409) == "CAMERA_PTZ_BOX_OFFLINE"
    hello(p.box, capable=False)
    assert error(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)), 409) == "CAMERA_PTZ_NOT_SUPPORTED"
    views = data(p.editor.get(p.url("cameras")))["views"]
    assert [v["ptz_adjust"] for v in views] == ["UNSUPPORTED"]


def test_second_person_is_told_occupied_and_box_busy(p):
    hello(p.box)
    other = p.add(2)
    p.view(other, name="二号全景")
    goto = data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)))
    # 同一台盒子另一台球机：盒子正忙
    assert error(p.manager.post(p.url("camera-ptz"), json=ptz(other)), 409) == "CAMERA_PTZ_BUSY"
    finish(goto["request_id"])
    # 同一台球机：被前一个人占着，区块里显示谁在调
    assert error(p.manager.post(p.url("camera-ptz"), json=ptz(p.ptz)), 409) == "CAMERA_PTZ_OCCUPIED"
    seen = {v["camera_id"]: v for v in data(p.manager.get(p.url("cameras")))["views"]}
    assert (seen[p.ptz]["ptz_adjust"], seen[p.ptz]["ptz_occupied_by"]) == ("OCCUPIED", "超管")
    assert (seen[other]["ptz_adjust"], seen[other]["ptz_occupied_by"]) == ("READY", None)
    end = data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz, "END")))
    finish(end["request_id"], pan=None, tilt=None, zoom=None)
    assert data(p.manager.post(p.url("camera-ptz"), json=ptz(p.ptz)))["status"] == "PENDING"
    with owner() as c:
        assert c.execute(
            "SELECT count(*) AS n FROM farm.camera_ptz_commands WHERE gateway_id=%s "
            "AND status IN ('PENDING','RESERVED','SENT')", (p.box,)).fetchone()["n"] == 1


def test_bullet_or_inactive_view_refused(p):
    hello(p.box)
    bullet = p.add(2, "BULLET")
    p.view(bullet, preset=None, name="枪机全景")
    assert error(p.editor.post(p.url("camera-ptz"), json=ptz(bullet)), 422) == "CAMERA_PTZ_NOT_PTZ"
    p.view(p.ptz, preset=2, name="停用位", active=False)
    for preset in (2, 3):  # 停用的视角、没登记的预置位
        refused = p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz, preset=preset))
        assert error(refused, 422) == "CAMERA_PTZ_VIEW_INVALID"
    views = {v["preset_no"]: v["ptz_adjust"] for v in data(p.editor.get(p.url("cameras")))["views"]}
    assert views == {None: None, 1: "READY", 2: None}


def test_preview_visible_only_inside_scope(p):
    hello(p.box)
    made = data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)))
    captured = datetime.now().astimezone()
    asset = insert("media_assets", "asset_id", organization_id=p.s.ids.org,
                   uploaded_by=p.s.ids.people["超管"], client_asset_id=uuid4(), content_type="image/jpeg",
                   byte_size=10, upload_state="VERIFIED", upload_purpose="CAMERA_PREVIEW")
    insert("camera_ptz_previews", "preview_id", organization_id=p.s.ids.org, gateway_id=p.box,
           request_id=made["request_id"], captured_at=captured, sha256="a" * 64, byte_size=10,
           asset_id=asset, grant_hash="b" * 64, grant_expires_at=captured + timedelta(minutes=10),
           state="DONE", width=640, height=360)
    raw = b"\xff\xd8\xff" + asset.encode()
    (p.root / asset).write_bytes(raw)
    finish(made["request_id"])
    got = data(p.editor.get(p.url(f"camera-ptz/{made['request_id']}")))
    assert got["status"] == "OK" and got["position"] == {"pan_deg": 120, "tilt_deg": -10, "zoom": 2}
    assert got["preview"]["asset_id"] == asset
    # 预览图不能拿去 AI 整理（也就不会被任务表引用、挡住 7 天清理）
    refused = p.editor.post(p.s.path("/document-jobs"),
                            json={"client_job_id": str(uuid4()), "name": "预览图", "asset_ids": [asset]})
    assert error(refused, 404) == "RESOURCE_NOT_FOUND"

    def access(client, org=None):
        path = f"{PREFIX}/organizations/{org}/media/{asset}/access-url" if org else p.s.path(
            f"/media/{asset}/access-url")
        return client.post(path, json={"purpose": "VIEW"})

    grant_ = data(access(p.farmer))  # 本基地只读成员也能看
    assert p.farmer.get(grant_["url"], headers=grant_["headers"]).content == raw
    p.s.person("只管塘的人", "MANAGER", phone=new_phone(), scopes=[("unit", p.ins.pond_a)])
    assert error(access(p.s.client("只管塘的人")), 404) == "RESOURCE_NOT_FOUND"
    # 别家公司的人
    org = uuid4()
    with owner() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'示例果园二')", (org,))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    mine, p.s.ids.org = p.s.ids.org, org
    p.s.person("别家负责人", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    stranger = p.s.client("别家负责人")
    p.s.ids.org = mine
    assert error(access(stranger, org), 404) == "RESOURCE_NOT_FOUND"
    assert access(stranger).status_code in (403, 404)
    # 保险公司开了摄像头照片也拿不到预览图
    grant(p.ins, [p.field], ["PROFILE", "CAMERA"])
    assert p.ins.client.post(f"{INS}/units/{p.field}/media/{asset}/access").status_code == 404


def test_photos_carry_adjustments(p):
    hello(p.box)
    goto = data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz)))
    finish(goto["request_id"], pan=100, tilt=-5, zoom=1)
    save = data(p.editor.post(p.url("camera-ptz"), json=ptz(p.ptz, "SAVE")))
    finish(save["request_id"], pan=130, tilt=-12, zoom=3)
    with owner() as c:
        new_view = c.execute("SELECT farm._camera_ptz_saved(%s) AS v", (save["request_id"],)).fetchone()["v"]
    old = insert("camera_photos", "photo_id", organization_id=p.s.ids.org, gateway_id=p.box, camera_id=p.ptz,
                 view_id=p.first["view_id"], unit_id=p.field, kind="INTRUSION", captured_at=at(7),
                 asset_id=insert("media_assets", "asset_id", organization_id=p.s.ids.org,
                                 uploaded_by=p.s.ids.people["超管"], client_asset_id=uuid4(),
                                 content_type="image/jpeg", byte_size=10, upload_state="VERIFIED",
                                 upload_purpose="CAMERA_PHOTO"),
                 sha256="a" * 64, width=640, height=360)
    page = data(p.editor.get(p.url("camera-photos"), params={"camera_id": p.ptz, "preset_no": 1}))
    assert [(x["photo_id"], x["view_id"]) for x in page["items"]] == [(old, p.first["view_id"])]
    (adjusted,) = page["adjustments"]
    assert adjusted["view_id"] == str(new_view) and adjusted["adjusted_by"] == "超管"
    assert adjusted["position"] == {"pan_deg": 130, "tilt_deg": -12, "zoom": 3}
    assert adjusted["before"] == {"pan_deg": 100, "tilt_deg": -5, "zoom": 1}
    (view,) = data(p.editor.get(p.url("cameras")))["views"]
    assert view["view_id"] == str(new_view) and view["adjusted_at"] == adjusted["adjusted_at"]
    assert adjusted["view_ids"] == [str(new_view)]
    # 调整后改名（加一个不带方向的新版本）：“方向最后调整”和分隔线都还在
    renamed = p.view(p.ptz, name="全景改名")["view_id"]
    (view,) = data(p.editor.get(p.url("cameras")))["views"]
    assert (view["view_id"], view["adjusted_at"]) == (renamed, adjusted["adjusted_at"])
    page = data(p.editor.get(p.url("camera-photos"), params={"camera_id": p.ptz, "preset_no": 1}))
    (adjusted,) = page["adjustments"]
    assert adjusted["view_id"] == str(new_view) and adjusted["view_ids"] == [str(new_view), renamed]
