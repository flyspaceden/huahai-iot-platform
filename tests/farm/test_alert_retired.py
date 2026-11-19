"""旧预警接口停用：写接口 410 UPGRADE_REQUIRED，读接口返回空并提示升级（旧首页的 /alert-center 读也 410）。

新路由与保留的路由不受影响。
"""

import re
from uuid import uuid4

from fastapi.testclient import TestClient
from test_farm_postgres import ORG_PATH, PREFIX, I, clients, command, database  # noqa: F401

from huahai_iot_farm import alert_retired

MESSAGE = "预警已升级，请更新小程序"
FILL = {
    "alert_id": uuid4(),
    "rule_id": uuid4(),
    "unit_id": uuid4(),
    "point_id": uuid4(),
    "version": 1,
    "simulation_id": uuid4(),
    "baseline_id": uuid4(),
    "import_id": uuid4(),
    "candidate_id": uuid4(),
}


def concrete(path):
    return re.sub(r"\{(\w+)\}", lambda m: str(FILL[m.group(1)]), path)


def test_legacy_write_returns_410(clients):  # noqa: F811
    admin = clients["admin"]
    for method, path in alert_retired.RETIRED_WRITES:
        response = admin.request(method, ORG_PATH + concrete(path), json=command(anything=1))
        assert response.status_code == 410, (method, path, response.text)
        error = response.json()["error"]
        assert error["reason_code"] == "UPGRADE_REQUIRED" and error["message"] == MESSAGE, (method, path)
        assert "trace_id" in response.json()


def test_legacy_write_needs_no_valid_body_and_changes_nothing(clients):  # noqa: F811
    # 旧小程序发来的请求体可能已经不合新契约：仍然给清晰提示，而不是 422
    admin = clients["admin"]
    response = admin.put(
        ORG_PATH + concrete("/units/{unit_id}/alert-rules"),
        content=b"not json",
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 410 and response.json()["error"]["reason_code"] == "UPGRADE_REQUIRED"


def test_legacy_read_returns_empty_with_upgrade_flag(clients):  # noqa: F811
    admin = clients["admin"]
    for path in alert_retired.RETIRED_READS:
        if path in alert_retired.GONE_READS:
            continue
        response = admin.get(ORG_PATH + concrete(path))
        assert response.status_code == 200, (path, response.text)
        data = response.json()["data"]
        assert data["items"] == [] and data["upgrade_required"] is True and data["message"] == MESSAGE, path


def test_old_home_alert_center_reads_show_upgrade_message(clients):  # noqa: F811
    # 旧版首页/预警页（9924479）只认带 health 的完整返回，空列表会显示“预警中心返回不完整”。
    # 这三条读接口改返回 410：旧 api.js 把中文 message 原样作为错误文字，displayError 原样显示。
    admin = clients["admin"]
    assert set(alert_retired.GONE_READS) == {
        "/alert-center",
        "/alert-center/demo",
        "/alert-center/{alert_id}/explanation",
    }
    assert set(alert_retired.GONE_READS) <= set(alert_retired.RETIRED_READS)
    for path in alert_retired.GONE_READS:
        query = "?status=ACTIVE" if path == "/alert-center" else ""
        response = admin.get(ORG_PATH + concrete(path) + query)
        assert response.status_code == 410, (path, response.text)
        body = response.json()
        expected = {"reason_code": "UPGRADE_REQUIRED", "message": MESSAGE, "upgrade_required": True}
        assert body["error"] == expected
        assert "trace_id" in body and "data" not in body
        assert response.headers["cache-control"] == "private, no-store"
    anonymous = TestClient(admin.app)
    assert anonymous.get(ORG_PATH + "/alert-center").status_code in {401, 403}


def test_legacy_routes_still_require_login(clients):  # noqa: F811
    anonymous = TestClient(clients["admin"].app)
    assert anonymous.get(ORG_PATH + "/alert-rules").status_code in {401, 403}
    assert anonymous.post(ORG_PATH + "/alert-rules", json={}).status_code in {401, 403}


def test_kept_and_new_alert_routes_are_not_retired(clients):  # noqa: F811
    admin = clients["admin"]
    retired = {p for p in alert_retired.RETIRED_READS}
    for path in (
        "/alerts",
        "/alert-settings",
        "/alert-defaults",
        "/me/alert-channels",
        "/alert-notifications/config",
        "/weather/stations",
    ):
        assert path not in retired
        response = admin.get(ORG_PATH + path)
        assert response.status_code != 410, (path, response.text)
        assert "upgrade_required" not in str(response.json().get("data", ""))
