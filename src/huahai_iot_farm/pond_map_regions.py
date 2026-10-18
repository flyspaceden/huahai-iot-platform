"""塘图的确定性分区与证据回投；只处理字节，不调用模型或写入档案。"""

from __future__ import annotations

import hashlib
import io
import math
from dataclasses import dataclass

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
LOCATION_INVALID = "CROP_LOCATION_INVALID"


@dataclass(frozen=True)
class PondMapRegion:
    crop_id: int
    bounds: tuple[int, int, int, int]
    size: tuple[int, int]
    content: bytes
    sha256: str


@dataclass(frozen=True)
class PondMapRegions:
    original_size: tuple[int, int]
    image_sha256: str
    views: tuple[PondMapRegion, ...]

    def manifest(self):
        return {
            "original_size": list(self.original_size), "image_sha256": self.image_sha256,
            "views": [{"crop_id": view.crop_id, "bounds": list(view.bounds), "size": list(view.size),
                       "sha256": view.sha256} for view in self.views],
        }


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
    bounds = [(0, 0, width, height)]
    if min(width, height) >= 256:
        tile_width, tile_height = math.ceil(width / 1.85), math.ceil(height / 1.85)
        bounds = [(x, y, x + tile_width, y + tile_height) for x, y in (
            (0, 0), (width - tile_width, 0), (0, height - tile_height),
            (width - tile_width, height - tile_height),
        )]
    views = []
    for crop_id, rectangle in enumerate(bounds, 1):
        tile = image.crop(rectangle)
        if len(bounds) > 1:
            scale = 3072 / max(tile.size)
            tile = tile.resize(tuple(round(side * scale) for side in tile.size), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        tile.save(output, format="PNG", optimize=True)
        raw = output.getvalue()
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("POND_MAP_REGION_VIEW_TOO_LARGE")
        views.append(PondMapRegion(crop_id, rectangle, tile.size, raw, hashlib.sha256(raw).hexdigest()))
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
        issues = result["uncertainties"]
        if type(issues) not in (list, tuple):
            raise ValueError("POND_MAP_REGION_CANDIDATE_INVALID")
        result["uncertainties"] = list(issues) + ([] if LOCATION_INVALID in issues else [LOCATION_INVALID])
        return result
    left, top, right, bottom = context.views[crop_id - 1].bounds
    width, height = context.original_size
    result["bbox"] = [(left + box[0] * (right - left)) / width, (top + box[1] * (bottom - top)) / height,
                      (left + box[2] * (right - left)) / width, (top + box[3] * (bottom - top)) / height]
    return result
