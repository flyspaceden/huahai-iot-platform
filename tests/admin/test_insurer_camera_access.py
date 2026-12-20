"""平台后台：保险公司相机照片总开关 PUT /insurers/{insurer_id}/camera-access（大屏看相机照片 Task 5）。

- 真库对接：接口层经 HTTP 调用，_protected_rpc 接到本机测试库的一个事务（照 test_insurer_admin_postgres），
  用例结束回滚；开通后版本 1，保险公司列表里 camera_enabled 为真。
- 内存仓库：非平台超管 403、缺 Idempotency-Key 428，都不进库。"""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_insurer_admin_api import build, login
from test_insurer_admin_postgres import ORIGIN, PASSWORD, P, TxRepository

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.security import hash_admin_password

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))
from test_insurers_070_postgres import _act_as, _admin_user, _create, _owner_tx  # noqa: E402

INSURER = "22222222-3333-4444-8555-666666666666"


@pytest.fixture
def api():
    with _owner_tx(apply=False) as c:
        db_user, db_session = _admin_user(c, "相机开关平台超管", platform=True)
        _act_as(c, db_user, db_session)
        insurer = _create(c, "相机开关保险")
        c.execute("RESET ROLE")
        user = AdminUser("platform", "platform", "平台超管", hash_admin_password(PASSWORD),
                         frozenset({SystemRole.PLATFORM_SUPER_ADMIN}))
        repo = TxRepository(c, db_user, db_session, users=[user])
        settings = AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False)
        app = create_admin_app(repository=repo, settings=settings)
        client = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        with client:
            csrf = login(client, "platform")
            yield client, csrf, insurer["insurer_id"]


def _put(client, csrf, insurer_id, body, key="cam-key-1"):
    headers = {"X-CSRF-Token": csrf}
    if key:
        headers["Idempotency-Key"] = key
    return client.put(P + f"/insurers/{insurer_id}/camera-access", json=body, headers=headers)


def test_platform_turns_camera_on_and_list_shows_it(api):
    client, csrf, insurer_id = api
    body = {"enabled": True, "expected_version": 0, "reason": "买了摄像头"}
    on = _put(client, csrf, insurer_id, body)
    assert on.status_code == 200, on.text
    value = on.json()["data"]
    assert (value["insurer_id"], value["enabled"], value["version"]) == (insurer_id, True, 1)
    assert _put(client, csrf, insurer_id, body).json()["data"] == value  # 同一个 Key 重放
    listed = client.get(P + "/insurers").json()["data"]["items"]
    mine = next(item for item in listed if item["insurer_id"] == insurer_id)
    assert (mine["camera_enabled"], mine["camera_version"]) == (True, 1)
    # 版本不对 → 409 VERSION_CONFLICT；已经是这个状态 → 409 SETTING_UNCHANGED
    stale = _put(client, csrf, insurer_id, {"enabled": False, "expected_version": 0, "reason": "关"}, "k2")
    assert (stale.status_code, stale.json()["error"]["reason_code"]) == (409, "VERSION_CONFLICT")
    same = _put(client, csrf, insurer_id, {"enabled": True, "expected_version": 1, "reason": "再开"}, "k3")
    assert (same.status_code, same.json()["error"]["reason_code"]) == (409, "SETTING_UNCHANGED")


def test_body_is_validated_before_db(api):
    client, csrf, insurer_id = api
    for body in ({"enabled": "true", "expected_version": 0, "reason": "开"},
                 {"enabled": True, "expected_version": -1, "reason": "开"},
                 {"enabled": True, "expected_version": 0, "reason": ""},
                 {"enabled": True, "expected_version": 0, "reason": "长" * 201}):
        assert _put(client, csrf, insurer_id, body).status_code == 422


def test_camera_access_is_platform_only_and_needs_idempotency_key():
    body = {"enabled": True, "expected_version": 0, "reason": "开"}
    for name in ("viewer", "company"):
        client, repo = build()
        with client:
            denied = _put(client, login(client, name), INSURER, body)
            assert denied.status_code == 403 and denied.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
        assert repo.calls == []
    client, repo = build()
    with client:
        missing = _put(client, login(client, "platform"), INSURER, body, key=None)
        assert missing.status_code == 428
        assert missing.json()["error"]["reason_code"] == "IDEMPOTENCY_KEY_REQUIRED"
    assert repo.calls == []
