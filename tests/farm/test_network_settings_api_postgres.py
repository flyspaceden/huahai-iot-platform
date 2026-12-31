"""盒子联网方式的后台接口：保存、再试一次、盒子页数据和记录（迁移 157）。

只在显式指定的本机审计库运行，库里要先执行过 157；接口、登录、权限都是真的，夹具见
test_box_configuration_gap_143_postgres。盒子那头直接以收图账号调库函数。"""
# ruff: noqa: F401,F811

import base64
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from insurer_scene import ins
from insurer_scene import scene as insurer_base
from psycopg.types.json import Jsonb
from test_bases_postgres import InsurerStandIn, places
from test_box_configuration_gap_143_postgres import FARM, Person, b
from test_device_operations_postgres import online
from test_gateway_network_settings_157_postgres import report
from test_pond_maps_postgres import isolated_scene, maps_scene
from test_sensor_initialization_postgres import data

from huahai_iot_farm import collection_models as cm
from huahai_iot_farm import collection_service as collection
from huahai_iot_farm import network_settings
from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView
from huahai_iot_farm.network_secret import open_sealed, seal
from huahai_iot_farm.repository import FarmError

SSID, PASSWORD = "示例果园", "synthetic-" + uuid4().hex
CODES = ["collection.read", "collection.deploy", "gateway:create"]


@pytest.fixture
def scene(insurer_base):
    """insurer_scene 的 ins 夹具按名字取 scene。"""
    return insurer_base


@pytest.fixture
def keys(tmp_path, monkeypatch):
    from scripts.network_settings_keypair import create_keypair

    private, public = tmp_path / "private.pem", tmp_path / "public.pem"
    create_keypair(private, public)
    monkeypatch.setenv(network_settings.KEY_FILE, str(public))
    return private.read_bytes(), public.read_bytes()


def path(b, gateway, tail=""):
    return f"{FARM}{b.org}/collection/gateways/{gateway}/network-settings{tail}"


def save(b, gateway, person=None, key=None, **changes):
    body = {
        "client_command_id": key or str(uuid4()), "primary": "LTE", "backup": True, "lte_apn": "",
        "wifi_ssid": SSID, "wifi_password_sealed": None, "keep_wifi_password": False, "via": "REMOTE",
        **changes,
    }  # fmt: skip
    return (person or b.boss).send("PUT", path(b, gateway), body)


def retry(b, gateway, person=None):
    return (person or b.boss).send("POST", path(b, gateway, "/retries"), {"client_command_id": str(uuid4())})


def sealed(keys, gateway):
    return base64.b64encode(seal(keys[1], UUID(gateway), PASSWORD)).decode()


def page(b, gateway, person=None):
    return data((person or b.boss).http.get(f"{FARM}{b.org}/device-board/{gateway}"))


def network_records(b, gateway, person=None):
    return [r for r in page(b, gateway, person)["records"] if r["kind"] == "NETWORK"]


def box_reports(b, gateway, **values):
    """盒子来报一次状态。"""
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
        c.execute("SET LOCAL session_replication_role=origin")
        c.execute("SET LOCAL ROLE huahai_camera_intake")
        return c.execute(
            "SELECT farm.gateway_network_exchange(%s,%s,%s)",
            ("g143-" + gateway, uuid4().hex, Jsonb(report(**values))),
        ).fetchone()[0]


def ready(b):
    """能远程改联网方式的盒子：ED2，最近一次开机报过这个能力，也来报过状态。"""
    gateway = b.add(hardware="ED2-V1")
    node = "g143-" + gateway
    with b.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute("INSERT INTO iot.sensor_control_hello_events(gateway_id,node_id,control_epoch,boot_nonce,"
                  "boot_id,capabilities,received_at) VALUES(%s,%s,1,'boot','boot',%s,clock_timestamp())",
                  (gateway, node, Jsonb({"network_switch_v1": True})))
        c.execute("INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,"
                  "boot_id,last_hello_at) VALUES(%s,%s,1,'boot','boot',now())", (gateway, node))
    box_reports(b, gateway)
    return gateway


def refused(response, code, status):
    assert response.status_code == status, response.text
    assert response.json()["error"]["reason_code"] == code


def stored(b, gateway):
    return b.sql("SELECT * FROM farm.gateway_network_settings WHERE gateway_id=%s", (gateway,))[0]


def test_save_then_view_shows_pending(b, keys):
    gateway, key = ready(b), str(uuid4())
    body = {"wifi_password_sealed": sealed(keys, gateway), "lte_apn": "cmnet"}
    saved = data(save(b, gateway, key=key, **body))
    assert set(saved) == {"support", "seal_key", "desired", "reported"}
    desired = saved["desired"]
    assert (desired["status"], desired["primary"], desired["backup"]) == ("PENDING", "LTE", True)
    assert desired["version"] == stored(b, gateway)["version"] and desired["lte_apn"] == "cmnet"
    assert saved["support"] == "READY" and desired["updated_by_name"] and saved["reported"]["link"] == "WIFI"
    assert page(b, gateway)["settings"]["network"] == saved
    # 同一条命令重发：不再存一版；内容换了不收
    assert data(save(b, gateway, key=key, **body)) == saved
    refused(save(b, gateway, key=key, **{**body, "lte_apn": "other"}), "COMMAND_PAYLOAD_CONFLICT", 409)
    # 盒子取到的就是浏览器加密的那一份
    wifi = box_reports(b, gateway)["settings"]["wifi"]
    assert open_sealed(keys[0], UUID(gateway), base64.b64decode(wifi["wifi_password_sealed"])) == PASSWORD


def test_unsupported_box_only_takes_usb_save(b, keys):
    gateway, key = b.add(), str(uuid4())
    for response in (
        save(b, gateway, key=key, wifi_password_sealed=sealed(keys, gateway)),
        save(b, gateway, backup=False, wifi_ssid=None),
        retry(b, gateway),
    ):
        refused(response, "NETWORK_SWITCH_UNSUPPORTED", 409)
        assert response.json()["error"]["message"] == "这台盒子的程序还不支持，请先升级或用 USB 改"
    for table in ("gateway_network_settings", "gateway_network_events"):
        assert b.sql(f"SELECT 1 FROM farm.{table} WHERE gateway_id=%s", (gateway,)) == []
    assert b.sql("SELECT 1 FROM farm.command_receipts WHERE client_command_id=%s", (key,)) == []
    saved = data(save(b, gateway, via="USB"))
    assert saved["support"] == "UNSUPPORTED"
    assert (saved["desired"]["via"], saved["desired"]["status"]) == ("USB", "PENDING")


def test_scrapped_box_takes_nothing(b, keys):
    gateway = ready(b)
    before = data(save(b, gateway, wifi_password_sealed=sealed(keys, gateway)))["desired"]["version"]
    body = b.command(cm.GatewayRetirement, [("GATEWAY", gateway)], occurred_at=datetime.now(UTC))
    b.run(lambda tx: collection.scrap(tx, gateway, body))
    lte_only = save(b, gateway, backup=False, wifi_ssid=None)
    for response in (lte_only, save(b, gateway, via="USB"), retry(b, gateway)):
        refused(response, "GATEWAY_REVOKED_IMMUTABLE", 409)
        assert response.json()["error"]["message"] == "盒子已经报废，不能再发设置。"
    assert stored(b, gateway)["version"] == before


def test_records_say_what_changed():
    def saved(**changes):
        return {"kind": "SAVED", "detail": {
            "version": 1, "primary": "LTE", "backup": True, "wifi_ssid_hex": SSID.encode().hex(),
            "via": "REMOTE", "retry": False, **changes}}

    def texts(*oldest_first):
        found = network_settings.event_texts([*reversed(oldest_first)])
        return [text for _, text in reversed(found)]

    other = "示例果园二".encode().hex()
    lte = {"backup": False, "wifi_ssid_hex": None}
    assert texts(saved(), saved(wifi_ssid_hex=other), saved(wifi_ssid_hex=other, retry=True),
                 saved(wifi_ssid_hex=other), saved(**lte), saved(**lte),
                 saved(primary="WIFI", via="USB")) == [
        "联网方式改为主用 4G、备用 WiFi",
        "WiFi 改为“示例果园二”",
        "让盒子再试一次：主用 4G、备用 WiFi",
        "4G 或 WiFi 设置改了",
        "联网方式改为只用 4G",
        "4G 设置改了",
        "联网方式改为主用 WiFi、备用 4G（现场插 USB 写入）",
    ]
    detail = {"at": None, "reason": "LAST_RESORT", "from": "WIFI", "to": "LTE"}
    assert texts({"kind": "SWITCHED", "detail": detail}) == ["一直连不上平台，换成 4G 再试"]


def test_without_key_only_lte_can_be_saved(b, monkeypatch):
    monkeypatch.delenv(network_settings.KEY_FILE, raising=False)
    gateway = ready(b)
    refused(save(b, gateway, wifi_password_sealed=base64.b64encode(b"\x01" * 384).decode()),
            "DEPENDENCY_NOT_READY", 503)
    saved = data(save(b, gateway, backup=False, wifi_ssid=None))
    assert saved["seal_key"] is None and saved["desired"]["status"] == "PENDING"


def test_retry_after_failure(b, keys):
    gateway = ready(b)
    refused(retry(b, gateway), "NETWORK_RETRY_UNAVAILABLE", 409)
    first = data(save(b, gateway, wifi_password_sealed=sealed(keys, gateway)))["desired"]["version"]
    box_reports(b, gateway)
    box_reports(b, gateway, rejected={"version": first, "reason": "WIFI_AUTH_FAILED"})
    failed = page(b, gateway)["settings"]["network"]["desired"]
    assert (failed["status"], failed["reason_code"]) == ("FAILED", "WIFI_AUTH_FAILED") and failed["can_retry"]
    again = data(retry(b, gateway))["desired"]
    assert again["version"] > first and (again["status"], again["can_retry"]) == ("PENDING", False)


def test_requires_gateway_create_permission(b, keys):
    gateway = ready(b)
    refused_people = [
        Person(b, unit=b.ua, codes=[c for c in CODES if c != missing], shadow=True)
        for missing in ("gateway:create", "collection.deploy")
    ]
    for person in refused_people:
        refused(save(b, gateway, person, backup=False, wifi_ssid=None), "SCOPE_FORBIDDEN", 403)
        refused(retry(b, gateway, person), "SCOPE_FORBIDDEN", 403)
    # 管别的塘的人、别的公司的盒子：当作没有
    elsewhere = Person(b, unit=b.ua2, codes=CODES, shadow=True)
    refused(save(b, gateway, elsewhere, backup=False, wifi_ssid=None), "RESOURCE_NOT_FOUND", 404)
    foreign = str(uuid4())
    with b.owner() as c:
        org, station = str(uuid4()), str(uuid4())
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'别的示例公司')", (org,))
        c.execute("INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type)"
                  " VALUES(%s,%s,%s,'别的示例基地','AQUACULTURE')",
                  (station, org, "NET-" + station))
        c.execute("INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status)"
                  " VALUES(%s,%s,%s,%s,'PENDING')", (foreign, station, "NET-" + foreign, "net-" + foreign))
    refused(save(b, foreign, backup=False, wifi_ssid=None), "RESOURCE_NOT_FOUND", 404)
    refused(retry(b, foreign), "RESOURCE_NOT_FOUND", 404)
    assert b.sql("SELECT 1 FROM farm.gateway_network_settings WHERE gateway_id=ANY(%s::uuid[])",
                 ([gateway, foreign],)) == []
    # 两样权限都有、管这口塘的人可以；他在盒子页看不到人名
    allowed, key = Person(b, unit=b.ua, codes=CODES, shadow=True), str(uuid4())
    data(save(b, gateway, allowed, key=key, backup=False, wifi_ssid=None))
    found = page(b, gateway, allowed)
    assert found["scope"] == "PONDS" and found["settings"]["network"]["desired"]["updated_by_name"] is None
    assert [r["actor_name"] for r in network_records(b, gateway, allowed)] == [None]
    # 别人又存过以后重发自己那条命令，也看不到别人的名字
    latest = data(save(b, gateway, backup=False, wifi_ssid=None, lte_apn="cmnet"))["desired"]
    assert latest["updated_by_name"]
    again = data(save(b, gateway, allowed, key=key, backup=False, wifi_ssid=None))["desired"]
    assert again == {**latest, "updated_by_name": None}


def test_insurer_is_refused(places, ins):
    InsurerStandIn(ins)  # 给这家保险公司授权
    view = InsurerView(ins.insurer["insurer_id"], (ins.pond_a,),
                       CATEGORY_PERMISSIONS["PROFILE"] | CATEGORY_PERMISSIONS["DEVICES"])
    body = network_settings.NetworkSettings(
        client_command_id=uuid4(), primary="LTE", backup=False, via="REMOTE")
    for call in (lambda tx: network_settings.save(tx, uuid4(), body),
                 lambda tx: network_settings.retry(tx, uuid4(), body)):
        for stand_in in ({}, {"insurer_view": view}):  # 直接调公司接口；保险查看的替身
            with pytest.raises(FarmError) as denied:
                ins.repository().run(ins.person, ins.org, call, **stand_in)
            assert denied.value.status == 403


def test_receipt_and_response_hold_no_plain_password(b, keys):
    gateway, key = ready(b), str(uuid4())
    secret = sealed(keys, gateway)
    response = save(b, gateway, key=key, wifi_password_sealed=secret)
    data(response)
    [receipt] = b.sql("SELECT * FROM farm.command_receipts WHERE client_command_id=%s", (key,))
    events = b.sql("SELECT detail FROM farm.gateway_network_events WHERE gateway_id=%s", (gateway,))
    shown = json.dumps(page(b, gateway), ensure_ascii=False)
    for text in (response.text, json.dumps(receipt, default=str), json.dumps(events), shown):
        assert PASSWORD not in text and secret not in text
    assert set(receipt["response"]) == {"version", "receipt_id", "replayed"}
    assert bytes(stored(b, gateway)["wifi_password_sealed"]) == base64.b64decode(secret)
    # 填错被退回的，也不把填的内容带回来
    wrong = save(b, gateway, wifi_password=PASSWORD, wifi_password_sealed=PASSWORD)
    refused(wrong, "VALIDATION_FAILED", 422)
    assert PASSWORD not in wrong.text


def test_chinese_ssid_stored_as_hex(b, keys):
    gateway = ready(b)
    for name in ("示例果园", " 示例 果园 ", "a" * 32):  # 头尾的空格也是名称的一部分
        saved = data(save(b, gateway, wifi_ssid=name, wifi_password_sealed=sealed(keys, gateway)))
        assert stored(b, gateway)["wifi_ssid_hex"] == name.encode().hex() == saved["desired"]["wifi_ssid_hex"]
    for bad in ({"wifi_ssid": "示" * 11}, {"wifi_ssid": ""}, {"wifi_ssid": None}, {"lte_apn": "a b"},
                {"wifi_password_sealed": base64.b64encode(b"\x01" * 383).decode()}):  # fmt: skip
        refused(save(b, gateway, **bad), "VALIDATION_FAILED", 422)


def test_name_changed_without_password_409(b, keys):
    gateway = ready(b)
    data(save(b, gateway, wifi_password_sealed=sealed(keys, gateway)))
    kept = data(save(b, gateway, primary="WIFI", keep_wifi_password=True))  # 名称没变，沿用
    refused(save(b, gateway, wifi_ssid="示例果园二", keep_wifi_password=True), "WIFI_PASSWORD_REQUIRED", 409)
    assert stored(b, gateway)["version"] == kept["desired"]["version"]


def test_box_detail_has_network_and_records(b, keys):
    gateway = ready(b)
    assert page(b, gateway)["settings"]["network"]["desired"] is None
    first = data(save(b, gateway, wifi_password_sealed=sealed(keys, gateway)))["desired"]["version"]
    box_reports(b, gateway)
    box_reports(b, gateway, rejected={"version": first, "reason": "WIFI_AUTH_FAILED"})
    second = data(retry(b, gateway))["desired"]["version"]
    at = {"link": "LTE", "role": "PRIMARY", "active_version": second, "signal": 23}
    box_reports(b, gateway, **at)
    down = {"at": 1798700000, "reason": "PRIMARY_DOWN", "from": "LTE", "to": "WIFI"}
    box_reports(b, gateway, **{**at, "link": "WIFI", "role": "BACKUP"}, switch_count=1, last_switch=down)
    box_reports(b, gateway, **at, switch_count=2,
                last_switch={"at": None, "reason": "PRIMARY_BACK", "from": "WIFI", "to": "LTE"})
    records = network_records(b, gateway)
    assert [r["text"] for r in records] == [
        "换回主用 4G",
        "主用 4G 断了，换到备用 WiFi",
        "盒子已换成主用 4G、备用 WiFi",
        "让盒子再试一次：主用 4G、备用 WiFi",
        "没换成：密码不对",
        "联网方式改为主用 4G、备用 WiFi",
    ]
    assert [bool(r["actor_name"]) for r in records] == [False, False, False, True, False, True]
    network = page(b, gateway)["settings"]["network"]
    assert network["seal_key"] and network["desired"]["status"] == "APPLIED"
    assert (network["reported"]["link"], network["reported"]["active_version"]) == ("LTE", second)
    assert set(network) == {"support", "seal_key", "desired", "reported"}


def test_box_detail_works_before_migration(b):
    gateway = ready(b)
    online(b, gateway)
    name = "ALTER FUNCTION farm.{}(uuid) RENAME TO {}"
    with b.owner() as c:
        c.execute(name.format("gateway_network_view", "gateway_network_view_off"))
    try:
        found = page(b, gateway)
        refused(save(b, gateway, backup=False, wifi_ssid=None), "DEPENDENCY_NOT_READY", 503)
    finally:
        with b.owner() as c:
            c.execute(name.format("gateway_network_view_off", "gateway_network_view"))
    assert found["settings"]["network"] is None and found["box"]["device_id"] == gateway
    assert [r for r in found["records"] if r["kind"] == "NETWORK"] == [] and found["records"]
