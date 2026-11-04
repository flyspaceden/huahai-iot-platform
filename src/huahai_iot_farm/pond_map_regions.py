"""塘图的确定性分区与证据回投；只处理字节，不调用模型或写入档案。"""

from __future__ import annotations

import hashlib
import io
import math
from dataclasses import dataclass

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
LOCATION_INVALID = "CROP_LOCATION_INVALID"
OWNERSHIP_CONFLICT = "CROP_OWNERSHIP_CONFLICT"
REGION_PROFILE = "native-grid6-jpeg95-444-alpha-png-v2"


@dataclass(frozen=True)
class PondMapRegion:
    crop_id: int
    bounds: tuple[int, int, int, int]
    size: tuple[int, int]
    content: bytes
    sha256: str
    core_bounds: tuple[int, int, int, int]
    content_type: str = "image/png"


@dataclass(frozen=True)
class PondMapRegions:
    original_size: tuple[int, int]
    image_sha256: str
    views: tuple[PondMapRegion, ...]

    def manifest(self):
        return {
            "original_size": list(self.original_size), "image_sha256": self.image_sha256,
            "profile": REGION_PROFILE,
            "views": [{"crop_id": view.crop_id, "bounds": list(view.bounds),
                       "core_bounds": list(view.core_bounds), "size": list(view.size),
                       "sha256": view.sha256, "content_type": view.content_type} for view in self.views],
        }


def _region_bounds(width, height):
    if min(width, height) < 256:
        return (((0, 0, width, height), (0, 0, width, height)),)
    columns, rows = (3, 2) if width >= height else (2, 3)
    xs = tuple(width * index // columns for index in range(columns + 1))
    ys = tuple(height * index // rows for index in range(rows + 1))
    result = []
    for top, bottom in zip(ys[:-1], ys[1:], strict=True):
        for left, right in zip(xs[:-1], xs[1:], strict=True):
            pad_x, pad_y = (right - left + 9) // 10, (bottom - top + 9) // 10
            core = (left, top, right, bottom)
            crop = (max(0, left - pad_x), max(0, top - pad_y),
                    min(width, right + pad_x), min(height, bottom + pad_y))
            result.append((core, crop))
    return tuple(result)


def _owns_point(point, core, size):
    x, y = point
    return (core[0] <= x and core[1] <= y and (x < core[2] or core[2] == size[0] == x)
            and (y < core[3] or core[3] == size[1] == y))


def _add_uncertainty(item, code):
    issues = item["uncertainties"]
    if type(issues) not in (list, tuple):
        raise ValueError("POND_MAP_REGION_CANDIDATE_INVALID")
    item["uncertainties"] = list(issues) + ([] if code in issues else [code])


def build_regions(content: bytes) -> PondMapRegions:
    from PIL import Image, ImageFile, UnidentifiedImageError

    if type(content) is not bytes or not 0 < len(content) <= MAX_IMAGE_BYTES:
        raise ValueError("POND_MAP_REGION_IMAGE_INVALID")
    if ImageFile.LOAD_TRUNCATED_IMAGES:
        raise ValueError("POND_MAP_REGION_STRICT_DECODE_REQUIRED")
    try:
        with Image.open(io.BytesIO(content), formats=["JPEG", "PNG"]) as source:
            width, height = source.size
            if not 0 < width * height <= MAX_IMAGE_PIXELS:
                raise ValueError("POND_MAP_REGION_PIXEL_LIMIT")
            source.verify()
        with Image.open(io.BytesIO(content), formats=["JPEG", "PNG"]) as source:
            if source.getexif().get(274, 1) != 1:
                raise ValueError("POND_MAP_REGION_ORIENTATION_UNSUPPORTED")
            source.load()
            image = source.convert("RGBA" if "A" in source.mode or "transparency" in source.info else "RGB")
    except Image.DecompressionBombError:
        raise ValueError("POND_MAP_REGION_PIXEL_LIMIT") from None
    except (UnidentifiedImageError, OSError, SyntaxError):
        raise ValueError("POND_MAP_REGION_IMAGE_INVALID") from None
    bounds = _region_bounds(width, height)
    views = []
    for crop_id, (core, rectangle) in enumerate(bounds, 1):
        tile = image.crop(rectangle)
        transparent = tile.mode == "RGBA" and tile.getchannel("A").getextrema()[0] < 255
        content_type = "image/png" if transparent else "image/jpeg"
        output = io.BytesIO()
        try:
            if transparent:
                tile.save(output, format="PNG", optimize=True)
            else:
                tile = tile.convert("RGB")
                tile.save(output, format="JPEG", quality=95, subsampling=0, optimize=True)
        except (OSError, ValueError):
            raise ValueError("POND_MAP_REGION_VIEW_ENCODING_FAILED") from None
        raw = output.getvalue()
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("POND_MAP_REGION_VIEW_TOO_LARGE")
        views.append(PondMapRegion(crop_id, rectangle, tile.size, raw, hashlib.sha256(raw).hexdigest(),
                                   core, content_type))
    return PondMapRegions((width, height), hashlib.sha256(content).hexdigest(), tuple(views))


def project_candidate(item: dict, context: PondMapRegions) -> dict:
    result = dict(item)
    crop_id = result.pop("crop_id", None)
    box = result.get("bbox")
    valid = (
        type(crop_id) is int and 1 <= crop_id <= len(context.views)
        and type(box) in (list, tuple) and len(box) == 4
        and all(type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value) for value in box)
        and box[0] < box[2] and box[1] < box[3]
    )
    if not valid:
        result["bbox"] = None
        _add_uncertainty(result, LOCATION_INVALID)
        return result
    view = context.views[crop_id - 1]
    left, top, right, bottom = view.bounds
    width, height = context.original_size
    pixels = [left + box[0] * (right - left), top + box[1] * (bottom - top),
              left + box[2] * (right - left), top + box[3] * (bottom - top)]
    result["bbox"] = [pixels[0] / width, pixels[1] / height, pixels[2] / width, pixels[3] / height]
    center = ((pixels[0] + pixels[2]) / 2, (pixels[1] + pixels[3]) / 2)
    if not _owns_point(center, view.core_bounds, context.original_size):
        _add_uncertainty(result, OWNERSHIP_CONFLICT)
    return result
