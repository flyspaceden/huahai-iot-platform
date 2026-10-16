"""服务器独立的五天遥感流水线；无管理账号、数据库或大模型依赖。"""

import base64
import fcntl
import io
import json
import math
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.features import geometry_mask, shapes
from rasterio.warp import transform_bounds, transform_geom
from rasterio.windows import Window, from_bounds
from rasterio.windows import bounds as window_bounds
from scipy import ndimage
from shapely.geometry import box, mapping, shape

from . import pond_analysis, pond_catalog
from . import remote_sensing_store as store

CATALOG = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-c1-l2a"
ASSET_HOST = "e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com"
ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_TIMEOUT": "300",
    "GDAL_HTTP_MULTIRANGE": "SERIAL",  # 并发范围在慢链路上曾返回截断的206，逐块读取以便重试。
    "GDAL_HTTP_MAX_RETRY": "2",
    "GDAL_HTTP_RETRY_DELAY": "1",
    "GDAL_CACHEMAX": 32_000_000,
}


def asset_url(item, band):
    url = item["assets"][band]["href"]
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc != ASSET_HOST
        or parts.query
        or parts.fragment
        or not parts.path.startswith("/sentinel-2-c1-l2a/")
        or not parts.path.endswith(".tif")
        or "/../" in parts.path
        or "%" in parts.path
    ):
        raise ValueError("Unexpected satellite asset origin")
    return url


def search(seed, after, now):
    query = urlencode(
        {
            "collections": COLLECTION,
            "bbox": ",".join(map(str, seed["bbox_wgs84"])),
            "datetime": after + "/" + store.utc_text(now),
            "sortby": "-properties.datetime",
            "limit": 100,
        }
    )
    request = Request(CATALOG + "?" + query, headers={"User-Agent": "Huahai-RemoteSensing/1.0"})
    with urlopen(request, timeout=30) as response:
        data = response.read(12_000_001)
    if len(data) > 12_000_000:
        raise ValueError("Satellite catalog exceeds its bound")
    items = json.loads(data)["features"]
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError("Invalid satellite catalog")
    complete = [
        item
        for item in items
        if item["collection"] == COLLECTION
        and store.timestamp(after) < store.timestamp(item["properties"]["datetime"]) <= now
    ]
    complete.sort(key=lambda item: store.timestamp(item["properties"]["datetime"]), reverse=True)
    return complete


def read_scl(item, bbox):
    with rasterio.Env(**ENV), rasterio.open(asset_url(item, "scl")) as source:
        extent = transform_bounds("EPSG:4326", source.crs, *bbox, densify_pts=21)
        raw = from_bounds(*extent, transform=source.transform)
        left, top = math.floor(raw.col_off), math.floor(raw.row_off)
        window = Window(
            left, top, math.ceil(raw.col_off + raw.width) - left, math.ceil(raw.row_off + raw.height) - top
        )
        if left < 0 or top < 0 or left + window.width > source.width or top + window.height > source.height:
            raise ValueError("Satellite grid does not cover the whole sample")
        if not 1 <= window.width <= 2000 or not 1 <= window.height <= 2000:
            raise ValueError("Unexpected satellite window size")
        scl = source.read(1, window=window)
        transform, crs = source.window_transform(window), source.crs
        if (
            crs.to_epsg() not in {*range(32601, 32661), *range(32701, 32761)}
            or abs(transform.a - 20) > 1e-6
            or abs(transform.e + 20) > 1e-6
            or transform.b != 0
            or transform.d != 0
        ):
            raise ValueError("Expected a 20 metre projected grid")
        region = transform_geom("EPSG:4326", crs, mapping(box(*bbox)))
        aoi = geometry_mask([region], out_shape=scl.shape, transform=transform, invert=True)
        bad = ndimage.binary_dilation(np.isin(scl, [3, 8, 9, 10, 11]), iterations=1)
        valid = np.isin(scl, [4, 5, 6]) & ~bad & aoi
        if not aoi.any():
            raise ValueError("Empty satellite sample")
        return scl, transform, crs, window_bounds(window, source.transform), aoi, valid


def reflectance(raw, metadata, offset_applied=None, collection=None, embedded=None):
    scale, offset = metadata["scale"], metadata["offset"]
    if not math.isfinite(scale) or not 0 < scale <= 0.01 or not math.isfinite(offset) or abs(offset) > 1:
        raise ValueError("Unexpected reflectance calibration")
    if offset_applied is not None and type(offset_applied) is not bool:
        raise ValueError("Invalid reflectance offset flag")
    if collection == COLLECTION:
        # C1固定桶按资产raster:bands转换原始DN；旧集合的已偏移COG不进入此流水线。
        if offset_applied is True and offset != 0:
            raise ValueError("Conflicting C1 reflectance metadata")
        if (
            offset != 0
            and offset_applied is None
            and (
                embedded is None
                or not math.isclose(embedded[0], scale, abs_tol=1e-12)
                or not math.isclose(embedded[1], offset, abs_tol=1e-12)
            )
        ):
            raise ValueError("C1 raster and catalog calibration cannot be verified")
        correction = offset
    else:
        if offset != 0 and offset_applied is None:
            raise ValueError("Reflectance offset cannot be verified")
        correction = 0 if offset_applied else offset
    return raw.astype(np.float32) * scale + correction


def read_band(item, band, extent, target_shape, crs, *, native_pixel_m=None):
    metadata = item["assets"][band]["raster:bands"][0]
    with rasterio.Env(**ENV), rasterio.open(asset_url(item, band)) as source:
        transform = source.transform
        if (
            source.crs != crs
            or transform.b != 0
            or transform.d != 0
            or transform.a not in (10, 20)
            or transform.e != -transform.a
            or source.dtypes[0] != "uint16"
        ):
            raise ValueError("Satellite band projection or grid differs")
        window = from_bounds(*extent, transform=transform)
        coordinates = (window.col_off, window.row_off, window.width, window.height)
        if (
            any(abs(value - round(value)) > 1e-6 for value in coordinates)
            or window.col_off < -1e-6
            or window.row_off < -1e-6
            or window.col_off + window.width > source.width + 1e-6
            or window.row_off + window.height > source.height + 1e-6
        ):
            raise ValueError("Satellite band does not cover the aligned sample")
        window = Window(*(round(value) for value in coordinates))
        if native_pixel_m is not None and (
            transform.a != native_pixel_m or target_shape != (window.height, window.width)
        ):
            raise ValueError("Expected an unresampled native satellite grid")
        raw = source.read(
            1,
            window=window,
            out_shape=target_shape,
            resampling=Resampling.nearest if native_pixel_m is not None else Resampling.average,
        )
        calibrated = reflectance(
            raw,
            metadata,
            item["properties"].get("earthsearch:boa_offset_applied"),
            item["collection"],
            (source.scales[0], source.offsets[0]),
        )
    return raw != metadata.get("nodata", 0), calibrated


def ratio(a, b):
    result = np.full(a.shape, np.nan, dtype=np.float32)
    np.divide(a - b, a + b, out=result, where=np.abs(a + b) > 1e-6)
    return result


def candidate_labels(water, valid):
    labels, _ = ndimage.label(water)
    sizes = np.bincount(labels.ravel())
    unknown = ndimage.binary_dilation(~valid, iterations=1)
    selected = []
    for ident, section in enumerate(ndimage.find_objects(labels), 1):
        if section is None or not 5 <= sizes[ident] * 400 / (2000 / 3) <= 100:
            continue
        rows, cols = section
        height, width = rows.stop - rows.start, cols.stop - cols.start
        if sizes[ident] / (height * width) < 0.45 or max(height, width) / min(height, width) > 4:
            continue
        if rows.start == 0 or cols.start == 0 or rows.stop == water.shape[0] or cols.stop == water.shape[1]:
            continue
        if not np.any(unknown[section] & (labels[section] == ident)):
            selected.append(ident)
    return labels, sizes, selected


def screen_water_metric(labels, chosen, signal, good):
    """各指标按自己的原生网格剔除一圈岸边，再按有效样本分级。"""
    policy = store.WATER_QUALITY_POLICY
    sections = ndimage.find_objects(labels)
    result = {}
    for ident in chosen:
        section = sections[ident - 1] if ident <= len(sections) else None
        if section is None:
            core_count, samples = 0, np.empty(0)
        else:
            core = ndimage.binary_erosion(labels[section] == ident, structure=np.ones((3, 3)), border_value=0)
            core_count = int(core.sum())
            samples = signal[section][core & good[section]]
        count = int(samples.size)
        usable = (
            count >= policy["minimum_low_confidence_pixels"]
            and count >= core_count * policy["minimum_valid_fraction"]
        )
        low = usable and count < policy["minimum_pixels"]
        result[ident] = {
            "core_pixels": core_count,
            "status": "LOW_CONFIDENCE" if low else "ESTIMATED" if usable else "DATA_INSUFFICIENT",
            "value": round(float(np.median(samples)), 6) if usable else None,
            "valid_pixels": count,
            "reason": "FEW_VALID_PIXELS"
            if low
            else None
            if usable
            else (
                "CORE_PIXELS_INSUFFICIENT"
                if core_count < policy["minimum_low_confidence_pixels"]
                else "VALID_PIXELS_INSUFFICIENT"
            ),
        }
    return result


def screen_water_quality(labels, chosen, valid, red, rededge, rededge_valid, native, native_valid):
    policy = store.WATER_QUALITY_POLICY
    red_good = valid & np.isfinite(red) & (red > policy["minimum_reflectance"]) & (red <= 1)
    edge_good = (
        red_good
        & rededge_valid
        & np.isfinite(rededge)
        & (rededge > policy["minimum_reflectance"])
        & (rededge <= 1)
        & (red + rededge > policy["minimum_ratio_sum"])
    )
    ndci = np.full(red.shape, np.nan, dtype=np.float32)
    ndci[edge_good] = (rededge[edge_good] - red[edge_good]) / (rededge[edge_good] + red[edge_good])
    chlorophyll = screen_water_metric(labels, chosen, ndci, edge_good)
    fine_shape = tuple(n * 2 for n in labels.shape)
    if native_valid.shape != fine_shape or any(data.shape != fine_shape for data in native.values()):
        raise ValueError("Native water screening grid differs")
    native_valid = native_valid & valid.repeat(2, axis=0).repeat(2, axis=1)
    for name in ("green", "red", "nir"):
        native_valid &= np.isfinite(native[name]) & (native[name] <= 1)
    native_valid &= (
        (native["green"] > policy["minimum_reflectance"])
        & (native["red"] > policy["minimum_reflectance"])
        & (native["nir"] >= 0)
        & (native["green"] + native["nir"] > policy["minimum_ratio_sum"])
        & (native["red"] + native["nir"] > policy["minimum_ratio_sum"])
    )
    water = np.zeros(fine_shape, dtype=bool)
    water[native_valid] = (ratio(native["green"][native_valid], native["nir"][native_valid]) > 0) & (
        ratio(native["nir"][native_valid], native["red"][native_valid]) < 0.25
    )
    fine_labels = labels.repeat(2, axis=0).repeat(2, axis=1)
    # 缺测仍留在内区分母；只有可靠非水像元才能细化边缘。
    fine_labels[native_valid & ~water] = 0
    red_good = native_valid & water
    turbidity = screen_water_metric(fine_labels, chosen, native["red"], red_good)
    return {ident: {"chlorophyll": chlorophyll[ident], "turbidity": turbidity[ident]} for ident in chosen}


def analyze(seed, item, prepared=None):
    if item["collection"] != COLLECTION:
        raise ValueError("Unsupported satellite calibration collection")
    scl, transform, crs, extent, aoi, valid = prepared or read_scl(item, seed["bbox_wgs84"])
    valid = valid.copy()
    bands = {}
    for band in ("blue", "green", "red", "nir", "swir16"):
        band_valid, bands[band] = read_band(item, band, extent, scl.shape, crs)
        valid &= band_valid
    coverage = float(valid.sum() / aoi.sum()) * 100
    if coverage < 90:
        return None
    mndwi = ratio(bands["green"], bands["swir16"])
    water = (
        valid
        & (mndwi > 0.05)
        & (ratio(bands["green"], bands["nir"]) > 0)
        & (ratio(bands["nir"], bands["red"]) < 0.25)
    )
    labels, sizes, chosen = candidate_labels(water, valid)
    quality = {}
    catalog_mode = "_previous_ponds" in seed
    if chosen or catalog_mode:
        # 获取失败沿原任务失败/重试链路处理，不把网络错误写成水质结论。
        edge_valid, edge = read_band(item, "rededge1", extent, scl.shape, crs)
        native, native_valid = {}, np.ones(tuple(n * 2 for n in scl.shape), dtype=bool)
        for band in ("green", "red", "nir"):
            band_valid, native[band] = read_band(
                item, band, extent, native_valid.shape, crs, native_pixel_m=10
            )
            native_valid &= band_valid
        quality = screen_water_quality(
            labels, chosen, valid, bands["red"], edge, edge_valid, native, native_valid
        )
        del band_valid
    region = seed.get("job_id") or store.dataset_region(seed["dataset_id"])
    ident = (
        region
        + "-"
        + (f"r{seed['config_revision']}-" if seed.get("job_id") else "")
        + item["properties"]["datetime"][:10].replace("-", "")
        + "-"
        + store.digest(
            (
                item["id"]
                + "|"
                + store.WATER_QUALITY_POLICY["version"]
                + (
                    "|"
                    + pond_catalog.VERSION
                    + "|"
                    + store.digest(
                        store.json_bytes(
                            {"manual": seed.get("manual_ponds", []), "previous": seed["_previous_ponds"]}
                        )
                    )
                    if catalog_mode
                    else ""
                )
            ).encode()
        )[:8]
    )
    features, primary = [], []
    for geom, number in shapes(labels.astype(np.int32), mask=np.isin(labels, chosen)):
        number = int(number)
        pixel_polygon = shape(geom)
        x, y = transform * (pixel_polygon.centroid.x, pixel_polygon.centroid.y)
        center = transform_geom(crs, "EPSG:4326", {"type": "Point", "coordinates": [x, y]})["coordinates"]
        path = " ".join(
            "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in ring) + " Z" for ring in geom["coordinates"]
        )
        area = float(sizes[number] * 400)
        features.append(
            {
                "id": f"{region}-water-{number}",
                "label": f"{ {'pinggang': 'PG', 'maoming': 'MM'}.get(region, 'RS') }-{number:03d}",
                "path": path,
                "area_m2": area,
                "area_mu": round(area / (2000 / 3), 2),
                "longitude": round(center[0], 6),
                "latitude": round(center[1], 6),
                "mndwi": round(float(np.nanmedian(mndwi[labels == number])), 3),
                "status": "WATER_OBSERVED",
                "verification": "UNVERIFIED",
                "water_quality": quality[number],
            }
        )
        primary.append((features[-1], geom))
    ponds = None
    if catalog_mode:
        context = seed | {
            "_region": region,
            "_scope_key": region + (f"-r{seed['config_revision']}" if seed.get("job_id") else ""),
        }
        ponds = pond_analysis.catalogue(
            context,
            item,
            primary,
            transform=transform,
            crs=crs,
            valid=valid,
            water=water,
            native=native,
            native_valid=native_valid,
            red=bands["red"],
            rededge=edge,
            rededge_valid=edge_valid,
            ratio=ratio,
            screen_metric=screen_water_metric,
        )
    if chosen or catalog_mode:
        del native, native_valid
    rgb = np.clip(np.stack([bands["red"], bands["green"], bands["blue"]], axis=-1) / 0.3, 0, 1) ** (1 / 1.6)
    rgb[~valid] = [0.85, 0.85, 0.85]
    geographic_bbox = None
    if catalog_mode:
        rgb, geographic_bbox = pond_analysis.preview(rgb, transform, crs, seed["bbox_wgs84"])
        for feature in features:
            if "boundary" not in feature:
                raise ValueError("Primary candidate cannot be projected for display")
            feature["path"] = pond_analysis.preview_path(
                feature["boundary"], geographic_bbox, [rgb.shape[1], rgb.shape[0]]
            )
    buffer = io.BytesIO()
    Image.fromarray(np.uint8(np.nan_to_num(rgb) * 255)).save(buffer, "WEBP", quality=88)
    image = buffer.getvalue()
    area = sum(feature["area_m2"] for feature in features)
    value = {k: deepcopy(v) for k, v in seed.items() if not k.startswith("_") and k != "manual_ponds"}
    value.update(
        dataset_id=ident,
        observed_at=item["properties"]["datetime"],
        image_file=ident + ".webp",
        image_size=[rgb.shape[1], rgb.shape[0]],
        image_sha256=store.digest(image),
        features=features,
        candidate_count=len(features),
        water_area_m2=area,
        water_area_mu=round(area / (2000 / 3), 2),
        valid_area_pct=round(coverage, 2),
        water_quality=deepcopy(store.WATER_QUALITY_POLICY),
    )
    if catalog_mode:
        value.update(
            pond_catalog_version=pond_catalog.VERSION,
            ponds=ponds,
            image_bbox_wgs84=geographic_bbox,
            pond_inputs_hash=store.digest(store.json_bytes(seed.get("manual_ponds", []))),
        )
    value["method"] = {
        **seed["method"],
        "source_item": item["id"],
        "source_collection": COLLECTION,
        "calibration": "C1产品scale/offset仅应用一次；云/云影膨胀20米；现场精度与归属未核验。",
        "water_quality": (
            "叶绿素NDCI=(B5-B4)/(B5+B4)，20米网格；浊度B4反射率按原生10米独立计算。"
            "浊度仅在原候选内用原生B3/B4/B8筛选NDWI>0、NDVI<0.25的水像元。"
            "各网格剔除一圈岸边；有效内区3–8像元为低可信初筛，至少9像元为普通初筛，覆盖均须达80%。"
            "使用L2A地表反射率，未做水体专用大气、邻近效应与耀斑校正。"
            "遥感估算、未实测校准，不换算浓度或NTU。"
        ),
    }
    if catalog_mode:
        value["method"]["pond_catalog"] = (
            "20米主候选统计保持；原生10米NDWI/NDVI辅助识别，至少9个像元；"
            "跨期按重叠匹配去重，已确认塘界长期保留。未有效观测不等同无水或晒塘。"
            "影像预览重投影为WGS84规则网格，面积和水质仍按原生UTM网格计算。"
        )
    value["conclusions"] = [
        f"识别到 {len(features)} 处候选塘状水面，可见水面合计 {value['water_area_mu']} 亩。",
        "候选在影像当日判定有水；真实塘号、养殖用途与归属待核验。",
        seed["conclusions"][-1],
    ]
    value.pop("version", None)
    value["version"] = store.digest(store.json_bytes(value))[:16]
    store.validate_dataset(value, seed)
    return {
        "data": value,
        "image": base64.b64encode(image).decode(),
        "evidence": {"source": item, "valid_area_pct": coverage},
    }


def enrich_existing(seed, item):
    """首次补充已展示影像；塘口、面积、影像字节与影像日期必须保持。"""
    region = store.dataset_region(seed["dataset_id"])
    if seed != store.seeds().get(region):
        raise ValueError("Existing enrichment requires the protected original sample")
    original_image = (store.SEED_ROOT / seed["image_file"]).read_bytes()
    result = analyze(seed, item)
    if result is None:
        raise ValueError("Existing image no longer passes its quality gate")
    analyzed = result["data"]
    if (
        store.timestamp(seed["observed_at"]) != store.timestamp(analyzed["observed_at"])
        or seed["image_size"] != analyzed["image_size"]
        or seed["features"]
        != [{k: v for k, v in feature.items() if k != "water_quality"} for feature in analyzed["features"]]
    ):
        raise ValueError("Existing candidate geometry or imagery baseline differs")
    value = deepcopy(seed)
    value.update(
        dataset_id=analyzed["dataset_id"],
        image_file=analyzed["image_file"],
        image_sha256=store.digest(original_image),
        features=analyzed["features"],
        water_quality=analyzed["water_quality"],
    )
    value["method"].update(
        {k: analyzed["method"][k] for k in ("source_item", "source_collection", "water_quality")}
    )
    value.pop("version", None)
    value["version"] = store.digest(store.json_bytes(value))[:16]
    store.validate_dataset(value, seed)
    return {
        "data": value,
        "image": base64.b64encode(original_image).decode(),
        "evidence": result["evidence"]
        | {
            "previous_dataset_id": seed["dataset_id"],
            "previous_version": seed["version"],
            "image_preserved": True,
        },
    }


def next_check(now, days):
    return now.astimezone(UTC).replace(hour=1, minute=30, second=0, microsecond=0) + timedelta(days=days)


def build_packet(
    previous, now, seed_values, find=search, classify=read_scl, process=analyze, previous_catalogs=None
):
    state = deepcopy(previous) if previous else {"schema_version": 1, "regions": {}}
    removed = {
        key
        for key, row in state["regions"].items()
        if key not in seed_values or row.get("config_revision") != seed_values[key].get("config_revision")
    }
    state["regions"] = {key: row for key, row in state["regions"].items() if key not in removed}
    if any(key.startswith("base-") for key in seed_values) or removed:
        state["schema_version"] = 2
    results, checks, checked, processed = [], [], bool(removed), 0
    for region, seed in seed_values.items():
        if seed.get("_ready_for_processing") is False:
            continue
        old = state["regions"].get(region)
        if old and old.get("config_revision") != seed.get("config_revision"):
            old = None
        if old and store.timestamp(old["next_check_at"]) > now:
            continue
        # 每轮最多八个到期基地；其余留在队列，下一次守卫继续。
        if processed == 8:
            break
        processed += 1
        current = old["dataset_id"] if old else seed["dataset_id"]
        observed = old["observed_at"] if old else seed["observed_at"]
        after = observed or store.utc_text(now - timedelta(days=90))
        row = {
            "dataset_id": current,
            "observed_at": observed,
            "checked_at": store.utc_text(now),
            "next_check_at": store.utc_text(next_check(now, 5)),
            "diagnostics": [],
        }
        if old and old.get("history_head"):
            row["history_head"] = old["history_head"]
        if seed.get("job_id"):
            row["config_revision"] = seed["config_revision"]
        scenes, result = [], None
        try:
            items = find(seed, after, now)
            row.update(
                status="NO_NEW_IMAGE" if not items else "NO_USABLE_IMAGE",
                message="本次未发现完整覆盖的合格新影像，保留上一期。",
            )
            # shortcut: 每期至多分析最近8幅完整场景，长期多云再另行评估多景合成。
            analyzed = 0
            for item in items:
                evidence = {"source_item": item["id"]}
                row["diagnostics"].append(evidence)
                if not shape(item["geometry"]).covers(box(*seed["bbox_wgs84"])):
                    evidence["reason"] = "INCOMPLETE_FOOTPRINT"
                    if len(row["diagnostics"]) > 24:
                        row["diagnostics"].pop()
                    else:
                        scenes.append(item)
                    continue
                if analyzed == 8:
                    row["diagnostics"].pop()
                    break
                analyzed += 1
                scenes.append(item)
                prepared = classify(item, seed["bbox_wgs84"])
                coverage = float(prepared[-1].sum() / prepared[-2].sum()) * 100
                evidence["valid_scl_pct"] = round(coverage, 2)
                if coverage < 90:
                    continue
                old_catalog = (previous_catalogs or {}).get(region) if old and current is not None else None
                if old_catalog and old_catalog["dataset_id"] != current:
                    raise ValueError("Previous pond catalogue pointer differs")
                result = process(
                    seed | {"_previous_ponds": (old_catalog or {}).get("ponds", [])}, item, prepared
                )
                if result is not None:
                    row.update(
                        dataset_id=result["data"]["dataset_id"],
                        observed_at=result["data"]["observed_at"],
                        status="UPDATED",
                        message="已接入质量检查通过的新一期真实影像。",
                    )
                    if result["data"].get("pond_catalog_version"):
                        row["history_head"] = result["data"]["dataset_id"]
                    break
        except Exception as error:
            row.update(
                status="FAILED",
                message="本次检查失败，保留上一期，服务器将自动重试。",
                error_type=type(error).__name__,
                next_check_at=store.utc_text(next_check(now, 1)),
            )
        evidence = {
            "region": region,
            "config_revision": seed.get("config_revision"),
            "checked_at": row["checked_at"],
            "scenes": scenes,
            "error_type": row.get("error_type"),
        }
        row["evidence_id"] = store.digest(store.json_bytes(evidence))
        candidate = {**state, "regions": {**state["regions"], region: row}}
        next_results = results + ([result] if result is not None and row["status"] == "UPDATED" else [])
        # 原始场景只存本轮证据；不在所有基地的当前指针中重复累计。
        if (
            len(
                store.json_bytes(
                    {"state": candidate, "datasets": next_results, "checks": checks + [evidence]}
                )
            )
            > store.MAX_TRANSFER - 2_000_000
            and checked
        ):
            break
        state = candidate
        results = next_results
        checks.append(evidence)
        checked = True
    return {"state": state, "datasets": results, "checks": checks} if checked else None


def main():
    os.umask(0o027)
    work = store.LIVE_ROOT / "work"
    with (work / ".refresh.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store.atomic_json(work / "pending.json", {"status": "NOT_DUE"})
        registry_path = store.LIVE_ROOT / "registry.json"
        registry = store.read_json(registry_path) if registry_path.exists() else None
        catalogs_path = store.LIVE_ROOT / "pond-catalogs.json"
        catalogs = store.read_json(catalogs_path) if catalogs_path.exists() else {}
        packet = build_packet(
            store.load_state(), datetime.now(UTC), store.targets(registry), previous_catalogs=catalogs
        )
        if packet is None:
            print(json.dumps({"status": "NOT_DUE"}), flush=True)
            return
        store.validate_state(packet["state"])
        if len(store.json_bytes(packet)) > store.MAX_TRANSFER:
            raise ValueError("Remote publication exceeds its bound")
        store.atomic_json(work / "pending.json", packet)
        print(
            json.dumps(
                {
                    "status": "PREPARED",
                    "regions": {k: v["status"] for k, v in packet["state"]["regions"].items()},
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
