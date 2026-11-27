"""锦鲤通道：鱼照片与短视频——登记、小图、作废、补体长。

- 每个接口第一步 require_koi（非锦鲤公司 409 KOI_ONLY，先于 403 / 404），
  再要“管理鱼档案（锦鲤）”（koi.fish.manage）；
- 鱼在命令里读取（visible_fish），已删除 / 不在本人范围一律 404；所有检查都在 tx.command 的 apply 里：
  同一命令编号重放（离线队列补传超时后再发）总能拿回原回执，库里只有一条记录、一行小图素材；
- 登记照片（media_kind 缺省 PHOTO）：attachments 正好 1 个素材，
  须是本公司、本人上传、已校验（VERIFIED）的 JPEG / PNG，
  通用上传（upload_purpose 为空，小程序传 DOCUMENT），没被别的鱼照片用过；在养的鱼能登记（R5），
  不在养的只放行拍摄时间（按基地时区）不晚于离场日期的照片——离线补传（R11）；
- 登记视频（media_kind=VIDEO）：attachments 正好 2 个——第 1 个 video/mp4、第 2 个 JPEG / PNG 封面，
  两个素材的要求同上
  （“用过”同时查 asset_id / thumb_asset_id / cover_asset_id）；不带体长；R5 / R11 同照片；
  鱼行加锁后数有效（未作废）视频，已有 VIDEO_LIMIT（10）段 → 409 KOI_FISH_VIDEO_LIMIT；
- 小图（R6）：最长边 640 的 JPEG，编号由原图编号固定推出（thumb_asset_id_for），文件写在私有目录；
  视频的小图由封面生成；
  生成失败（坏文件、像素过大、没装 Pillow）不影响登记，thumb_asset_id 为空，列表退回用原图；
- 作废 / 补体长：照片所在的鱼须可见；作废本人录的可以，别人录的要“撤销照片”（photos.void，R10）；
  已作废的不再出现，也不能补体长（404）；视频不能补体长（422）。
- 下载授权在 media._asset_access 的鱼照片分支（authorize_asset），视频、封面、封面小图同样走这里；
  视频文件已清（files_purged_at 非空）也按作废处理（404）。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import logging
import os
import secrets
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid5

from .koi_fish import DELETE, MANAGE, READ, _number, visible_fish
from .koi_manual import require_koi
from .media import VIDEO_TYPES
from .repository import fail

log = logging.getLogger(__name__)

THUMB_NAMESPACE = UUID("6f0b6c1e-5a43-4c1b-9d0e-7b2f3c8a9e14")  # 固定，改了会让已登记照片的小图编号对不上
THUMB_EDGE = 640
THUMB_QUALITY = 80
MAX_PIXELS = 40_000_000  # 实际解码像素上限（draft 之后），与塘图同值；超出不生成小图，登记照常成功
IMAGE_TYPES = {"image/jpeg", "image/png"}
VIDEO = "VIDEO"
VIDEO_LIMIT = 10  # 每条鱼最多 10 段有效（未作废）视频
KEEPING = "KEEPING"
OTHER_POOL = "其他鱼池"
PURGE_DELAY = timedelta(hours=1)  # 作废 / 删鱼一小时后才删视频文件
PURGE_BATCH = 200  # 每轮最多清 200 段


def thumb_asset_id_for(asset_id) -> UUID:
    """同一张原图永远得到同一个小图编号。"""
    return uuid5(THUMB_NAMESPACE, "koi-thumb:" + str(asset_id))


def make_thumbnail(source: Path, target: Path) -> dict | None:
    """把原图按 EXIF 摆正、最长边缩到 640，存成 JPEG（质量 80、0600 权限）；返回 {sha256, byte_size}。

    先写临时文件再 os.link 到目标，目标已存在就直接用。JPEG 先 draft 按缩小比例解码，不把整张原图读进内存。
    Pillow 不可用、解码失败、draft 后像素数仍超过 MAX_PIXELS、写文件出错时返回 None 并记日志，不抛错。"""
    if not target.exists():
        try:
            from PIL import Image, ImageOps
        except Exception:  # pragma: no cover - 部署环境都装了 Pillow
            log.warning("koi thumbnail skipped: Pillow unavailable")
            return None
        try:
            with Image.open(source) as image:
                # JPEG 按缩小比例解码；上限针对实际要解码的像素（PNG 等不能缩小解码，尺寸不变仍受限）
                image.draft("RGB", (THUMB_EDGE, THUMB_EDGE))
                if image.width * image.height > MAX_PIXELS:
                    log.warning("koi thumbnail skipped: %s too many pixels", source.name)
                    return None
                image = ImageOps.exif_transpose(image)
                image.thumbnail((THUMB_EDGE, THUMB_EDGE))
                if image.mode != "RGB":
                    image = image.convert("RGB")
                out = io.BytesIO()
                image.save(out, format="JPEG", quality=THUMB_QUALITY)
        except Exception as exc:
            log.warning("koi thumbnail skipped: %s cannot be decoded (%s)", source.name, type(exc).__name__)
            return None
        temporary = target.with_name(target.name + "." + secrets.token_hex(8) + ".tmp")
        try:
            with temporary.open("xb") as file:
                temporary.chmod(0o600)
                file.write(out.getvalue())
            # 并发生成：同一原图得到的小图内容相同，目标已存在就用已有的
            with contextlib.suppress(FileExistsError):
                os.link(temporary, target)
        except OSError as exc:
            log.warning("koi thumbnail skipped: cannot write %s (%s)", target.name, type(exc).__name__)
            return None
        finally:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
    try:
        content = target.read_bytes()
    except OSError as exc:
        log.warning("koi thumbnail skipped: cannot read %s (%s)", target.name, type(exc).__name__)
        return None
    return {"sha256": hashlib.sha256(content).hexdigest(), "byte_size": len(content)}


def _length(value):
    """体长：1.0–150.0 cm，最多一位小数；None 表示没填 / 清空。"""
    if value is None:
        return None
    value = Decimal(str(value))
    if not value.is_finite() or not Decimal("1.0") <= value <= Decimal("150.0") or value != value.quantize(
        Decimal("0.1")
    ):
        fail("VALIDATION_FAILED", "体长须在 1.0–150.0 厘米之间，最多一位小数", 422)
    return value


def _photo(tx, photo_id, *, lock=False):
    """取一张未作废、所在的鱼可见的照片；取不到 404。"""
    photo = tx.one(
        "SELECT * FROM farm.koi_fish_photos WHERE organization_id=%s AND photo_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (tx.org, photo_id),
    )
    if not photo:
        fail("NOT_FOUND", "没有找到这张照片", 404)
    visible_fish(tx, photo["fish_id"])  # 鱼已删除 / 不在本人范围 → 404
    return photo


def _taken_while_keeping(tx, fish, taken_at):
    """R11：不在养的鱼，拍摄时间换算成鱼当前鱼池所在基地业务时区的日期，不晚于离场日期（status_date）才放行，
    用于离线拍的照片在鱼离场后补传；否则 409。"""
    unit = tx.one(
        "SELECT station_id FROM farm.production_units WHERE organization_id=%s AND unit_id=%s",
        (tx.org, fish["unit_id"]),
    )
    left = fish["status_date"]
    if left is None or tx.station_day(unit["station_id"], taken_at) > left:
        fail("KOI_FISH_NOT_KEEPING", "拍照时这条鱼已经不在养了", 409)


# ---------------------------------------------------------------- 登记


# 农事那边引用素材的地方（农事照片、记录附件、文档整理、点数）；登记查重和清视频文件共用
FARM_REFS = """SELECT 1 FROM farm.photo_records WHERE organization_id=%s AND asset_id=%s
 UNION ALL SELECT 1 FROM farm.record_media_links WHERE organization_id=%s AND asset_id=%s
 UNION ALL SELECT 1 FROM farm.document_job_items WHERE organization_id=%s AND asset_id=%s
 UNION ALL SELECT 1 FROM farm.document_jobs WHERE organization_id=%s AND result_asset_id=%s
 UNION ALL SELECT 1 FROM farm.counting_jobs
 WHERE organization_id=%s AND (input_asset_id=%s OR output_asset_id=%s)"""


def _farm_ref_params(tx, asset_id):
    return (*[tx.org, asset_id] * 4, tx.org, asset_id, asset_id)


def _asset(tx, asset_id, *, types, kind):
    """登记用的素材：本公司、本人上传、已校验、通用上传（upload_purpose 为空）、类型对、没被用过；锁住素材行。

    kind 是报错里的叫法（照片 / 视频 / 封面）；照片的报错文字与改动前一字不差。"""
    asset = tx.one(
        "SELECT * FROM farm.media_assets WHERE organization_id=%s AND asset_id=%s FOR UPDATE",
        (tx.org, asset_id),
    )
    if not asset:
        fail()
    if str(asset["uploaded_by"]) != str(tx.actor):
        fail("SCOPE_FORBIDDEN", f"只能登记本人上传的{kind}", 403)
    if asset["upload_state"] != "VERIFIED":
        fail("VALIDATION_FAILED", f"{kind}还没有上传完成", 422)
    if asset.get("upload_purpose") is not None:
        fail(
            "VALIDATION_FAILED",
            "这个文件不是照片上传，不能登记成鱼照片"
            if kind == "照片"
            else "这个文件不是鱼档案上传，不能登记成鱼视频",
            422,
        )
    if asset["content_type"] not in types:
        fail("VALIDATION_FAILED", "只能登记 JPEG 或 PNG 照片" if kind != "视频" else "视频只能是 mp4", 422)
    used = tx.one(
        """SELECT 1 FROM farm.koi_fish_photos
 WHERE organization_id=%s AND (asset_id=%s OR thumb_asset_id=%s OR cover_asset_id=%s)
 UNION ALL """ + FARM_REFS + " LIMIT 1",
        (tx.org, asset_id, asset_id, asset_id, *_farm_ref_params(tx, asset_id)),
    )
    if used:
        message = "这张照片已经登记过了" if kind == "照片" else f"这个{kind}已经登记过了"
        fail("KOI_PHOTO_ASSET_USED", message, 409)
    return asset


def _thumbnail(tx, source_id, storage_root):
    """按原图（照片原图 / 视频封面）生成小图并登记素材行；生成失败返回 None。"""
    candidate = thumb_asset_id_for(source_id)
    made = make_thumbnail(Path(storage_root) / str(source_id), Path(storage_root) / str(candidate))
    if not made:
        return None
    tx.execute(
        """INSERT INTO farm.media_assets
 (asset_id,organization_id,uploaded_by,client_asset_id,object_key,sha256,content_type,byte_size,upload_state)
 VALUES(%s,%s,%s,%s,%s,%s,'image/jpeg',%s,'VERIFIED') ON CONFLICT (asset_id) DO NOTHING""",
        (candidate, tx.org, tx.actor, candidate, str(candidate), made["sha256"], made["byte_size"]),
    )
    return candidate


def register(tx, fish_id, body, *, storage_root) -> dict:
    """给一条在养的鱼（或离场前拍的，R11）登记一张照片或一段短视频（素材已走完上传三步），顺手生成小图。

    视频：attachments = [mp4, 封面]，小图由封面生成；
    鱼行加锁后数有效视频，已满 10 段 → 409 KOI_FISH_VIDEO_LIMIT。
    数量检查在 tx.command 的 apply 里：同一命令编号重放直接拿回原回执，不会再数
    （不会把第 10 段的重放当成第 11 段）。"""
    require_koi(tx)
    tx.require(MANAGE)
    video = body.media_kind == VIDEO

    def apply():
        fish = visible_fish(tx, fish_id, lock=True)
        if fish["status"] != KEEPING:
            _taken_while_keeping(tx, fish, body.taken_at)
        if video:
            if len(body.attachments) != 2:
                fail("VALIDATION_FAILED", "登记视频须带一段视频和一张封面", 422)
            if len(set(body.attachments)) != 2:
                fail("VALIDATION_FAILED", "视频和封面不能是同一个文件", 422)
            asset_id, cover_id = body.attachments
            _asset(tx, asset_id, types=VIDEO_TYPES, kind="视频")
            _asset(tx, cover_id, types=IMAGE_TYPES, kind="封面")
            active = tx.one(
                """SELECT count(*) AS n FROM farm.koi_fish_photos
 WHERE organization_id=%s AND fish_id=%s AND media_kind='VIDEO' AND voided_at IS NULL""",
                (tx.org, fish_id),
            )
            if active["n"] >= VIDEO_LIMIT:
                fail("KOI_FISH_VIDEO_LIMIT", f"这条鱼已经有 {VIDEO_LIMIT} 段视频了，请先作废旧的再拍", 409)
            length, thumb_id = None, _thumbnail(tx, cover_id, storage_root)
        else:
            if len(body.attachments) != 1:
                fail("VALIDATION_FAILED", "一次只能登记一张照片", 422)
            length = _length(body.length_cm)
            asset_id, cover_id = body.attachments[0], None
            _asset(tx, asset_id, types=IMAGE_TYPES, kind="照片")
            thumb_id = _thumbnail(tx, asset_id, storage_root)
        row = tx.one(
            """INSERT INTO farm.koi_fish_photos
 (organization_id,fish_id,asset_id,thumb_asset_id,unit_id,taken_at,time_source,length_cm,recorded_by,
  media_kind,duration_s,cover_asset_id)
 VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING photo_id""",
            (
                tx.org,
                fish_id,
                asset_id,
                thumb_id,
                fish["unit_id"],
                body.taken_at,
                body.time_source,
                length,
                tx.actor,
                body.media_kind,
                body.duration_s if video else None,
                cover_id,
            ),
        )
        receipt = {
            "photo_id": row["photo_id"],
            "fish_id": fish["fish_id"],
            "asset_id": asset_id,
            "thumb_asset_id": thumb_id,
        }
        if video:  # 照片回执字段保持原样
            receipt.update({"media_kind": VIDEO, "cover_asset_id": cover_id})
        return receipt

    return tx.command(f"koi-fish-photo:{fish_id}", body, apply)


# ---------------------------------------------------------------- 作废 / 补体长


def void(tx, photo_id, body) -> dict:
    """作废一张鱼照片：本人录的可作废，别人录的要“撤销照片”（photos.void）。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        photo = tx.one(
            "SELECT * FROM farm.koi_fish_photos WHERE organization_id=%s AND photo_id=%s FOR UPDATE",
            (tx.org, photo_id),
        )
        if not photo:
            fail("NOT_FOUND", "没有找到这张照片", 404)
        visible_fish(tx, photo["fish_id"])
        if str(photo["recorded_by"]) != str(tx.actor) and DELETE not in tx.permissions():
            fail("SCOPE_FORBIDDEN", "只有拍照人或能撤销照片的人可以作废这张照片", 403)
        tx.execute(
            """UPDATE farm.koi_fish_photos SET voided_at=clock_timestamp(),voided_by=%s
 WHERE organization_id=%s AND photo_id=%s AND voided_at IS NULL""",
            (tx.actor, tx.org, photo_id),
        )
        return {"photo_id": photo_id, "voided": True}

    return tx.command(f"koi-fish-photo-void:{photo_id}", body, apply)


def set_length(tx, photo_id, body) -> dict:
    """补填 / 改 / 清空一张照片上的体长（null = 清空）。已作废的照片不能改（404）。"""
    require_koi(tx)
    tx.require(MANAGE)

    def apply():
        photo = _photo(tx, photo_id, lock=True)
        if photo["voided_at"] is not None:
            fail("NOT_FOUND", "没有找到这张照片", 404)
        if photo["media_kind"] == VIDEO:
            fail("VALIDATION_FAILED", "视频不能填体长", 422)
        length = _length(body.length_cm)
        tx.execute(
            "UPDATE farm.koi_fish_photos SET length_cm=%s WHERE organization_id=%s AND photo_id=%s",
            (length, tx.org, photo_id),
        )
        return {"photo_id": photo_id, "length_cm": _number(length)}

    return tx.command(f"koi-fish-photo-length:{photo_id}", body, apply)


# ---------------------------------------------------------------- 详情页用


def photos_of(tx, fish_id) -> list[dict]:
    """未作废的照片和视频，按拍摄时间升序；池名只对本人范围内的鱼池给真实名字。调用方自己先核权限与范围。

    视频项：asset_id 是 mp4，thumb_asset_id 是封面的小图（可能为空），cover_asset_id 是封面原图，
    duration_s 是秒数；
    照片项这三个字段为 "PHOTO"、null、null。"""
    rows = tx.all(
        """SELECT photo_id,asset_id,thumb_asset_id,taken_at,length_cm,unit_id,recorded_by,
 media_kind,duration_s,cover_asset_id
 FROM farm.koi_fish_photos WHERE organization_id=%s AND fish_id=%s AND voided_at IS NULL
 ORDER BY taken_at, recorded_at""",
        (tx.org, fish_id),
    )
    names = visible_unit_names(tx, {str(r["unit_id"]) for r in rows})
    permissions = tx.permissions()
    can_manage, can_void_any = MANAGE in permissions, DELETE in permissions
    return [
        {
            "photo_id": r["photo_id"],
            "media_kind": r["media_kind"],
            "asset_id": r["asset_id"],
            "thumb_asset_id": r["thumb_asset_id"],
            "cover_asset_id": r["cover_asset_id"],
            "duration_s": _number(r["duration_s"]),
            "taken_at": r["taken_at"],
            "length_cm": _number(r["length_cm"]),
            "unit_name": names.get(str(r["unit_id"]), OTHER_POOL),
            "can_void": can_manage and (can_void_any or str(r["recorded_by"]) == str(tx.actor)),
        }
        for r in rows
    ]


def visible_unit_names(tx, unit_ids) -> dict[str, str]:
    """本人范围内的鱼池名（不看是否停用）；范围外的不返回，调用方显示“其他鱼池”。"""
    if not unit_ids:
        return {}
    scope, params = tx.scope_sql("unit", "u")
    return {
        str(u["unit_id"]): u["name"]
        for u in tx.all(
            f"""SELECT u.unit_id,u.name FROM farm.production_units u
 WHERE u.organization_id=%s AND u.unit_id=ANY(%s::uuid[]) AND ({scope})""",
            [tx.org, sorted(unit_ids), *params],
        )
    }


# ---------------------------------------------------------------- 清视频文件（koi-routine）


def purge_video_files(tx, *, storage_root, now) -> int:
    """删掉本公司作废满一小时、或所在的鱼删除满一小时的视频文件（视频、封面、封面小图），返回本轮清了几段。

    系统任务调用，不查功能权限；每轮最多 PURGE_BATCH 段。照片文件一律不动，media_assets 行不动。
    仍被农事记录引用（同 _asset 的查重范围）的文件跳过不删。
    先删文件、后记 files_purged_at：事务重试或中途退出时下一轮再删一次（文件已没有也不报错），不会漏删。
    某个文件删除报错（权限、只读挂载等，不含“文件已没有”）时只跳过这一段：
    不记 files_purged_at、记一条 warning，下一轮再试；其它段照常清，不让整批回滚。"""
    cutoff = now - PURGE_DELAY
    rows = tx.all(
        """SELECT p.photo_id,p.asset_id,p.cover_asset_id,p.thumb_asset_id FROM farm.koi_fish_photos p
 JOIN farm.koi_fish f ON f.organization_id=p.organization_id AND f.fish_id=p.fish_id
 WHERE p.organization_id=%s AND p.media_kind='VIDEO' AND p.files_purged_at IS NULL
   AND (p.voided_at<=%s OR f.deleted_at<=%s)
 ORDER BY p.photo_id LIMIT %s""",
        (tx.org, cutoff, cutoff, PURGE_BATCH),
    )
    root = Path(storage_root)
    purged = 0
    for row in rows:
        try:
            for key in ("asset_id", "cover_asset_id", "thumb_asset_id"):
                # 仍被农事记录引用的文件不删（照片文件一律保留），这一段照样记已清
                if row[key] is None or tx.one(FARM_REFS + " LIMIT 1", _farm_ref_params(tx, row[key])):
                    continue
                (root / str(row[key])).unlink(missing_ok=True)
        except OSError as exc:
            log.warning("锦鲤视频文件删除失败，本段下一轮重试：公司 %s 视频 %s（%s）",
                        tx.org, row["photo_id"], type(exc).__name__)
            continue
        purged += 1
        tx.execute(
            """UPDATE farm.koi_fish_photos SET files_purged_at=%s
 WHERE organization_id=%s AND photo_id=%s AND files_purged_at IS NULL""",
            (now, tx.org, row["photo_id"]),
        )
    if purged:
        log.info("锦鲤视频文件已清理 %s 段", purged)
    return purged


def authorize_asset(tx, row, koi):
    """media._asset_access 的鱼照片分支（照片原图 / 小图，视频 / 封面 / 封面小图）：
    已作废、视频文件已清（files_purged_at）或鱼已删除 → 404；要“看记录”且鱼当前鱼池在本人范围内。"""
    if any(koi.get(k) is not None for k in ("voided_at", "deleted_at", "files_purged_at")):
        fail()
    tx.require(READ)
    tx.resource("unit", koi["unit_id"])
    return row
