"""保险公司查看接口：承保基地 AI 分析报告的列表、文件凭据与下载（AI 报告第 1 期 Task 13）。

- 列表 GET /insurer/ai-reports：库函数 farm.insurer_ai_reports()（迁移 080）给出此刻可见的
  “授权 × 基地”（带保险期）和此刻可见的报告；这里按基地分组成
  {station_id, station_name, organization_name, MONTH, QUARTER, YEAR, upcoming}。
  upcoming = 这个基地各条授权里最近一期还没到生成时间的月度报告（ai_report_periods.next_month），
  保险期已全部到期为 null。一个基地既没有报告、也没有下一期时整组不出现。
- 文件凭据 POST /insurer/ai-reports/{report_id}/access、下载 GET …/download：
  顺序和检查照 insurer_media 的那一对路由；凭据 kind=INSURER_AI_REPORT、claims 里记 report（不是 unit），
  与照片 / 资料的凭据（kind=INSURER）互不通用。
  下载时重新调一次 farm.insurer_ai_report_asset，为 NULL 一律 404。
- 可见性全部由库判（farm.insurer_ai_report_visible：授权在效、含 DOCUMENTS、塘仍全在授权里、
  快照种类是授权种类的子集…），这里不缓存、不另算。
- 平台预览（as_insurer）和保险公司的大屏幕账号：080 的函数按 farm.actor() 认保险人员，
  这两种身份都没有业务人员，库里看不到任何报告；为不把“看不到”伪装成“没有报告”，
  这三条路由对它们一律 404（等库函数支持后再放开）。
- 不是保险人员、会话无效等一律沿用 ctx.who：拿不到 404，会话失效 401。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime
from uuid import UUID

from fastapi import Request
from fastapi.responses import FileResponse

from .ai_report_periods import LOCAL, TITLES, Period, next_month, period_label
from .insurer_media import GRANT_HEADER, GRANT_SECONDS, _actor_claim, _same_session
from .repository import fail

GRANT_KIND = "INSURER_AI_REPORT"
KINDS = ("MONTH", "QUARTER", "YEAR")
DOWNLOAD_URL = "/api/iot/farm/v1/insurer/ai-reports/{report_id}/download"


def _now() -> float:
    return time.time()


def _clock() -> datetime:
    """算“下一期”用的此刻（北京时间）；测试可替换。"""
    return datetime.now(LOCAL)


def _only_people(actor, as_insurer) -> None:
    """平台预览和大屏幕账号：库函数认不出保险人员，一律 404（见模块说明）。"""
    if as_insurer is not None or actor.get("insurer_display") is True or not actor.get("user_id"):
        fail()


def _read(ctx, actor, sql, params=()):
    """身份级只读事务里调一个 080 的函数（同 insurer_access._lookup 的开法）。"""
    return ctx.service.run(actor, None, lambda tx: tx.one(sql, params)["value"], read_only=True)


def _report_item(row) -> dict:
    period = Period(row["kind"], int(row["index"]), date.fromisoformat(row["period_start"]),
                    date.fromisoformat(row["period_end"]))
    return {
        "report_id": str(row["report_id"]),
        "title": TITLES[row["kind"]],
        "period_label": period_label(period),
        "report_no": row["insurer_no"],
        "version": row["version"],
        "generated_at": row["generated_at"],
    }


def _upcoming(grants, now) -> dict | None:
    """这个基地各条授权里最近可看的下一期月度报告；全部到期为 None。"""
    found = []
    for item in grants:
        if not item.get("insured_from") or not item.get("insured_until"):
            continue
        start, until = date.fromisoformat(item["insured_from"]), date.fromisoformat(item["insured_until"])
        nxt = next_month(start, until, now)
        if nxt is not None:
            found.append(nxt)
    if not found:
        return None
    period, available_on = min(found, key=lambda pair: (pair[1], pair[0].start, pair[0].index))
    return {
        "kind": period.kind,
        "index": period.index,
        "period_start": period.start.isoformat(),
        "period_end": period.end.isoformat(),
        "available_on": available_on.isoformat(),
    }


def group_reports(listed: dict, now: datetime) -> list[dict]:
    """farm.insurer_ai_reports() 的结果 → 按基地分组的列表项。
    基地顺序同 grants；报告新的在前（沿用库函数的顺序）。"""
    stations: dict[str, dict] = {}
    station_grants: dict[str, list[dict]] = {}
    for item in listed.get("grants") or []:
        key = str(item["station_id"])
        if key not in stations:
            stations[key] = {
                "station_id": key,
                "station_name": item["station_name"],
                "organization_name": item["organization_name"],
                **{kind: [] for kind in KINDS},
            }
        station_grants.setdefault(key, []).append(item)
    for row in listed.get("reports") or []:
        group = stations.get(str(row["station_id"]))
        # 报告可见时它的基地必在 grants 里（同一套条件）；万一不在，没有基地名就不给，宁缺勿错
        if group is not None and row["kind"] in KINDS:
            group[row["kind"]].append(_report_item(row))
    items = []
    for key, group in stations.items():
        group["upcoming"] = _upcoming(station_grants[key], now)
        if group["upcoming"] is None and not any(group[kind] for kind in KINDS):
            continue
        items.append(group)
    return items


def _sign(ctx, claims) -> str:
    encoded = json.dumps(claims, separators=(",", ":")).encode().hex()
    return encoded + "." + hmac.new(ctx.signing_key, encoded.encode(), hashlib.sha256).hexdigest()


def _claims(ctx, token) -> dict:
    """核签名并解出凭据；格式、签名或种类不对一律 404（只认 kind=INSURER_AI_REPORT）。"""
    if not token or len(token) > 4096:
        fail()
    try:
        encoded, signature = token.split(".")
        expected = hmac.new(ctx.signing_key, encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            fail()
        claims = json.loads(bytes.fromhex(encoded))
        if not isinstance(claims, dict) or claims.get("kind") != GRANT_KIND:
            fail()
        if type(claims.get("exp")) is not int:
            fail()
        UUID(str(claims["report"]))
        return claims
    except (ValueError, KeyError, TypeError):
        fail()


def _asset(ctx, actor, report_id) -> dict:
    """此刻可见的保险公司版文件；不可见（库函数返回 NULL）一律 404。"""
    found = _read(ctx, actor, "SELECT farm.insurer_ai_report_asset(%s) AS value", (str(report_id),))
    if not found:
        fail()
    return found


def install(router, ctx):
    @router.get("/insurer/ai-reports")
    def insurer_ai_reports(request: Request):
        as_insurer = ctx.preview(request)
        actor, _insurer, _units = ctx.who(request, as_insurer=as_insurer)
        _only_people(actor, as_insurer)
        listed = _read(ctx, actor, "SELECT farm.insurer_ai_reports() AS value") or {}
        return ctx.result(request, {"items": group_reports(listed, _clock())})

    @router.post("/insurer/ai-reports/{report_id}/access")
    def insurer_ai_report_access(request: Request, report_id: UUID):
        as_insurer = ctx.preview(request)
        actor, insurer, _units = ctx.who(request, as_insurer=as_insurer, write=True)
        _only_people(actor, as_insurer)
        _asset(ctx, actor, report_id)
        admin = bool(actor.get("admin_user_id"))
        if admin and not actor.get("admin_session_id"):
            fail("AUTH_REQUIRED", "电脑端查看必须使用当前登录", 401)
        if not admin and not actor.get("session_id"):
            fail("AUTH_REQUIRED", "文件查看必须关联当前有效会话", 401)
        claims = {
            "kind": GRANT_KIND,
            "report": str(report_id),
            "actor": _actor_claim(actor),
            "session": None if admin else str(actor["session_id"]),
            "admin_user_id": str(actor["admin_user_id"]) if admin else None,
            "admin_session_id": str(actor["admin_session_id"]) if admin else None,
            "insurer": str(insurer["insurer_id"]),
            "exp": int(_now()) + GRANT_SECONDS,
        }
        return ctx.result(request, {
            "url": DOWNLOAD_URL.format(report_id=report_id),
            "headers": {GRANT_HEADER: _sign(ctx, claims)},
            "expires_at": datetime.fromtimestamp(claims["exp"], UTC),
        })

    @router.get("/insurer/ai-reports/{report_id}/download")
    def insurer_ai_report_download(request: Request, report_id: UUID):
        ctx._actor(request)  # 会话失效先 401，再看凭据
        claims = _claims(ctx, request.headers.get(GRANT_HEADER, ""))
        # 下载不读查询参数里的 as_insurer：凭据只发给保险人员本人，按本人重做判定
        actor, insurer, _units = ctx.who(request, as_insurer=None)
        _only_people(actor, None)
        if claims["exp"] <= _now():
            fail("MEDIA_GRANT_EXPIRED", "文件查看授权已过期，请重新打开", 410)
        if (
            claims.get("report") != str(report_id)
            or claims.get("actor") != _actor_claim(actor)
            or claims.get("insurer") != str(insurer["insurer_id"])
            or not _same_session(actor, claims)
        ):
            fail()
        found = _asset(ctx, actor, report_id)
        path = ctx.service.private_storage_root / str(UUID(str(found["asset_id"])))
        if not path.is_file():
            fail()
        return FileResponse(path, media_type=found["content_type"], headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        })
