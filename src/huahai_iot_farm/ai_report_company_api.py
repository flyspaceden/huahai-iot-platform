"""养殖公司查看公司版承保基地 AI 分析报告（AI 报告第 1 期 Task 14）。

- 列表 GET /organizations/{organization_id}/ai-reports：库函数 farm.company_ai_reports()（迁移 096）给出
  这家公司（已开通时）能看的报告——“同一基地只露一串”、只给带公司版文件的最新版、没有任何保险字段，
  全部由库判；这里只再按“这个人能不能看这个基地”过滤，不增、不并、不另算。
  没开通：200 {enabled:false, can_download, items:[]}（小程序只在有报告查看权时才调）。
- 文件：不另开下载路由，走通用的 POST …/media/{asset_id}/access-url 与 GET …/download；
  media._asset_access 遇到 AI_REPORT_COMPANY 调本模块 authorize_asset，遇到 AI_REPORT_INSURER 一律 404。
- “能看这个基地”沿用报告域的基地共享只读（quality_reports.read_scope_sql：基地本身或其中任一塘的
  当前授权；只看大屏、保险查看替身都不享受）。reports.read 是按基地派生的共享阅读码，不在有效权限集合里，
  所以路由层不预检它，进业务事务后用 quality_reports.require_any 判。
- 保险查看替身（INSURER_VIEWER）进这里一律 404（库函数在保险查看上下文里本来就什么都不给）。
- generated_at 等时间原样返回（前端按北京时间显示）。
- AI 会员（收费第二期 Task 10，迁移 116）：平台手动开关关着时，报告涉及的塘和地块里
  至少有一个已开通 AI 会员也能看。先走 096 的原函数（开关开着时和以前完全一样）；
  没给出来才问收费服务要已开通对象，交给 116 的 *_for_units 函数筛。
  只在收费总开关为 OBSERVE / ENFORCE 时这样放行；METER_ONLY、收费服务没接或连不上（quota 回 None）
  一律和第一期一样只看手动开关（METER_ONLY 不改变任何行为，故障也不能把报告放给所有公司）。
  给保险公司的那份不受影响。"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import Request

from . import quality_reports as reports
from .ai_report_periods import TITLES, Period, period_label
from .repository import fail

ORG = "/organizations/{organization_id}"
KINDS = frozenset(TITLES)

# install() 时记下农事服务：通用文件接口（media._asset_access）只把 tx 交过来，取 ai_gate 要靠它
_service = None


def _gate(service):
    return getattr(service, "ai_gate", None)


# 收费总开关这两档才按已开通对象放行报告；METER_ONLY 和第一期完全一样
_UNIT_ACCESS_MODES = frozenset({"OBSERVE", "ENFORCE"})


def _entitled_units(tx, gate) -> list[str]:
    """开关关着时额外放行的单元（已开通对象里合法的 UUID，其余跳过）；
    收费服务没接、连不上、总开关是 METER_ONLY 或认不出时回空列表 = 不额外放行（同第一期）。"""
    if gate is None or not getattr(gate, "configured", True):
        return []
    quota = gate.quota(str(tx.org))
    if not isinstance(quota, dict) or quota.get("mode") not in _UNIT_ACCESS_MODES:
        return []
    raw = quota.get("entitled_object_ids")
    units = set()
    for value in raw if isinstance(raw, list) else []:
        try:
            units.add(str(UUID(str(value))))
        except ValueError:
            continue
    return sorted(units)


def _not_insurer_view(tx) -> None:
    """保险查看替身不能走养殖公司的报告接口。"""
    if tx.membership().get("role_code") == "INSURER_VIEWER":
        fail()


def _visible_stations(tx, station_ids) -> set[str]:
    """这些基地里当前这个人能看的（报告域的基地共享只读口径）。"""
    if not station_ids:
        return set()
    scope, args = reports.read_scope_sql(tx, "st")
    rows = tx.all(
        f"""SELECT st.station_id FROM iot.stations st
        WHERE st.organization_id=%s AND st.station_id=ANY(%s::uuid[]) AND ({scope})""",
        (tx.org, sorted(station_ids), *args),
    )
    return {str(row["station_id"]) for row in rows}


def _item(row) -> dict:
    period = Period(row["kind"], int(row["index"]), date.fromisoformat(row["period_start"]),
                    date.fromisoformat(row["period_end"]))
    return {
        "report_id": str(row["report_id"]),
        "station_id": str(row["station_id"]),
        "station_name": row["station_name"],
        "title": TITLES[row["kind"]],
        "period_label": period_label(period),
        "report_no": row["company_no"],
        "version": row["version"],
        "generated_at": row["generated_at"],
        "asset_id": str(row["asset_id"]),
    }


def list_reports(tx, gate=None) -> dict:
    _not_insurer_view(tx)
    reports.require_any(tx, {reports.READ})
    listed = tx.one("SELECT farm.company_ai_reports() AS value")["value"] or {}
    if not listed.get("enabled"):
        units = _entitled_units(tx, gate)
        if units:
            listed = tx.one(
                "SELECT farm.company_ai_reports_for_units(%s::uuid[]) AS value", (units,)
            )["value"] or {}
    can_download = reports.DOWNLOAD in tx.permissions()
    rows = [row for row in listed.get("items") or [] if row.get("kind") in KINDS]
    visible = _visible_stations(tx, {str(row["station_id"]) for row in rows})
    # 顺序沿用库函数（期初新的在前）
    items = [_item(row) for row in rows if str(row["station_id"]) in visible]
    return {"enabled": bool(listed.get("enabled")), "can_download": can_download, "items": items}


def authorize_asset(tx, asset: dict, *, purpose: str) -> dict:
    """通用文件接口遇到公司版报告文件时的判定：只认库函数选中的那份报告最新版的公司版，
    要有报告查看权（下载还要 reports.download），且能看这个基地；其余一律 404 / 403。"""
    if purpose not in {"VIEW", "DOWNLOAD"}:
        fail("VALIDATION_FAILED", "文件访问用途无效", 422)
    _not_insurer_view(tx)
    if asset.get("upload_purpose") != "AI_REPORT_COMPANY":
        fail()
    station = tx.one(
        "SELECT farm.company_ai_report_asset_station(%s) AS value", (asset["asset_id"],)
    )["value"]
    if station is None:
        units = _entitled_units(tx, _gate(_service))
        if units:
            station = tx.one(
                "SELECT farm.company_ai_report_asset_station_for_units(%s, %s::uuid[]) AS value",
                (asset["asset_id"], units),
            )["value"]
    if station is None:
        fail()
    reports.require_any(tx, {reports.READ})
    if purpose == "DOWNLOAD":
        tx.require(reports.DOWNLOAD)
    if str(station) not in _visible_stations(tx, {str(station)}):
        fail()
    return asset


def install(router, run, service):
    global _service
    _service = service

    @router.get(ORG + "/ai-reports")
    def company_ai_reports(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: list_reports(tx, _gate(service)))
