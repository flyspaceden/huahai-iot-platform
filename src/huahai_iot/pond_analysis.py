"""原生10米补充识别与跨期塘口匹配；只由低权限影像worker加载。"""

import math
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from affine import Affine
from rasterio.features import geometry_mask, shapes
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject, transform_geom
from rasterio.windows import Window
from scipy import ndimage
from shapely import affinity
from shapely.geometry import box, mapping, shape

from . import pond_catalog as policy


def geographic(boundary, transform, crs, bbox):
    projected = affinity.affine_transform(
        shape(boundary), [transform.a, transform.b, transform.d, transform.e, transform.c, transform.f]
    )
    polygon = shape(transform_geom(crs, "EPSG:4326", mapping(projected), precision=7))
    polygon = polygon.intersection(box(*bbox)).simplify(0.000001, preserve_topology=True)
    if polygon.geom_type != "Polygon" or polygon.is_empty or not polygon.is_valid:
        return None
    result = {
        "type": "Polygon",
        "coordinates": [
            [list(p) for p in polygon.exterior.coords],
            *[[list(p) for p in ring.coords] for ring in polygon.interiors],
        ],
    }
    try:
        policy.validate_boundary(result, bbox)
    except ValueError:
        return None
    return result


class PondIndex:
    def __init__(self):
        self.cells, self.polygons = {}, {}

    @staticmethod
    def keys(bounds):
        a, b, c, d = (math.floor(v / 0.002) for v in bounds)
        return ((x, y) for x in range(a, c + 1) for y in range(b, d + 1))

    def add(self, identifier, polygon):
        self.polygons[identifier] = polygon
        for key in self.keys(polygon.bounds):
            self.cells.setdefault(key, set()).add(identifier)

    def matches(self, polygon):
        identifiers = set().union(*(self.cells.get(k, set()) for k in self.keys(polygon.bounds)))
        matches = []
        for identifier in sorted(identifiers):
            other = self.polygons[identifier]
            intersection = polygon.intersection(other).area
            # 同塘水位变化可改变水面，但少量相交不能合并相邻塘。
            overlap = intersection / min(polygon.area, other.area)
            union = intersection / (polygon.area + other.area - intersection)
            if overlap >= 0.75 and union >= 0.25:
                matches.append((union, identifier))
        return [ident for _, ident in sorted(matches, reverse=True)]


def reconcile(seed, candidates):
    previous = deepcopy(seed.get("_previous_ponds", []))
    entries = {p["pond_id"]: p for p in previous}
    manual_ids = {p["pond_id"] for p in seed.get("manual_ponds", [])}
    for record in seed.get("manual_ponds", []):
        identifier = record["pond_id"]
        old = entries.get(identifier, {})
        entries[identifier] = {
            **old,
            **{k: deepcopy(record[k]) for k in ("pond_id", "label", "boundary", "source")},
            "verification": "CONFIRMED",
            "first_seen_at": old.get("first_seen_at", record["created_at"]),
            "last_observed_at": old.get("last_observed_at"),
        }
    index = PondIndex()
    for identifier in sorted(manual_ids):
        index.add(identifier, shape(entries[identifier]["boundary"]))
    for pond in previous:
        identifier = pond["pond_id"]
        if identifier in manual_ids or pond.get("superseded_by"):
            continue
        matches = index.matches(shape(pond["boundary"]))
        if matches:
            entries[identifier]["superseded_by"] = matches[0]
        else:
            index.add(identifier, shape(pond["boundary"]))
    for candidate in candidates:
        polygon = shape(candidate["boundary"])
        if index.matches(polygon):
            continue
        if len(entries) == policy.MAX_PONDS:
            raise ValueError("Pond catalogue is full; retain prior result")
        identifier = str(uuid5(NAMESPACE_URL, seed["_scope_key"] + "|" + polygon.normalize().wkt))
        entries[identifier] = {
            **candidate,
            "pond_id": identifier,
            "verification": "UNVERIFIED",
            "first_seen_at": seed["_observed_at"],
            "last_observed_at": None,
        }
        index.add(identifier, polygon)
    return list(entries.values())


def local_mask(boundary, transform, crs, dimensions):
    projected = transform_geom("EPSG:4326", crs, boundary)
    west, south, east, north = shape(projected).bounds
    a, b = ~transform * (west, north)
    c, d = ~transform * (east, south)
    left, top = max(0, math.floor(a)), max(0, math.floor(b))
    right, bottom = min(dimensions[1], math.ceil(c)), min(dimensions[0], math.ceil(d))
    if right <= left or bottom <= top:
        return None, None
    window = Window(left, top, right - left, bottom - top)
    mask = geometry_mask(
        [projected],
        out_shape=(int(window.height), int(window.width)),
        transform=transform * Affine.translation(left, top),
        invert=True,
    )
    return (slice(top, bottom), slice(left, right)), mask


def observe(
    pond,
    *,
    observed_at,
    transform,
    crs,
    valid,
    water,
    native_valid,
    native_water,
    red,
    rededge,
    rededge_valid,
    native_red,
    ratio,
    screen_metric,
):
    unknown = {
        "status": "NOT_EFFECTIVELY_OBSERVED",
        "observed_at": observed_at,
        "water_area_m2": None,
        "water_quality": None,
        "reason": "NO_RELIABLE_WATER",
    }
    fine_transform = transform * Affine.scale(0.5)
    fine, mask = local_mask(pond["boundary"], fine_transform, crs, native_valid.shape)
    if fine is None or not mask.any():
        return unknown
    good = native_valid[fine]
    if (mask & good).sum() < mask.sum() * 0.8:
        return unknown | {"reason": "INSUFFICIENT_VALID_COVERAGE"}
    fine_water = native_water[fine]
    count = int((mask & fine_water).sum())
    if count < 3:
        return unknown
    coarse, coarse_mask = local_mask(pond["boundary"], transform, crs, valid.shape)
    chlorophyll = {
        "status": "DATA_INSUFFICIENT",
        "value": None,
        "core_pixels": 0,
        "valid_pixels": 0,
        "reason": "CORE_PIXELS_INSUFFICIENT",
    }
    coarse_area = 0
    if coarse is not None and coarse_mask.any():
        coarse_area = int(coarse_mask.sum()) * 400
        r, e = red[coarse], rededge[coarse]
        edge_good = (
            valid[coarse]
            & rededge_valid[coarse]
            & np.isfinite(r)
            & np.isfinite(e)
            & (r > 0.0001)
            & (r <= 1)
            & (e > 0.0001)
            & (e <= 1)
            & (e + r > 0.001)
        )
        labels = (coarse_mask & (water[coarse] | ~valid[coarse])).astype(np.int32)
        chlorophyll = screen_metric(labels, [1], ratio(e, r), edge_good)[1]
    fine_labels = (mask & (fine_water | ~good)).astype(np.int32)
    turbidity = screen_metric(fine_labels, [1], native_red[fine], good)[1]
    return {
        "status": "WATER_OBSERVED",
        "observed_at": observed_at,
        "water_area_m2": count * 100,
        "screening_area_m2": max(int(mask.sum()) * 100, coarse_area),
        "water_quality": {"chlorophyll": chlorophyll, "turbidity": turbidity},
        "reason": None,
    }


def catalogue(
    seed,
    item,
    primary,
    *,
    transform,
    crs,
    valid,
    water,
    native,
    native_valid,
    red,
    rededge,
    rededge_valid,
    ratio,
    screen_metric,
):
    observed_at = item["properties"]["datetime"]
    reliable = (
        np.isfinite(native["green"])
        & np.isfinite(native["red"])
        & np.isfinite(native["nir"])
        & (native["green"] > 0.0001)
        & (native["green"] <= 1)
        & (native["red"] > 0.0001)
        & (native["red"] <= 1)
        & (native["nir"] >= 0)
        & (native["nir"] <= 1)
        & (native["green"] + native["nir"] > 0.001)
        & (native["red"] + native["nir"] > 0.001)
    )
    native_valid = native_valid & reliable & valid.repeat(2, 0).repeat(2, 1)
    native_water = (
        native_valid
        & (ratio(native["green"], native["nir"]) > 0)
        & (ratio(native["nir"], native["red"]) < 0.25)
    )
    labels, _ = ndimage.label(native_water)
    sizes = np.bincount(labels.ravel())
    unknown = ndimage.binary_dilation(~native_valid, iterations=1)
    chosen = []
    for identifier, section in enumerate(ndimage.find_objects(labels), 1):
        if section is None or not 9 <= sizes[identifier] <= 666:
            continue
        rows, cols = section
        height, width = rows.stop - rows.start, cols.stop - cols.start
        if (
            sizes[identifier] / (height * width) < 0.35
            or max(height, width) / min(height, width) > 6
            or rows.start == 0
            or cols.start == 0
            or rows.stop == labels.shape[0]
            or cols.stop == labels.shape[1]
            or np.any(unknown[section] & (labels[section] == identifier))
        ):
            continue
        chosen.append(identifier)
    candidates = []
    for feature, geometry in primary:
        boundary = geographic(geometry, transform, crs, seed["bbox_wgs84"])
        if boundary:
            feature["boundary"] = boundary
            candidates.append({"label": feature["label"], "boundary": boundary, "source": "SATELLITE20"})
    for geometry, number in shapes(labels.astype(np.int32), mask=np.isin(labels, chosen)):
        boundary = geographic(geometry, transform * Affine.scale(0.5), crs, seed["bbox_wgs84"])
        if boundary:
            prefix = {"pinggang": "PG", "maoming": "MM"}.get(seed["_region"], "RS")
            candidates.append(
                {"label": f"{prefix}-10-{int(number):04d}", "boundary": boundary, "source": "SATELLITE10"}
            )
    merged = reconcile(seed | {"_observed_at": observed_at}, candidates)
    for pond in merged:
        observation = observe(
            pond,
            observed_at=observed_at,
            transform=transform,
            crs=crs,
            valid=valid,
            water=water,
            native_valid=native_valid,
            native_water=native_water,
            red=red,
            rededge=rededge,
            rededge_valid=rededge_valid,
            native_red=native["red"],
            ratio=ratio,
            screen_metric=screen_metric,
        )
        pond["observation"] = observation
        if observation["status"] == "WATER_OBSERVED":
            pond["last_observed_at"] = observed_at
    return merged


def preview(rgb, transform, crs, bbox):
    west, south, east, north = bbox
    width = math.ceil((east - west) * 111320 * math.cos(math.radians((north + south) / 2)) / 20)
    height = math.ceil((north - south) * 111320 / 20)
    if not 1 <= width <= 2000 or not 1 <= height <= 2000:
        raise ValueError("Geographic preview dimensions exceed their bound")
    target = from_bounds(west, south, east, north, width, height)
    result = np.zeros((height, width, 3), dtype=np.float32)
    for band in range(3):
        reproject(
            rgb[:, :, band],
            result[:, :, band],
            src_transform=transform,
            src_crs=crs,
            dst_transform=target,
            dst_crs="EPSG:4326",
            resampling=Resampling.bilinear,
        )
    return result, [west, south, east, north]


def preview_path(boundary, bbox, dimensions):
    west, south, east, north = bbox
    width, height = dimensions
    return " ".join(
        "M"
        + " L".join(
            f"{(p[0] - west) / (east - west) * width:.3f},{(north - p[1]) / (north - south) * height:.3f}"
            for p in ring
        )
        + " Z"
        for ring in boundary["coordinates"]
    )
