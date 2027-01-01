"""相机照片只读投影：公司大屏、保险公司看一块地的相机照片用。

只给视角名、编号、拍照时间、图片编号；不给相机地址、型号、相机编号、盒子。
这里不查权限、不查成员：tx 是调用方已开好、已管好范围的只读事务（大屏先过 screen_ponds._context，
保险先过自己的授权）。照片只按照片行自己的 unit_id 给，口径同 camera_section。"""

from uuid import UUID

from . import camera_section
from .repository import fail

# 每块地现行版本的视角：同一 (相机, 预置位) 取最新一版；相机须在这块地的基地（同 camera_section._views）。
# 删掉（拆除）的相机整台不给，连旧照片也不给；in_use 照 farm._camera_views_at 的“在用”：视角 active，且相机已启用
_CURRENT_VIEWS = """
    SELECT v.*,c.slot_no,c.status AS camera_status,
        (v.active AND c.activated_at<=now()) AS in_use FROM (
        SELECT DISTINCT ON (w.camera_id,w.preset_no) w.* FROM farm.camera_views w
        WHERE w.organization_id=%s AND w.camera_id IN (
            SELECT camera_id FROM farm.camera_views WHERE organization_id=%s AND unit_id=ANY(%s::uuid[]))
        ORDER BY w.camera_id,w.preset_no,w.created_at DESC,w.view_id DESC) v
    JOIN farm.production_units u ON u.organization_id=v.organization_id AND u.unit_id=v.unit_id
    JOIN farm.cameras c ON c.organization_id=v.organization_id AND c.camera_id=v.camera_id
        AND c.station_id=u.station_id AND c.removed_at IS NULL
    WHERE v.unit_id=ANY(%s::uuid[])"""


def views(tx, unit_id: UUID) -> list[dict]:
    """这块地在用或拍过照片的视角，各带这块地的最新一张；按相机编号、预置位排。"""
    rows = tx.all(
        f"""SELECT v.view_id,v.slot_no AS camera_no,v.preset_no,v.name,v.purpose,v.in_use AS active,
            p.photo_id,p.captured_at,p.thumb_asset_id,p.asset_id
        FROM ({_CURRENT_VIEWS}) v
        LEFT JOIN LATERAL (
            SELECT p.photo_id,p.captured_at,p.thumb_asset_id,p.asset_id FROM farm.camera_photos p
            JOIN farm.camera_views w ON w.view_id=p.view_id
            WHERE p.organization_id=v.organization_id AND p.camera_id=v.camera_id AND p.unit_id=v.unit_id
            AND w.preset_no IS NOT DISTINCT FROM v.preset_no
            ORDER BY p.captured_at DESC,p.photo_id DESC LIMIT 1) p ON true
        WHERE v.in_use OR p.photo_id IS NOT NULL
        ORDER BY v.slot_no,coalesce(v.preset_no,0),v.view_id""",
        (tx.org, tx.org, [str(unit_id)], [str(unit_id)]),
    )
    latest = ("photo_id", "captured_at", "thumb_asset_id", "asset_id")
    return [
        {
            **{key: row[key] for key in ("view_id", "camera_no", "preset_no", "name", "purpose", "active")},
            "latest": {key: row[key] for key in latest} if row["photo_id"] else None,
        }
        for row in rows
    ]


def photos(tx, unit_id: UUID, view_id: UUID, *, before: str | None, limit: int = 12) -> dict:
    """一个视角在这块地的历史照片，新的在前。视角现行版本不在这块地（改对着别的地、或不存在）一律 404。"""
    view = tx.one(
        f"SELECT v.camera_id,v.preset_no FROM ({_CURRENT_VIEWS}) v WHERE v.view_id=%s",
        (tx.org, tx.org, [str(unit_id)], [str(unit_id)], view_id),
    )
    if not view:
        fail()
    page = camera_section.photo_page(
        tx, unit_id, view["camera_id"], view["preset_no"], before=before, limit=limit,
    )
    keys = ("photo_id", "captured_at", "kind", "asset_id", "thumb_asset_id")
    items = [{key: row[key] for key in keys} for row in page["items"]]
    return {"items": items, "next_before": page["next_before"]}


def asset_in_unit(tx, unit_id: UUID, asset_id: UUID) -> dict | None:
    """这张图（原图或缩略图）属于这块地的照片时给出大小，否则 None；按照片行的地块判断。"""
    return tx.one(
        """SELECT a.asset_id,'image/jpeg' AS content_type,a.byte_size FROM farm.camera_photos p
        JOIN farm.media_assets a ON a.organization_id=p.organization_id AND a.asset_id=%s
        WHERE p.organization_id=%s AND p.unit_id=%s AND (p.asset_id=%s OR p.thumb_asset_id=%s)
        AND a.upload_state='VERIFIED' AND a.upload_purpose IN ('CAMERA_PHOTO','CAMERA_THUMB')
        AND a.content_type='image/jpeg' LIMIT 1""",
        (asset_id, tx.org, unit_id, asset_id, asset_id),
    )


def has_cameras(tx, unit_ids: list) -> set[str]:
    """这些地块里，现行版本有在用视角的地块编号（一次查完）。"""
    if not unit_ids:
        return set()
    ids = [str(unit) for unit in unit_ids]
    rows = tx.all(
        f"SELECT DISTINCT v.unit_id FROM ({_CURRENT_VIEWS}) v WHERE v.in_use",
        (tx.org, tx.org, ids, ids),
    )
    return {str(row["unit_id"]) for row in rows}
