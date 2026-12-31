"""Map existing HTTP operations to the fixed IAM permission catalogue."""
from __future__ import annotations

from dataclasses import dataclass

PREFIX = "/api/iot/admin/v1"


@dataclass(frozen=True)
class RoutePermission:
    code: str
    surface: str = "BACKEND"
    also: tuple[str, ...] = ()  # 还要同时有的权限


def route_permission(path: str, method: str, *, body: dict | None = None, query: dict | None = None) -> RoutePermission | None:
    """None is reserved for authentication and the caller's own session metadata."""
    if path.startswith("/api/iot/farm/v1/"):
        # 含人员页“大屏幕”标签的 /organizations/{id}/screen-accounts（迁移 022）：管理要进后台，
        # 只看大屏的账号（含大屏幕账号本身）一律拒绝；谁能管哪些账号由数据库函数再判定。
        return RoutePermission("surface.backend.access")
    relative = path.removeprefix(PREFIX)
    parts = [part for part in relative.split("/") if part and not part.startswith("{")]
    read = method in {"GET", "HEAD"}
    head = parts[0] if parts else ""
    if head == "auth" or relative in {"/me", "/me/logins"}:
        return None
    if head in {"permission-items", "role-definitions", "platform-settings", "insurers", "crops", "stock",
                "billing"}:
        # 权限清单任何登录者可读；职责设置、平台开关、保险公司授权、作物管理、设备进出库只平台超管
        # （接口与数据库函数各判一次）；AI 用量与模型成本（billing）只平台超管，由接口判。
        return RoutePermission("surface.backend.access")
    if head == "organizations" and "ai-report-access" in parts:
        # 按公司开通 AI 分析报告：只平台超管（接口与数据库函数各判一次），不走公司资料的读写权限。
        return RoutePermission("surface.backend.access")
    if head == "device-platform":
        # 平台运维（探头型号名单与登记）：只平台超管，接口与数据库函数各判一次。
        return RoutePermission("surface.backend.access")
    if head == "resource-options" and read:
        return RoutePermission("surface.backend.access")
    if head == "ponds" and read:
        return RoutePermission("surface.backend.access")
    if head == "organizations" and "super-admins" in parts:
        # 公司超级管理员名单与添加：与负责人管理同一权限；数据库函数再判定平台或本公司超管。
        return RoutePermission("iam:permissions:manage")
    if head in {"screens", "screen-overview", "remote-sensing"} and read:
        return RoutePermission("screen:read", "SCREEN")
    if any(part.startswith("screen-") for part in parts):
        return RoutePermission("screen:read" if read else "screen:publish" if
                               any(part in {"screen-publish", "screen-rollback", "screen-status", "publish"}
                                   for part in parts) else "screen:template-manage" if "screen-profile" in parts else "screen:configure")
    if head in {"users", "roles", "permissions"}:
        # 这一组只剩读取；写请求不应到达，万一到达按最严的身份权限处理。
        code = ("iam:role:read" if head != "users" else "iam:user:read") if read else "iam:role:assign"
        return RoutePermission(code)
    if head == "organizations":
        return RoutePermission("organization:read" if read else "organization:update")
    if head in {"stations", "overview"}:
        return RoutePermission("station:read" if read else "station:update")
    if head == "gateways" and "channel-calibrations" in parts:
        return RoutePermission("sensor:calibrate" if not read or query and query.get("editing") == "true" else "sensor:read")
    if head in {"gateway-install-bundles", "gateway-onboardings", "gateway-app-releases", "gateway-app-deployments", "gateways", "mqtt"}:
        if query and query.get("initial") == "true" and (head == "gateway-install-bundles" and read or
                head == "gateway-onboardings" and (read or relative != "/gateway-onboardings")):
            return RoutePermission("gateway:create")
        if (read and relative.startswith("/gateway-app-releases/")
                and query and query.get("files") == "true"):
            # 取程序文件插 USB 换程序：写之前要先登记一次升级，所以两项都要
            return RoutePermission("gateway:create", also=("gateway:update",))
        if method == "POST" and relative == "/gateway-app-deployments" \
                and isinstance(body, dict) and body.get("replace_pending"):
            # 插 USB 换程序时顶掉卡住的升级，和取程序文件一样两项都要
            return RoutePermission("gateway:update", also=("gateway:create",))
        if method == "POST" and relative == "/gateway-onboardings/station-place":
            return RoutePermission("gateway:create")
        if method == "POST" and relative == "/gateway-onboardings/lookup":
            return RoutePermission("gateway:create")
        if method == "POST" and relative == "/gateway-onboardings":
            return RoutePermission("gateway:update" if body and body.get("gateway_id") is not None else "gateway:create")
        if method == "POST" and relative == "/gateways":
            return RoutePermission("gateway:create")
        if "channel-telemetry" in parts:
            return RoutePermission("telemetry:read")
        if read:
            return RoutePermission("gateway:read")
        if "credential-versions" in parts:
            return RoutePermission("gateway:credential:rotate")
        if "activate" in parts or head == "mqtt" and "review" in parts:
            return RoutePermission("gateway:activate")
        if "revoke" in parts:
            return RoutePermission("gateway:revoke")
        if "diagnostic-reads" in parts or "address-changes" in parts:
            return RoutePermission("sensor:create")
        return RoutePermission("gateway:update")
    if head in {"sensor-initializations", "sensor-initialization-options"}:
        return RoutePermission("sensor:create")
    if head == "sensor-model-requests" and not read:
        return RoutePermission("sensor:create")
    if head == "sensors" and parts[-1] == "calibration-targets":
        return RoutePermission("sensor:calibrate")
    if head.startswith("sensor-") or head in {"sensors", "measurement-points"}:
        if method == "POST" and relative in {"/measurement-points", "/sensors"}:
            return RoutePermission("sensor:create")
        return RoutePermission("sensor:read" if read else "sensor:calibrate" if "calibrations" in parts else "sensor:update")
    if head == "batches":
        return RoutePermission("batch:read" if read else "batch:cancel" if "cancel" in parts else "batch:update")
    if head == "inspections":
        return RoutePermission("inspection:read" if read else "inspection:finalize" if "finalize" in parts else "inspection:create")
    if head == "alerts":
        return RoutePermission("alert:read" if read else "alert:ack" if any(p in {"ack", "acknowledge"} for p in parts) else "alert:dispose")
    if head in {"aquaculture", "aquaculture-real", "water-monitor", "disease-demo"}:
        return RoutePermission(("station:read" if head in {"water-monitor", "disease-demo"} else "alert:read")
                               if read else "alert:ack" if head == "aquaculture" and "ack" in parts else "station:update")
    if head == "decision-advice":
        return RoutePermission("advice:read" if read else "advice:review")
    if head in {"feeding-plans", "feeding-ledgers", "feeding"}:
        return RoutePermission("feeding:read" if read else "feeding:prepare" if "prepare-command" in parts else
                               "feeding:safety_release" if any(p in {"release", "release-request"} for p in parts) else
                               "feeding:safety_lock" if "safety-locks" in parts else "feeding:review")
    if head == "telemetry":
        return RoutePermission("telemetry:read")
    if head == "telemetry-corrections":
        return RoutePermission("telemetry:read" if read else "telemetry:correct")
    if head in {"metrics", "metric-change-requests"}:
        return RoutePermission("metric:read" if read else "metric:change")
    if head == "change-requests":
        if parts[-1] in {"calibration-submit", "calibration-reviews", "calibration-apply"}:
            return RoutePermission("sensor:calibrate")
        return RoutePermission("change_request:read" if read else "iam:role:assign")
    if head in {"audit-logs", "audit-exports"}:
        return RoutePermission("audit:read" if read else "audit:export")
    if head == "ingest":
        # 接入消息与拒绝列表都按“查看接入消息与拒绝”（telemetry:read）；审计码只给平台。
        return RoutePermission("telemetry:read")
    if head == "system":
        return RoutePermission("admin_job:read" if read and "jobs" in parts else "system:read" if read else "admin_job:create")
    return RoutePermission("UNREGISTERED_OPERATION")
