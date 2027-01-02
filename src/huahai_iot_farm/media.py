"""私有文件、内容修订与位置归档；无永久公开URL。"""

import contextlib
import hashlib
import io
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from psycopg.types.json import Jsonb

from . import models as m
from . import photo_dates
from .coordinates import convert_point
from .production import effective_links
from .repository import FarmError, effective_photo, fail, serializable

MAX_BYTES = 20_000_000
TYPED_UPLOAD_PURPOSES = {
    "POND_MAP", "ALERT_RULE_IMPORT", "LAB_REPORT", "REPORT_STANDARD_SOURCE", "KB_RECOGNITION",
    "SAMPLE_TREE_PHOTO",
}
# AI 拍照识别照片的像素上限（缩图前的原图；后台进程的缩图依赖这里先拦住超大图）
KB_RECOGNITION_MAX_PIXELS = 64_000_000
# 短视频只给锦鲤鱼档案用；其它入口（农事照片、文档整理、点数、记录附件）一律拒收
VIDEO_TYPES = {"video/mp4"}
VIDEO_PURPOSES = {"PHOTO", "ATTACHMENT", "DOCUMENT"}


def is_mp4(content: bytes) -> bool:
    """MP4 文件头：第 4–8 字节是 ftyp。"""
    return len(content) >= 12 and content[4:8] == b"ftyp"


def require_video_upload(tx, purpose):
    """视频票据只给锦鲤公司、本人有“管理鱼档案”的人；水产公司统一 422，不走 require_koi 的 409。"""
    from .koi_manual import is_koi

    if purpose not in VIDEO_PURPOSES or "koi.fish.manage" not in tx.permissions() or not is_koi(tx):
        fail("VALIDATION_FAILED", "只有锦鲤公司的鱼档案可以上传视频", 422)


def reject_video(asset):
    if asset["content_type"] in VIDEO_TYPES:
        fail("VALIDATION_FAILED", "视频只能用在鱼档案里", 422)


def reject_camera_preview(asset):
    """调球机预览图能看不能拿来用：不进 AI 整理/点数、不登记成照片
    （也就不会被别的表引用，挡住 7 天清理）。与文件不存在同样回答。"""
    if asset.get("upload_purpose") == "CAMERA_PREVIEW":
        fail()


UPLOAD_ACTIONS = {
    "photos.submit", "documents.create", "counting.create", "production.stock", "production.supplement",
    "production.transfer", "production.harvest", "production.mortality", "production.feed",
    "production.close_cycle", "production.observation",
    # 锦鲤鱼照片（通用上传）；水产养殖公司的有效权限里不会有这个码（effective_permissions 按公司类型剔除）
    "koi.fish.manage",
}


def may_upload(tx):
    return bool(
        tx.permissions() & (UPLOAD_ACTIONS | {
            "pond_maps.upload", "iot.alert_imports.edit", "lab.edit", "report_standards.configure",
            "kb_recognition.create", "structure.unit.update",
        })
    )


def require_upload(tx, *, asset=None, purpose=None):
    if purpose == "LAB_REPORT" or (asset and asset.get("upload_purpose") == "LAB_REPORT"):
        tx.membership()
        tx.require("lab.edit")
    elif purpose == "REPORT_STANDARD_SOURCE" or (
        asset and asset.get("upload_purpose") == "REPORT_STANDARD_SOURCE"
    ):
        tx.require("report_standards.configure")
    elif purpose == "ALERT_RULE_IMPORT" or (asset and asset.get("upload_purpose") == "ALERT_RULE_IMPORT"):
        tx.membership()
        tx.require("iot.alert_imports.edit")
    elif purpose == "POND_MAP" or (asset and asset.get("upload_purpose") == "POND_MAP"):
        from .pond_map_service import write_member

        write_member(tx)
        tx.require("pond_maps.upload")
    elif purpose == "KB_RECOGNITION" or (asset and asset.get("upload_purpose") == "KB_RECOGNITION"):
        # AI 拍照识别照片：平台超管只能看和判，不能上传
        tx.membership()
        if getattr(tx, "platform_super_admin", False) is True:
            fail("KB_RECOGNITION_PLATFORM_READONLY", "平台管理员只能查看和判断识别结果，不能发起识别", 403)
        tx.require("kb_recognition.create")
    elif purpose == "SAMPLE_TREE_PHOTO" or (asset and asset.get("upload_purpose") == "SAMPLE_TREE_PHOTO"):
        # 样本树位置照片：能改地块的人才能传
        from .pond_map_service import write_member

        write_member(tx)
        tx.require("structure.unit.update")
    elif not tx.permissions() & UPLOAD_ACTIONS:
        fail("SCOPE_FORBIDDEN", "没有文件上传对应的业务权限", 403)


def asset_access(tx, asset_id, *, include_void=False, purpose="VIEW"):
    key = (str(asset_id), include_void, purpose)
    if not hasattr(tx, "_asset_access_cache"):
        tx._asset_access_cache, tx._asset_access_stack = {}, set()
    if key in tx._asset_access_cache:
        return tx._asset_access_cache[key]
    if key in tx._asset_access_stack or len(tx._asset_access_stack) >= 100:
        fail("DEPENDENCY_NOT_READY", "文件任务依赖存在循环或层数过深", 409)
    tx._asset_access_stack.add(key)
    try:
        row = _asset_access(tx, asset_id, include_void=include_void, purpose=purpose)
        tx._asset_access_cache[key] = row
        return row
    finally:
        tx._asset_access_stack.discard(key)


def _asset_access(tx, asset_id, *, include_void=False, purpose="VIEW"):
    row = tx.one(
        """SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s AND
upload_state='VERIFIED'""",
        (tx.org, asset_id),
    )
    if not row:
        fail()
    # 承保基地 AI 分析报告：保险公司版在养殖公司的任何接口都拿不到（含公司负责人）；
    # 公司版只认库函数选中的那份报告最新版（ai_report_company_api.authorize_asset），
    # 必须排在下面的“记录引用 / 上传者本人”等通用分支之前，免得绕过
    if row.get("upload_purpose") == "AI_REPORT_INSURER":
        fail()
    if row.get("upload_purpose") == "AI_REPORT_COMPANY":
        from .ai_report_company_api import authorize_asset as authorize_ai_report

        return authorize_ai_report(tx, row, purpose=purpose)
    # 锦鲤月度养殖报告：只认某行 READY 报告当前的文件，谁能看由 koi_monthly_api 唯一判定
    # （同样排在通用分支之前）
    if row.get("upload_purpose") == "KOI_MONTHLY_REPORT":
        from .koi_monthly_api import authorize_asset as authorize_koi_monthly

        return authorize_koi_monthly(tx, row, purpose=purpose)
    if row.get("upload_purpose") in {"LAB_REPORT", "QUALITY_REPORT", "REPORT_STANDARD_SOURCE"}:
        from .quality_reports import authorize_asset

        return authorize_asset(tx, row, purpose=purpose)
    if row.get("upload_purpose") == "ALERT_RULE_IMPORT":
        tx.membership()
        if not tx.permissions() & {"iot.alert_imports.read", "iot.alert_imports.edit"}:
            fail("SCOPE_FORBIDDEN", "没有预警资料查看权限", 403)
        return row
    if row.get("upload_purpose") == "POND_MAP":
        from .pond_map_service import member

        member(tx)
        linked = tx.one(
            "SELECT map_id FROM farm.pond_map_documents WHERE organization_id=%s AND asset_id=%s",
            (tx.org, asset_id),
        )
        if linked:
            return row
        if str(row["uploaded_by"]) == str(tx.actor) and "pond_maps.upload" in tx.permissions():
            return row
        fail("SCOPE_FORBIDDEN", "未登记塘图只对有上传权限的本人可见", 403)
    if row.get("upload_purpose") == "KB_RECOGNITION":
        from .kb_recognition_service import authorize_asset as authorize_kb_asset

        return authorize_kb_asset(tx, row)
    if row.get("upload_purpose") in {"CAMERA_PHOTO", "CAMERA_THUMB", "SAMPLE_TREE_PHOTO", "CAMERA_PREVIEW"}:
        from .camera_section import authorize_asset as authorize_camera

        return authorize_camera(tx, row)
    photo_state = tx.one(
        """SELECT r.operation FROM farm.photo_records p JOIN farm.business_records b USING(record_id)
JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id WHERE
p.organization_id=%s AND p.asset_id=%s AND r.operation='VOID' LIMIT 1""",
        (tx.org, asset_id),
    )
    if photo_state and not include_void:
        fail()
    references = tx.all(
        """SELECT DISTINCT b.record_id FROM farm.record_media_links l JOIN farm.business_records b ON
b.current_revision_id=l.revision_id JOIN farm.record_revisions r ON
r.revision_id=l.revision_id WHERE l.organization_id=%s AND l.asset_id=%s AND
r.operation<>'VOID'""",
        (tx.org, asset_id),
    )
    for reference in references:
        try:
            tx.record(reference["record_id"])
            return row
        except Exception as exc:
            if not hasattr(exc, "status") or exc.status not in {403, 404}:
                raise
    photo = tx.one(
        "SELECT photo_id FROM farm.photo_records WHERE organization_id=%s AND asset_id=%s", (tx.org, asset_id)
    )
    if photo:
        p = tx.photo(photo["photo_id"])
        if p["operation"] == "VOID" and not include_void:
            fail()
        return row
    results = tx.all(
        """SELECT 'documents.read' AS permission,j.created_by,j.job_id,'DOCUMENT' AS kind
        FROM farm.document_jobs j WHERE j.organization_id=%s AND j.result_asset_id=%s
        UNION ALL SELECT 'counting.read',j.created_by,j.job_id,'COUNTING'
        FROM farm.counting_jobs j WHERE j.organization_id=%s AND j.output_asset_id=%s""",
        (tx.org, asset_id, tx.org, asset_id),
    )
    for job in results:
        if str(job["created_by"]) == str(tx.actor) and job["permission"] in tx.permissions():
            inputs = (
                tx.all(
                    "SELECT asset_id FROM farm.document_job_items WHERE organization_id=%s AND job_id=%s",
                    (tx.org, job["job_id"]),
                )
                if job["kind"] == "DOCUMENT"
                else tx.all(
                    "SELECT input_asset_id AS asset_id FROM farm.counting_jobs WHERE organization_id=%s AND job_id=%s",
                    (tx.org, job["job_id"]),
                )
            )
            for source in inputs:
                asset_access(tx, source["asset_id"])
            return row
    if results:
        fail("SCOPE_FORBIDDEN", "任务结果读取权限已撤销或任务不属于当前操作者", 403)
    if references:
        fail("SCOPE_FORBIDDEN", "有效关联记录的当前读取范围已撤销", 403)
    inputs = tx.all(
        """SELECT 'documents.read' AS permission,j.created_by,j.job_id,'document' AS kind FROM farm.document_job_items i
        JOIN farm.document_jobs j USING(job_id) WHERE i.organization_id=%s AND i.asset_id=%s
        UNION ALL SELECT 'counting.read',j.created_by,j.job_id,'counting' FROM farm.counting_jobs j
        WHERE j.organization_id=%s AND j.input_asset_id=%s""",
        (tx.org, asset_id, tx.org, asset_id),
    )
    if inputs and not any(
        str(job["created_by"]) == str(tx.actor)
        and (
            job["permission"] in tx.permissions()
            or (
                getattr(tx, "processing_job", None) == (job["kind"], str(job["job_id"]))
                and job["permission"].replace(".read", ".create") in tx.permissions()
            )
        )
        for job in inputs
    ):
        fail("SCOPE_FORBIDDEN", "任务输入文件的读取权限已撤销", 403)
    koi = tx.one(
        """SELECT p.voided_at,p.files_purged_at,f.deleted_at,f.unit_id
FROM farm.koi_fish_photos p JOIN farm.koi_fish f
ON f.organization_id=p.organization_id AND f.fish_id=p.fish_id
WHERE p.organization_id=%s AND (p.asset_id=%s OR p.thumb_asset_id=%s OR p.cover_asset_id=%s) LIMIT 1""",
        (tx.org, asset_id, asset_id, asset_id),
    )
    if koi:
        # 锦鲤鱼照片（原图 / 小图）与视频（视频 / 封面 / 封面小图）：跟着鱼当前所在鱼池的范围授权，
        # 作废 / 视频文件已清 / 鱼已删除 → 404
        from .koi_fish_photos import authorize_asset

        return authorize_asset(tx, row, koi)
    if str(row["uploaded_by"]) != str(tx.actor):
        fail("SCOPE_FORBIDDEN", "文件仅对上传者或获授权的有效关联记录可见", 403)
    return row


def ticket(tx, body, service):
    require_upload(tx, purpose=body.purpose)
    if body.content_type in VIDEO_TYPES:
        require_video_upload(tx, body.purpose)
    old = tx.one(
        """SELECT * FROM farm.media_assets WHERE organization_id=%s AND uploaded_by=%s AND
client_asset_id=%s""",
        (tx.org, tx.actor, body.client_asset_id),
    )
    if old:
        if (
            old["content_type"] != body.content_type
            or old["byte_size"] != body.byte_size
            or (body.sha256 and old["sha256"] not in {None, body.sha256})
            or old.get("upload_purpose") != (body.purpose if body.purpose in TYPED_UPLOAD_PURPOSES else None)
        ):
            fail("COMMAND_PAYLOAD_CONFLICT", "相同文件编号的元数据不同", 409)
        asset = old
    else:
        asset = tx.insert(
            "media_assets",
            {
                "organization_id": tx.org,
                "uploaded_by": tx.actor,
                "client_asset_id": body.client_asset_id,
                "content_type": body.content_type,
                "byte_size": body.byte_size,
                "sha256": body.sha256,
                **({"upload_purpose": body.purpose} if body.purpose in TYPED_UPLOAD_PURPOSES else {}),
            },
        )
    expiry = datetime.now(UTC) + timedelta(minutes=15)
    if asset["upload_state"] != "VERIFIED":
        tx.execute(
            "UPDATE farm.media_assets SET upload_expires_at=%s WHERE asset_id=%s", (expiry, asset["asset_id"])
        )
    response = {
        "asset_id": asset["asset_id"],
        "upload_url": f"/api/iot/farm/v1/organizations/{tx.org}/media/{asset['asset_id']}/content",
        "upload_method": "PUT",
        "headers": {"Content-Type": asset["content_type"]},
        "expires_at": expiry,
        "upload_state": asset["upload_state"],
    }
    if body.purpose in {"LAB_REPORT", "REPORT_STANDARD_SOURCE"}:
        response.update({key: asset[key] for key in (
            "client_asset_id", "uploaded_by", "organization_id", "content_type", "byte_size", "sha256"
        )})
    return response


def complete(tx, asset_id, body, service):
    initial = tx.one(
        """SELECT upload_purpose FROM farm.media_assets
        WHERE organization_id=%s AND asset_id=%s AND uploaded_by=%s""",
        (tx.org, asset_id, tx.actor),
    )
    if initial and initial.get("upload_purpose") in TYPED_UPLOAD_PURPOSES:
        require_upload(tx, asset=initial)

    def apply():
        asset = tx.one(
            """SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s AND uploaded_by=%s
FOR UPDATE""",
            (tx.org, asset_id, tx.actor),
        )
        if not asset:
            fail()
        path = service.private_storage_root / str(asset_id)
        if not path.is_file() or path.stat().st_size != asset["byte_size"]:
            fail("DEPENDENCY_NOT_READY", "文件未上传完整", 409)
        content = path.read_bytes()
        sha = hashlib.sha256(content).hexdigest()
        if sha != body.sha256 or (asset["sha256"] and sha != asset["sha256"]):
            fail("VALIDATION_FAILED", "文件摘要不匹配", 422)
        valid = (
            (asset["content_type"] == "image/jpeg" and content.startswith(b"\xff\xd8\xff"))
            or (asset["content_type"] == "image/png" and content.startswith(b"\x89PNG\r\n\x1a\n"))
            or (asset["content_type"] == "application/pdf" and content.startswith(b"%PDF-"))
            or (asset["content_type"] == "video/mp4" and is_mp4(content))
        )
        if not valid:
            fail("VALIDATION_FAILED", "文件内容与类型不一致", 422)
        if asset.get("upload_purpose") == "POND_MAP":
            from PIL import Image

            try:
                with Image.open(io.BytesIO(content)) as image:
                    if image.format not in {"JPEG", "PNG"} or image.width * image.height > 40_000_000:
                        raise ValueError("Unsupported map image")
                    image.verify()
            except Exception:
                fail("VALIDATION_FAILED", "塘图不是可验证的JPEG/PNG图片或像素过大", 422)
        if asset.get("upload_purpose") == "KB_RECOGNITION":
            from PIL import Image

            try:
                with Image.open(io.BytesIO(content)) as image:
                    if (
                        image.format not in {"JPEG", "PNG"}
                        or image.width * image.height > KB_RECOGNITION_MAX_PIXELS
                    ):
                        raise ValueError("Unsupported recognition image")
                    image.verify()
            except Exception:
                fail("VALIDATION_FAILED", "识别照片不是可验证的JPEG/PNG图片或像素过大", 422)
        tx.execute(
            "UPDATE farm.media_assets SET upload_state='VERIFIED',sha256=%s,object_key=%s WHERE asset_id=%s",
            (sha, str(asset_id), asset_id),
        )
        return {"asset_id": asset_id, "upload_state": "VERIFIED", "sha256": sha, "byte_size": len(content)}

    return tx.command(f"media-complete:{asset_id}", body, apply)


def point_inside(x, y, polygon):
    inside = False
    for i in range(len(polygon) - 1):
        x1, y1 = polygon[i]
        x2, y2 = polygon[i + 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def segment_intersects_box(start, end, left, bottom, right, top):
    lower, upper = 0.0, 1.0
    for origin, delta, minimum, maximum in [
        (start[0], end[0] - start[0], left, right),
        (start[1], end[1] - start[1], bottom, top),
    ]:
        if delta == 0:
            if origin < minimum or origin > maximum:
                return False
        else:
            first, last = sorted(((minimum - origin) / delta, (maximum - origin) / delta))
            lower, upper = max(lower, first), min(upper, last)
            if lower > upper:
                return False
    return True


def location_matches(photo, geometry):
    polygon = geometry["shape"]
    (x, y), conversion_uncertainty = convert_point(
        (float(photo["longitude"]), float(photo["latitude"])),
        photo["coordinate_system"],
        geometry["coordinate_system"],
    )
    if not point_inside(x, y, polygon):
        return False
    precision = float(photo["accuracy_m"] or 0) + float(geometry["accuracy_m"] or 0) + conversion_uncertainty
    if photo["accuracy_m"] is None:
        return False
    if precision <= 0:
        return True
    # 精度圆采用保守包围框；凹多边形还需检查边界，四角在内不足以证明整框在内。
    dy = precision / 111320
    dx = dy / max(0.01, math.cos(math.radians(y)))
    return all(
        point_inside(x + sx * dx, y + sy * dy, polygon) for sx in [-1, 1] for sy in [-1, 1]
    ) and not any(
        segment_intersects_box(start, end, x - dx, y - dy, x + dx, y + dy)
        for start, end in zip(polygon, polygon[1:], strict=False)
    )


def cycle_date_context(tx, photo):
    cycle_id = photo.get("cycle_id")
    if not cycle_id:
        return {"cycle_date_state": "UNASSIGNED", "cycle_date_issue_codes": []}
    cycle = tx.one(
        "SELECT state,date_issue_codes,opened_at,closed_at FROM farm.unit_cycles "
        "WHERE organization_id=%s AND cycle_id=%s",
        (tx.org, cycle_id),
    )
    if cycle is None:
        return {"cycle_date_state": "UNKNOWN", "cycle_date_issue_codes": []}
    codes = list(cycle["date_issue_codes"])
    if cycle.get("state") == "VOIDED" and "CYCLE_VOIDED" not in codes:
        codes.append("CYCLE_VOIDED")
    when = photo.get("capture_at")
    if when and (when < cycle["opened_at"] or (cycle["closed_at"] and when > cycle["closed_at"])):
        codes.append("ASSIGNMENT_TIME_OUTSIDE_CURRENT_CYCLE")
    return {
        "cycle_date_state": "NEEDS_REVIEW" if codes else "CLEAR" if when else "UNKNOWN",
        "cycle_date_issue_codes": codes,
    }


def assignment_states(value):
    if value in {None, ""}:
        return None
    if value == "ASSIGNED":
        return ["UNIT_ONLY", "UNIT_CYCLE"]
    if value not in {"UNASSIGNED", "UNIT_ONLY", "UNIT_CYCLE", "RETRACTED"}:
        fail("VALIDATION_FAILED", "照片归档筛选无效，请重新选择", 422)
    return [value]


def cycles_at(tx, unit_id, when):
    return tx.all(
        """SELECT * FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
        AND state<>'VOIDED' AND opened_at<=%s AND (closed_at IS NULL OR closed_at>=%s)""",
        (tx.org, unit_id, when, when),
    )


def unresolved_cycle_dates(tx, unit_id):
    return bool(tx.all(
        """SELECT cycle_id FROM farm.unit_cycles WHERE organization_id=%s AND unit_id=%s
        AND state<>'VOIDED' AND (state='CONFLICT' OR cardinality(date_issue_codes)>0) LIMIT 1""",
        (tx.org, unit_id),
    ))


def unit_only_origin(tx, photo_id, assignment):
    state = assignment.get("assignment_state") or assignment.get("state")
    if state == "UNIT_ONLY":
        return True
    if state != "UNASSIGNED" or assignment.get("unit_id") is None:
        return False
    previous = tx.one(
        """SELECT state FROM farm.photo_assignment_revisions
        WHERE organization_id=%s AND photo_id=%s AND assignment_version<%s
        AND state IN ('UNIT_ONLY','UNIT_CYCLE') ORDER BY assignment_version DESC LIMIT 1""",
        (tx.org, photo_id, assignment["assignment_version"]),
    )
    return bool(previous and previous["state"] == "UNIT_ONLY")


def assign(
    tx,
    photo,
    *,
    manual=False,
    unit_id=None,
    cycle_id=None,
    revision_id=None,
    reason=None,
    capture_date_cause="AUTO_ASSIGN",
    time_context_changed=False,
    position_changed=False,
):
    old = (
        tx.one(
            "SELECT * FROM farm.photo_assignment_revisions WHERE assignment_id=%s",
            (photo.get("current_assignment_id"),),
        )
        if photo.get("current_assignment_id")
        else None
    )
    explicit_pond_change = bool(manual and old and old.get("unit_id")
                               and unit_id and str(unit_id) != str(old["unit_id"]))
    if manual and old and old.get("unit_id") and (time_context_changed or explicit_pond_change):
        # 改塘/时间重判当时唯一轮次，不能沿用表单里原来的轮次。
        cycle_id = None
    resolve_known_pond = bool(
        old and revision_id is not None and unit_id and not cycle_id
        and (time_context_changed or explicit_pond_change or unit_only_origin(tx, photo["photo_id"], old))
        and not (position_changed and old["method"] == "AUTO")
    )
    if resolve_known_pond and not manual and str(unit_id) != str(old["unit_id"]):
        fail("SCOPE_FORBIDDEN", "拍摄时间更正只能重新判断照片原来的塘口", 403)
    if old and old["method"] == "MANUAL" and not manual and not resolve_known_pond:
        return old
    if old and old["state"] == "UNIT_ONLY" and not manual and revision_id is None:
        # 后补养殖轮次不能改写已经确认的仅归塘照片。
        return old
    if (
        old
        and not manual
        and revision_id is None
        and old["state"] == "UNIT_CYCLE"
        and cycle_date_context(tx, {**photo, "cycle_id": old["cycle_id"]})["cycle_date_state"]
        == "NEEDS_REVIEW"
    ):
        # 首放日期矛盾只提示核对；后台重试不能替用户改写已有照片归属。
        return old
    geometry = None
    target = None
    target_unit = None
    pending_reason = None
    state = "UNASSIGNED"
    when = photo["capture_at"]
    if manual and unit_id and cycle_id:
        target = tx.cycle(cycle_id)
        if str(target["unit_id"]) != str(unit_id):
            fail("VALIDATION_FAILED", "塘期与单元不一致", 422)
        if not when or target["opened_at"] > when or (target["closed_at"] and target["closed_at"] < when):
            fail("VALIDATION_FAILED", "照片时间不在所选轮次内", 422)
        if target["state"] in {"CONFLICT", "VOIDED"}:
            fail("VERSION_CONFLICT", "所选轮次存在关闭冲突", 409)
        state = "UNIT_CYCLE"
    elif unit_id and (manual or resolve_known_pond):
        target_unit = tx.resource("unit", unit_id, True) if manual else old
        reliable_time = when and photo.get("time_source") in {"DEVICE", "EXIF", "USER_REPORTED"}
        if when is None:
            state = "UNIT_ONLY"
            if resolve_known_pond:
                pending_reason = "拍摄时间未知，已仅归塘，轮次待核对"
        elif resolve_known_pond:
            # 主动更正时间只在已确认塘重判；未知或冲突先归塘，不随后开轮次改挂。
            state = "UNIT_ONLY"
            cycles = cycles_at(tx, unit_id, when) if reliable_time else []
            if not reliable_time:
                pending_reason = "拍摄时间依据不明确，已仅归塘，轮次待核对"
            elif len(cycles) == 1 and cycles[0]["state"] != "CONFLICT":
                target, state = cycles[0], "UNIT_CYCLE"
            elif cycles:
                pending_reason = "拍摄时点存在多个或冲突轮次，已仅归塘，请核对归属"
            elif unresolved_cycle_dates(tx, unit_id):
                pending_reason = "塘口轮次日期存在矛盾，已仅归塘，轮次待核对"
            else:
                state = "UNIT_ONLY"
        else:
            if not reliable_time:
                fail("VALIDATION_FAILED", "请先补充可靠的拍摄时间，再将照片仅归到塘口或地块", 422)
            if unresolved_cycle_dates(tx, unit_id):
                fail("VERSION_CONFLICT", "塘口轮次日期存在矛盾，暂不能确定轮次归属，请先核对轮次", 409)
            if cycles_at(tx, unit_id, when):
                fail("VALIDATION_FAILED", "拍摄时点已有养殖轮次，请选择对应轮次", 422)
            state = "UNIT_ONLY"
    elif (
        not manual
        and when
        and photo["latitude"] is not None
        and photo["longitude"] is not None
        and photo["coordinate_system"]
    ):
        # 公司内全部候选决定是否唯一；不可用较窄操作者范围消除真实歧义。
        geometries = tx.all(
            """SELECT g.*,u.station_id FROM farm.unit_geometry_versions g
            JOIN farm.production_units u ON u.unit_id=g.unit_id AND u.organization_id=g.organization_id
            WHERE g.organization_id=%s AND g.valid_from<=%s
            AND (g.valid_until IS NULL OR g.valid_until>%s)""",
            (tx.org, when, when),
        )
        matches = [g for g in geometries if location_matches(photo, g)]
        if len(matches) == 1:
            # 自动归档按公司内确定事实；不借归属授予塘业务数据的读取权限。
            geometry = matches[0]
            cycles = cycles_at(tx, geometry["unit_id"], when)
            if len(cycles) == 1 and cycles[0]["state"] != "CONFLICT":
                target = cycles[0]
                state = "UNIT_CYCLE"
            elif not cycles and photo.get("time_source") in {"DEVICE", "EXIF", "USER_REPORTED"}:
                if not unresolved_cycle_dates(tx, geometry["unit_id"]):
                    state = "UNIT_ONLY"
                else:
                    pending_reason = "塘口轮次日期存在矛盾，暂不能确定轮次归属"
            elif not cycles:
                pending_reason = "拍摄时间依据不明确，暂不能确定轮次归属"
    if old and not manual and revision_id is None:
        old_batches = {
            str(r["batch_id"])
            for r in tx.all(
                "SELECT batch_id FROM farm.photo_batch_contexts WHERE assignment_id=%s",
                (old["assignment_id"],),
            )
        }
        new_batches = (
            {str(r["batch_id"]) for r in effective_links(tx, target["cycle_id"], when)} if target else set()
        )
        if (
            old["state"] == state
            and old["cycle_id"] == (target["cycle_id"] if target else None)
            and old["geometry_version_id"] == (geometry["geometry_id"] if geometry else None)
            and old_batches == new_batches
        ):
            return old
    version = (old["assignment_version"] if old else 0) + 1
    unit_context = target or target_unit or geometry
    manual_history = manual or (resolve_known_pond and old["method"] == "MANUAL")
    result = tx.insert(
        "photo_assignment_revisions",
        {
            "organization_id": tx.org,
            "photo_id": photo["photo_id"],
            "revision_id": revision_id,
            "assignment_version": version,
            "station_id": unit_context["station_id"] if unit_context else None,
            "unit_id": unit_context["unit_id"] if unit_context else None,
            "cycle_id": target["cycle_id"] if target else None,
            "state": state,
            "method": "MANUAL" if manual_history else "AUTO",
            "geometry_version_id": geometry["geometry_id"] if geometry else None,
            "rule_version": "unique-polygon-precision-coordinates-v3-unit-only",
            "reason": pending_reason or reason or (
                "位置及轮次唯一匹配"
                if target
                else "已确认所属塘，未关联养殖轮次"
                if state == "UNIT_ONLY"
                else "塘已确认，轮次待确定"
                if geometry
                else "缺少明确的唯一位置或轮次依据"
            ),
            "created_by": tx.actor if manual_history else None,
        },
    )
    tx.execute(
        "UPDATE farm.photo_records SET current_assignment_id=%s WHERE photo_id=%s",
        (result["assignment_id"], photo["photo_id"]),
    )
    if target:
        for batch in effective_links(tx, target["cycle_id"], when):
            tx.insert(
                "photo_batch_contexts",
                {
                    "assignment_id": result["assignment_id"],
                    "organization_id": tx.org,
                    "batch_id": batch["batch_id"],
                    "basis": "CAPTURE_TIME_LINEAGE",
                },
            )
    photo_dates.freeze(tx, photo["photo_id"], capture_date_cause)
    return result


def _assign_chosen_pond(tx, photo, unit_id, revision_id):
    """拍照时选定的塘：唯一轮次时归到该轮，否则仅归塘；无法确定时返回 None 交给自动匹配。"""
    tx.resource("unit", unit_id)
    when = photo["capture_at"]
    reliable = when and photo.get("time_source") in {"DEVICE", "EXIF", "USER_REPORTED"}
    cycles = cycles_at(tx, unit_id, when) if reliable else []
    try:
        if len(cycles) == 1 and cycles[0]["state"] not in {"CONFLICT", "VOIDED"}:
            return assign(tx, photo, manual=True, unit_id=unit_id, cycle_id=cycles[0]["cycle_id"],
                          revision_id=revision_id, reason="拍照时选定塘", capture_date_cause="CREATE")
        if not cycles:
            return assign(tx, photo, manual=True, unit_id=unit_id, revision_id=revision_id,
                          reason="拍照时选定塘", capture_date_cause="CREATE")
    except FarmError:
        return None
    return None


def create_photo(tx, body: m.PhotoCreate):
    def apply():
        asset = asset_access(tx, body.asset_id)
        reject_camera_preview(asset)
        if str(asset["uploaded_by"]) != str(tx.actor):
            fail("SCOPE_FORBIDDEN", "只能将本人上传的文件登记为新照片", 403)
        if asset["content_type"] not in {"image/jpeg", "image/png"}:
            fail("VALIDATION_FAILED", "照片必须是图片文件", 422)
        when = body.capture_at or datetime.now(UTC)
        record_id, revision = tx.new_revision("PHOTO", when, body.model_dump(mode="json"), no_review=True)
        photo = tx.insert(
            "photo_records",
            {
                "organization_id": tx.org,
                "asset_id": body.asset_id,
                "record_id": record_id,
                **body.model_dump(exclude={"client_command_id", "asset_id", "category_code", "note", "unit_id"}),
            },
        )
        tx.insert(
            "photo_content_revisions",
            {
                "revision_id": revision["revision_id"],
                "organization_id": tx.org,
                "photo_id": photo["photo_id"],
                "category_code": body.category_code,
                "note": body.note,
                "effective_capture_at": body.capture_at,
                "time_basis": body.time_source,
            },
        )
        response = tx.finish(record_id, revision)
        assignment = (
            _assign_chosen_pond(tx, photo, body.unit_id, revision["revision_id"])
            if body.unit_id
            else None
        ) or assign(tx, photo, capture_date_cause="CREATE")
        response.update(
            photo_id=photo["photo_id"],
            assignment_state=assignment["state"],
            assignment_version=assignment["assignment_version"],
        )
        return response

    return tx.command("photos", body, apply)


def correct_photo(tx, photo_id, body: m.PhotoCorrection):
    def apply():
        photo = tx.photo(photo_id)
        old = tx.record(photo["record_id"], True, "correct")  # 别人的照片要 photos.correct
        if old["current_version"] != body.expected_version:
            fail("VERSION_CONFLICT", "照片内容已有新版", 409)
        if old["operation"] == "VOID":
            fail("VERSION_CONFLICT", "照片已撤销", 409)
        changes_assignment = bool(body.unit_id or body.cycle_id or body.clear_assignment)
        metadata_provided = bool(
            body.model_fields_set
            & {"capture_at", "time_source", "latitude", "longitude", "coordinate_system", "accuracy_m"}
        )
        if changes_assignment:
            tx.require("photos.rearchive")
        if (
            changes_assignment or metadata_provided and body.expected_assignment_version is not None
        ) and photo["assignment_version"] != body.expected_assignment_version:
            fail("VERSION_CONFLICT", "照片归属已有新版", 409)
        if changes_assignment and not body.clear_assignment and not body.unit_id:
            fail("VALIDATION_FAILED", "手工归属必须指定塘口或地块", 422)
        record_id, revision = tx.new_revision(
            "PHOTO",
            old["occurred_at"],
            body.model_dump(mode="json"),
            record_id=old["record_id"],
            old=old,
            operation="CORRECT",
            reason=body.reason,
        )
        updated = dict(photo)
        for key in ["capture_at", "time_source", "latitude", "longitude", "coordinate_system", "accuracy_m"]:
            if key in body.model_fields_set:
                updated[key] = getattr(body, key)
        raw_instant_changed = updated["capture_at"] != photo["capture_at"]

        def effective_capture_time(value):
            return (
                value["capture_at"]
                if value["capture_at"] is not None
                and value.get("time_source") in {"DEVICE", "EXIF", "USER_REPORTED"}
                else None
            )

        time_context_changed = raw_instant_changed or (
            effective_capture_time(photo) != effective_capture_time(updated)
        )

        def numeric_position(value):
            return Decimal(str(value)) if value is not None else None

        position_changed = updated["coordinate_system"] != photo["coordinate_system"] or any(
            numeric_position(updated[key]) != numeric_position(photo[key])
            for key in ("latitude", "longitude", "accuracy_m")
        )
        archive_inputs_changed = time_context_changed or position_changed
        capture_date_cause = (
            "EXPLICIT_CORRECTION"
            if time_context_changed or changes_assignment
            else "AUTO_ASSIGN"
        )
        location = {key: updated[key] for key in ["latitude", "longitude", "coordinate_system", "accuracy_m"]}
        tx.insert(
            "photo_content_revisions",
            {
                "revision_id": revision["revision_id"],
                "organization_id": tx.org,
                "photo_id": photo_id,
                "category_code": body.category_code or photo["category_code"],
                "note": body.note if "note" in body.model_fields_set else photo["note"],
                "effective_capture_at": updated["capture_at"],
                "time_basis": updated["time_source"],
                "location_override": Jsonb(serializable(location)),
            },
        )
        response = tx.finish(record_id, revision)
        if archive_inputs_changed and not changes_assignment:
            known_pond = photo.get("unit_id") if time_context_changed else None
            assign(
                tx,
                updated,
                unit_id=known_pond,
                revision_id=revision["revision_id"],
                reason="采集信息更正后重新匹配",
                capture_date_cause=capture_date_cause,
                time_context_changed=time_context_changed,
                position_changed=position_changed,
            )
        if changes_assignment:
            assign(
                tx,
                updated,
                manual=True,
                unit_id=body.unit_id,
                cycle_id=body.cycle_id,
                revision_id=revision["revision_id"],
                reason=body.reason,
                capture_date_cause=capture_date_cause,
                time_context_changed=time_context_changed,
            )
        if capture_date_cause == "EXPLICIT_CORRECTION":
            photo_dates.freeze(tx, photo_id, capture_date_cause)
        response["photo_id"] = photo_id
        return response

    return tx.command(f"photo-correct:{photo_id}", body, apply)


def void_photo(tx, old, revision):
    photo = tx.photo(record_id=old["record_id"])
    tx.insert(
        "photo_content_revisions",
        {
            "revision_id": revision["revision_id"],
            "organization_id": tx.org,
            "photo_id": photo["photo_id"],
            "category_code": photo["category_code"],
            "note": photo["note"],
            "effective_capture_at": photo["capture_at"],
            "time_basis": photo["time_source"],
            "location_override": Jsonb(serializable(photo.get("location_override")))
            if photo.get("location_override")
            else None,
        },
    )
    assignment = tx.insert(
        "photo_assignment_revisions",
        {
            "organization_id": tx.org,
            "photo_id": photo["photo_id"],
            "revision_id": revision["revision_id"],
            "assignment_version": photo["assignment_version"] + 1,
            "state": "RETRACTED",
            "method": "MANUAL",
            "created_by": tx.actor,
            "reason": revision["reason"],
        },
    )
    tx.execute(
        "UPDATE farm.photo_records SET current_assignment_id=%s WHERE photo_id=%s",
        (assignment["assignment_id"], photo["photo_id"]),
    )


def job_create(tx, body, kind, service):
    if kind == "counting" and (
        service.counting_provider is None
        or not getattr(service.counting_provider, "is_ready", lambda: False)()
    ):
        fail("COUNTING_PROVIDER_UNAVAILABLE", "AI点数推理服务尚未核验可用", 503)
    table = "document_jobs" if kind == "document" else "counting_jobs"
    old = tx.one(
        f"SELECT * FROM farm.{table} WHERE organization_id=%s AND created_by=%s AND client_job_id=%s",
        (tx.org, tx.actor, body.client_job_id),
    )
    if old:
        tx.processing_job = kind, str(old["job_id"])
    asset_ids = body.asset_ids if kind == "document" else [body.asset_id]
    input_assets = [asset_access(tx, asset_id) for asset_id in asset_ids]
    for asset in input_assets:
        reject_camera_preview(asset)
        reject_video(asset)
    if sum(asset["byte_size"] for asset in input_assets) > 100_000_000:
        fail("DOCUMENT_INPUT_SIZE_LIMIT", "整理输入合计最多100MB", 422)
    if old:
        if kind == "document":
            original = tx.all(
                "SELECT asset_id FROM farm.document_job_items WHERE job_id=%s ORDER BY position",
                (old["job_id"],),
            )
            matches = [str(a["asset_id"]) for a in original] == [str(a) for a in asset_ids] and old[
                "name"
            ] == body.name
        else:
            matches = str(old["input_asset_id"]) == str(body.asset_id)
        if not matches:
            fail("COMMAND_PAYLOAD_CONFLICT", "相同任务编号的输入不同", 409)
        return {**old, "replayed": True}
    values = {"organization_id": tx.org, "created_by": tx.actor, "client_job_id": body.client_job_id}
    if kind == "document":
        values["name"] = body.name
    else:
        values["input_asset_id"] = body.asset_id
    job = tx.insert(table, values)
    if kind == "document":
        for position, asset_id in enumerate(asset_ids):
            tx.insert(
                "document_job_items",
                {
                    "job_id": job["job_id"],
                    "organization_id": tx.org,
                    "asset_id": asset_id,
                    "position": position,
                },
            )
    return {**job, "replayed": False}


def expire_interrupted_jobs(tx, kind, job_id=None):
    table = "document_jobs" if kind == "document" else "counting_jobs"
    tx.membership()
    tx.execute(
        f"""UPDATE farm.{table} SET state='FAILED',error_code='JOB_INTERRUPTED'
        WHERE organization_id=%s AND created_by=%s AND state='RUNNING'
        AND (%s::uuid IS NULL OR job_id=%s::uuid)
        AND coalesce(started_at,created_at)<now()-interval '15 minutes'""",
        (tx.org, tx.actor, job_id, job_id),
    )


def execute_job(service, actor, org, job_id, kind):
    table = "document_jobs" if kind == "document" else "counting_jobs"

    def begin(tx):
        tx.membership()
        tx.require("documents.create" if kind == "document" else "counting.create")
        job = tx.one(
            f"SELECT * FROM farm.{table} WHERE organization_id=%s AND job_id=%s AND created_by=%s FOR UPDATE",
            (org, job_id, tx.actor),
        )
        if not job or job["state"] != "QUEUED":
            return None
        tx.processing_job = kind, str(job_id)
        inputs = (
            tx.all(
                "SELECT asset_id FROM farm.document_job_items WHERE job_id=%s ORDER BY position", (job_id,)
            )
            if kind == "document"
            else [{"asset_id": job["input_asset_id"]}]
        )
        assets = [asset_access(tx, a["asset_id"]) for a in inputs]
        started = tx.one(
            f"UPDATE farm.{table} SET state='RUNNING',started_at=clock_timestamp() WHERE job_id=%s RETURNING started_at",
            (job_id,),
        )["started_at"]
        return {"assets": assets, "started_at": started}

    started = None
    try:
        claimed = service.run(actor, org, begin)
        if not claimed:
            return
        assets, started = claimed["assets"], claimed["started_at"]
        if kind == "counting":
            result = service.counting_provider.count(
                service.private_storage_root / assets[0]["asset_id"], assets[0]["content_type"]
            )
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("count"), int)
                or isinstance(result["count"], bool)
                or result["count"] < 0
                or not result.get("model_version")
            ):
                fail("COUNTING_PROVIDER_INVALID_RESULT", "推理结果缺少有效数量或模型版本", 503)
            from psycopg.types.json import Jsonb

            def finish_count(tx):
                tx.membership()
                tx.require("counting.create")
                tx.processing_job = kind, str(job_id)
                asset_access(tx, assets[0]["asset_id"])
                tx.execute(
                    "UPDATE farm.counting_jobs SET state='SUCCEEDED',model_version=%s,result=%s "
                    "WHERE job_id=%s AND state='RUNNING' AND started_at=%s",
                    (result["model_version"], Jsonb(result), job_id, started),
                )

            service.run(actor, org, finish_count)
        else:
            from pypdf import PdfReader, PdfWriter
            from reportlab.lib.utils import ImageReader
            from reportlab.pdfgen import canvas

            writer = PdfWriter()
            page_count = 0
            for asset in assets:
                raw = (service.private_storage_root / asset["asset_id"]).read_bytes()
                if asset["content_type"] == "application/pdf":
                    reader = PdfReader(io.BytesIO(raw), strict=True)
                    if reader.is_encrypted:
                        fail("PDF_ENCRYPTED", "不接受加密PDF，请先提供已解密文件", 422)
                else:
                    output = io.BytesIO()
                    pdf = canvas.Canvas(output)
                    from PIL import Image, ImageOps

                    with Image.open(io.BytesIO(raw)) as original:
                        if original.width * original.height > 40_000_000:
                            fail("IMAGE_PIXEL_LIMIT", "图片最多4000万像素", 422)
                        oriented = ImageOps.exif_transpose(original)
                        oriented.load()
                    image = ImageReader(oriented)
                    width, height = image.getSize()
                    scale = min(535 / width, 760 / height)
                    pdf.drawImage(
                        image, 30, 40, width=width * scale, height=height * scale, preserveAspectRatio=True
                    )
                    pdf.showPage()
                    pdf.save()
                    reader = PdfReader(io.BytesIO(output.getvalue()), strict=True)
                page_count += len(reader.pages)
                if page_count > 500:
                    fail("PDF_PAGE_LIMIT", "整理最多接受500页", 422)
                for page in reader.pages:
                    writer.add_page(page)
            output = io.BytesIO()
            writer.write(output)
            content = output.getvalue()
            if len(content) > MAX_BYTES:
                fail("PDF_SIZE_LIMIT", "整理结果超过20MB", 422)
            asset_id = uuid4()
            path = service.private_storage_root / str(asset_id)
            path.write_bytes(content)
            path.chmod(0o600)

            def finish_doc(tx):
                tx.membership()
                tx.require("documents.create")
                tx.processing_job = kind, str(job_id)
                if not tx.one(
                    "SELECT 1 FROM farm.document_jobs WHERE job_id=%s AND state='RUNNING' AND started_at=%s FOR UPDATE",
                    (job_id, started),
                ):
                    return False
                for asset in assets:
                    asset_access(tx, asset["asset_id"])
                tx.insert(
                    "media_assets",
                    {
                        "asset_id": asset_id,
                        "organization_id": org,
                        "uploaded_by": tx.actor,
                        "client_asset_id": uuid4(),
                        "object_key": str(asset_id),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "content_type": "application/pdf",
                        "byte_size": len(content),
                        "upload_state": "VERIFIED",
                    },
                )
                tx.execute(
                    "UPDATE farm.document_jobs SET state='SUCCEEDED',result_asset_id=%s WHERE job_id=%s",
                    (asset_id, job_id),
                )
                return True

            if service.run(actor, org, finish_doc) is False:
                path.unlink(missing_ok=True)
    except Exception as exc:
        code = (
            exc.code
            if hasattr(exc, "code")
            else "DOCUMENT_PROVIDER_UNAVAILABLE"
            if isinstance(exc, ImportError)
            else "JOB_PROCESSING_FAILED"
        )
        with contextlib.suppress(Exception):
            service.run(
                actor,
                org,
                lambda tx: (
                    tx.execute(
                        f"UPDATE farm.{table} SET state='FAILED',error_code=%s WHERE job_id=%s AND created_by=%s "
                        "AND ((state='QUEUED' AND %s::timestamptz IS NULL) OR (state='RUNNING' AND started_at=%s))",
                        (code, job_id, tx.actor, started, started),
                    )
                    and {"state": "FAILED"}
                ),
            )


def retry_auto_archive(tx, preserve_cycle_ids=()):
    """服务端补足来源/轮次后重试；人工归属及其他授权范围内已归档内容不被覆盖。"""
    query = """SELECT p.*,c.effective_capture_at,c.time_basis,c.location_override
        FROM farm.photo_records p JOIN farm.business_records b USING(record_id)
        JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
        JOIN farm.photo_content_revisions c ON c.revision_id=b.current_revision_id
        JOIN farm.photo_assignment_revisions a ON a.assignment_id=p.current_assignment_id
        WHERE p.organization_id=%s AND r.operation<>'VOID' AND a.method='AUTO' AND a.state<>'UNIT_ONLY'
        AND NOT EXISTS(SELECT 1 FROM farm.unit_cycles old_cycle
        WHERE old_cycle.cycle_id=a.cycle_id AND old_cycle.state='VOIDED')"""
    params = [tx.org]
    if preserve_cycle_ids:
        query += " AND (a.cycle_id IS NULL OR NOT(a.cycle_id=ANY(%s::uuid[])))"
        params.append(list(preserve_cycle_ids))
    candidates = tx.all(query, tuple(params))
    for candidate in candidates:
        snapshot = effective_photo(candidate)
        if snapshot["capture_at"] and snapshot["latitude"] is not None and snapshot["longitude"] is not None:
            assign(tx, snapshot)
