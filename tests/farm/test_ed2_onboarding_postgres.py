"""用真打出来的程序包，把一台 ED2 和一台 ED1 从登记走到上线，再给 ED2 存第一份两路配置。

只在显式指定的本机审计库运行，全程一个不提交的事务，最后整体回滚；MQTT 服务器是假的，不连接设备。
"""
# ruff: noqa: F401,F811

import base64
import hashlib
import json
import secrets
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from test_gateway_hardware_130_postgres import ED1_UNAME, ED2_UNAME, SameTransaction
from test_gateway_hardware_130_postgres import scene as hardware_scene
from test_gateway_multi_bus_131_postgres import ONE, TWO, AdminSession, bus_ids, publish_template
from test_gateway_multi_bus_131_postgres import scene as multi_bus_scene
from test_initial_gateway_onboarding_postgres import module
from test_pond_maps_postgres import isolated_scene, maps_scene

from huahai_iot.gateway_onboarding_service import (
    OnboardingProofReceiver,
    OnboardingWorker,
    PrivateDelivery,
)
from huahai_iot.mqtt_provision_worker import FileCredentialVault, MQTTProvisionWorker
from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration
from huahai_iot_admin.gateway_onboarding import OnboardingRepository, Probe
from huahai_iot_admin.sensor_config_repository import SensorConfigurationRepository

ROOT = Path(__file__).resolve().parents[2]
FIRMWARE = ROOT / "firmware/ed1_v2"
ED1_TEMPLATE, ED2_TEMPLATE = "config.example.py", "config.v2.example.py"
# ED1 用旧模板，代表线上已登记的旧包：两份模板并存时各取各的
BOXES = {
    "ED1-V2": ("2.1.6", "2.2.0", ED1_TEMPLATE, ED1_UNAME, "LTE"),
    "ED2-V1": ("0.1.1", "2.2.0-ed2", ED2_TEMPLATE, ED2_UNAME, "WIFI"),
}

# 在单独的进程里，用交付下来的程序文件和配置生成上线消息，和盒子上同一段代码
BOX_HELLO = """
import hashlib, json, sys, time
from pathlib import Path
from types import SimpleNamespace as N
box = Path(sys.argv[1])
sys.path[:0] = [str(box), str(box / "ed1/apps/candidate"), str(box / "ed1/support")]
import device_config as config
config.validate()
import application
sent = []
app = N(
    runtime=N(), clock=N(gmtime=time.gmtime, time=lambda: int(time.time())),
    capabilities={"max_devices": 16, "max_channels": 64, "app_version": config.APP_VERSION},
    last_address_request_id=None, last_address_error=None, app_slots=N(state=lambda: {"status": "HEALTHY"}),
    onboarding={"session_id": config.ONBOARDING_SESSION_ID, "install_nonce": config.ONBOARDING_INSTALL_NONCE},
    app_package_sha256=hashlib.sha256((box / "ed1/manifest.json").read_bytes()).hexdigest(),
    node_id=config.NODE_ID, control_epoch=config.CONTROL_EPOCH, app_version=config.APP_VERSION,
    control_key=bytes.fromhex(config.CONTROL_KEY_HEX), boot_id="boot-1", boot_nonce="nonce-1",
    hello_interval_ms=30000, _reported=lambda: (None, None), _deadline=lambda now, wait: now + wait,
    _publish=lambda topic, value: sent.append((topic, value)),
)
app.capabilities["app_package_sha256"] = app.app_package_sha256
application.Application._publish_hello(app, 0)
topic, hello = sent[0]
print(json.dumps([topic.decode() if isinstance(topic, bytes) else topic, hello]))
"""


class WorkerTransaction(SameTransaction):
    def rollback(self):
        pass  # 开通服务收尾时会 rollback 已提交过的连接；这里没有真提交，不能把整条用例退掉


class Broker:
    """只记得住账号和权限的假 MQTT 服务器。"""

    def __init__(self):
        self.clients, self.roles = {}, {}

    def request(self, command, *, username=None, rolename=None, **args):
        client = self.clients.get(username)
        if command == "listClients":
            return {"data": {"clients": list(self.clients)}}
        if command == "listRoles":
            return {"data": {"roles": list(self.roles)}}
        if command == "getDefaultACLAccess":
            kinds = ("publishClientSend", "publishClientReceive", "subscribe", "unsubscribe")
            return {"data": {"acls": [{"acltype": kind, "allow": False} for kind in kinds]}}
        if command == "getClient":
            return {"data": {"client": client}}
        if command == "getRole":
            return {"data": {"role": self.roles[rolename]}}
        if command == "createClient":
            self.clients[username] = {**args, "disabled": False, "roles": [], "groups": []}
        elif command == "createRole":
            self.roles[rolename] = args
        elif command == "addClientRole":
            client["roles"].append({"rolename": rolename})
        elif command == "setClientPassword":
            client["password"] = args["password"]
        else:
            client["disabled"] = {"disableClient": True, "enableClient": False}[command]
        return {}

    def verify_login(self, username, password, client_id):
        client = self.clients[username]
        assert (client["password"], client["clientid"]) == (password, client_id)


@pytest.fixture
def scene(multi_bus_scene, tmp_path):
    s = multi_bus_scene
    s.tmp = tmp_path
    for name in ("vault", "keys"):
        (tmp_path / name).mkdir(mode=0o700)
    # 和线上一样：登录用户直接授权新盒子；基地是后台新建、还没接过设备的
    s.conn.execute(
        "INSERT INTO iot.simple_device_management(singleton,enabled,reason) VALUES(true,true,'仅本地合成') "
        "ON CONFLICT(singleton) DO UPDATE SET enabled=true"
    )
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "UPDATE iot.organizations SET data_truth='FIELD_UNVERIFIED' WHERE organization_id=%s", (s.ids["org"],)
    )
    s.conn.execute(
        "UPDATE iot.stations SET source_type='ADMIN_MANAGED',data_truth='FIELD_UNVERIFIED',"
        "field_telemetry_verified=false WHERE station_id=%s",
        (s.ids["a"],),
    )
    s.conn.execute(  # 测试库没有指标数据，补一条
        "INSERT INTO iot.metric_definitions(code,name,unit,value_type,registry_status,current_version_id) "
        "VALUES(41206,'溶解氧','mg/L','NUMBER','ACTIVE',%s) ON CONFLICT DO NOTHING",
        (str(uuid4()),),
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    s.onboardings = OnboardingRepository(AdminSession(s))
    s.boxes = SensorConfigurationRepository(
        AdminSession(s),
        CapabilityProfile(max_buses=1),
        require_device_profile=True,
        require_metric_admission=True,
    )
    s.worker = lambda: WorkerTransaction(s.conn, "huahai_gateway_onboarding_worker")
    s.provisioner = MQTTProvisionWorker(
        lambda: WorkerTransaction(s.conn, "huahai_mqtt_provisioner"),
        Broker(),
        FileCredentialVault(tmp_path / "vault"),
        control_enabled=True,
    )
    s.delivery = PrivateDelivery(
        s.worker,
        mqtt_directory=tmp_path / "vault",
        control_directory=tmp_path / "keys",
        config_templates=[(FIRMWARE / name).read_text() for name in (ED1_TEMPLATE, ED2_TEMPLATE)],
    )
    return s


def python(*args):
    done = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def register(s, hardware, monkeypatch):
    """按打包、预检、登记程序、登记安装包的真实步骤走，返回安装包编号和清单。"""
    firmware, version, template, _, _ = BOXES[hardware]
    bundle, artifact = s.tmp / ("bundle-" + hardware), s.tmp / ("artifact-" + hardware)
    python(
        ROOT / "scripts/build_ed1_v2_bundle.py", bundle, "--version", version, "--target-hardware", hardware,
        "--vendor-firmware", firmware, "--config-template", template,
    )  # fmt: skip
    evidence = s.tmp / "evidence.txt"
    evidence.write_text("synthetic-local-only")
    python(
        ROOT / "scripts/prepare_sensor_app_artifact.py", "--bundle", bundle, "--review-evidence", evidence,
        "--output", artifact,
    )  # fmt: skip

    def operator():
        return SameTransaction(s.conn, "huahai_release_operator")

    release = module("ed2_release_register", ROOT / "scripts/register_sensor_app_release.py")
    monkeypatch.setattr(release, "RELEASE_LOCK_PATH", str(s.tmp / "release.lock"))
    database = s.conn.execute("SELECT current_database()").fetchone()[0]
    target = dict(dsn="", password_file="", expected_database=database, connect_factory=operator)
    confirmation = release.register_artifact(artifact, **target)["confirmation"]
    registered = release.register_artifact(artifact, **target, apply=True, confirmation=confirmation)
    assert registered["status"] == "REGISTERED" and registered["version"] == version

    install = module("ed2_install_register", ROOT / "scripts/register_gateway_install_bundle.py")
    manifest, files, _ = install.load_bundle(bundle)
    manifest["review_evidence_sha256"] = hashlib.sha256(evidence.read_bytes()).hexdigest()
    with operator() as conn:
        bundle_id = conn.execute(
            "SELECT operator_rpc.gateway_install_bundle_register(%s,%s,true)", (Jsonb(manifest), Jsonb(files))
        ).fetchone()[0]["bundle_id"]
    return bundle_id, manifest


def onboard(s, hardware, bundle_id, manifest):
    """向导建接入 → 检测 → 准备 → 开通账号 → 交付 → 盒子上线，返回盒子编号和交付的配置。"""
    firmware, version, template, uname, network = BOXES[hardware]
    state = s.onboardings.create_for_pond(
        s.ids["a"], s.ids["ua"], hardware + " 合成盒子", "", None, secrets.token_hex(32), str(uuid4())
    )

    def step(operation, **body):
        return s.onboardings.mutate(
            state["id"], state["version"], operation, body, secrets.token_hex(32), str(uuid4())
        )

    detected = Probe(
        expected_version=state["version"], hardware=hardware, vendor_firmware=firmware, uname_machine=uname,
        uid=uuid4().hex[:12], free_bytes=1572864, existing_identity=False,
    )  # fmt: skip
    state = step("probe", **detected.model_dump(mode="json", exclude={"expected_version"}))
    assert state["phase"] == "DETECTED"
    listed = {row["bundle_id"]: row for row in s.onboardings.bundles()}[bundle_id]
    assert (listed["hardware"], listed["version"], listed["network_mode"]) == (hardware, version, network)
    state = step("prepare", bundle_id=bundle_id)
    assert state["phase"] == "PROVISIONING"
    assert s.provisioner.process_once()["status"] == "APPLIED"
    worker = OnboardingWorker(s.worker, control_directory=s.tmp / "keys")
    assert worker.process_once() == {"session_id": state["id"], "phase": "INSTALL_READY"}
    state = s.onboardings.get(state["id"])
    token = secrets.token_urlsafe(32)
    state = step("delivery", delivery_token=token)
    delivered = s.delivery.deliver(state["id"], token)

    text = base64.b64decode(delivered["device_config_b64"]).decode()
    config = {}
    exec(compile(text, "device_config.py", "exec"), config)  # noqa: S102 本仓库模板生成的配置
    profile = (config["HARDWARE"], config["VENDOR_FIRMWARE"], config["APP_VERSION"])
    assert profile == (hardware, firmware, version)
    assert (config["NETWORK_MODE"], config["WIFI_SSID"], config["WIFI_PASSWORD"]) == (network, "", "")
    # 交付用的就是打包时那一份模板：指纹和包一致，检查函数也原样带着
    raw = (FIRMWARE / template).read_bytes()
    assert manifest["template_sha256"] == hashlib.sha256(raw).hexdigest()
    assert delivered["manifest"]["template_sha256"] == manifest["template_sha256"]
    assert text[text.index("def validate") :].startswith(raw.decode()[raw.decode().index("def validate") :])
    if network == "WIFI":
        with pytest.raises(ValueError, match="placeholders"):
            config["validate"]()  # WiFi 没填就不能用；由网页在电脑本机填
        text = text.replace("WIFI_SSID = ''", "WIFI_SSID = 'synthetic'")
        text = text.replace("WIFI_PASSWORD = ''", "WIFI_PASSWORD = 'synthetic-only'")

    box = s.tmp / ("box-" + hardware)
    for item in delivered["files"]:
        path = box / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(item["body_b64"]))
    (box / "device_config.py").write_text(text)
    state = step("installation-report", success=True)
    assert state["phase"] == "WAITING_DEVICE"
    topic, hello = json.loads(python("-I", "-c", BOX_HELLO, box))
    receiver = OnboardingProofReceiver(s.worker, control_directory=s.tmp / "keys")
    assert receiver.handle_hello(topic, hello) is True
    assert s.onboardings.get(state["id"])["phase"] == "READY"
    for table in ("capabilities", "baselines"):
        assert s.conn.execute(
            f"SELECT hardware,vendor_firmware FROM iot.sensor_app_gateway_{table} WHERE gateway_id=%s",
            (state["gateway_id"],),
        ).fetchone() == (hardware, firmware)
    return state["gateway_id"], config["NODE_ID"]


def first_configuration(s, node, ports):
    """每一路各一只探头，Modbus 地址都是 1。"""
    devices = []
    for port in ports:
        point = str(uuid4())
        s.conn.execute(
            "INSERT INTO iot.measurement_points(point_id,station_id,name,created_by) VALUES(%s,%s,%s,%s)",
            (point, s.ids["a"], point, s.actor),
        )
        s.conn.execute(
            "INSERT INTO farm.pond_measurement_points(point_id,organization_id,unit_id) VALUES(%s,%s,%s)",
            (point, s.ids["org"], s.ids["ua"]),
        )
        block = {"block_id": "water", "function": 3, "start": 0, "count": 1}
        output = {
            "channel_key": "oxygen", "metric_code": 41206, "unit": "mg/L", "block_id": "water",
            "register_offset": 0, "data_type": "u16", "byte_order": "AB", "scale": 0.1,
        }  # fmt: skip
        devices.append({
            "asset_id": str(uuid4()), "point_id": point, "bus_id": port, "modbus_address": 1,
            "template": {"template_id": "ed2-synthetic", "version": 1, "source_ref": "仅本地合成协议",
                         "blocks": [block], "outputs": [output]},
            "channels": [{"channel_id": str(uuid4()), "channel_key": "oxygen"}],
        })  # fmt: skip
    return GatewayConfiguration.model_validate(
        {"node_id": node, "buses": [{"bus_id": port} for port in ports], "devices": devices}
    )


def test_ed2_and_ed1_go_from_registration_to_online(scene, monkeypatch):
    s = scene
    bundles = {hardware: register(s, hardware, monkeypatch) for hardware in BOXES}
    assert bundles["ED2-V1"][1]["total_size"] > 131072 >= bundles["ED1-V2"][1]["total_size"]

    ed2, ed2_node = onboard(s, "ED2-V1", *bundles["ED2-V1"])
    ed1, ed1_node = onboard(s, "ED1-V2", *bundles["ED1-V2"])
    assert (bus_ids(s, ed2), bus_ids(s, ed1)) == (TWO, ONE)

    publish_template(s, first_configuration(s, ed2_node, ONE).devices[0].template)
    for gateway, node, ports in [(ed2, ed2_node, TWO), (ed1, ed1_node, ONE)]:
        desired = first_configuration(s, node, ports)
        saved = s.boxes.save(gateway, desired, 0, "first-" + gateway, unit_id=s.ids["ua"])
        assert (saved["revision"], saved["sync_status"]) == (1, "WAITING_DEVICE")
        snapshot = s.boxes.get(gateway, s.ids["ua"])
        body = json.loads(snapshot["payload"])
        assert snapshot["bus_ids"] == ports == [bus["bus_id"] for bus in body["buses"]]
        assert sorted((d["bus_id"], d["modbus_address"]) for d in body["devices"]) == [(p, 1) for p in ports]
