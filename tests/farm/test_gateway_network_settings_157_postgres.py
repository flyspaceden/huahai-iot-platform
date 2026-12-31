"""盒子联网方式 Task 9：迁移 157（联网设置、联网报告、联网记录三张表和存取函数）。

本机专用测试库（.local/farm-dev/owner-dsn）。每个用例一个不提交的事务，用例里先执行一遍 157，结束整体回滚。
盒子请求 SET ROLE 收图账号、后台操作 SET ROLE 运行账号后调函数。只测主流程和权限安全。
"""

import base64
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_orchard_camera_120_postgres import OWNER_DSN, _camera, _company, _insert, _refused

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "157_gateway_network_settings.sql"
DOWN = NEXT / "rollback/157_gateway_network_settings_down.sql"
RUNTIME, INTAKE = "huahai_farm_runtime", "huahai_camera_intake"
TABLES = ("gateway_network_settings", "gateway_network_reports", "gateway_network_events")
SSID, OTHER_SSID = "示例果园".encode().hex(), "示例果园二".encode().hex()
OLD, NEW = b"\x01" * 384, b"\x02" * 384
REASON = psycopg.errors.RaiseException


@pytest.fixture
def owner():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row) as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        try:
            yield c
        finally:
            c.rollback()


def run_file(c, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    c.execute("DROP TABLE IF EXISTS _m157_contract")  # 正式执行时随提交消失
    lines = [line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")]
    with c.transaction():
        c.execute("\n".join(lines))


@pytest.fixture
def scene(owner):
    user = _insert(owner, "farm.business_users", user_id=uuid4(), display_name="示例管理员")["user_id"]
    run_file(owner, UP)
    # 这台盒子没有相机
    return SimpleNamespace(c=owner, user=user, farm=_company(owner, user, "示例果园"))


def call(s, role, function, *args, farm=None):
    farm = farm or s.farm
    with s.c.transaction():
        for key, value in (("farm.organization_id", farm.org), ("farm.actor_id", s.user)):
            s.c.execute("SELECT set_config(%s,%s,true)", (key, str(value) if role == RUNTIME else ""))
        s.c.execute("SET LOCAL ROLE " + role)
        marks = ",".join(["%s"] * len(args))
        value = s.c.execute(f"SELECT farm.{function}({marks}) AS r", args).fetchone()["r"]
        s.c.execute("RESET ROLE")
    return value


def report(**extra):
    return {
        "schema": "HH-NETWORK-REPORT-v1", "active_version": 0, "trying_version": None, "rejected": None,
        "link": "WIFI", "role": "LEGACY", "signal": -60, "wifi_ssid_hex": None, "backup_ok": None,
        "backup_reason": None, "switch_count": 0, "last_switch": None, "blocked": None, "override": None,
        **extra,
    }  # fmt: skip


def exchange(s, nonce=None, farm=None, **extra):
    node = (farm or s.farm).code
    return call(s, INTAKE, "gateway_network_exchange", node, nonce or uuid4().hex, Jsonb(report(**extra)))


def save(s, primary="LTE", backup=True, ssid=SSID, sealed=None, keep=False, via="REMOTE", apn="", farm=None):
    args = ((farm or s.farm).gateway, primary, backup, apn, ssid, sealed, keep, via)
    return call(s, RUNTIME, "gateway_network_save", *args)


def view(s):
    return call(s, RUNTIME, "gateway_network_view", s.farm.gateway)


def row(s):
    return s.c.execute(
        "SELECT * FROM farm.gateway_network_settings WHERE gateway_id=%s", (s.farm.gateway,)
    ).fetchone()


def kinds(s):
    return [event["kind"] for event in view(s)["events"]]


def age(s, interval):
    """把密文的存放时间往前挪。"""
    s.c.execute(
        "UPDATE farm.gateway_network_settings SET sealed_at=clock_timestamp()-%s::interval"
        " WHERE gateway_id=%s",
        (interval, s.farm.gateway),
    )


def b64(value):
    return base64.b64encode(value).decode()


def test_apply_twice_rollback_twice_apply_again(scene):
    s = scene

    def contract():
        return s.c.execute(
            "SELECT farm._history_contract_ok() AS ok,farm._history_contract_hash() AS h"
        ).fetchone()

    before = contract()
    first = save(s, sealed=OLD)["desired"]["version"]
    run_file(s.c, UP)  # 夹具已执行过一次：可重复执行，数据还在
    assert row(s)["version"] == first
    with pytest.raises(psycopg.Error, match="157 回退被拒绝") as refused:  # 还有一版在路上
        run_file(s.c, DOWN)
    assert s.farm.code in refused.value.diag.message_detail
    exchange(s)
    with pytest.raises(psycopg.Error, match="157 回退被拒绝"):
        run_file(s.c, DOWN)
    exchange(s, active_version=first)
    run_file(s.c, DOWN)
    run_file(s.c, DOWN)
    left = s.c.execute(
        "SELECT (SELECT count(*) FROM pg_class WHERE relname LIKE 'gateway\\_network\\_%%') +"
        " (SELECT count(*) FROM pg_proc WHERE proname LIKE '%%gateway\\_network\\_%%') AS n"
    ).fetchone()["n"]
    assert left == 0
    run_file(s.c, UP)
    assert view(s)["desired"] is None and contract() == before
    # 回退前盒子存着的是很早的一版；重装后盒子还没报就保存，不会和它撞号被当成已换好
    assert save(s, sealed=NEW)["desired"]["version"] >= first > 1
    assert exchange(s, active_version=1)["settings"] is not None and row(s)["status"] == "FETCHED"


def test_exchange_marks_fetched_then_applied_and_wipes_sealed(scene):
    s = scene
    assert exchange(s) == {"gateway_id": str(s.farm.gateway), "desired_version": 0, "settings": None}
    saved = save(s, sealed=OLD, apn="cmnet")
    assert saved["desired"]["status"] == "PENDING" and saved["desired"]["updated_by_name"] == "示例管理员"
    blocked = exchange(s, blocked="APP_TRIAL")
    v = saved["desired"]["version"]
    assert blocked["desired_version"] == v and blocked["settings"] is None and row(s)["status"] == "PENDING"
    for _ in range(2):  # 回复丢了可以再取
        assert exchange(s)["settings"] == {
            "schema": "HH-NETWORK-SETTINGS-v1", "version": v, "primary": "LTE", "backup": True,
            "lte": {"apn": "cmnet"}, "wifi": {"ssid_hex": SSID, "wifi_password_sealed": b64(OLD)},
        }  # fmt: skip
        assert row(s)["status"] == "FETCHED"
    done = exchange(s, active_version=v, link="LTE", role="PRIMARY", signal=23, wifi_ssid_hex=SSID)
    assert done["desired_version"] == v and done["settings"] is None
    assert row(s)["status"] == "APPLIED" and row(s)["wifi_password_sealed"] is None
    # 换到备用记一条；次数没变不重复记
    switch = {"at": 1798700000, "reason": "PRIMARY_DOWN", "from": "LTE", "to": "WIFI"}
    for _ in range(2):
        exchange(s, active_version=v, role="BACKUP", switch_count=1, last_switch=switch, wifi_ssid_hex=SSID)
    page = view(s)
    assert [e["kind"] for e in page["events"]] == ["SWITCHED", "APPLIED", "SAVED"]
    assert page["events"][0]["detail"] == switch and page["reported"]["last_switch"] == switch
    assert "sealed" not in str(page) and b64(OLD) not in str(page)
    # 还在用这一版：上次留下的标记不算
    exchange(s, active_version=v, override="DEVICE_CONFIG", switch_count=1)
    assert row(s)["status"] == "APPLIED"


def test_switch_records_are_capped_and_never_push_out_people(scene):
    s = scene

    def switches():
        return s.c.execute(
            "SELECT count(*) AS n FROM farm.gateway_network_events WHERE gateway_id=%s AND kind='SWITCHED'",
            (s.farm.gateway,),
        ).fetchone()["n"]

    def back(interval):
        s.c.execute(
            "UPDATE farm.gateway_network_events SET at=at-%s::interval WHERE gateway_id=%s",
            (interval, s.farm.gateway),
        )

    for _ in range(6):
        v = save(s, backup=False, ssid=None)["desired"]["version"]
        exchange(s, active_version=v)
    count = 0
    for hour in range(3):
        for _ in range(8):
            count += 1
            exchange(s, active_version=v, switch_count=count)
        assert switches() == 6 * (hour + 1)  # 每小时最多 6 条
        assert s.c.execute(
            "SELECT switch_count FROM farm.gateway_network_reports WHERE gateway_id=%s", (s.farm.gateway,)
        ).fetchone()["switch_count"] == count  # 当前状态照样更新
        back("61 minutes")
    shown = kinds(s)
    assert len(shown) == 20 and shown.count("SWITCHED") == 10 and shown[10:] == ["APPLIED", "SAVED"] * 5
    # 180 天以前的自动换网在下次记录时删掉，人改的留着
    back("180 days")
    exchange(s, active_version=v, switch_count=count + 1)
    assert switches() == 1
    assert kinds(s) == ["SWITCHED"] + ["APPLIED", "SAVED"] * 6


def test_applied_becomes_overridden_when_box_stops_using_it(scene):
    s = scene
    # 现场改过 /device_config.py；设置文件坏了或没了（只报 0）
    for lost in ({"override": "DEVICE_CONFIG"}, {}):
        v = save(s, backup=False, ssid=None)["desired"]["version"]
        exchange(s, active_version=v)
        assert row(s)["status"] == "APPLIED"
        assert exchange(s, **lost)["settings"] is None
        assert row(s)["status"] == "OVERRIDDEN"


def test_overridden_returns_to_applied_when_box_uses_it_again(scene):
    s = scene
    v = save(s, backup=False, ssid=None)["desired"]["version"]
    exchange(s, active_version=v)
    exchange(s)  # 这次没读到设置文件
    exchange(s, active_version=v, override="DEVICE_CONFIG")
    assert row(s)["status"] == "OVERRIDDEN"
    assert exchange(s, active_version=v)["settings"] is None
    assert row(s)["status"] == "APPLIED" and kinds(s) == ["APPLIED", "SAVED"]


def test_version_starts_from_unix_minutes_and_ignores_box(scene):
    s = scene
    low = int(time.time() // 60) - 1  # 数据库和本机的钟可能差一点
    exchange(s, active_version=10**9, rejected={"version": 10**9, "reason": "POWER_LOST"})
    first = save(s, backup=False, ssid=None)["desired"]["version"]
    assert low <= first <= low + 3
    s.c.execute(
        "UPDATE farm.gateway_network_settings SET version=version+100 WHERE gateway_id=%s", (s.farm.gateway,)
    )
    assert save(s, backup=False, ssid=None)["desired"]["version"] == first + 101
    s.c.execute("UPDATE farm.gateway_network_settings SET version=5 WHERE gateway_id=%s", (s.farm.gateway,))
    exchange(s, rejected={"version": 5, "reason": "LTE_NO_SIM"})
    retried = call(s, RUNTIME, "gateway_network_retry", s.farm.gateway)["desired"]
    assert low <= retried["version"] <= low + 3
    # 没有报告时 USB 保存照样能用
    s.c.execute("DELETE FROM farm.gateway_network_reports WHERE gateway_id=%s", (s.farm.gateway,))
    assert save(s, via="USB")["desired"]["version"] > retried["version"]


def test_rejected_keeps_sealed_and_retry_bumps_version(scene):
    s = scene
    v = save(s, sealed=OLD)["desired"]["version"]
    exchange(s)
    rejected = {"version": v, "reason": "LTE_NO_SIM"}
    assert exchange(s, rejected=rejected)["settings"] is None
    failed = view(s)["desired"]
    assert (failed["status"], failed["reason_code"], failed["can_retry"]) == ("FAILED", "LTE_NO_SIM", True)
    again = call(s, RUNTIME, "gateway_network_retry", s.farm.gateway)["desired"]
    assert again["version"] > v and (again["status"], again["reason_code"]) == ("PENDING", None)
    # 盒子还报着旧版没成：新版照常给，密文没动
    assert exchange(s, rejected=rejected)["settings"]["wifi"]["wifi_password_sealed"] == b64(OLD)
    _refused(
        s.c, REASON, "NETWORK_RETRY_UNAVAILABLE", call, s, RUNTIME, "gateway_network_retry", s.farm.gateway
    )
    # 解不开：只认还在路上的那一版，清掉密文，不能再试
    call(s, INTAKE, "gateway_network_unreadable", s.farm.gateway, v)
    assert row(s)["status"] == "FETCHED"
    call(s, INTAKE, "gateway_network_unreadable", s.farm.gateway, again["version"])
    failed = view(s)["desired"]
    assert (failed["reason_code"], failed["can_retry"]) == ("PASSWORD_UNREADABLE", False)
    assert row(s)["wifi_password_sealed"] is None
    # 密码已经没了、盒子里也没有：留空要重新填
    _refused(s.c, REASON, "WIFI_PASSWORD_REQUIRED", save, s, keep=True)


def test_save_during_fetch_supersedes_old_version(scene):
    s = scene
    v1 = save(s, sealed=OLD)["desired"]["version"]
    exchange(s)
    # 名称换了没给新密码：不收，旧版原样
    for keep in (True, False):
        _refused(s.c, REASON, "WIFI_PASSWORD_REQUIRED", save, s, ssid=OTHER_SSID, keep=keep)
    v2 = save(s, ssid=OTHER_SSID, sealed=NEW)["desired"]["version"]
    assert exchange(s, active_version=v1, blocked="APP_TRIAL")["settings"] is None  # 旧版换好了
    assert v2 > v1 and row(s)["status"] == "PENDING"
    wifi = exchange(s, active_version=v1)["settings"]["wifi"]
    assert wifi == {"ssid_hex": OTHER_SSID, "wifi_password_sealed": b64(NEW)}
    exchange(s, active_version=v1, rejected={"version": v1, "reason": "WIFI_AUTH_FAILED"})
    assert row(s)["status"] == "FETCHED" and kinds(s) == ["SAVED", "SAVED"]
    # 名称没变、留空：带着原来的密文，存放时间不重算
    since = row(s)["sealed_at"]
    save(s, primary="WIFI", backup=False, ssid=OTHER_SSID, keep=True)
    assert row(s)["version"] > v2 and row(s)["sealed_at"] == since
    assert bytes(row(s)["wifi_password_sealed"]) == NEW


def test_keep_password_when_box_already_has_it(scene):
    s = scene
    _refused(s.c, REASON, "WIFI_PASSWORD_REQUIRED", save, s, keep=True)
    exchange(s, wifi_ssid_hex=SSID)
    save(s, keep=True)
    assert exchange(s)["settings"]["wifi"] == {"ssid_hex": SSID, "wifi_password_sealed": None}
    save(s, backup=False, ssid=None)
    assert exchange(s)["settings"]["wifi"] is None  # 不用 WiFi
    # 插 USB：密码不经过服务器，也不由平台下发；盒子报上来就算换好
    save(s, ssid=OTHER_SSID, via="USB")
    assert exchange(s)["settings"] is None and row(s)["status"] == "PENDING"
    exchange(s, active_version=row(s)["version"])
    assert row(s)["status"] == "APPLIED"
    for bad in ({"sealed": OLD[:-1]}, {"sealed": OLD, "via": "USB"}, {"ssid": None}, {"ssid": "xyz"},
                {"sealed": OLD, "keep": True}, {"primary": "ETH"}, {"apn": "a b"}):  # fmt: skip
        _refused(s.c, REASON, "VALIDATION_FAILED", save, s, **bad)


def test_keep_password_refused_after_password_problem(scene):
    s = scene
    held = {"wifi_ssid_hex": SSID}  # 盒子一直报存着同名 WiFi 的密码
    for reason in ("WIFI_AUTH_FAILED", "WIFI_PASSWORD_MISSING", "PASSWORD_UNREADABLE", "EXPIRED"):
        v = save(s, sealed=OLD)["desired"]["version"]
        exchange(s, **held)
        if reason == "PASSWORD_UNREADABLE":
            call(s, INTAKE, "gateway_network_unreadable", s.farm.gateway, v)
        elif reason == "EXPIRED":
            age(s, "8 days")
            call(s, INTAKE, "gateway_network_purge")
        else:
            exchange(s, rejected={"version": v, "reason": reason}, **held)
        now = view(s)["desired"]
        assert reason in (now["status"], now["reason_code"])
        assert now["can_retry"] is (reason == "WIFI_AUTH_FAILED")
        _refused(s.c, REASON, "WIFI_PASSWORD_REQUIRED", save, s, keep=True)
    # 别的原因没成：照旧可以留空
    v = save(s, sealed=OLD)["desired"]["version"]
    exchange(s, rejected={"version": v, "reason": "LTE_NO_SIM"}, **held)
    save(s, keep=True)
    assert bytes(row(s)["wifi_password_sealed"]) == OLD


def test_nonce_replay_refused(scene):
    s = scene
    nonce = uuid4().hex
    exchange(s, nonce=nonce)
    _refused(s.c, REASON, "NONCE_REPLAYED", exchange, s, nonce=nonce)
    # 和收图用同一张随机数表
    _camera(s.c, s.farm)
    _refused(s.c, REASON, "NONCE_REPLAYED", call, s, INTAKE, "camera_intake_plan", s.farm.code, nonce)
    _refused(s.c, REASON, "BAD_NONCE", exchange, s, nonce="short")


def test_bad_report_refused(scene):
    s = scene
    switch = {"at": None, "reason": "PRIMARY_DOWN", "from": "LTE", "to": "WIFI"}
    for bad in (
        {"schema": "x"}, {"extra": 1}, {"active_version": "1"}, {"active_version": -1},
        {"active_version": 1.5}, {"active_version": None}, {"switch_count": 10**12}, {"role": "BOSS"},
        {"link": 1}, {"signal": "强"},
        {"wifi_ssid_hex": "XY"}, {"backup_ok": "yes"}, {"backup_reason": "whatever"}, {"blocked": "x"},
        {"override": "x"}, {"rejected": {"version": 1}},
        {"rejected": {"version": 1, "reason": "PASSWORD_UNREADABLE"}},
        {"rejected": [1]}, {"last_switch": {**switch, "reason": "x"}},
        {"last_switch": {**switch, "more": "x" * 9000}},
        {"last_switch": {**switch, "at": "now"}},
    ):  # fmt: skip
        _refused(s.c, REASON, "VALIDATION_FAILED", exchange, s, **bad)
    for bad in (None, Jsonb(None), Jsonb([report()]), Jsonb("x")):
        _refused(s.c, REASON, "VALIDATION_FAILED", call, s, INTAKE, "gateway_network_exchange",
                 s.farm.code, uuid4().hex, bad)  # fmt: skip
    assert view(s)["reported"] is None
    exchange(s, last_switch=switch)


def test_gateway_without_camera_is_served(scene):
    s = scene
    _refused(
        s.c, REASON, "GATEWAY_NOT_IN_SERVICE", call, s, INTAKE, "camera_intake_plan", s.farm.code, uuid4().hex
    )
    assert exchange(s)["gateway_id"] == str(s.farm.gateway)
    s.c.execute("UPDATE iot.gateways SET auth_status='REVOKED' WHERE gateway_id=%s", (s.farm.gateway,))
    _refused(s.c, REASON, "GATEWAY_NOT_IN_SERVICE", exchange, s)


def test_purge_expires_after_seven_days(scene):
    s = scene
    v = save(s, sealed=OLD)["desired"]["version"]
    exchange(s, rejected={"version": v, "reason": "WIFI_NOT_FOUND"})
    age(s, "6 days 23 hours")
    call(s, INTAKE, "gateway_network_purge")
    assert row(s)["wifi_password_sealed"] is not None
    age(s, "7 days 1 minute")
    assert view(s)["desired"]["can_retry"] is False  # 还没轮到清理也不能再试
    assert call(s, INTAKE, "gateway_network_purge") >= 1
    assert row(s)["wifi_password_sealed"] is None and row(s)["status"] == "EXPIRED"
    assert kinds(s) == ["EXPIRED", "FAILED", "SAVED"]
    assert exchange(s)["settings"] is None


def test_exchange_never_delivers_sealed_older_than_seven_days(scene):
    s = scene
    save(s, sealed=OLD)
    age(s, "6 days 23 hours")
    assert exchange(s)["settings"] is not None
    age(s, "7 days")
    assert exchange(s)["settings"] is None  # 还没轮到每小时的清理
    assert row(s)["status"] == "EXPIRED" and row(s)["wifi_password_sealed"] is None
    assert kinds(s) == ["EXPIRED", "SAVED"]


def test_runtime_roles_cannot_select_sealed_column(scene):
    s = scene
    for role in (RUNTIME, INTAKE):
        for table in TABLES:
            for sql in (f"SELECT * FROM farm.{table}", f"DELETE FROM farm.{table}"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), s.c.transaction():
                    s.c.execute("SET LOCAL ROLE " + role)
                    s.c.execute(sql)
    grants = {
        r["proname"]: (r["farm"], r["box"], r["everyone"], r["prosecdef"], r["proconfig"])
        for r in s.c.execute(
            "SELECT proname,prosecdef,proconfig,has_function_privilege(%s,oid,'EXECUTE') AS farm,"
            "has_function_privilege(%s,oid,'EXECUTE') AS box,"
            "has_function_privilege('public',oid,'EXECUTE') AS everyone"
            " FROM pg_proc WHERE pronamespace='farm'::regnamespace"
            " AND proname LIKE '%%gateway\\_network\\_%%'",
            (RUNTIME, INTAKE),
        )
    }
    path = ["search_path=pg_catalog, pg_temp"]
    farm, box, internal = (True, False, False), (False, True, False), (False, False, False)
    assert grants == {
        "gateway_network_save": (*farm, True, path),
        "gateway_network_retry": (*farm, True, path),
        "gateway_network_view": (*farm, True, path),
        "gateway_network_exchange": (*box, True, path),
        "gateway_network_unreadable": (*box, True, path),
        "gateway_network_purge": (*box, True, path),
        "_gateway_network_enter": (*internal, True, path),
        "_gateway_network_check": (*internal, True, path),
        "_gateway_network_is_int": (*internal, True, path),
        "_gateway_network_event": (*internal, True, path),
        "_gateway_network_next_version": (*internal, True, path),
        "_gateway_network_can_retry": (*internal, True, path),
    }


def test_save_refuses_other_company_gateway(scene):
    s = scene
    other = _company(s.c, s.user, "示例果园二")
    for function, args in (
        ("gateway_network_save", ("LTE", False, "", None, None, False, "REMOTE")),
        ("gateway_network_retry", ()),
        ("gateway_network_view", ()),
    ):
        _refused(s.c, REASON, "RESOURCE_NOT_FOUND", call, s, RUNTIME, function, other.gateway, *args)
    # 盒子转到别的公司：看不到原公司的 WiFi 名称、记录，也取不到原公司的设置；版本号接着往上加
    v = save(s, sealed=OLD)["desired"]["version"]
    exchange(s, wifi_ssid_hex=SSID)
    s.c.execute("UPDATE iot.gateways SET station_id=%s WHERE gateway_id=%s", (other.station, s.farm.gateway))
    s.farm.org = other.org
    moved = view(s)
    assert (moved["desired"], moved["reported"], moved["events"]) == (None, None, [])
    assert exchange(s) == {"gateway_id": str(s.farm.gateway), "desired_version": 0, "settings": None}
    _refused(s.c, REASON, "WIFI_PASSWORD_REQUIRED", save, s, keep=True)
    assert save(s, backup=False, ssid=None)["desired"]["version"] > v
    assert row(s)["wifi_password_sealed"] is None and row(s)["organization_id"] == other.org


def test_support_ready_needs_capability_and_a_report(scene):
    s, farm = scene, scene.farm
    s.c.execute(
        "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,config_schema,"
        "launcher_version) VALUES(%s,'ED2-V1','0.1.1','test','test')",
        (farm.gateway,),
    )

    def boot(name, **capabilities):
        s.c.execute(
            "INSERT INTO iot.sensor_control_hello_events(gateway_id,node_id,control_epoch,boot_nonce,boot_id,"
            "capabilities,received_at) VALUES(%s,%s,1,%s,%s,%s,clock_timestamp())",
            (farm.gateway, farm.code, name, name, Jsonb(capabilities)),
        )
        s.c.execute(
            "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,"
            "boot_id,last_hello_at) VALUES(%s,%s,1,%s,%s,now()-interval '1 day') ON CONFLICT (gateway_id)"
            " DO UPDATE SET current_boot_nonce=EXCLUDED.current_boot_nonce,boot_id=EXCLUDED.boot_id",
            (farm.gateway, farm.code, name, name),
        )

    boot("boot-1", network_switch_v1=True)
    assert view(s)["support"] == "UNSUPPORTED"  # 还没收到过联网报告
    exchange(s)
    assert view(s)["support"] == "READY"  # 离线也算，页面另外写“盒子离线”
    boot("boot-2")  # 退回旧程序
    assert view(s)["support"] == "UNSUPPORTED"
    boot("boot-3", network_switch_v1=True)
    s.c.execute(
        "UPDATE iot.sensor_app_gateway_capabilities SET hardware='ED1-V2' WHERE gateway_id=%s",
        (farm.gateway,),
    )
    assert view(s)["support"] == "UNSUPPORTED"


def test_159_dispatch_only_learns_that_settings_are_waiting(scene):
    s = scene

    def waiting(node=None):
        with s.c.transaction():
            s.c.execute("SET LOCAL ROLE huahai_config_dispatch")
            sql = "SELECT service_rpc.gateway_network_waiting(%s) r"
            found = s.c.execute(sql, (node or s.farm.code,))
            value = found.fetchone()["r"]
            s.c.execute("RESET ROLE")
        return value

    up = NEXT / "159_gateway_network_waiting.sql"
    down = NEXT / "rollback/159_gateway_network_waiting_down.sql"
    run_file(s.c, up)
    run_file(s.c, up)
    assert waiting() is False
    save(s, sealed=OLD)
    assert waiting() is True and waiting("test-node-none") is False
    exchange(s)  # 取走了就不再催
    assert waiting() is False
    save(s, sealed=NEW)
    s.c.execute("UPDATE farm.gateway_network_settings SET updated_at=updated_at-interval '11 minutes'"
                " WHERE gateway_id=%s", (s.farm.gateway,))  # fmt: skip
    assert waiting() is False
    save(s, sealed=None, via="USB")
    assert waiting() is False
    for role in (RUNTIME, INTAKE):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), s.c.transaction():
            s.c.execute("SET LOCAL ROLE " + role)
            s.c.execute("SELECT service_rpc.gateway_network_waiting('x')")
    run_file(s.c, down)
    run_file(s.c, down)
