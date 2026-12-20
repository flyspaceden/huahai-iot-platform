"""保险公司查看接口：照片、报告和检测资料、文件凭据与下载（第 2 期 Task 6）。经 insurer_api.Ctx 取身份、开查看事务。

- 照片：只列当前归属是这口塘（UNIT_ONLY / UNIT_CYCLE）、没作废、文件已核验的照片；不借用公司照片列表和 Tx.photo
  （它们只看 photos.read，不按塘过滤）。
- 报告和检测资料（塘口和地块，按 UNIT_CATEGORIES）：S = 这家保险公司此刻在这家养殖公司里开了
  “报告和检测资料”的全部单元（view(widen=True) 后的 tx.insurer_units）；只列 unit_ids 含这口塘、且 unit_ids
  全在 S 里的。不借用 quality_reports 的列表和 read_scope_sql。
  检测资料只取直接挂在塘上的（scope_level='UNIT'，062 起）：公司级、基地级资料（含“基地级自动含新塘”）一律不给
  保险公司看（用户 2026-11-29 定）；资质证照 / 检测报告 / 其他三类只要是塘级且挂在授权塘上都照常给，列表带 category。
- 地块土壤化验值（土壤氮磷钾第 3 期 Task 4）：/soil-nutrients 复用 soil_nutrient_reads.latest，
  范围条件同检测资料。
- 地块相机照片（大屏看相机照片 Task 5）：种类 CAMERA，按照片行自己的地块判断（camera_reads.asset_in_unit），
  下载从相机照片目录（service.camera_storage_root）读，列表接口在 insurer_cameras。
- 文件凭据：另开一对身份级路由，不改公司接口的 access-url / download，也不经 media.asset_access。
  凭据 = JSON 的十六进制 + "." + HMAC-SHA256，120 秒，带 kind=INSURER（下载时核对，不对 404）；平台预览时
  凭据里记 as_insurer，下载按它重做判定。下载时核签名、种类、过期（410）、文件、人、保险公司、会话，
  再重做一遍归属和授权判定。拿不到一律 404。"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from uuid import UUID

from fastapi import Request
from fastapi.responses import FileResponse

from . import camera_reads, camera_section, soil_nutrient_reads
from .repository import FarmError, fail

GRANT_SECONDS = 120
GRANT_HEADER = "X-Farm-Media-Grant"
GRANT_KIND = "INSURER"
LIST_LIMIT = 100
PHOTO_PAGE = 30
PHOTO_FIELDS = ("photo_id", "asset_id", "captured_at", "capture_date", "category_code")
REPORT_FIELDS = ("report_id", "title", "report_type", "date_from", "date_to", "updated_at", "asset_id")
LAB_FIELDS = ("document_id", "title", "category", "updated_at", "asset_id", "content_type")

# 当前归属是这口塘的照片（没作废、文件已核验）；captured_at 以 occurred_at 名义给 tx.page 按时间翻页
_PHOTOS = """SELECT p.photo_id,p.asset_id,c.effective_capture_at AS occurred_at,
    fd.capture_local_date AS capture_date,c.category_code,s.content_type
    FROM farm.photo_records p
    JOIN farm.business_records b ON b.record_id=p.record_id AND b.organization_id=p.organization_id
    JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
    JOIN farm.photo_content_revisions c ON c.revision_id=b.current_revision_id
    JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
        AND a.organization_id=p.organization_id
    JOIN farm.media_assets s ON s.asset_id=p.asset_id AND s.organization_id=p.organization_id
        AND s.upload_state='VERIFIED'
    LEFT JOIN farm.photo_capture_date_revisions fd ON fd.capture_date_id=p.current_capture_date_id
    WHERE p.organization_id=%s AND a.unit_id=%s AND a.state IN ('UNIT_ONLY','UNIT_CYCLE')
    AND r.operation<>'VOID' {extra}
    ORDER BY occurred_at DESC NULLS LAST,p.photo_id DESC"""

# 已生成过的报告：最新版本的 PDF；报告和该版本涉及的塘都要含这口塘、且全部在 S 里
_REPORTS = """SELECT r.report_id,r.title,r.report_type,r.date_from,r.date_to,r.updated_at,
    v.asset_id,s.content_type
    FROM farm.quality_reports r
    JOIN farm.quality_report_versions v ON v.organization_id=r.organization_id AND v.report_id=r.report_id
        AND v.version=r.latest_version
    JOIN farm.media_assets s ON s.asset_id=v.asset_id AND s.organization_id=r.organization_id
        AND s.upload_state='VERIFIED'
    WHERE r.organization_id=%s AND r.latest_version IS NOT NULL
    AND %s::uuid=ANY(r.unit_ids) AND r.unit_ids <@ %s::uuid[] AND v.unit_ids <@ %s::uuid[] {extra}
    ORDER BY r.updated_at DESC,r.report_id LIMIT {limit}"""

# 在用的检测资料：当前版本的原件；只取塘级归属（公司级 / 基地级不给保险公司，见模块说明）
_LAB = """SELECT d.document_id,d.title,d.category,d.updated_at,v.asset_id,s.content_type
    FROM farm.lab_documents d
    JOIN farm.lab_document_versions v ON v.organization_id=d.organization_id AND v.document_id=d.document_id
        AND v.version=d.current_version
    JOIN farm.media_assets s ON s.asset_id=v.asset_id AND s.organization_id=d.organization_id
        AND s.upload_state='VERIFIED'
    WHERE d.organization_id=%s AND d.status='ACTIVE' AND d.scope_level='UNIT'
    AND %s::uuid=ANY(d.unit_ids) AND d.unit_ids <@ %s::uuid[] {extra}
    ORDER BY d.updated_at DESC,d.document_id LIMIT {limit}"""


def _now() -> float:
    return time.time()


def _pick(row, fields):
    return {key: row[key] for key in fields}


def photo_rows(tx, unit_id):
    """这口塘的照片（按 tx.pagination 翻页，captured_at 新的在前），每行只有 Photo 的五个键。"""
    rows = tx.page(_PHOTOS.format(extra=""), (tx.org, str(unit_id)), id_key="photo_id")
    items = [_pick({**row, "captured_at": row["occurred_at"]}, PHOTO_FIELDS) for row in rows]
    return {"items": items, "next_cursor": getattr(rows, "next_cursor", None)}


def document_rows(tx, unit_id) -> dict:
    """这口塘的报告和检测资料：{"reports":[…], "lab_documents":[…]}；S = tx.insurer_units（view(widen=True)）。"""
    scope = list(tx.insurer_units)
    reports = tx.all(_REPORTS.format(extra="", limit=LIST_LIMIT), (tx.org, str(unit_id), scope, scope))
    labs = tx.all(_LAB.format(extra="", limit=LIST_LIMIT), (tx.org, str(unit_id), scope))
    return {
        "reports": [_pick(row, REPORT_FIELDS) for row in reports],
        "lab_documents": [_pick(row, LAB_FIELDS) for row in labs],
    }


def _photo_asset(_ctx, tx, unit_id, asset_id):
    return tx.one(_PHOTOS.format(extra="AND p.asset_id=%s"), (tx.org, str(unit_id), str(asset_id)))


def _document_asset(ctx, tx, unit_id, asset_id):
    if not ctx.supports(tx, "DOCUMENTS"):  # 单元类型没有“报告和检测资料”（同 /documents 的判断）
        return None
    scope = list(tx.insurer_units)
    only = "AND v.asset_id=%s"
    return tx.one(
        _REPORTS.format(extra=only, limit=1), (tx.org, str(unit_id), scope, scope, str(asset_id))
    ) or tx.one(_LAB.format(extra=only, limit=1), (tx.org, str(unit_id), scope, str(asset_id)))


def _camera_asset(ctx, tx, unit_id, asset_id):
    """这块地的相机照片（原图或缩略图），按照片行自己的地块判断（camera_reads.asset_in_unit）。"""
    if not ctx.supports(tx, "CAMERA"):
        return None
    return camera_reads.asset_in_unit(tx, unit_id, asset_id)


def _authorize(ctx, request, unit_id, asset_id, as_insurer) -> tuple[str, str]:
    """(种类, 文件类型)：这口塘的照片 → PHOTOS；“报告和检测资料”规则下可见的报告 PDF 或资料原件 → DOCUMENTS；
    这块地的相机照片 → CAMERA（文件在相机照片目录，见下载路由）。
    经 ctx.unit 开查看事务（换一个只回原值的 result，不包成响应）；没开这一类的 404 换下一类试，都不中 404。
    as_insurer：平台预览的保险公司编号（None 为本人查看），显式传给 ctx.unit，不读请求里的查询参数。"""
    raw = dataclasses.replace(ctx, result=lambda _request, value: value)
    for category, find, kw in (
        ("PHOTOS", _photo_asset, {}),
        ("DOCUMENTS", _document_asset, {"widen": True}),
        ("CAMERA", _camera_asset, {}),
    ):
        try:
            found = raw.unit(
                request, unit_id, category, lambda tx, find=find: {"row": find(ctx, tx, unit_id, asset_id)},
                as_insurer=as_insurer, **kw,
            )["row"]
        except FarmError as exc:
            if exc.status != 404:
                raise
            continue
        if found:
            return category, found["content_type"]
    fail()


def authorize(ctx, request, unit_id, asset_id, *, as_insurer=None) -> str:
    """返回 "PHOTOS"、"DOCUMENTS" 或 "CAMERA"，否则 404。access 和 download 都调它。"""
    return _authorize(ctx, request, unit_id, asset_id, as_insurer)[0]


def _sign(ctx, claims) -> str:
    encoded = json.dumps(claims, separators=(",", ":")).encode().hex()
    return encoded + "." + hmac.new(ctx.signing_key, encoded.encode(), hashlib.sha256).hexdigest()


def _claims(ctx, token) -> dict:
    """核签名并解出凭据；格式或签名不对一律 404。"""
    if not token or len(token) > 4096:
        fail()
    try:
        encoded, signature = token.split(".")
        expected = hmac.new(ctx.signing_key, encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            fail()
        claims = json.loads(bytes.fromhex(encoded))
        # 只认保险查看自己的凭据（kind=INSURER），别的凭据结构再像也不通用
        if not isinstance(claims, dict) or claims.get("kind") != GRANT_KIND:
            fail()
        if type(claims.get("exp")) is not int:
            fail()
        UUID(str(claims["unit"]))
        if claims.get("as_insurer") is not None:
            UUID(str(claims["as_insurer"]))
        return claims
    except (ValueError, KeyError, TypeError):
        fail()


def _same_session(actor, claims) -> bool:
    """凭据里的会话与当前请求一致：电脑登录核后台账号和后台会话，小程序登录核会话编号（同公司接口的凭据）。"""
    if claims.get("admin_user_id"):
        return bool(
            actor.get("admin_session_id")
            and str(actor.get("admin_user_id")) == str(claims["admin_user_id"])
            and str(actor.get("admin_session_id")) == str(claims.get("admin_session_id"))
            and claims.get("session") is None
        )
    return bool(
        not actor.get("admin_user_id")
        and actor.get("session_id")
        and str(actor["session_id"]) == str(claims.get("session"))
        and claims.get("admin_session_id") is None
    )


def _actor_claim(actor):
    """凭据里的 actor：保险人员是业务人员编号；大屏幕账号（电脑会话，没有业务人员）是 None。"""
    if actor.get("insurer_display") is True:
        return None
    return str(actor["user_id"])


def install(router, ctx):
    @router.get("/insurer/units/{unit_id}/photos")
    def insurer_photos(request: Request, unit_id: UUID):
        return ctx.unit(
            request, unit_id, "PHOTOS", lambda tx: photo_rows(tx, unit_id), page=ctx.page(request, PHOTO_PAGE)
        )

    @router.get("/insurer/units/{unit_id}/documents")
    def insurer_documents(request: Request, unit_id: UUID):
        def read(tx):
            if not ctx.supports(tx, "DOCUMENTS"):
                return {"available": False, "reports": [], "lab_documents": []}
            return {"available": True, **document_rows(tx, unit_id)}

        return ctx.unit(request, unit_id, "DOCUMENTS", read, widen=True)

    @router.get("/insurer/units/{unit_id}/soil-nutrients")
    def insurer_soil_nutrients(request: Request, unit_id: UUID):
        """地块最近一次土壤化验值（结构 B），归“报告和检测资料”。化验单的范围同 _LAB：
        塘级（单元级）归属、文件已核验、关联的单元全在 S（widen 后的 tx.insurer_units）里。塘口给“不可用”。"""

        def read(tx):
            if tx.insurer_unit.get("unit_type") != "FIELD" or not ctx.supports(tx, "DOCUMENTS"):
                return dict(soil_nutrient_reads.EMPTY, items=[])
            # 和 _LAB 一样要求资料归属里含这块地，返回的 asset_id 才能经 media/{asset_id}/access 打开
            mine = ("%s::uuid=ANY(d.unit_ids)", [str(unit_id)])
            within = list(tx.insurer_units)
            return soil_nutrient_reads.latest(tx, str(unit_id), visibility=mine, within=within)

        return ctx.unit(request, unit_id, "DOCUMENTS", read, widen=True)

    @router.post("/insurer/units/{unit_id}/media/{asset_id}/access")
    def insurer_media_access(request: Request, unit_id: UUID, asset_id: UUID):
        as_insurer = ctx.preview(request)
        actor, insurer, _units = ctx.who(request, as_insurer=as_insurer, write=True)
        authorize(ctx, request, unit_id, asset_id, as_insurer=as_insurer)
        admin = bool(actor.get("admin_user_id"))
        if admin and not actor.get("admin_session_id"):
            fail("AUTH_REQUIRED", "电脑端查看必须使用当前登录", 401)
        if not admin and not actor.get("session_id"):
            fail("AUTH_REQUIRED", "文件查看必须关联当前有效会话", 401)
        claims = {
            "kind": GRANT_KIND,
            "asset": str(asset_id),
            "unit": str(unit_id),
            # 大屏幕账号没有业务人员：actor 记 null，只按电脑账号和电脑会话核（_same_session）
            "actor": _actor_claim(actor),
            "session": None if admin else str(actor["session_id"]),
            "admin_user_id": str(actor["admin_user_id"]) if admin else None,
            "admin_session_id": str(actor["admin_session_id"]) if admin else None,
            "insurer": str(insurer["insurer_id"]),
            # 平台预览时记下预览的保险公司；下载按它（不按下载请求的查询参数）重做判定
            "as_insurer": as_insurer,
            "exp": int(_now()) + GRANT_SECONDS,
        }
        return ctx.result(request, {
            "url": f"/api/iot/farm/v1/insurer/media/{asset_id}/download",
            "headers": {GRANT_HEADER: _sign(ctx, claims)},
            "expires_at": datetime.fromtimestamp(claims["exp"], UTC),
        })

    @router.get("/insurer/media/{asset_id}/download")
    def insurer_media_download(request: Request, asset_id: UUID):
        ctx._actor(request)  # 会话失效先 401，再看凭据
        claims = _claims(ctx, request.headers.get(GRANT_HEADER, ""))
        as_insurer = claims.get("as_insurer")
        actor, insurer, _units = ctx.who(request, as_insurer=as_insurer)
        if claims["exp"] <= _now():
            fail("MEDIA_GRANT_EXPIRED", "文件查看授权已过期，请重新打开", 410)
        if (
            claims.get("asset") != str(asset_id)
            or claims.get("actor") != _actor_claim(actor)
            or claims.get("insurer") != str(insurer["insurer_id"])
            or not _same_session(actor, claims)
        ):
            fail()
        category, content_type = _authorize(ctx, request, claims["unit"], asset_id, as_insurer)
        if category == "CAMERA":
            # 相机照片在单独的目录（目录不合格 503，同公司接口）；文件是链接或不存在 404
            path = camera_section.photo_path(ctx.service.camera_storage_root, asset_id)
            if path.is_symlink():
                fail()
        else:
            path = ctx.service.private_storage_root / str(asset_id)
        if not path.is_file():
            fail()
        return FileResponse(path, media_type=content_type, headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        })
