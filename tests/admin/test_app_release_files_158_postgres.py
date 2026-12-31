"""插 USB 换程序（迁移 158）：取程序文件（原样、只给可用的版本），离线时顶掉卡住的升级。两项权限缺一不可。

只在显式指定的本机审计库运行；全部经真实后台 HTTP 入口和线上同一登录角色。
"""
# ruff: noqa: F811

import base64
import hashlib
import json
import os
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
import test_sensor_platform_139_postgres as models_139  # noqa: E402
from test_pond_maps_postgres import isolated_scene, maps_scene  # noqa: E402,F401
from test_sensor_initialization_postgres import data, setup_sensor_initial_scene  # noqa: E402

from huahai_iot.app_release import AppReleaseService  # noqa: E402
from huahai_iot.config_control_service import ControlHandler  # noqa: E402
from huahai_iot.config_dispatch import DownloadGrant  # noqa: E402
from huahai_iot_admin.app_release_repository import AppReleaseRepository  # noqa: E402
from huahai_iot_admin.metadata_repository import MetadataRepositoryError  # noqa: E402
from huahai_iot_admin.postgres_repository import PostgresAdminRepository  # noqa: E402
from huahai_iot_admin.security import token_hash  # noqa: E402

RELEASES = "/gateway-app-releases"
CODES = [*models_139.CODES, "gateway:create"]
HARDWARE, FIRMWARE = "ED2-V1", "0.1.1"
# 第一个文件够长，base64 会折行；第二个是空文件；第三个有中文和 CRLF
FILES = {
    "application.py": bytes(range(256)) * 9,
    "lib/empty.py": b"",
    "lib/link.py": "# 换网\r\nX = 1\n".encode(),
}


def register(s, *, bundle=True):
    entries = [
        {"path": path, "size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
        for path, body in FILES.items()
    ]
    version = "t158-" + uuid4().hex[:12]
    # 故意不是紧凑写法：盒子按原字节验指纹，重新排版就对不上
    raw = json.dumps(
        {
            "schema": "HH-APP-PACKAGE-v1", "version": version, "files": entries,
            "total_size": sum(e["size"] for e in entries), "target_hardware": HARDWARE,
            "vendor_firmware_min": FIRMWARE, "vendor_firmware_max": FIRMWARE,
            "config_schema_min": "HH-CONFIG-v1", "config_schema_max": "HH-CONFIG-v1",
            "min_launcher_version": "1.0.0",
        },
        indent=1,
    ) + "\n"  # fmt: skip
    supplied = [{**e, "body_b64": base64.b64encode(FILES[e["path"]]).decode()} for e in entries]
    digest = hashlib.sha256(raw.encode()).hexdigest()
    with s.owner() as c:
        c.execute("SET LOCAL ROLE huahai_release_operator")
        release = c.execute(
            "SELECT operator_rpc.sensor_app_release_register(%s,%s,%s,%s)",
            (raw, digest, "e" * 64, json.dumps(supplied)),
        ).fetchone()[0]["release_id"]
        c.execute("RESET ROLE")
        if bundle:
            c.execute(
                "INSERT INTO iot.gateway_install_bundles(release_id,hardware,vendor_firmware,manifest,files) "
                "VALUES(%s,%s,%s,%s,'[]')",
                (release, HARDWARE, FIRMWARE, Jsonb(json.loads(raw))),
            )
    s.releases.append(release)
    return version, raw, digest


@pytest.fixture
def scene(maps_scene, monkeypatch):
    monkeypatch.setattr(models_139, "CODES", CODES)
    owner_dsn = conninfo_to_dict(Path(os.environ["HUAI_FARM_REHEARSAL_OWNER_DSN_FILE"]).read_text())
    admin_dsn = make_conninfo(**{**owner_dsn, "user": "huahai_admin_login"})
    with maps_scene.owner() as c:
        models_139.seed(c)
    s = setup_sensor_initial_scene(maps_scene, admin_dsn=admin_dsn)
    s.admin_dsn, s.owner, s.app, s.org = admin_dsn, maps_scene.owner, s.client.app, s.ids["org"]
    s.releases = []
    yield s
    s.client.close()
    mine = "gateway_id IN (SELECT gateway_id FROM iot.gateways WHERE node_id LIKE 'p158-%')"
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(f"DELETE FROM farm.pond_operation_targets WHERE {mine}")
        c.execute(f"DELETE FROM farm.gateway_pond_targets WHERE {mine}")
        for table in (
            "sensor_app_acks", "sensor_app_offers", "sensor_app_deployment_writes", "sensor_app_deployments",
            "sensor_app_gateway_state", "sensor_app_gateway_capabilities", "sensor_control_state",
            "mqtt_device_admissions", "mqtt_identities", "gateways",
        ):  # fmt: skip
            c.execute(f"DELETE FROM iot.{table} WHERE {mine}")
        for table in ("gateway_install_bundles", "sensor_app_release_files", "sensor_app_releases"):
            c.execute(f"DELETE FROM iot.{table} WHERE release_id=ANY(%s::uuid[])", (s.releases,))


def person(s, *without, platform=False):
    """登录一个人；without 是收回的权限。"""
    with s.owner() as c:
        login, password = models_139.account(c, None if platform else s.org, platform=platform)
        user = c.execute("SELECT user_id FROM iam.admin_users WHERE login_name=%s", (login,)).fetchone()[0]
        if without:
            models_139.grants(c, user, s.org, [code for code in CODES if code not in without])
    who = models_139.Person(s, login, password)
    who.user = user
    return who


def test_files_come_back_byte_for_byte(scene):
    version, raw, digest = register(scene)
    for who in (person(scene), person(scene, platform=True)):
        response = who.get(f"{RELEASES}/{version}", files="true")
        got = data(response)
        assert response.headers["Cache-Control"] == "no-store"
        assert {k: v for k, v in got.items() if k != "files"} == {
            "version": version, "target_hardware": HARDWARE, "vendor_firmware": FIRMWARE,
            "manifest_raw": raw, "package_sha256": digest,
        }  # fmt: skip
        assert hashlib.sha256(got["manifest_raw"].encode()).hexdigest() == digest
        assert all(set(f) == {"path", "size", "sha256", "content_b64"} for f in got["files"])
        assert {f["path"]: base64.b64decode(f["content_b64"], validate=True) for f in got["files"]} == FILES


def test_both_permissions_are_required(scene):
    version, _, _ = register(scene)
    path = f"{RELEASES}/{version}"
    for missing in ("gateway:create", "gateway:update"):
        who = person(scene, missing)
        assert who.get(path, files="true").status_code == 403
        assert who.get(path).status_code == 200  # 不带参数时照旧
        assert_database_refuses(scene, who, version)
    assert_database_refuses(scene, person(scene, "gateway:create", "gateway:update"), version)


def direct(s, who):
    """绕过接口那一层，直接用这个人的会话调数据库。"""
    base = conninfo_to_dict(s.admin_dsn)
    password = base.pop("password")
    repository = PostgresAdminRepository(dsn=make_conninfo(**base), password=password)
    repository.bind_session_context(session_hash(s, who))
    return AppReleaseRepository(repository)


def session_hash(s, who):
    # 会话 cookie 只有一个能对上库里的会话
    with s.owner() as c:
        return next(
            h for h in map(token_hash, who.http.cookies.values())
            if c.execute("SELECT 1 FROM iam.admin_session_tokens WHERE token_hash=%s", (h,)).fetchone()
        )  # fmt: skip


def assert_database_refuses(s, who, version):
    with pytest.raises(MetadataRepositoryError) as refused:
        direct(s, who).get_release_files(version)
    assert refused.value.status_code == 403, refused.value.reason_code


def test_permissions_split_over_two_companies_do_not_add_up(scene):
    """甲公司只能加、乙公司只能改，凑不成两项都有。"""
    version, _, _ = register(scene)
    who = person(scene, "gateway:update")
    with scene.owner() as c:
        other = c.execute(
            "INSERT INTO iot.organizations(name) VALUES(%s) RETURNING organization_id",
            ("示例果园" + uuid4().hex[:8],),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
            (who.user, other),
        )
        models_139.grants(c, who.user, other, [code for code in CODES if code != "gateway:create"])
    assert who.get(f"{RELEASES}/{version}", files="true").status_code == 403
    assert_database_refuses(scene, who, version)
    with scene.owner() as c:
        models_139.grants(c, who.user, other, CODES)  # 同一家公司两项都有就行
    assert who.get(f"{RELEASES}/{version}", files="true").status_code == 200


def test_only_usable_versions_are_given(scene):
    who = person(scene)
    unbundled, _, _ = register(scene, bundle=False)
    usable, _, _ = register(scene)
    assert who.get(f"{RELEASES}/no-such-version", files="true").status_code == 404
    assert who.get(f"{RELEASES}/{unbundled}", files="true").status_code == 404  # 没登记成安装包
    retire = "UPDATE iot.gateway_hardware_profiles SET status=%s WHERE hardware=%s AND vendor_firmware=%s"
    try:
        with scene.owner() as c:
            c.execute(retire, ("RETIRED", HARDWARE, FIRMWARE))
        assert who.get(f"{RELEASES}/{usable}", files="true").status_code == 404
    finally:
        with scene.owner() as c:
            c.execute(retire, ("ACTIVE", HARDWARE, FIRMWARE))
    assert who.get(f"{RELEASES}/{usable}", files="true").status_code == 200


def test_only_the_admin_login_may_call(scene):
    with scene.owner() as c:
        rows = c.execute(
            "SELECT proowner::regrole::text,prosecdef,array_to_string(proconfig,';'),"
            " ARRAY(SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END"
            "  FROM aclexplode(proacl) a WHERE a.grantee<>proowner)"
            " FROM pg_proc WHERE pronamespace='admin_rpc'::regnamespace"
            " AND proname IN ('sensor_app_release_files','sensor_app_deployment_replace')"
        ).fetchall()
    expected = (
        "huahai_admin_data_rpc_owner",
        True,
        "search_path=pg_catalog, pg_temp",
        ["huahai_admin_login"],
    )
    assert rows == [expected, expected]


def stuck_box(s, *, silent="7 hours"):
    """一台正在升别的版本、已经下发过、最后联系在 silent 以前的盒子。"""
    b = SimpleNamespace(id=str(uuid4()), node="p158-" + uuid4().hex, unit=str(s.ids["unit"]))
    b.version, _, b.digest = register(s)
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,display_name,serial_no,"
            "auth_status) VALUES(%s,%s,%s,%s,'示例盒子',%s,'ACTIVE')",
            (b.id, s.ids["base"], "C-" + b.node, b.node, "S-" + b.node),
        )
        c.execute(
            "INSERT INTO farm.gateway_pond_targets(organization_id,station_id,unit_id,gateway_id,"
            "recorded_by) VALUES(%s,%s,%s,%s,%s)",
            (s.org, s.ids["base"], b.unit, b.id, s.ids["actor"]),
        )
        policy = c.execute("SELECT iot.mqtt_station_source_policy(%s)", (s.ids["base"],)).fetchone()[0]
        request = str(uuid4())
        c.execute(
            "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,"
            "source_policy,credential_version,expires_at,approval_id) "
            "VALUES(%s,%s,%s,%s,'ACTIVE','SYNCED',%s,1,now()+interval '1 day',%s)",
            (b.id, b.node, b.node, b.node, policy, request),
        )
        c.execute(
            "INSERT INTO iot.mqtt_device_admissions(request_id,gateway_id,station_id,organization_id,"
            "node_id,credential_version,approved_at,expires_at) "
            "SELECT %s,gateway_id,%s,%s,node_id,1,now(),expires_at "
            "FROM iot.mqtt_identities WHERE gateway_id=%s",
            (request, s.ids["base"], s.org, b.id),
        )
        c.execute(
            "INSERT INTO iot.sensor_app_gateway_capabilities(gateway_id,hardware,vendor_firmware,"
            "config_schema,launcher_version) VALUES(%s,%s,%s,'HH-CONFIG-v1','1.0.0')",
            (b.id, HARDWARE, FIRMWARE),
        )
        c.execute(
            "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,"
            "boot_id,last_hello_at) VALUES(%s,%s,1,'n1','b1',now()-%s::interval)",
            (b.id, b.node, silent),
        )
    b.boss = person(s)
    b.first = data(deploy(b, b.version, 0), 202)["deployment_id"]
    offer(s, b)
    return b


def deploy(b, version, expected, *, who=None, key=None, **options):
    body = {"gateway_id": b.id, "release_version": version, "expected_version": expected, **options}
    return (who or b.boss).send("POST", f"/gateway-app-deployments?unit_id={b.unit}", body, key)


def service(s, statement, params):
    """下发服务那一侧，用它自己的角色调原来的函数。"""
    with s.owner() as c:
        c.execute("SET LOCAL ROLE huahai_config_dispatch")
        return c.execute(statement, params).fetchone()[0]


def offer(s, b):
    """照下发服务的次序：看有什么要下发 → 占号 → 存下。"""
    due = service(s, "SELECT service_rpc.sensor_app_pending_release(%s)", (b.node,))
    held = service(
        s,
        "SELECT service_rpc.sensor_app_reserve_offer(%s,%s,%s,1,'n1',%s,%s,%s)",
        (due["deployment_id"], b.id, b.node, due["release_id"], due["version"], due["package_sha256"]),
    )
    manifest = {
        "schema": "HH-APP-RELEASE-OFFER-v1", "node": b.node, "epoch": 1, "nonce": "n1", "seq": held["seq"],
        "kind": "APP_RELEASE", "version": due["version"], "package_sha256": due["package_sha256"],
        "signature": "a" * 64,
        "manifest_path": f"/api/iot/control/v1/devices/{b.node}/app-releases/{due['version']}/manifest",
    }  # fmt: skip
    service(
        s,
        "SELECT service_rpc.sensor_app_store_offer(%s,%s,%s,1,'n1',%s,%s,%s,%s,%s)",
        (due["deployment_id"], b.id, b.node, held["seq"], due["release_id"], due["version"],
         due["package_sha256"], json.dumps(manifest)),
    )  # fmt: skip
    return SimpleNamespace(seq=held["seq"], version=due["version"], digest=due["package_sha256"])


def ack(s, b, sent, number, status):
    health = "HEALTHY" if status == "HEALTHY" else "UNKNOWN"
    return service(
        s,
        "SELECT service_rpc.sensor_app_record_ack(%s,1,%s,%s,'n1','b1',%s,%s,'B',%s,%s,NULL,NULL)",
        (b.node, sent.seq, number, sent.version, sent.digest, status, health),
    )


def state(b):
    got = data(b.boss.get(f"/gateways/{b.id}/application-state", unit_id=b.unit))
    return got["deployment_version"], got["deployment_id"], got["status"], got["active_version"]


def deployments(s, b):
    with s.owner() as c:
        return c.execute(
            "SELECT deployment_id::text,status,last_error FROM iot.sensor_app_deployments "
            "WHERE gateway_id=%s ORDER BY created_at",
            (b.id,),
        ).fetchall()


def audits(s, b):
    with s.owner() as c:
        return c.execute(
            "SELECT action,context->>'reason_code' FROM iot.audit_logs WHERE object_id=%s AND action LIKE %s "
            "ORDER BY audit_id",
            (b.id, "gateway.app_release.%"),
        ).fetchall()


def test_offline_box_gets_the_stuck_upgrade_replaced(scene):
    s, b = scene, stuck_box(scene)
    old = SimpleNamespace(seq=1, version=b.version, digest=b.digest)
    assert ack(s, b, old, 1, "REBOOT_PENDING")["advanced"] is True
    newer, _, digest = register(s)
    # 不带参数照旧冲突；版本对不上也不动
    assert models_139.reason(deploy(b, newer, 1), 409) == "APP_RELEASE_DEPLOYMENT_CONFLICT"
    assert models_139.reason(deploy(b, newer, 0, replace_pending=True), 409) == "VERSION_CONFLICT"
    assert state(b) == (1, b.first, "REBOOT_PENDING", None)
    # 新版本登记不成时，卡住的那次原样留着
    missing = deploy(b, "no-such-version", 1, replace_pending=True)
    assert models_139.reason(missing, 404) == "RESOURCE_NOT_FOUND"
    assert deployments(s, b) == [(b.first, "REBOOT_PENDING", None)]

    key = uuid4().hex
    sent = data(deploy(b, newer, 1, key=key, replace_pending=True), 202)
    second = sent["deployment_id"]
    assert (sent["status"], sent["version"]) == ("PENDING_RELEASE", newer)
    after = [(b.first, "RECOVERY_REQUIRED", "REPLACED_BY_USB"), (second, "PENDING_RELEASE", None)]
    assert deployments(s, b) == after and state(b) == (2, second, "PENDING_RELEASE", None)
    created = ("gateway.app_release.create", "APP_RELEASE_DEPLOYMENT_CREATED")
    trail = [created, ("gateway.app_release.replace", "REPLACED_BY_USB"), created]
    assert audits(s, b) == trail

    # 重发同一条命令只回原来的结果；同一个编号换了内容要拒绝
    again = data(deploy(b, newer, 1, key=key, replace_pending=True), 202)
    assert again == sent | {"replayed": True}
    assert models_139.reason(deploy(b, newer, 1, key=key), 409) == "IDEMPOTENCY_CONFLICT"
    assert deployments(s, b) == after and audits(s, b) == trail

    # 旧的那次迟到的回执只记下，不改状态
    for number, status in enumerate(("TRIAL_BOOT", "HEALTHY", "ROLLED_BACK"), 2):
        late = ack(s, b, old, number, status)
        assert (late["advanced"], late["reason_code"]) == (False, "ACK_TARGET_NOT_CURRENT")
    assert deployments(s, b) == after and state(b) == (2, second, "PENDING_RELEASE", None)

    # 盒子连上来后，新的这次照常下发、收尾
    current = offer(s, b)
    assert (current.version, current.digest) == (newer, digest)
    assert ack(s, b, current, 5, "HEALTHY")["advanced"] is True
    assert state(b) == (2, second, "HEALTHY", newer)


@pytest.mark.parametrize("silent", ["1 minute", "5 hours 59 minutes"])
def test_box_that_is_not_offline_keeps_its_upgrade(scene, silent):
    b = stuck_box(scene, silent=silent)
    newer, _, _ = register(scene)
    refused = deploy(b, newer, 1, replace_pending=True)
    assert models_139.reason(refused, 409) == "APP_RELEASE_DEPLOYMENT_CONFLICT"
    assert deployments(scene, b) == [(b.first, "OFFERED", None)]


def dispatcher(s, b, step, interrupt):
    """真库上的下发服务；第一次走到 step 之前先做 interrupt。"""
    raced, sent = [], []

    def connect():
        c = s.owner()
        c.execute("SET ROLE huahai_config_dispatch")
        return c

    class Racing(AppReleaseRepository):
        def __getattribute__(self, name):
            if name == step and not raced:
                raced.append(name)
                interrupt()
            return super().__getattribute__(name)

    repository = Racing(connect_factory=connect)
    release_service = AppReleaseService(
        repository,
        key_vault=SimpleNamespace(get_control_key=lambda node: b"k" * 32),
        publisher=SimpleNamespace(publish=lambda topic, payload, **options: sent.append(payload) or True),
        download_grant_issuer=SimpleNamespace(
            issue=lambda **values: DownloadGrant(
                secrets.token_urlsafe(32), datetime.now(UTC) + timedelta(minutes=5)
            )
        ),
    )
    handler = ControlHandler(SimpleNamespace(repository=repository), release_service)
    hello = SimpleNamespace(
        topic=f"huahai/control/v1/devices/{b.node}/hello", qos=1, retain=False,
        payload=json.dumps({
            "node": b.node, "epoch": 1, "boot_nonce": "n2", "boot_id": "b2",
            "reported_revision": None, "reported_hash": None, "capabilities": {},
        }).encode(),
    )  # fmt: skip
    # process 抛出来就等于下发服务退出
    return SimpleNamespace(hello=lambda: handler.process(hello), raced=raced, sent=sent)


@pytest.mark.parametrize("step", ["reserve_release_offer", "store_release_offer", "store_release_grant"])
def test_box_connecting_while_replaced_does_not_stop_dispatch(scene, step):
    """顶掉的事务先看到“离线”，盒子随后连上来；下发服务取到旧的那次，走到 step 之前才被顶掉。"""
    s, b = scene, stuck_box(scene)
    newer, _, _ = register(s)
    # 单独一条连接，次序才定得住：先开好事务，等下面走到那一步再顶
    admin = psycopg.connect(s.admin_dsn)

    def replace():
        admin.execute(
            "SELECT admin_rpc.sensor_app_deployment_replace(%s,%s,1,%s,%s,%s,interval '6 hours')",
            (b.id, newer, uuid4().hex * 2, uuid4().hex * 2, uuid4()),
        )
        admin.commit()

    box = dispatcher(s, b, step, replace)
    with admin:
        admin.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
        admin.execute(
            "SELECT iam.authorize_request(%s,'gateway.update',%s,%s)",
            (session_hash(s, b.boss), s.org, s.ids["base"]),
        )
        box.hello()
    assert box.raced
    assert [row[1:] for row in deployments(s, b)] == [
        ("RECOVERY_REQUIRED", "REPLACED_BY_USB"), ("PENDING_RELEASE", None),
    ]  # fmt: skip
    before = len(box.sent)
    assert before == (step == "store_release_grant")  # 已经存好的旧下发照样发出，回执不会算数
    box.hello()
    assert len(box.sent) == before + 1 and newer.encode() in box.sent[-1]
    assert deployments(s, b)[1][1] == "OFFERED"


@pytest.mark.parametrize(
    ("step", "broken", "restored"),
    [
        *(
            (step, "gateways SET auth_status='QUARANTINED'", "gateways SET auth_status='ACTIVE'")
            for step in ("pending_release", "reserve_release_offer", "store_release_offer")
        ),
        (
            "reserve_release_offer",
            "sensor_control_state SET node_id='p158-other'",
            "sensor_control_state t SET node_id=(SELECT node_id FROM iot.gateways g"
            " WHERE g.gateway_id=t.gateway_id)",
        ),
    ],
    ids=["disabled-pending", "disabled-reserve", "disabled-store", "node-mismatch"],
)
def test_box_losing_access_after_hello_does_not_stop_dispatch(scene, step, broken, restored):
    """打招呼时还有资格，走到 step 之前被停用（或编号对不上）：这台不下发，服务照常。"""
    s, b = scene, stuck_box(scene)

    def update(change):
        with s.owner() as c:
            c.execute("SET LOCAL session_replication_role=replica")
            c.execute(f"UPDATE iot.{change} WHERE gateway_id=%s", (b.id,))

    box = dispatcher(s, b, step, lambda: update(broken))
    box.hello()
    assert box.raced and not box.sent
    update(restored)
    box.hello()
    assert len(box.sent) == 1


def test_replacing_needs_both_permissions(scene):
    b = stuck_box(scene)
    newer, _, _ = register(scene)
    for missing in ("gateway:create", "gateway:update"):
        who = person(scene, missing)
        assert deploy(b, newer, 1, who=who, replace_pending=True).status_code == 403
        with pytest.raises(MetadataRepositoryError) as refused:
            direct(scene, who).create_deployment(b.id, newer, 1, uuid4().hex, replace_pending=True)
        assert refused.value.status_code == 403, refused.value.reason_code
    assert deployments(scene, b) == [(b.first, "OFFERED", None)]
