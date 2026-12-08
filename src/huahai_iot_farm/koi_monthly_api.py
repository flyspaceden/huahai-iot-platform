"""锦鲤月度养殖报告：列表接口与文件权限（计划 KOI_MONTHLY_REPORT_PLAN_20261208 Task 7、约定 C）。

- 列表 GET /organizations/{organization_id}/koi/monthly-reports：
  {"can_download": bool, "items": [{"month": "YYYY-MM", "state", "asset_id", "generated_at"}]}，
  按月份倒序最多 36 条；对外四种状态 READY / EMPTY / FAILED / PENDING（库里的 QUEUED、RUNNING 都报 PENDING，
  但月份早于当前应出月份（koi_monthly_worker.due_month）的 QUEUED / RUNNING 报 FAILED：
  生成任务只做当前应出的月，更早的月份不会再有人接着做）；
  asset_id 只在 READY 时给，generated_at 只在 READY / EMPTY 时给（北京时间）。
- 谁能看（后端唯一判定，can_view）：公司超级管理员（tx.is_company_permission_owner()），
  或成员职责是场长 / 公司管理员（MANAGER / COMPANY_ADMIN）且范围是全公司（ALL_COMPANY）。
  能下载 = 能看且（公司超级管理员，或有 reports.download）。
  其余一律 404：养殖员、技术员、只看、只看大屏、大屏幕账号、保险查看替身（INSURER_VIEWER）、别的公司；
  不是锦鲤公司也 404（这里不用 require_koi 的 409，免得向没权限的人露出“这是锦鲤功能”）。
- 文件：不另开下载路由，走通用的 POST …/media/{asset_id}/access-url 与 GET …/download；
  media._asset_access 遇到 KOI_MONTHLY_REPORT 调本模块 authorize_asset（排在通用分支之前），
  只认某行 READY 报告当前的 asset_id。
- 给锦鲤老板看，不给保险公司：保险查看替身在 tx.membership() 里是 INSURER_VIEWER、
  is_company_permission_owner() 为假，按上面的口径自然 404，且在碰库之前就拒。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Request

from .koi_manual import is_koi
from .koi_monthly_worker import due_month
from .repository import FarmError, fail

ORG = "/organizations/{organization_id}"
VIEW_ROLES = frozenset({"MANAGER", "COMPANY_ADMIN"})
DOWNLOAD = "reports.download"
PURPOSE = "KOI_MONTHLY_REPORT"
LIMIT = 36
BEIJING = ZoneInfo("Asia/Shanghai")
PUBLIC_STATE = {
    "QUEUED": "PENDING", "RUNNING": "PENDING", "READY": "READY", "EMPTY": "EMPTY", "FAILED": "FAILED",
}


def can_view(tx) -> bool:
    if tx.is_company_permission_owner():
        return True
    try:
        member = tx.membership()
    except FarmError as exc:
        if exc.status in {403, 404}:
            return False
        raise
    return member.get("role_code") in VIEW_ROLES and member.get("scope_mode") == "ALL_COMPANY"


def can_download(tx) -> bool:
    return can_view(tx) and (tx.is_company_permission_owner() or DOWNLOAD in tx.permissions())


def _require_view(tx) -> None:
    # 先判人（保险查看替身等不碰库就拒），再判公司类型；两者都答 404
    if not can_view(tx) or not is_koi(tx):
        fail()


def _current_month(now: datetime) -> date | None:
    """当前应出的月份；本月 1 日 06:00 以前（还没轮到上个月）取再上一个月。"""
    return due_month(now) or due_month(now - timedelta(days=1))


def _item(row, current: date | None) -> dict:
    state = PUBLIC_STATE[row["state"]]
    if state == "PENDING" and current is not None and row["month"] < current:
        state = "FAILED"  # 已过了它的生成期，生成任务不会再接着做
    generated = row["generated_at"] if state in {"READY", "EMPTY"} else None
    return {
        "month": row["month"].strftime("%Y-%m"),
        "state": state,
        "asset_id": str(row["asset_id"]) if state == "READY" and row["asset_id"] else None,
        "generated_at": generated.astimezone(BEIJING).isoformat() if generated else None,
    }


def list_reports(tx, now: datetime | None = None) -> dict:
    _require_view(tx)
    current = _current_month(now or datetime.now(UTC))
    rows = tx.all(
        """SELECT month, state, asset_id, generated_at FROM farm.koi_monthly_reports
        WHERE organization_id=%s ORDER BY month DESC LIMIT %s""",
        (tx.org, LIMIT),
    )
    return {"can_download": can_download(tx), "items": [_item(row, current) for row in rows]}


def authorize_asset(tx, asset: dict, *, purpose: str) -> dict:
    """通用文件接口遇到月报文件时的判定：没权限 / 非锦鲤公司 404，下载没有“下载报告”403，
    不是某行 READY 报告当前的文件 404。"""
    if asset.get("upload_purpose") != PURPOSE:
        fail()
    _require_view(tx)
    if purpose not in {"VIEW", "DOWNLOAD"}:
        fail("VALIDATION_FAILED", "文件访问用途无效", 422)
    if purpose == "DOWNLOAD" and not can_download(tx):
        fail("SCOPE_FORBIDDEN", "当前账号没有下载报告的权限，请联系公司超级管理员", 403)
    current = tx.one(
        """SELECT 1 AS ok FROM farm.koi_monthly_reports
        WHERE organization_id=%s AND asset_id=%s AND state='READY'""",
        (tx.org, asset["asset_id"]),
    )
    if not current:
        fail()
    return asset


def install(router, run, service):
    @router.get(ORG + "/koi/monthly-reports")
    def koi_monthly_reports(request: Request, organization_id: UUID):
        return run(request, organization_id, list_reports)
