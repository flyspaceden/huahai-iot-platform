"""公司内健康／接入读取遵循各自授权，全局拒绝证据保留平台资格。"""
from test_function_http_postgres import P, adjust, join, http_environment as http_environment
from test_monitor_function_access import session_client

from huahai_iot_farm.local_fixture import LOCAL_IDS


def test_health_grant_and_ingest_read_mapping_keep_global_evidence_closed(http_environment):
    clients, uid = http_environment
    viewer = clients["viewer"]

    def grant(telemetry):
        # 审计码（audit:*）已是平台专属，不再授给公司内人员；接入消息与拒绝列表都挂 telemetry:read
        adjust(uid, LOCAL_IDS["organization_id"], [
            {"permission_code": "system:read", "allowed": True},
            {"permission_code": "telemetry:read", "allowed": telemetry},
        ])

    grant(True)
    response = viewer.get(P + "/system/health")
    assert response.status_code == 200, response.text
    response = viewer.get(P + "/ingest/messages")
    assert response.status_code == 200, response.text
    # 拒绝列表仍是平台全局证据：路由层放行后由接口的全局角色门禁拒绝
    assert viewer.get(P + "/ingest/rejections").status_code == 403
    assert viewer.get(P + "/me").json()["data"]["roles"] == ["VIEWER"]
    grant(False)
    assert viewer.get(P + "/ingest/messages").status_code == 403
    assert viewer.get(P + "/ingest/rejections").status_code == 403
    # 另一公司也是成员（触发器补公司范围），且不授系统摘要
    join(uid, LOCAL_IDS["other_organization_id"])
    adjust(uid, LOCAL_IDS["other_organization_id"], [{"permission_code": "system:read", "allowed": False}])
    with session_client({"clients": clients, "viewer_id": uid}) as multi_viewer:
        response = multi_viewer.get(P + "/system/health")
        assert response.status_code == 200, response.text
        assert multi_viewer.get(P + "/ingest/rejections").status_code == 403
