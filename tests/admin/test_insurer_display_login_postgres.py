"""保险公司查看授权第 5 期 Task 2：保险公司的大屏幕账号（后台侧）。

后台（huahai_admin_login）真实连接本机任务专用测试库（已执行 070–077）；平台超管经真实 HTTP 建保险公司、建大屏幕账号，
大屏幕账号用登录名和密码登录。只测主流程与安全边界：
登录后只能进保险接口（其他一律 403 INSURER_SCREEN_ONLY）、停用账号 / 停用保险公司即退出且不能再登录、
大屏幕账号一直登录（会话 10 年，别的账号仍 15 分钟 / 8 小时）、同一请求只查一次保险身份。"""

import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from test_insurer_screen_login_postgres import (  # noqa: F401
    ADMIN,
    FARM,
    ORIGIN,
    OWNER_DSN,
    RUNTIME_DSN,
    apps,
    dsn_as,
    fresh_create_budget,
    owner,
    qr_login,
    verify_phone,
)

from huahai_iot_admin.api import SESSION_COOKIE, AdminSettings, create_admin_app
from huahai_iot_admin.function_permissions import FunctionPermissionService
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.security import hash_admin_password

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
from insurer_scene import ins, scene  # noqa: E402, F401

PASSWORD = "local-display-platform-password"
SCREEN_PASSWORD = "Screen-pass-2026"
TEN_YEARS = timedelta(days=3650)

pytestmark = pytest.mark.skipif(
    not OWNER_DSN.exists() or not RUNTIME_DSN.exists(),
    reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）",
)


class CountingRepository(PostgresAdminRepository):
    """数一数查了几次 admin_rpc.insurer_screen_identity（后台仓库和功能权限都经 _rpc 查）。"""

    identity_lookups = 0

    def _rpc(self, statement, params=(), *, write=False):
        if "insurer_screen_identity" in statement:
            type(self).identity_lookups += 1
        return super()._rpc(statement, params, write=write)


@pytest.fixture(scope="module")
def display(apps, tmp_path_factory):  # noqa: F811 —— 复用它补好的系统角色和权限目录
    shift = [timedelta(0)]

    def clock():
        return datetime.now(UTC) + shift[0]

    from huahai_iot_farm.repository import PostgresFarmRepository
    from huahai_iot_farm.service import FarmService

    repo = CountingRepository(connect_factory=lambda: psycopg.connect(dsn_as("huahai_admin_login")))
    farm = FarmService(
        PostgresFarmRepository(lambda: psycopg.connect(RUNTIME_DSN.read_text().strip())),
        private_storage_root=tmp_path_factory.mktemp("display-farm"),
        local_test_mode=True,
    )
    app = create_admin_app(
        repository=repo,
        now=clock,
        settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False, screens_enabled=True),
        function_permission_service=FunctionPermissionService(repo, clock=clock, require_mfa=False),
        farm_service=farm,
    )
    login_name = "platform_" + secrets.token_hex(6)
    with owner() as c:
        user = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'平台超管',%s,'ACTIVE') RETURNING user_id",
            (login_name, hash_admin_password(PASSWORD)),
        ).fetchone()[0]
        c.execute("INSERT INTO iam.user_roles(user_id,role_id,valid_from) SELECT %s,role_id,now()-interval '1 minute' "
                  "FROM iam.roles WHERE role_code='PLATFORM_SUPER_ADMIN'", (user,))
    yield {"app": app, "repo": repo, "farm": farm, "shift": shift, "platform_login": login_name}
    shift[0] = timedelta(0)


@pytest.fixture(autouse=True)
def reset_clock(display):
    display["shift"][0] = timedelta(0)


def browser(display):
    return TestClient(display["app"], base_url=ORIGIN, headers={"Origin": ORIGIN})


def login(pc, login_name, password):
    response = pc.post(ADMIN + "/auth/login", json={"login_name": login_name, "password": password})
    if response.status_code == 200:
        pc.headers["X-CSRF-Token"] = response.json()["data"]["csrf_token"]
    return response


def data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


def write(pc, method, path, body):
    return pc.request(method, ADMIN + path, json=body, headers={"Idempotency-Key": secrets.token_hex(8)})


def new_screen(display, platform):
    """平台超管建一家保险公司和它的一个大屏幕账号，返回 (insurer, account, login_name)。"""
    insurer = data(write(platform, "POST", "/insurers", {"name": "大屏保险" + secrets.token_hex(4)}), 201)
    login_name = "scr_" + secrets.token_hex(6)
    account = data(write(platform, "POST", f"/insurers/{insurer['insurer_id']}/display-accounts",
                         {"name": "会议室大屏", "login_name": login_name, "password": SCREEN_PASSWORD}), 201)
    return insurer, account, login_name


def platform_browser(display):
    pc = browser(display)
    pc.__enter__()
    assert login(pc, display["platform_login"], PASSWORD).status_code == 200
    return pc


def session_spans(user_id):
    with owner() as c:
        return c.execute(
            "SELECT idle_expires_at-issued_at, absolute_expires_at-issued_at FROM iam.admin_sessions "
            "WHERE user_id=%s AND revoked_at IS NULL ORDER BY issued_at DESC LIMIT 1", (user_id,),
        ).fetchone()


def admin_user_of(account):
    with owner() as c:
        return str(c.execute("SELECT admin_user_id FROM iam.insurer_display_accounts WHERE display_account_id=%s",
                             (account["display_account_id"],)).fetchone()[0])


def denied(response):
    assert response.status_code == 403, response.text
    return response.json()["error"]["reason_code"]


def business_user_count():
    with owner() as c:
        return c.execute("SELECT count(*) FROM farm.business_users").fetchone()[0]


def assert_no_scope_or_business_user(account, insurer, business_users_before):
    """大屏幕账号绝不能有业务人员、公司范围、基地范围、功能权限集；建账号也不写保险人员。"""
    user_id = admin_user_of(account)
    with owner() as c:
        def count(sql, value):
            return c.execute(sql, (value,)).fetchone()[0]

        assert count("SELECT count(*) FROM iam.user_organization_scopes WHERE user_id=%s", user_id) == 0
        assert count("SELECT count(*) FROM iam.user_station_scopes WHERE user_id=%s", user_id) == 0
        assert count("SELECT count(*) FROM iam.function_permission_sets WHERE user_id=%s", user_id) == 0
        assert count("SELECT count(*) FROM farm.business_users WHERE linked_admin_user_id=%s", user_id) == 0
        assert count("SELECT count(*) FROM farm.insurer_members WHERE insurer_id=%s", insurer["insurer_id"]) == 0
    assert business_user_count() == business_users_before


def test_display_account_reaches_only_insurer_reads(display):
    platform = platform_browser(display)
    business_users_before = business_user_count()
    insurer, account, login_name = new_screen(display, platform)
    assert set(account) == {"display_account_id", "insurer_id", "name", "login_name", "status", "last_login_at",
                            "version"}
    listed = data(platform.get(ADMIN + f"/insurers/{insurer['insurer_id']}/display-accounts"))["items"]
    assert [item["display_account_id"] for item in listed] == [account["display_account_id"]]
    expected = {"surface_mode": "INSURER_SCREEN", "effective_permissions": [], "route_permissions": [],
                "insurer": {"insurer_id": insurer["insurer_id"], "name": insurer["name"]},
                "insurer_account": "DISPLAY"}
    with browser(display) as pc:
        logged_in = login(pc, login_name, SCREEN_PASSWORD)
        assert logged_in.status_code == 200, logged_in.text
        assert logged_in.json()["data"]["user"]["function_access"] == expected
        assert data(pc.get(ADMIN + "/me"))["function_access"] == expected
        for path in ("/organizations", "/users", "/insurers", "/screens"):
            assert denied(pc.get(ADMIN + path)) == "INSURER_SCREEN_ONLY", path
        response = pc.post(ADMIN + "/auth/password/set", json={"new_password": "abcdefgh123"},
                           headers={"Idempotency-Key": "display-password-set"})
        assert denied(response) == "INSURER_SCREEN_ONLY"
        # 端到端：真实后台的 farm_iam_authenticator 带上大屏幕账号标记和名称，农事侧按它认人
        home = data(pc.get(FARM + "/insurer/home"))
        assert home["insurer"] == {"insurer_id": insurer["insurer_id"], "name": insurer["name"]}
        assert home["stats"]["units"] == 0
        me = data(pc.get(FARM + "/insurer/me"))
        assert me == {"insurer": {"insurer_id": insurer["insurer_id"], "name": insurer["name"]},
                      "display_name": "会议室大屏", "alert_push": False}
        data(pc.get(FARM + "/insurer/units"))
    assert_no_scope_or_business_user(account, insurer, business_users_before)
    platform.__exit__(None, None, None)


def test_suspended_display_account_cannot_log_in(display):
    platform = platform_browser(display)
    insurer, account, login_name = new_screen(display, platform)
    path = f"/insurers/{insurer['insurer_id']}/display-accounts/{account['display_account_id']}"
    with browser(display) as pc:
        assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200
        stopped = data(write(platform, "PATCH", path, {"status": "SUSPENDED", "expected_version": account["version"]}))
        assert stopped["status"] == "SUSPENDED"
        assert pc.get(ADMIN + "/me").status_code == 401
        assert login(pc, login_name, SCREEN_PASSWORD).status_code != 200
        back = data(write(platform, "PATCH", path, {"status": "ACTIVE", "expected_version": stopped["version"]}))
        assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200

        # 保险公司停用期间：会话作废、登录失败；恢复账号也不行
        suspended = data(write(platform, "PATCH", f"/insurers/{insurer['insurer_id']}",
                               {"status": "SUSPENDED", "expected_version": insurer["version"]}))
        assert pc.get(ADMIN + "/me").status_code == 401
        assert login(pc, login_name, SCREEN_PASSWORD).status_code != 200
        refused = write(platform, "PATCH", path, {"status": "ACTIVE", "expected_version": back["version"]})
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["reason_code"] == "INSURER_SUSPENDED"
        assert login(pc, login_name, SCREEN_PASSWORD).status_code != 200
        data(write(platform, "PATCH", f"/insurers/{insurer['insurer_id']}",
                   {"status": "ACTIVE", "expected_version": suspended["version"]}))
        assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200
    platform.__exit__(None, None, None)



def test_renaming_display_account_keeps_screen_logged_in(display):
    """平台改大屏幕账号名称：只改登记名，挂墙屏幕用原 Cookie 仍在登录
    （不碰电脑账号，免得它的 version 变了、会话以 USER_CHANGED 作废）。"""
    platform = platform_browser(display)
    insurer, account, login_name = new_screen(display, platform)
    path = f"/insurers/{insurer['insurer_id']}/display-accounts/{account['display_account_id']}"
    with browser(display) as pc:
        assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200
        patch = {"name": "二楼屏", "expected_version": account["version"]}
        renamed = data(write(platform, "PATCH", path, patch))
        assert renamed["name"] == "二楼屏"
        me = pc.get(ADMIN + "/me")
        assert me.status_code == 200, me.text
    platform.__exit__(None, None, None)


def close_to(span, expected):
    return abs(span - expected) < timedelta(minutes=1)


def test_display_account_session_stays_logged_in(display, apps, ins):  # noqa: F811
    platform = platform_browser(display)
    insurer, account, login_name = new_screen(display, platform)
    screen_user = admin_user_of(account)
    with browser(display) as pc:
        assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200
        idle, absolute = session_spans(screen_user)
        assert close_to(idle, TEN_YEARS) and close_to(absolute, TEN_YEARS)
        for later in (timedelta(hours=9), timedelta(days=20)):
            display["shift"][0] = later
            assert pc.get(ADMIN + "/me").status_code == 200, later
        refreshed = pc.post(ADMIN + "/auth/refresh")
        assert refreshed.status_code == 200, refreshed.text
        cookie = refreshed.headers["set-cookie"].lower()
        assert f"max-age={int(TEN_YEARS.total_seconds())}" in cookie
        pc.headers["X-CSRF-Token"] = refreshed.json()["data"]["csrf_token"]
        display["shift"][0] = timedelta(0)

        # 重设密码后旧会话作废
        path = f"/insurers/{insurer['insurer_id']}/display-accounts/{account['display_account_id']}/password"
        data(write(platform, "POST", path, {"password": "Another-pass-2026"}))
        assert pc.get(ADMIN + "/me").status_code == 401
        assert login(pc, login_name, "Another-pass-2026").status_code == 200

    # 普通后台账号（平台超管）与保险人员扫码登录的电脑账号：仍是 15 分钟 / 8 小时
    with owner() as c:
        platform_user = str(c.execute("SELECT user_id FROM iam.admin_users WHERE login_name=%s",
                                      (display["platform_login"],)).fetchone()[0])
    idle, absolute = session_spans(platform_user)
    assert close_to(idle, timedelta(minutes=15)) and close_to(absolute, timedelta(hours=8))
    verify_phone(ins.person)
    with TestClient(apps["admin"], base_url=ORIGIN, headers={"Origin": ORIGIN}) as person_pc:
        person = qr_login(person_pc, ins.client)
        assert person["user"]["function_access"]["insurer_account"] == "PERSON"
        idle, absolute = session_spans(person["user"]["user_id"])
        assert close_to(idle, timedelta(minutes=15)) and close_to(absolute, timedelta(hours=8))
    platform.__exit__(None, None, None)


def refresh_then_lose_response(pc):
    """续期一次但假装响应没到浏览器：浏览器还拿着续期前的 Cookie，像前端那样先 bootstrap 拿 CSRF 再续期。
    返回 (第一次续期是否换了令牌, 之后 bootstrap 的响应, 之后续期的响应或 None)。"""
    before = pc.cookies.get(SESSION_COOKIE)
    first = pc.post(ADMIN + "/auth/refresh")
    assert first.status_code == 200, first.text
    changed = pc.cookies.get(SESSION_COOKIE) != before
    pc.cookies.clear()
    pc.cookies.set(SESSION_COOKIE, before)
    bootstrap = pc.post(ADMIN + "/auth/session/bootstrap")
    if bootstrap.status_code != 200:
        return changed, bootstrap, None
    pc.headers["X-CSRF-Token"] = bootstrap.json()["data"]["csrf_token"]
    return changed, bootstrap, pc.post(ADMIN + "/auth/refresh")


def test_display_refresh_only_extends_and_survives_lost_response(display):
    """大屏幕账号续期不换令牌、只顺延空闲到期时间；某次续期响应丢了也不掉线。普通账号照旧换令牌、旧令牌重用作废。"""
    platform = platform_browser(display)
    insurer, account, login_name = new_screen(display, platform)
    screen_user = admin_user_of(account)
    with browser(display) as pc:
        assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200
        display["shift"][0] = timedelta(days=1)
        changed, bootstrap, second = refresh_then_lose_response(pc)
        assert not changed
        assert bootstrap.status_code == 200, bootstrap.text
        assert second is not None and second.status_code == 200, second.text
        assert f"max-age={int(TEN_YEARS.total_seconds())}" in second.headers["set-cookie"].lower()
        assert pc.get(ADMIN + "/me").status_code == 200
        with owner() as c:
            sessions, seen_ahead, tokens = c.execute(
                "SELECT count(*), max(s.last_seen_at) - now(), "
                "(SELECT count(*) FROM iam.admin_session_tokens t "
                " JOIN iam.admin_sessions s2 USING (session_id) WHERE s2.user_id=%s) "
                "FROM iam.admin_sessions s WHERE s.user_id=%s AND s.revoked_at IS NULL",
                (screen_user, screen_user),
            ).fetchone()
        # 只有一个会话、一个令牌（没有轮换出新令牌），最近活动时间已按续期时刻顺延
        assert sessions == 1 and tokens == 1
        assert close_to(seen_ahead, timedelta(days=1))

    # 普通账号（平台超管）：续期换令牌；拿续期前的令牌再来 = 重用，整族作废
    display["shift"][0] = timedelta(0)
    changed, bootstrap, second = refresh_then_lose_response(platform)
    assert changed and second is None
    assert bootstrap.status_code == 401
    assert bootstrap.json()["error"]["reason_code"] == "AUTH_SESSION_TOKEN_REUSED"
    platform.__exit__(None, None, None)


def test_identity_is_looked_up_once_per_request(display):
    platform = platform_browser(display)
    _insurer, _account, login_name = new_screen(display, platform)
    platform.__exit__(None, None, None)
    farm = display["farm"]
    principals = []
    original = farm.iam_authenticator

    def capture(request, write):
        principals.append(original(request, write))
        return principals[-1]

    farm.iam_authenticator = capture
    try:
        with browser(display) as pc:
            assert login(pc, login_name, SCREEN_PASSWORD).status_code == 200
            CountingRepository.identity_lookups = 0
            assert pc.get(ADMIN + "/me").status_code == 200
            assert CountingRepository.identity_lookups == 1

            CountingRepository.identity_lookups = 0
            pc.get(FARM + "/insurer/me")
            assert CountingRepository.identity_lookups == 1
    finally:
        farm.iam_authenticator = original
    assert principals and all(p["insurer_display"] is True for p in principals)
    assert all(p["insurer_display_name"] == "会议室大屏" for p in principals)
