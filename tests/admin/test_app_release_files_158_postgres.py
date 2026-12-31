"""取程序文件（迁移 158）：插 USB 换程序用。内容原样、只给可用的版本、两项权限缺一不可。

只在显式指定的本机审计库运行；全部经真实后台 HTTP 入口和线上同一登录角色。
"""
# ruff: noqa: F811

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
import test_sensor_platform_139_postgres as models_139  # noqa: E402
from test_pond_maps_postgres import isolated_scene, maps_scene  # noqa: E402,F401
from test_sensor_initialization_postgres import data, setup_sensor_initial_scene  # noqa: E402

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
    with s.owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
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


def assert_database_refuses(s, who, version):
    """绕过接口那一层，数据库自己也要拒绝。"""
    base = conninfo_to_dict(s.admin_dsn)
    password = base.pop("password")
    repository = PostgresAdminRepository(dsn=make_conninfo(**base), password=password)
    # 会话 cookie 只有一个能对上库里的会话
    with s.owner() as c:
        hashed = next(
            h for h in map(token_hash, who.http.cookies.values())
            if c.execute("SELECT 1 FROM iam.admin_session_tokens WHERE token_hash=%s", (h,)).fetchone()
        )  # fmt: skip
    repository.bind_session_context(hashed)
    with pytest.raises(MetadataRepositoryError) as refused:
        AppReleaseRepository(repository).get_release_files(version)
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
        assert c.execute(
            "SELECT proowner::regrole::text,prosecdef,array_to_string(proconfig,';'),"
            " ARRAY(SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE a.grantee::regrole::text END"
            "  FROM aclexplode(proacl) a WHERE a.grantee<>proowner)"
            " FROM pg_proc WHERE oid='admin_rpc.sensor_app_release_files(text)'::regprocedure"
        ).fetchone() == (
            "huahai_admin_data_rpc_owner", True, "search_path=pg_catalog, pg_temp", ["huahai_admin_login"],
        )  # fmt: skip
