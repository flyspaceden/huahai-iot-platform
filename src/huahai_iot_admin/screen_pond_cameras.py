"""公司大屏看地块相机照片：视角列表、历史照片、图片字节。只读；范围先过 screen_ponds._context
（本基地、本人能看的地块，只认 FIELD），再调 camera_reads。看不了一律 404。"""

from pathlib import Path

from huahai_iot_farm import camera_reads, camera_section
from huahai_iot_farm.repository import fail

from .screen_pond_documents import _run
from .screen_ponds import _context

FIELD = ("FIELD",)


def views(service, user, station, revision_id, unit_id):
    def read(tx):
        frame, _, _, _ = _context(tx, user, station, revision_id, unit_id, FIELD)
        return {**frame, "unit_id": str(unit_id), "read_only": True, "views": camera_reads.views(tx, unit_id)}

    return _run(service, user, station, read)


def photos(service, user, station, revision_id, unit_id, view_id, *, before=None, limit=12):
    def read(tx):
        frame, _, _, _ = _context(tx, user, station, revision_id, unit_id, FIELD)
        page = camera_reads.photos(tx, unit_id, view_id, before=before, limit=limit)
        return {**frame, "unit_id": str(unit_id), "view_id": str(view_id), "read_only": True, **page}

    return _run(service, user, station, read)


def asset_metadata(service, user, station, revision_id, unit_id, asset_id):
    def read(tx):
        frame, _, _, _ = _context(tx, user, station, revision_id, unit_id, FIELD)
        asset = camera_reads.asset_in_unit(tx, unit_id, asset_id)
        if not asset:
            fail()
        return {**frame, "unit_id": str(unit_id), "asset_id": str(asset["asset_id"]),
                "content_type": asset["content_type"], "byte_size": asset["byte_size"]}

    return _run(service, user, station, read)


def asset_bytes(service, metadata) -> bytes:
    path: Path = camera_section.photo_path(service.camera_storage_root, metadata["asset_id"])
    if path.is_symlink() or not path.is_file():
        fail()
    try:
        return path.read_bytes()
    except OSError:
        fail("CAMERA_STORAGE_UNAVAILABLE", "摄像头照片暂时无法读取，请稍后重试", 503)


def asset_headers(metadata):
    return {
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Screen-Scope-Fingerprint": metadata["scope_fingerprint"],
        "X-Screen-Station-Id": metadata["station_id"], "X-Screen-Unit-Id": metadata["unit_id"],
        "X-Asset-Id": metadata["asset_id"],
    }
