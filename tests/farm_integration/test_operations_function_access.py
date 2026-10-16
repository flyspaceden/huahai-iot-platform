"""公司内健康／接入读取遵循各自授权，全局拒绝证据保留平台资格。"""
from uuid import uuid4

import psycopg
from test_function_http_postgres import P, PRIVATE, http_environment as http_environment
from test_monitor_function_access import session_client

from huahai_iot_farm.local_fixture import LOCAL_IDS


def test_health_grant_and_ingest_read_mapping_keep_global_evidence_closed(http_environment):
    clients, uid = http_environment
    platform, viewer = clients["platform"], clients["viewer"]
    path = P + f"/organizations/{LOCAL_IDS['organization_id']}/users/{uid}/function-permissions"

    def grant(telemetry, audit):
        version = platform.get(path).json()["data"]["version"]
        response = platform.put(path, json={
            "client_command_id": str(uuid4()), "expected_version": version,
            "surface_mode": "BACKEND_AND_SCREEN", "reason": "本地公司运营摘要权限",
            "grants": [{"permission_code": "system:read", "allowed": True},
                       {"permission_code": "telemetry:read", "allowed": telemetry},
                       {"permission_code": "audit:read", "allowed": audit}],
        })
        assert response.status_code == 200, response.text

    grant(True, False)
    response = viewer.get(P + "/system/health")
    assert response.status_code == 200, response.text
    response = viewer.get(P + "/ingest/messages")
    assert response.status_code == 200, response.text
    assert viewer.get(P + "/ingest/rejections").status_code == 403
    assert viewer.get(P + "/me").json()["data"]["roles"] == ["VIEWER"]
    grant(False, True)
    assert viewer.get(P + "/ingest/messages").status_code == 403
    assert viewer.get(P + "/ingest/rejections").status_code == 403
    with psycopg.connect((PRIVATE / "owner-dsn").read_text()) as connection:
        assert connection.info.dbname == "huahai_farm_local_20261015"
        connection.execute("INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
                           (uid, LOCAL_IDS["other_organization_id"]))
    other = P + f"/organizations/{LOCAL_IDS['other_organization_id']}/users/{uid}/function-permissions"
    response = platform.put(other, json={
        "client_command_id": str(uuid4()), "expected_version": 0,
        "surface_mode": "BACKEND_AND_SCREEN", "reason": "另一公司不授系统摘要",
        "grants": [{"permission_code": "system:read", "allowed": False}],
    })
    assert response.status_code == 200, response.text
    with session_client({"clients": clients, "viewer_id": uid}) as multi_viewer:
        response = multi_viewer.get(P + "/system/health")
        assert response.status_code == 200, response.text
        assert multi_viewer.get(P + "/ingest/rejections").status_code == 403
