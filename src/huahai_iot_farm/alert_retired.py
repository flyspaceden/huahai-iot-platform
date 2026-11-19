"""旧预警接口的停用：写接口返回 410，读接口返回空结果并带升级提示。

例外：旧版首页/预警页（9924479 及更早）读 /alert-center 系列时要求返回里有 health，
否则显示“预警中心返回不完整，请重试”，看不到升级提示。这三条读接口改为返回 410 UPGRADE_REQUIRED：
旧客户端把服务端中文 message 原样显示为“预警已升级，请更新小程序”（错误体里同样带 upgrade_required）。

新预警（farm.alerts）上线后，旧规则/基线/测点/鱼种标准/导入/试算等一整套预警配置不再生效。
旧版小程序仍会调用这些路径：如果继续成功，用户会以为“配了却没有提醒”；所以明确告知“请更新小程序”。
路由保持注册（旧客户端得到清晰的提示，而不是 404），数据与旧表不再读写。
"""

import re
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

REASON_CODE = "UPGRADE_REQUIRED"
MESSAGE = "预警已升级，请更新小程序"
STATUS = 410

# 组织路径（/organizations/{organization_id}）之后的部分
RETIRED_READS = (
    "/alert-center",
    "/alert-center/demo",
    "/alert-center/{alert_id}/explanation",
    "/alert-overview",
    "/alert-rules",
    "/alert-rules/{rule_id}",
    "/alert-rules/{rule_id}/versions",
    "/alert-rules/{rule_id}/versions/{version}/sources",
    "/units/{unit_id}/alert-plan",
    "/alert-simulation-options",
    "/alert-simulations",
    "/alert-simulations/{simulation_id}",
    "/alert-baselines",
    "/alert-baselines/{baseline_id}/versions",
    "/alert-point-options",
    "/units/{unit_id}/alert-points",
    "/units/{unit_id}/alert-points/{point_id}/versions",
    "/species-alert-standards",
    "/species-alert-standards/history",
    "/units/{unit_id}/species-stage-changes",
    "/units/{unit_id}/species-alerts",
    "/units/{unit_id}/species-alerts/history",
    "/units/{unit_id}/alert-rules",
    "/alert-rule-import-options",
    "/alert-rule-imports",
    "/alert-rule-imports/{import_id}",
    "/alert-rule-imports/{import_id}/pages",
    "/alert-rule-import-candidates/{candidate_id}",
    "/alert-rule-import-candidates/{candidate_id}/versions",
    "/alert-rule-import-candidates/{candidate_id}/versions/{version}",
)
# 旧首页/预警页实际调用、且只认带 health 的完整返回的读接口：返回 410 让旧客户端显示升级提示
GONE_READS = (
    "/alert-center",
    "/alert-center/demo",
    "/alert-center/{alert_id}/explanation",
)
RETIRED_WRITES = (
    ("POST", "/alert-center/{alert_id}/mute"),
    ("POST", "/alert-rules"),
    ("PUT", "/alert-rules/{rule_id}"),
    ("POST", "/alert-rules/{rule_id}/check"),
    ("POST", "/alert-rules/{rule_id}/activate"),
    ("POST", "/alert-rules/{rule_id}/disable"),
    ("POST", "/alert-simulations"),
    ("POST", "/alert-baselines"),
    ("PUT", "/alert-baselines/{baseline_id}"),
    ("POST", "/alert-baselines/{baseline_id}/confirm"),
    ("POST", "/units/{unit_id}/alert-points"),
    ("PUT", "/species-alert-standards"),
    ("POST", "/units/{unit_id}/species-stage-changes"),
    ("PUT", "/units/{unit_id}/species-alerts"),
    ("PUT", "/units/{unit_id}/alert-rules"),
    ("POST", "/alert-rule-imports"),
    ("POST", "/alert-rule-imports/{import_id}/extract"),
    ("POST", "/alert-rule-imports/{import_id}/cancel"),
    ("POST", "/alert-rule-imports/{import_id}/candidates"),
    ("PUT", "/alert-rule-import-candidates/{candidate_id}"),
    ("POST", "/alert-rule-import-candidates/{candidate_id}/skip"),
    ("POST", "/alert-rule-import-candidates/{candidate_id}/create-draft"),
)


def _pattern(path):
    return re.compile("^" + re.sub(r"\{\w+\}", "[^/]+", path) + "$")


_RETIRED = {("GET", _pattern(path)) for path in RETIRED_READS} | {
    (method, _pattern(path)) for method, path in RETIRED_WRITES
}


def is_retired(method, tail):
    """tail = /organizations/{org} 之后的路径（以 / 开头，不含查询串）。"""
    return any(m == method and rx.match(tail) for m, rx in _RETIRED)


def install(router, service, result, org_path):
    """注册停用的旧预警路径。仍要求有效登录（未登录/无权的请求与以前一样被拒，不会借此探测数据）。"""

    def read(request: Request, organization_id: UUID):
        service.context(request, organization_id)
        return result(
            request,
            {
                "items": [],
                "has_more": False,
                "next_cursor": None,
                "upgrade_required": True,
                "message": MESSAGE,
                "reason_code": REASON_CODE,
            },
        )

    def gone_read(request: Request, organization_id: UUID):
        service.context(request, organization_id)
        return JSONResponse(
            status_code=STATUS,
            headers={"Cache-Control": "private, no-store"},
            content={
                "error": {"reason_code": REASON_CODE, "message": MESSAGE, "upgrade_required": True},
                "trace_id": getattr(request.state, "trace_id", str(uuid4())),
            },
        )

    def write(request: Request, organization_id: UUID):
        from .repository import FarmError

        service.context(request, organization_id)
        raise FarmError(REASON_CODE, MESSAGE, STATUS)

    for path in RETIRED_READS:
        handler = gone_read if path in GONE_READS else read
        router.add_api_route(org_path + path, handler, methods=["GET"], name="retired-alert-read")
    for method, path in RETIRED_WRITES:
        router.add_api_route(org_path + path, write, methods=[method], name="retired-alert-write")
