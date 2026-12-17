"""147：取消后重装的盒子收得到设置、单台盒子出错不连累下发服务、丢掉的消息有日志、命令序号空一个、机身编号、执行和回退。

只在显式指定的本机审计库运行；全程一个不提交的事务，MQTT 服务器是假的。下发这一段用线上同一份服务代码。
"""
# ruff: noqa: F401,F811

import json
import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_collection_postgres import collection_scene
from test_ed2_onboarding_postgres import hardware_scene, multi_bus_scene, python, register
from test_ed2_onboarding_postgres import scene as onboarding_scene
from test_gateway_hardware_130_postgres import NEXT, SameTransaction, as_admin, run_file
from test_gateway_restart_138_postgres import (
    BOX_HELLO,
    cleanup,
    deliver,
    detect,
    expire,
    half_installed,
    install,
    reload,
    restart,
    scene,
    start,
    step,
)
from test_pond_maps_postgres import isolated_scene, maps_scene

from huahai_iot.config_control_service import ControlHandler
from huahai_iot.config_dispatch import ConfigDispatchService, GatewayHello
from huahai_iot.gateway_onboarding_service import OnboardingProofReceiver
from huahai_iot.sensor_address_service import AddressControlService
from huahai_iot.sensor_diagnostic_service import DiagnosticControlService
from huahai_iot_admin.app_release_repository import AppReleaseRepository
from huahai_iot_admin.config_dispatch_repository import ConfigDispatchRepository
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.sensor_address_repository import ControlAddressRepository
from huahai_iot_admin.sensor_diagnostic_repository import ControlDiagnosticRepository

UP = NEXT / "147_box_reinstall_control.sql"
DOWN = NEXT / "rollback/147_box_reinstall_control_down.sql"
PREFLIGHT = NEXT.parents[2] / "scripts/release/checks/device_redesign_preflight.sql"
DISPATCH_OWNER, READ_OWNER = "huahai_config_dispatch_owner", "huahai_farm_iot_read_owner"
HASH = "a" * 64
# 程序放行、数据库嫌长的能力登记：1e300 在库里展开成三百位数字
OVERSIZED = {f"k{number}": 1e300 for number in range(20)}


class Connection(SameTransaction):
    """下发服务的一条连接：每次调用一个保存点，数据库报错只退这一次。"""

    def __init__(self, conn):
        super().__init__(conn, "huahai_config_dispatch")

    def __enter__(self):
        self.point = self.conn.transaction()
        self.point.__enter__()
        return super().__enter__()

    def __exit__(self, kind, *rest):
        super().__exit__(kind, *rest)
        return self.point.__exit__(kind, *rest)


@pytest.fixture
def control(scene):
    s = scene

    def connect():
        return Connection(s.conn)

    s.connect, s.sent = connect, []
    publisher = SimpleNamespace(
        publish=lambda topic, raw, **_: s.sent.append((topic, json.loads(raw))) or True)
    keys = SimpleNamespace(get_control_key=lambda _: b"isolated-control-key-material-32!")
    s.dispatch = ConfigDispatchRepository(connect)
    s.diagnostics = DiagnosticControlService(ControlDiagnosticRepository(connect), keys, publisher)
    s.addresses = AddressControlService(ControlAddressRepository(connect), keys, publisher)
    s.handler = ControlHandler(
        ConfigDispatchService(s.dispatch, key_vault=keys, publisher=publisher),
        diagnostic_service=s.diagnostics, address_service=s.addresses,
        onboarding_service=OnboardingProofReceiver(s.worker, control_directory=s.tmp / "keys"),
    )  # fmt: skip
    return s


def send(s, topic, body):
    s.handler.process(SimpleNamespace(topic=topic, payload=json.dumps(body).encode(), qos=1, retain=False))


def hello(s, node, epoch, nonce="nonce-1", boot="boot-1", **capabilities):
    send(s, f"huahai/control/v1/devices/{node}/hello", {
        "node": node, "epoch": epoch, "boot_nonce": nonce, "boot_id": boot,
        "reported_revision": None, "reported_hash": None, "capabilities": capabilities,
    })


def state(s, gateway):
    return s.conn.execute(
        "SELECT control_epoch,current_boot_nonce,next_seq,last_ack_seq FROM iot.sensor_control_state "
        "WHERE gateway_id=%s", (gateway,)
    ).fetchone()


def node_of(s, gateway):
    return s.conn.execute("SELECT node_id FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]


def ask_read(s, gateway):
    """放一条“当场读一次”，跳过后台那边的前提检查。"""
    request = str(uuid4())
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "INSERT INTO iot.sensor_diagnostic_reads(request_id,gateway_id,node_id,requested_by,bus_id,address,"
        "function_code,start_register,register_count,expires_at) "
        "SELECT %s,gateway_id,node_id,%s,'rs485-1',5,3,0,4,clock_timestamp()+interval '60 seconds' "
        "FROM iot.gateways WHERE gateway_id=%s", (request, s.actor, gateway))
    s.conn.execute("SET LOCAL session_replication_role=origin")
    return request


def read_result(s, request, envelope, **changes):
    return {
        "schema": "HH-DIAGNOSTIC-RESULT-v1", "node": envelope["node"], "epoch": envelope["epoch"],
        "nonce": envelope["nonce"], "boot_id": "boot-1", "seq": envelope["seq"], "request_id": request,
        "payload_sha256": envelope["payload_sha256"], "status": "OK",
        "raw_frame_hex": "05030803e80117006800331ce7", "error_code": None,
        "observed_at_ms": int(time.time() * 1000), **changes,
    }


def answered(s, request):
    return s.conn.execute(
        "SELECT status FROM iot.sensor_diagnostic_reads WHERE request_id=%s", (request,)).fetchone()[0]


def reinstalled(s, bundle, old):
    """取消 → 收尾 → 另一个人重新开始 → 又写进盒子，盒子还没联系。"""
    step(s, old, "cancel")
    assert cleanup(s)["phase"] == "CLOSED"
    new = restart(s, s.second, old)
    return deliver(s, install(s, detect(s, new, previous=old["id"]), bundle), "box-second")


def power_on(s, box):
    topic, body = json.loads(python("-I", "-c", BOX_HELLO, box))
    send(s, topic, body)


@pytest.mark.parametrize("greeted", [False, True])
def test_reinstalled_box_gets_in_with_its_new_round(control, monkeypatch, greeted):
    s = control
    bundle, (old, _) = half_installed(s, monkeypatch)
    gateway, node = old["gateway_id"], node_of(s, old["gateway_id"])
    if greeted:
        hello(s, node, 1, "old-nonce", diagnostic_read_v1=True)
        unfinished = ask_read(s, gateway)
        assert s.diagnostics.dispatch_one() is True
        s.conn.execute("UPDATE iot.sensor_control_state SET last_ack_seq=9 WHERE gateway_id=%s", (gateway,))
        before = state(s, gateway)
    new, box = reinstalled(s, bundle, old)
    power_on(s, box)
    assert reload(s, new)["phase"] == "READY"
    epoch, nonce, next_seq, last_ack = state(s, gateway)
    assert (epoch, nonce, last_ack) == (2, "nonce-1", -1)
    assert next_seq == (before[2] if greeted else 1)  # 命令序号不回退

    # 旧轮次没等到结果的那条到点作废，不挡新轮次的命令；旧轮次的消息不再算数
    if greeted:
        s.conn.execute("UPDATE iot.sensor_diagnostic_reads SET status='EXPIRED' WHERE request_id=%s", (unfinished,))
    hello(s, node, 2, diagnostic_read_v1=True)
    request = ask_read(s, gateway)
    assert s.diagnostics.dispatch_one() is True
    envelope = s.sent[-1][1]["envelope"]
    assert envelope["epoch"] == 2
    hello(s, node, 1, "stale-nonce")
    assert state(s, gateway)[:2] == (2, "nonce-1")
    send(s, f"huahai/control/v1/devices/{node}/diagnostic", read_result(s, request, envelope))
    assert answered(s, request) == "OK"


def test_only_the_latest_live_installation_can_raise_the_round(control, monkeypatch):
    s = control
    bundle, (old, _) = half_installed(s, monkeypatch)
    gateway, node = old["gateway_id"], node_of(s, old["gateway_id"])

    def attempt(epoch, name=node):
        return s.dispatch.register_hello(GatewayHello.from_mapping({
            "node": name, "epoch": epoch, "boot_nonce": "n", "boot_id": "b",
            "reported_revision": None, "reported_hash": None, "capabilities": {}}))

    def denied(epoch, name=node):
        before = state(s, gateway)
        with pytest.raises(MetadataRepositoryError) as caught:
            attempt(epoch, name)
        assert (caught.value.status_code, caught.value.reason_code) == (403, "DEVICE_NOT_ADMITTED")
        assert gateway not in str(caught.value.__cause__) and node not in str(caught.value.__cause__)
        assert state(s, gateway) == before

    denied(0)
    denied(2)
    assert attempt(1).control_epoch == 1
    denied(2)  # 平台没登记过第 2 次安装
    denied(0)
    new, _ = reinstalled(s, bundle, old)
    denied(1)  # 已经有更新的有效安装，旧轮次不再算数
    denied(3)
    denied(2, "hw138-someone-else")
    s.conn.execute("SET LOCAL session_replication_role=replica")
    for change in ("expires_at=now()-interval '1 minute'", "phase='CANCELLED'", "phase='EXPIRED'",
                   "phase='CANCEL_PENDING'"):
        s.conn.execute("SAVEPOINT change")
        s.conn.execute(f"UPDATE iot.gateway_onboardings SET {change} WHERE id=%s", (new["id"],))
        denied(2)
        s.conn.execute("ROLLBACK TO SAVEPOINT change")
    assert attempt(2).control_epoch == 2
    denied(1)
    # 装好以后会话的期限早就过了，盒子重启照常进来
    s.conn.execute(
        "UPDATE iot.gateway_onboardings SET phase='READY',ready_at=now(),expires_at=now()-interval '1 day' "
        "WHERE id=%s", (new["id"],))
    s.conn.execute("DELETE FROM iot.sensor_control_state WHERE gateway_id=%s", (gateway,))
    assert attempt(2).control_epoch == 2
    # 没有安装记录的老盒子：第一次只认 1
    s.conn.execute("UPDATE iot.gateway_onboardings SET gateway_id=%s WHERE gateway_id=%s", (str(uuid4()), gateway))
    s.conn.execute("DELETE FROM iot.sensor_control_state WHERE gateway_id=%s", (gateway,))
    denied(2)
    assert attempt(1).control_epoch == 1


def test_one_bad_box_never_stops_the_dispatch_service(control, monkeypatch):
    """线上的下发服务遇到 503 就整个退出。下面每一条都只是一台盒子自己的问题，process 不能抛。"""
    s = control
    _, (old, _) = half_installed(s, monkeypatch)
    gateway, node = old["gateway_id"], node_of(s, old["gateway_id"])
    base = f"huahai/control/v1/devices/{node}/"
    hello(s, node, 7)  # 轮次不对
    hello(s, node, 1, diagnostic_read_v1=True, **OVERSIZED)  # 内容超长
    hello(s, node, 1, diagnostic_read_v1=True)
    assert state(s, gateway)[0] == 1
    send(s, base + "ack", {  # 错误码带小写：程序放行，数据库不认
        "node": node, "epoch": 1, "seq": 1, "ack_seq": 1, "nonce": "nonce-1", "boot_id": "boot-1", "revision": 1,
        "payload_sha256": HASH, "status": "REJECTED", "error_code": "bad_config"})

    request = ask_read(s, gateway)
    assert s.diagnostics.dispatch_one() is True
    envelope = s.sent[-1][1]["envelope"]
    send(s, base + "diagnostic", read_result(s, request, envelope, observed_at_ms=1))  # 盒子时钟不对
    assert answered(s, request) == "SENT"
    hello(s, node, 1, "nonce-2", "boot-2", diagnostic_read_v1=True)
    send(s, base + "diagnostic", read_result(s, request, envelope))  # 盒子重启前的结果
    assert answered(s, request) == "SENT"

    # 凭据失效后还连着的盒子
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "UPDATE iot.mqtt_identities SET expires_at=now()-interval '1 minute' WHERE gateway_id=%s", (gateway,))
    hello(s, node, 1)
    send(s, base + "diagnostic", read_result(s, request, envelope))
    with s.connect() as conn:
        assert conn.execute(
            "SELECT service_rpc.sensor_address_change_for_result(%s,%s)", (str(uuid4()), node)).fetchone() == (None,)
        assert conn.execute(
            "SELECT service_rpc.sensor_diagnostic_record(%s,%s,1,'n','b',1,%s,'OK','',NULL,1),"
            "service_rpc.sensor_address_change_record(%s,%s,1,'n','b',1,%s,'FAILED',NULL,NULL,NULL,NULL,false,'X',1)",
            (request, node, HASH, str(uuid4()), node, HASH)).fetchone() == (False, False)
    releases = AppReleaseRepository(None, connect_factory=s.connect)
    with pytest.raises(MetadataRepositoryError) as caught:
        releases._service_rpc(
            "SELECT service_rpc.sensor_app_record_ack(%s,1,1,1,'n','b','2.2.0',%s,'A','RECEIVED','UNKNOWN',NULL,NULL)",
            (node, HASH))
    assert caught.value.status_code == 409


def test_every_dropped_message_is_logged_with_reason_and_box(control, monkeypatch):
    s = control
    bundle, (old, _) = half_installed(s, monkeypatch)
    gateway, node = old["gateway_id"], node_of(s, old["gateway_id"])
    base = f"huahai/control/v1/devices/{node}/"
    logs = []
    s.conn.add_notice_handler(lambda note: logs.append((note.severity_nonlocalized, note.message_primary)))
    s.conn.execute("SET LOCAL client_min_messages=log")

    def logged(box=gateway):
        lines = [text for severity, text in logs if severity == "LOG" and text.startswith("HUAI_CONTROL_DROP")]
        logs.clear()
        for text in lines:
            assert text.endswith(f" gateway_id={box}")
            assert not any(secret in text for secret in (node, s.uid, "nonce", "boot-", HASH))
        return [text.split()[1].removeprefix("reason=") for text in lines]

    def ack(**changes):
        send(s, base + "ack", {
            "node": node, "epoch": 1, "seq": 1, "ack_seq": 1, "nonce": "nonce-1", "boot_id": "boot-1",
            "revision": 1, "payload_sha256": HASH, "status": "RECEIVED", "error_code": None, **changes})

    def asked():
        request = ask_read(s, gateway)
        assert s.diagnostics.dispatch_one() is True
        return request, s.sent[-1][1]["envelope"]

    def result(request, envelope, **changes):
        send(s, base + "diagnostic", read_result(s, request, envelope, **changes))

    def change_address():
        """一条发出去的改地址，直接写成已发送。"""
        request = str(uuid4())
        s.conn.execute("SET LOCAL session_replication_role=replica")
        s.conn.execute(
            "INSERT INTO iot.sensor_address_changes(request_id,gateway_id,node_id,requested_by,bus_id,profile_id,"
            "old_address,new_address,isolation_confirmed,config_revision,expires_at,status,control_epoch,"
            "control_nonce,boot_id,control_seq,payload_hash) VALUES(%s,%s,%s,%s,'rs485-1','LD758C_ID_0064_V1',1,3,"
            "true,1,clock_timestamp()+interval '60 seconds','SENT',1,'nonce-1','boot-1',50,%s)",
            (request, gateway, node, s.actor, HASH))
        s.conn.execute("SET LOCAL session_replication_role=origin")
        return request

    def address_result(request, observed, seq=50):
        with s.connect() as conn:
            assert conn.execute(
                "SELECT service_rpc.sensor_address_change_record(%s,%s,1,'nonce-1','boot-1',%s,%s,'FAILED',"
                "NULL,NULL,NULL,NULL,false,'X',%s)", (request, node, seq, HASH, observed)).fetchone() == (False,)

    # 正常的招呼、回执和结果一句都不记
    hello(s, node, 1, diagnostic_read_v1=True)
    ack()
    request, envelope = asked()
    result(request, envelope)
    assert answered(s, request) == "OK" and logged() == []

    result(request, envelope)  # 又送来一次
    assert logged() == ["RESULT_NOT_WAITING"]
    hello(s, node, 7)
    assert logged() == ["CONTROL_EPOCH_MISMATCH"]
    hello(s, node, 1, diagnostic_read_v1=True, **OVERSIZED)
    assert logged() == ["HELLO_INVALID"]
    ack(status="REJECTED", error_code="bad_config")
    assert logged() == ["ACK_INVALID"]

    now = int(time.time() * 1000)
    request, envelope = asked()
    result(request, envelope, observed_at_ms=now - 20_000)
    assert logged() == ["BOX_CLOCK_WRONG"]
    with s.connect() as conn:  # 序号对不上
        conn.execute(
            "SELECT service_rpc.sensor_diagnostic_record(%s,%s,1,'nonce-1','boot-1',999,%s,'OK','',NULL,%s)",
            (request, node, envelope["payload_sha256"], now))
    assert logged() == ["RESULT_INVALID"]
    change = change_address()
    address_result(change, now - 20_000)
    address_result(change, now, seq=999)
    assert logged() == ["BOX_CLOCK_WRONG", "RESULT_INVALID"]
    hello(s, node, 1, "nonce-2", "boot-2", diagnostic_read_v1=True)
    result(request, envelope)
    address_result(change, now)
    assert logged() == ["BOX_RESTARTED", "BOX_RESTARTED"]
    s.conn.execute("SET LOCAL session_replication_role=replica")
    for table in ("sensor_diagnostic_reads", "sensor_address_changes"):
        s.conn.execute(
            f"UPDATE iot.{table} SET created_at=created_at-interval '3 minutes',"
            "expires_at=expires_at-interval '3 minutes' WHERE gateway_id=%s", (gateway,))
    result(request, envelope, observed_at_ms=now - 150_000)  # 读得及时，送到晚了
    address_result(change, now)
    assert logged() == ["RESULT_LATE", "RESULT_LATE"]
    with s.connect() as conn:
        conn.execute("SELECT service_rpc.sensor_address_change_for_result(%s,%s)", (str(uuid4()), node))
    assert logged() == ["RESULT_NOT_WAITING"]

    s.conn.execute("UPDATE iot.sensor_control_state SET node_id='other' WHERE gateway_id=%s", (gateway,))
    hello(s, node, 1)
    assert logged() == ["CONTROL_NODE_MISMATCH"]

    # 凭据失效以后还在发
    s.conn.execute(
        "UPDATE iot.mqtt_identities SET expires_at=now()-interval '1 minute' WHERE gateway_id=%s", (gateway,))
    hello(s, node, 1)
    ack()
    result(request, envelope)
    with s.connect() as conn:
        conn.execute("SELECT service_rpc.sensor_address_change_for_result(%s,%s)", (str(uuid4()), node))
    with s.connect() as conn:
        conn.execute(
            "SELECT service_rpc.sensor_diagnostic_record(%s,%s,1,'n','b',1,%s,'OK','',NULL,1)", (request, node, HASH))
    address_result(change, now)
    releases = AppReleaseRepository(None, connect_factory=s.connect)
    with pytest.raises(MetadataRepositoryError):
        releases._service_rpc(
            "SELECT service_rpc.sensor_app_record_ack(%s,1,1,1,'n','b','2.2.0',%s,'A','RECEIVED','UNKNOWN',NULL,NULL)",
            (node, HASH))
    assert logged() == ["IDENTITY_NOT_ACTIVE"] * 7
    # 平台没登记过的
    with pytest.raises(MetadataRepositoryError):
        s.dispatch.register_hello(GatewayHello.from_mapping({
            "node": "hw147-nobody", "epoch": 1, "boot_nonce": "n", "boot_id": "b",
            "reported_revision": None, "reported_hash": None, "capabilities": {}}))
    assert logged("unknown") == ["IDENTITY_NOT_ACTIVE"]


def test_database_failure_still_stops_the_service(control, monkeypatch):
    s = control
    _, (old, _) = half_installed(s, monkeypatch)
    node = node_of(s, old["gateway_id"])
    s.conn.execute("REVOKE EXECUTE ON FUNCTION service_rpc.sensor_control_register_hello"
                   "(text,bigint,text,text,bigint,text,jsonb) FROM huahai_config_dispatch")
    with pytest.raises(MetadataRepositoryError) as caught:
        hello(s, node, 1)
    assert caught.value.status_code == 503


def test_reads_and_address_changes_skip_one_number(control, monkeypatch):
    s = control
    _, (old, _) = half_installed(s, monkeypatch)
    gateway, node = old["gateway_id"], node_of(s, old["gateway_id"])
    hello(s, node, 1, diagnostic_read_v1=True, address_change_v1=True)
    numbers = []
    for _ in range(3):
        request, following = ask_read(s, gateway), state(s, gateway)[2]
        assert s.diagnostics.dispatch_one() is True
        envelope = s.sent[-1][1]["envelope"]
        numbers.append(envelope["seq"])
        assert (envelope["seq"], state(s, gateway)[2]) == (following + 1, following + 2)
        send(s, f"huahai/control/v1/devices/{node}/diagnostic", read_result(s, request, envelope))
        assert answered(s, request) == "OK"
    assert numbers == [2, 4, 6]
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "INSERT INTO iot.sensor_configuration_state(gateway_id,desired_revision,reported_revision,sync_status) "
        "VALUES(%s,1,1,'APPLIED') ON CONFLICT(gateway_id) DO UPDATE SET desired_revision=1,reported_revision=1,"
        "sync_status='APPLIED'", (gateway,))
    s.conn.execute(
        "INSERT INTO iot.sensor_address_changes(request_id,gateway_id,node_id,requested_by,bus_id,profile_id,"
        "old_address,new_address,isolation_confirmed,config_revision,expires_at) "
        "VALUES(%s,%s,%s,%s,'rs485-1','LD758C_ID_0064_V1',1,3,true,1,clock_timestamp()+interval '60 seconds')",
        (str(uuid4()), gateway, node, s.actor))
    assert s.addresses.dispatch_one() is True
    assert (s.sent[-1][1]["envelope"]["seq"], state(s, gateway)[2]) == (8, 9)

    last = 2**63 - 1
    for number, allowed in ((last - 2, True), (last - 1, False)):
        s.conn.execute("UPDATE iot.sensor_control_state SET next_seq=%s WHERE gateway_id=%s", (number, gateway))
        ask_read(s, gateway)
        if allowed:
            assert s.diagnostics.dispatch_one() is True and state(s, gateway)[2] == last
            s.conn.execute("UPDATE iot.sensor_diagnostic_reads SET status='EXPIRED' WHERE gateway_id=%s", (gateway,))
        else:
            with pytest.raises(MetadataRepositoryError):
                s.diagnostics.dispatch_one()


def test_shown_serial_is_what_the_box_reported_unless_corrected(control, monkeypatch):
    s = control
    bundle, (old, _) = half_installed(s, monkeypatch)
    gateway = old["gateway_id"]
    s.conn.execute("SELECT set_config('farm.organization_id',%s,true)", (s.ids["org"],))

    def shown():
        farm = s.conn.execute("SELECT serial_no FROM farm.device_box_facts(ARRAY[%s]::uuid[])", (gateway,)).fetchone()
        platform = s.conn.execute(
            "SELECT serial_no FROM farm.platform_gateway_facts(NULL,NULL,false,interval '1 hour',NULL,10,%s)",
            (gateway,)).fetchone()
        assert farm == platform
        return farm[0]

    def found(text):
        return s.conn.execute(
            "SELECT count(*) FROM farm.platform_gateway_facts(%s,NULL,false,interval '1 hour',NULL,10,%s)",
            (text, gateway)).fetchone()[0]

    stored = s.conn.execute("SELECT serial_no FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]
    assert stored.startswith("platform:")
    assert shown() is None and found("platform:") == 0  # 还没装好
    _, box = reinstalled(s, bundle, old)
    power_on(s, box)
    assert shown() == s.uid and found(s.uid[2:8].upper()) == 1 and found("platform:") == 0
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute("UPDATE iot.gateways SET serial_no='SN-贴纸' WHERE gateway_id=%s", (gateway,))
    assert shown() == "SN-贴纸" and found("SN-贴") == 1


def attributes(s):
    """改过的函数除了正文以外的一切，和两张表上给了谁什么。"""
    return s.conn.execute(
        "SELECT (SELECT array_agg(ARRAY[p.oid::regprocedure::text,p.proowner::regrole::text,p.prosecdef::text,"
        "  p.proconfig::text,p.proacl::text] ORDER BY p.oid::regprocedure::text) FROM pg_proc p "
        "  JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='service_rpc' AND p.proname<>'log_control_drop' "
        "  OR p.proname IN('device_box_facts','platform_gateway_facts')),"
        " (SELECT md5(string_agg(p.prosrc,'' ORDER BY p.oid::regprocedure::text)) FROM pg_proc p "
        "  JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='service_rpc' "
        "  OR p.proname IN('device_box_facts','platform_gateway_facts')),"
        " (SELECT array_agg(a.attrelid::regclass||'.'||a.attname||' '||a.attacl::text ORDER BY a.attrelid::regclass::text,"
        "  a.attname) FROM pg_attribute a WHERE a.attrelid IN('iot.gateway_onboardings'::regclass,"
        "  'iot.sensor_control_state'::regclass) AND a.attacl IS NOT NULL),"
        " (SELECT array_agg(policyname||roles::text||cmd||qual ORDER BY policyname) FROM pg_policies "
        "  WHERE tablename='gateway_onboardings'),farm._history_contract_hash()"
    ).fetchone()


def redo(s, path):
    s.conn.execute("DROP TABLE IF EXISTS _m147_contract")  # 正式执行时随提交消失
    run_file(s, path)


def test_rollback_waits_for_reinstalled_boxes(control, monkeypatch):
    """退了 147，这种盒子一联系下发服务就会退出，所以要等它联系上或收完尾。"""
    s = control
    bundle, (old, _) = half_installed(s, monkeypatch)
    gateway = old["gateway_id"]
    code = s.conn.execute("SELECT gateway_code FROM iot.gateways WHERE gateway_id=%s", (gateway,)).fetchone()[0]

    def rollback():
        try:
            with s.conn.transaction(force_rollback=True):
                redo(s, DOWN)
        except psycopg.Error as error:
            return error.diag
        return None

    def listed():
        text = PREFLIGHT.read_text(encoding="utf-8").split("'== 18.", 1)[1].split("\nSELECT ", 1)[1]
        return [row[0] for row in s.conn.execute("SELECT " + text.split(";", 1)[0]).fetchall()]

    hello(s, node_of(s, gateway), 1)
    assert rollback() is None and code not in listed()  # 第一次装到一半的不受影响
    new, box = reinstalled(s, bundle, old)
    s.conn.execute("SET LOCAL session_replication_role=replica")
    for phase in (None, "READY", "CANCEL_PENDING"):  # CANCEL_PENDING 时凭据还没停，盒子还连得上
        with s.conn.transaction(force_rollback=True):
            if phase:
                s.conn.execute("UPDATE iot.gateway_onboardings SET phase=%s WHERE id=%s", (phase, new["id"]))
            blocked = rollback()
            assert blocked.sqlstate == "55000" and code in listed()
            assert "147 回退被拒绝" in blocked.message_primary
            assert f"{code}（登记第 2 轮，平台现在认第 1 轮" in blocked.message_primary
            assert "装完再退" in blocked.message_hint and "取消安装" in blocked.message_hint
    with s.conn.transaction(force_rollback=True):
        s.conn.execute("DELETE FROM iot.sensor_control_state WHERE gateway_id=%s", (gateway,))
        assert f"{code}（登记第 2 轮，平台还没认过它" in rollback().message_primary
    for phase in ("CANCELLED", "EXPIRED"):
        with s.conn.transaction(force_rollback=True):
            s.conn.execute("UPDATE iot.gateway_onboardings SET phase=%s WHERE id=%s", (phase, new["id"]))
            assert rollback() is None and code not in listed()
    s.conn.execute("SET LOCAL session_replication_role=origin")
    power_on(s, box)
    assert rollback() is None and code not in listed()


def test_apply_reapply_and_rollback(control):
    s = control
    applied = attributes(s)
    redo(s, UP)
    assert attributes(s) == applied
    assert s.conn.execute(
        "SELECT array_agg(a.attname::text ORDER BY a.attname) FILTER (WHERE has_column_privilege(%s,a.attrelid,a.attnum,'SELECT')),"
        "bool_or(has_column_privilege(%s,a.attrelid,a.attnum,'INSERT,UPDATE')) FROM pg_attribute a "
        "WHERE a.attrelid='iot.gateway_onboardings'::regclass AND a.attnum>0 AND NOT a.attisdropped",
        (DISPATCH_OWNER, DISPATCH_OWNER),
    ).fetchone() == (["control_epoch", "created_at", "expires_at", "gateway_id", "phase", "ready_at"], False)
    assert s.conn.execute(
        "SELECT p.proowner::regrole::text,p.proconfig,p.proacl::text FROM pg_proc p WHERE p.proname='gateway_shown_serial'"
    ).fetchone() == (READ_OWNER, ["search_path=pg_catalog"], f"{{{READ_OWNER}=X/{READ_OWNER}}}")

    assert s.conn.execute(
        "SELECT p.proowner::regrole::text,p.prosecdef,p.proacl::text FROM pg_proc p WHERE p.proname='log_control_drop'"
    ).fetchone() == (DISPATCH_OWNER, False, f"{{{DISPATCH_OWNER}=X/{DISPATCH_OWNER}}}")

    redo(s, DOWN)
    assert s.conn.execute("SELECT count(*) FROM pg_proc WHERE proname='log_control_drop'").fetchone() == (0,)
    bare = attributes(s)
    assert bare[0] == applied[0] and bare[1] != applied[1] and bare[4] == applied[4]  # 属主、授权、search_path 不变
    assert not [p for p in bare[3] if "dispatch" in p] and not [c for c in bare[2] if "onboardings" in c and "dispatch" in c]
    redo(s, DOWN)
    assert attributes(s) == bare
    redo(s, UP)
    assert attributes(s) == applied

    # 函数原文和核对过的不一样就停
    body = s.conn.execute(
        "SELECT pg_get_functiondef('service_rpc.sensor_diagnostic_claim()'::regprocedure)").fetchone()[0]
    redo(s, DOWN)
    s.conn.execute(body.replace("state_row.next_seq+1", "state_row.next_seq+3"))
    with pytest.raises(Exception, match="147 被拒绝：service_rpc.sensor_diagnostic_claim"):
        redo(s, UP)
