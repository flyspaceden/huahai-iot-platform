"""塘界的纯标准库校验；root导入器与API共用，不加载栅格依赖。"""

import math
import re
from uuid import UUID

VERSION = "pond-catalog-v1"
MAX_PONDS = 2000


def scope_key(value):
    from .remote_sensing_store import dataset_region

    return dataset_region(value["dataset_id"]) + (
        f"-r{value['config_revision']}" if value.get("job_id") else ""
    )


def polygon_area(boundary):
    rings = boundary["coordinates"]
    latitude = sum(p[1] for p in rings[0]) / len(rings[0])
    scale = 111320**2 * math.cos(math.radians(latitude))
    areas = [abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(r, r[1:], strict=False))) / 2 for r in rings]
    return (areas[0] - sum(areas[1:])) * scale


def validate_boundary(boundary, bbox):
    if not isinstance(boundary, dict) or set(boundary) != {"type", "coordinates"}:
        raise ValueError("POND_BOUNDARY_INVALID")
    rings = boundary["coordinates"]
    if boundary["type"] != "Polygon" or not isinstance(rings, list) or not 1 <= len(rings) <= 16:
        raise ValueError("POND_BOUNDARY_INVALID")
    if sum(len(ring) if isinstance(ring, list) else 10000 for ring in rings) > 1024:
        raise ValueError("POND_BOUNDARY_TOO_COMPLEX")
    west, south, east, north = bbox
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]:
            raise ValueError("POND_BOUNDARY_INVALID")
        for point in ring:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or any(type(n) not in (int, float) or not math.isfinite(n) for n in point)
                or not (west <= point[0] <= east and south <= point[1] <= north)
            ):
                raise ValueError("POND_BOUNDARY_OUTSIDE_RANGE")
        if len({tuple(p) for p in ring[:-1]}) != len(ring) - 1:
            raise ValueError("POND_BOUNDARY_INVALID")
    if not 50 <= polygon_area(boundary) <= 2_000_000:
        raise ValueError("POND_BOUNDARY_AREA_INVALID")
    return boundary


def validate_manual(entries, bbox):
    if not isinstance(entries, list) or len(entries) > MAX_PONDS:
        raise ValueError("POND_BOUNDARY_INVALID")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {
            "pond_id",
            "label",
            "boundary",
            "created_by",
            "created_at",
            "source",
        }:
            raise ValueError("POND_BOUNDARY_INVALID")
        identifier = entry["pond_id"]
        if str(UUID(identifier)) != identifier or identifier in seen:
            raise ValueError("POND_BOUNDARY_INVALID")
        seen.add(identifier)
        if (
            not isinstance(entry["label"], str)
            or not 1 <= len(entry["label"].strip()) <= 80
            or entry["source"] not in {"MANUAL", "SATELLITE_CONFIRMED"}
        ):
            raise ValueError("POND_BOUNDARY_INVALID")
        validate_boundary(entry["boundary"], bbox)
        from .remote_sensing_store import timestamp

        timestamp(entry["created_at"])
    return entries


def validate_drawing(boundary, bbox):
    validate_boundary(boundary, bbox)
    rings = boundary["coordinates"]
    if len(rings) != 1 or len(rings[0]) > 129:
        raise ValueError("POND_DRAWING_TOO_COMPLEX")
    ring = rings[0]

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    for i, (a, b) in enumerate(zip(ring, ring[1:], strict=False)):
        for j in range(i + 2, len(ring) - 1):
            if i == 0 and j == len(ring) - 2:
                continue
            c, d = ring[j : j + 2]
            if (
                max(min(a[0], b[0]), min(c[0], d[0])) <= min(max(a[0], b[0]), max(c[0], d[0]))
                and max(min(a[1], b[1]), min(c[1], d[1])) <= min(max(a[1], b[1]), max(c[1], d[1]))
                and cross(a, b, c) * cross(a, b, d) <= 0
                and cross(c, d, a) * cross(c, d, b) <= 0
            ):
                raise ValueError("POND_BOUNDARY_SELF_INTERSECTION")
    return boundary


def validate_catalog(value, seed):
    from . import remote_sensing_store as store

    if "pond_catalog_version" not in value:
        if any(key in value for key in ("ponds", "image_bbox_wgs84", "pond_inputs_hash")):
            raise ValueError("Pond catalogue policy missing")
        return
    if value["pond_catalog_version"] != VERSION or not isinstance(value.get("ponds"), list):
        raise ValueError("Invalid pond catalogue policy")
    if value.get("water_quality") != store.WATER_QUALITY_POLICY:
        raise ValueError("Pond catalogue needs its native-grid screening policy")
    for feature in value["features"]:
        validate_boundary(feature["boundary"], seed["bbox_wgs84"])
    bbox = value["image_bbox_wgs84"]
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or any(type(n) not in (int, float) or not math.isfinite(n) for n in bbox)
        or not (-180 <= bbox[0] < bbox[2] <= 180 and -55 <= bbox[1] < bbox[3] <= 83)
    ):
        raise ValueError("Invalid geographic preview extent")
    if bbox != seed["bbox_wgs84"]:
        raise ValueError("Geographic preview escaped its monitoring range")
    expected_hash = store.digest(store.json_bytes(seed.get("manual_ponds", [])))
    if not re.fullmatch(r"[0-9a-f]{64}", value["pond_inputs_hash"]):
        raise ValueError("Invalid pond input digest")
    if "manual_ponds" in seed and value["pond_inputs_hash"] != expected_hash:
        raise ValueError("Stale confirmed pond boundaries")
    if len(value["ponds"]) > MAX_PONDS:
        raise ValueError("Pond catalogue exceeds its bound")
    manual = {p["pond_id"]: p for p in seed.get("manual_ponds", [])}
    seen = set()
    for pond in value["ponds"]:
        identifier = pond["pond_id"]
        if str(UUID(identifier)) != identifier or identifier in seen:
            raise ValueError("Duplicate pond identity")
        seen.add(identifier)
        validate_boundary(pond["boundary"], bbox)
        # 显示外框由worker提供，不能拿它扩大已授权监测范围。
        validate_boundary(pond["boundary"], seed["bbox_wgs84"])
        if not isinstance(pond["label"], str) or not 1 <= len(pond["label"].strip()) <= 80:
            raise ValueError("Invalid pond label")
        if pond["verification"] not in {"UNVERIFIED", "CONFIRMED"}:
            raise ValueError("Invalid pond confirmation")
        if "manual_ponds" in seed and (
            identifier in manual
            and (
                pond["verification"] != "CONFIRMED"
                or any(pond[k] != manual[identifier][k] for k in ("boundary", "label", "source"))
            )
            or pond["verification"] == "CONFIRMED"
            and identifier not in manual
        ):
            raise ValueError("Confirmed pond boundary differs")
        if pond["source"] not in {"SATELLITE20", "SATELLITE10", "MANUAL", "SATELLITE_CONFIRMED"}:
            raise ValueError("Invalid pond boundary source")
        if pond["source"] in {"MANUAL", "SATELLITE_CONFIRMED"} and pond["verification"] != "CONFIRMED":
            raise ValueError("Manual pond provenance requires its confirmation")
        if pond["verification"] == "CONFIRMED" and pond.get("superseded_by") is not None:
            raise ValueError("Confirmed pond boundary cannot be superseded")
        if pond["source"] in {"SATELLITE20", "SATELLITE10"} and store.timestamp(
            pond["first_seen_at"]
        ) > store.timestamp(value["observed_at"]):
            raise ValueError("Pond discovery is in the future")
        last = pond.get("last_observed_at")
        if last is not None and store.timestamp(last) > store.timestamp(value["observed_at"]):
            raise ValueError("Pond observation is in the future")
        observation = pond["observation"]
        if observation["observed_at"] != value["observed_at"]:
            raise ValueError("Pond observation date differs")
        if observation["status"] not in {"WATER_OBSERVED", "NOT_EFFECTIVELY_OBSERVED"}:
            raise ValueError("Invalid pond observation status")
        if observation["status"] == "NOT_EFFECTIVELY_OBSERVED":
            if observation["water_area_m2"] is not None or observation["water_quality"] is not None:
                raise ValueError("Unobserved pond must not display stale estimates")
        else:
            if last != value["observed_at"] or not 0 < observation["water_area_m2"] <= 2_000_000:
                raise ValueError("Invalid pond observed area")
            store.validate_water_quality(
                {
                    "water_quality": value["water_quality"],
                    "analysis_pixel_m": 20,
                    "features": [
                        {
                            "area_m2": observation["screening_area_m2"],
                            "water_quality": observation["water_quality"],
                        }
                    ],
                }
            )
        if pond.get("superseded_by") is not None and not re.fullmatch(
            r"[0-9a-f-]{36}", pond["superseded_by"]
        ):
            raise ValueError("Invalid pond merge reference")
    if not set(manual).issubset(seen):
        raise ValueError("Confirmed pond boundary omitted")
    if any(p.get("superseded_by") is not None and p["superseded_by"] not in seen for p in value["ponds"]):
        raise ValueError("Pond merge target missing")
    aliases = {p["pond_id"]: p.get("superseded_by") for p in value["ponds"]}
    for identifier in aliases:
        visited = set()
        while identifier is not None:
            if identifier in visited:
                raise ValueError("Pond merge references form a cycle")
            visited.add(identifier)
            identifier = aliases[identifier]
