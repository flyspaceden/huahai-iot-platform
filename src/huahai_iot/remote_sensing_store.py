"""遥感任务与只读接口共用的版本存储；当前指针最后原子切换。"""

import base64
import hashlib
import json
import math
import os
import re
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import remote_monitoring as monitoring

SEED_ROOT = Path(__file__).parents[1] / "huahai_iot_admin/data/remote_sensing"
LIVE_ROOT = Path("/var/lib/huahai-remote-sensing")
SEEDS = {"pinggang": "pinggang-20261010", "maoming": "maoming-20260930"}
STATUSES = {"UPDATED", "NO_NEW_IMAGE", "NO_USABLE_IMAGE", "FAILED"}
MAX_JSON = 8_000_000
UTC = timezone.utc  # noqa: UP017 -- root导入器使用系统Python 3.10。
WATER_QUALITY_POLICY_V1 = {
    "version": "spectral-screen-v1",
    "label": "遥感估算、未实测校准",
    "reflectance": "SENTINEL2_C1_L2A_BOA",
    "pixel_m": 20,
    "shore_buffer_m": 20,
    "minimum_pixels": 9,
    "minimum_valid_fraction": 0.8,
    "minimum_reflectance": 0.0001,
    "minimum_ratio_sum": 0.001,
    "chlorophyll_method": "NDCI_B5_B4",
    "turbidity_method": "RED_REFLECTANCE_PROXY",
}
WATER_QUALITY_POLICY = {
    **{k: v for k, v in WATER_QUALITY_POLICY_V1.items() if k not in {"pixel_m", "shore_buffer_m"}},
    "version": "spectral-screen-v2",
    "analysis_pixel_m": 20,
    "minimum_low_confidence_pixels": 3,
    "chlorophyll_pixel_m": 20,
    "chlorophyll_shore_buffer_m": 20,
    "turbidity_pixel_m": 10,
    "turbidity_shore_buffer_m": 10,
    "turbidity_mask": "NATIVE_NDWI_NDVI_WITHIN_CANDIDATE",
}


def validate_water_quality(value):
    policy = value.get("water_quality")
    if policy is None:
        if any(feature.get("water_quality") is not None for feature in value["features"]):
            raise ValueError("Remote water screening policy missing")
        return
    legacy = policy == WATER_QUALITY_POLICY_V1
    if (not legacy and policy != WATER_QUALITY_POLICY) or value["analysis_pixel_m"] != 20:
        raise ValueError("Remote water screening policy differs")
    for feature in value["features"]:
        quality = feature.get("water_quality")
        keys = {"chlorophyll", "turbidity"} | ({"core_pixels"} if legacy else set())
        if not isinstance(quality, dict) or set(quality) != keys:
            raise ValueError("Invalid remote water screening")
        for name in ("chlorophyll", "turbidity"):
            metric = quality[name]
            keys = {"status", "value", "valid_pixels", "reason"} | (set() if legacy else {"core_pixels"})
            if not isinstance(metric, dict) or set(metric) != keys:
                raise ValueError("Invalid remote water screening metric")
            core = quality["core_pixels"] if legacy else metric["core_pixels"]
            pixel_m = policy["pixel_m"] if legacy else policy[name + "_pixel_m"]
            if type(core) is not int or not 0 <= core <= feature["area_m2"] / pixel_m**2:
                raise ValueError("Invalid remote water screening pixels")
            count = metric["valid_pixels"]
            if type(count) is not int or not 0 <= count <= core:
                raise ValueError("Invalid remote water screening sample count")
            minimum = policy["minimum_pixels"] if legacy else policy["minimum_low_confidence_pixels"]
            usable = count >= minimum and count >= core * policy["minimum_valid_fraction"]
            if usable:
                low = count < policy["minimum_pixels"]
                number = metric["value"]
                valid_number = type(number) in (int, float) and math.isfinite(number)
                valid_number = valid_number and (
                    -1 <= number <= 1
                    if name == "chlorophyll"
                    else policy["minimum_reflectance"] <= number <= 1
                )
                if (
                    metric["status"] != ("LOW_CONFIDENCE" if low else "ESTIMATED")
                    or metric["reason"] != ("FEW_VALID_PIXELS" if low else None)
                    or not valid_number
                ):
                    raise ValueError("Invalid remote water screening estimate")
            elif (
                metric["status"] != "DATA_INSUFFICIENT"
                or metric["value"] is not None
                or metric["reason"]
                != ("CORE_PIXELS_INSUFFICIENT" if core < minimum else "VALID_PIXELS_INSUFFICIENT")
            ):
                raise ValueError("Insufficient remote water screening needs an explicit reason")


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Invalid remote timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Remote timestamp needs a timezone")
    return result.astimezone(UTC)


def utc_text(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def dataset_region(dataset_id):
    match = (
        re.fullmatch(r"(pinggang|maoming|base-[0-9a-f]{32})-[a-z0-9-]{8,80}", dataset_id)
        if isinstance(dataset_id, str)
        else None
    )
    if not match:
        raise ValueError("Invalid remote dataset id")
    return match[1]


def read_json(path):
    if path.is_symlink() or path.stat().st_size > MAX_JSON:
        raise ValueError("Invalid remote JSON file")
    return json.loads(path.read_text(encoding="utf-8"))


def validate_dataset(value, seed):
    ident = value["dataset_id"]
    region = dataset_region(ident)
    if region.startswith("base-"):
        if monitoring.job_id(value["station_id"]) != region or value.get("job_id") != region:
            raise ValueError("Remote base identity differs")
        revision = value.get("config_revision")
        if (
            type(revision) is not int
            or revision < 1
            or not re.fullmatch(region + rf"-r{revision}-[0-9]{{8}}-[0-9a-f]{{8}}", ident)
        ):
            raise ValueError("Remote base version differs")
        confirmed = value["ownership_status"] == "CONFIRMED"
        if value["association"] != ("BASE_CLIPPED" if confirmed else "TEMPORARY") or value["visibility"] != (
            "BASE" if confirmed else "PLATFORM_ONLY"
        ):
            raise ValueError("Remote base visibility differs")
    if any(
        value[key] != seed[key]
        for key in (
            "station_id",
            "association",
            "ownership_status",
            "visibility",
            "bbox_wgs84",
            "analysis_pixel_m",
        )
    ):
        raise ValueError("Remote base binding or method scope changed")
    if value.get("job_id") != seed.get("job_id") or value.get("config_revision") != seed.get(
        "config_revision"
    ):
        raise ValueError("Remote configuration revision changed")
    timestamp(value["observed_at"])
    if value["image_file"] != ident + ".webp":
        raise ValueError("Remote image must match its immutable dataset")
    if (
        type(value["candidate_count"]) is not int
        or len(value["features"]) != value["candidate_count"]
        or not 0 <= value["candidate_count"] <= 10000
    ):
        raise ValueError("Remote candidate count differs")
    if len(value["image_size"]) != 2 or any(
        type(n) is not int or not 1 <= n <= 2000 for n in value["image_size"]
    ):
        raise ValueError("Invalid remote image size")
    if not math.isfinite(value["valid_area_pct"]) or not 0 <= value["valid_area_pct"] <= 100:
        raise ValueError("Invalid remote coverage")
    area = 0
    for feature in value["features"]:
        if feature["status"] != "WATER_OBSERVED" or feature["verification"] != "UNVERIFIED":
            raise ValueError("Remote candidates must remain unverified")
        if (
            not math.isfinite(feature["area_m2"])
            or not (2000 / 3) * 5 <= feature["area_m2"] <= (2000 / 3) * 100
        ):
            raise ValueError("Invalid candidate area")
        if not math.isclose(feature["area_m2"] / (2000 / 3), feature["area_mu"], abs_tol=0.011):
            raise ValueError("Candidate area units differ")
        if not re.fullmatch(r"[MLZ0-9.,\s-]+", feature["path"]) or len(feature["path"]) > 100000:
            raise ValueError("Invalid candidate outline")
        if any(not math.isfinite(feature[k]) for k in ("longitude", "latitude", "mndwi")):
            raise ValueError("Invalid candidate observation")
        west, south, east, north = seed["bbox_wgs84"]
        if not west <= feature["longitude"] <= east or not south <= feature["latitude"] <= north:
            raise ValueError("Candidate escaped its sample")
        area += feature["area_m2"]
    if not math.isclose(area, value["water_area_m2"], abs_tol=0.01) or not math.isclose(
        area / (2000 / 3),
        value["water_area_mu"],
        abs_tol=0.011,
    ):
        raise ValueError("Remote total area differs")
    validate_water_quality(value)
    return value


def seeds(seed_root=SEED_ROOT):
    return {key: read_json(seed_root / (ident + ".json")) for key, ident in SEEDS.items()}


def targets(registry=None, seed_root=SEED_ROOT):
    initial = seeds(seed_root)
    if registry is None:
        return initial
    if (
        registry.get("schema_version") != 1
        or not isinstance(registry.get("stations"), list)
        or len(registry["stations"]) > 1000
    ):
        raise ValueError("Invalid monitoring registry")
    timestamp(registry["generated_at"])
    configured = set()
    result = dict(initial)
    for station in registry["stations"]:
        ident = monitoring.job_id(station["station_id"])
        if ident in configured:
            raise ValueError("Duplicate monitoring base")
        configured.add(ident)
        config = monitoring.validate_configuration(
            station["remote_monitoring"], station["longitude"], station["latitude"]
        )
        for key, seed in initial.items():
            if seed["station_id"] == station["station_id"]:
                result.pop(key, None)
        if not config["enabled"]:
            continue
        confirmed = config["ownership_status"] == "CONFIRMED"
        value = deepcopy(initial["pinggang"])
        # 基地名称在页面实时显示，改名不应改变重试中同一影像的不可变内容。
        value.update(
            dataset_id=None,
            job_id=ident,
            config_revision=config["revision"],
            station_id=station["station_id"],
            name="基地遥感监测范围",
            association="BASE_CLIPPED" if confirmed else "TEMPORARY",
            ownership_status=config["ownership_status"],
            visibility="BASE" if confirmed else "PLATFORM_ONLY",
            bbox_wgs84=config["bbox_wgs84"],
            observed_at=None,
            features=[],
            candidate_count=0,
            water_area_m2=0,
            water_area_mu=0,
            valid_area_pct=0,
        )
        value.pop("version", None)
        value["conclusions"] = [
            "监测范围内的候选水面尚待影像分析。",
            "候选塘口用途仍需现场核验。",
            "该范围来自基地档案配置，归属确认与塘口识别分别记录。",
        ]
        result[ident] = value
    return result


def load_dataset(ident, root=LIVE_ROOT, seed_root=SEED_ROOT, expected=None):
    region = dataset_region(ident)
    directory = seed_root if ident == SEEDS.get(region) else root / "datasets"
    value = read_json(directory / (ident + ".json"))
    if value["dataset_id"] != ident:
        raise ValueError("Remote dataset id differs")
    if region.startswith("base-"):
        bbox = value["bbox_wgs84"]
        monitoring.validate_request(
            {"bbox_wgs84": bbox, "enabled": True, "ownership_status": value["ownership_status"]},
            (bbox[0] + bbox[2]) / 2,
            (bbox[1] + bbox[3]) / 2,
        )
        baseline = expected or value
    else:
        baseline = seeds(seed_root)[region]
    validate_dataset(value, baseline)
    image = directory / value["image_file"]
    if image.is_symlink() or not image.is_file():
        raise ValueError("Remote image missing")
    return value | {"_image_path": str(image)}


def validate_state(state):
    if (
        state.get("schema_version") not in (1, 2)
        or not isinstance(state.get("regions"), dict)
        or len(state["regions"]) > 1002
    ):
        raise ValueError("Invalid remote refresh state")
    if state["schema_version"] == 1 and set(state["regions"]) != set(SEEDS):
        raise ValueError("Invalid legacy remote state")
    if len(json_bytes(state)) > MAX_JSON:
        raise ValueError("Remote current state exceeds its bound")
    for region, row in state["regions"].items():
        if not re.fullmatch(r"pinggang|maoming|base-[0-9a-f]{32}", region) or row["status"] not in STATUSES:
            raise ValueError("Invalid remote refresh region")
        if region.startswith("base-") and (
            type(row.get("config_revision")) is not int or row["config_revision"] < 1
        ):
            raise ValueError("Invalid monitoring revision")
        if row["dataset_id"] is None:
            if not region.startswith("base-") or row["observed_at"] is not None or row["status"] == "UPDATED":
                raise ValueError("Invalid pending monitoring state")
        elif dataset_region(row["dataset_id"]) != region:
            raise ValueError("Invalid remote refresh dataset")
        checked, due = timestamp(row["checked_at"]), timestamp(row["next_check_at"])
        if row["observed_at"] is not None:
            timestamp(row["observed_at"])
        if due <= checked or not isinstance(row["message"], str) or len(row["message"]) > 240:
            raise ValueError("Invalid remote refresh cadence")
    return state


def load_state(root=LIVE_ROOT):
    path = root / "current.json"
    if path.is_symlink():
        raise ValueError("Remote state must not be a symlink")
    return validate_state(read_json(path)) if path.exists() else None


def catalog(root=LIVE_ROOT, seed_root=SEED_ROOT):
    state = load_state(root)
    result = []
    for region in dict.fromkeys([*SEEDS, *(state["regions"] if state else [])]):
        row = state["regions"].get(region) if state else None
        if row and row["dataset_id"] is None:
            continue
        ident = row["dataset_id"] if row else SEEDS.get(region)
        if ident is None:
            continue
        value = load_dataset(ident, root, seed_root)
        result.append(
            value
            | {
                "automatic_refresh": bool(state),
                "last_checked_at": row["checked_at"] if row else None,
                "next_check_at": row["next_check_at"] if row else None,
                "update_status": row["status"] if row else None,
                "update_message": row["message"] if row else None,
            }
        )
    return tuple(result)


def sync_directory(path):
    descriptor = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_json(path, value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True).encode()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    temp = path.with_name("." + path.name + "." + str(os.getpid()))
    try:
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o640)
        os.replace(temp, path)
        sync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True).encode()


def immutable_file(path, data):
    created = not path.parent.exists()
    path.parent.mkdir(exist_ok=True, mode=0o750)
    if created:
        sync_directory(path.parent.parent)
    temp = path.with_name("." + path.name + "." + str(os.getpid()))
    try:
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o640)
        try:
            os.link(temp, path)
        except FileExistsError:
            if path.is_symlink() or digest(path.read_bytes()) != digest(data):
                raise ValueError("Immutable remote version differs") from None
    finally:
        temp.unlink(missing_ok=True)
        sync_directory(path.parent)


def install_packet(packet, root=LIVE_ROOT, seed_root=SEED_ROOT, now=None, expected_targets=None):
    """只接受当前基地配置对应的结果；失败不移动当前指针。"""
    now = now or datetime.now(UTC)
    if (
        not root.is_dir()
        or root.is_symlink()
        or any((root / name).is_symlink() for name in ("datasets", "evidence"))
    ):
        raise ValueError("Remote store must not contain symlink directories")
    state = validate_state(packet["state"])
    initial = expected_targets if expected_targets is not None else seeds(seed_root)
    previous = load_state(root)
    if previous and any(
        key in initial
        and row.get("config_revision") == initial[key].get("config_revision")
        and key not in state["regions"]
        for key, row in previous["regions"].items()
    ):
        raise ValueError("Existing remote state cannot be omitted")
    if len(packet["datasets"]) > len(initial) or not set(state["regions"]).issubset(initial):
        raise ValueError("Too many remote datasets")
    supplied = {}
    checks = {}
    if not isinstance(packet.get("checks", []), list) or len(packet.get("checks", [])) > 8:
        raise ValueError("Too many remote check records")
    for check in packet.get("checks", []):
        ident = digest(json_bytes(check))
        row = state["regions"].get(check["region"])
        if (
            not row
            or ident != row.get("evidence_id")
            or check["checked_at"] != row["checked_at"]
            or check["config_revision"] != row.get("config_revision")
            or not isinstance(check["scenes"], list)
            or len(check["scenes"]) > 32
        ):
            raise ValueError("Remote check evidence differs")
        checks[ident] = check
    if len(checks) > 8:
        raise ValueError("Too many remote check records")
    for entry in packet["datasets"]:
        value = entry["data"]
        ident = value["dataset_id"]
        region = dataset_region(ident)
        if region not in initial:
            raise ValueError("Unknown monitoring base")
        if ident != state["regions"][region]["dataset_id"] or ident in supplied:
            raise ValueError("Unexpected remote dataset")
        validate_dataset(value, initial[region])
        image = base64.b64decode(entry["image"], validate=True)
        if len(image) > 8_000_000 or image[:4] != b"RIFF" or image[8:12] != b"WEBP":
            raise ValueError("Invalid remote WebP image")
        if value["image_sha256"] != digest(image) or not 90 <= value["valid_area_pct"] <= 100:
            raise ValueError("Remote image integrity or quality differs")
        unsigned = {k: v for k, v in value.items() if k != "version"}
        if value["version"] != digest(json_bytes(unsigned))[:16]:
            raise ValueError("Remote version digest differs")
        if entry["evidence"]["source"]["id"] != value["method"]["source_item"]:
            raise ValueError("Remote source evidence differs")
        supplied[ident] = (value, image, entry["evidence"])
    for region, row in state["regions"].items():
        old = previous["regions"].get(region) if previous else None
        target = initial[region]
        if row.get("config_revision") != target.get("config_revision"):
            raise ValueError("Stale monitoring configuration")
        if old and old.get("config_revision") != target.get("config_revision"):
            old = None
        if timestamp(row["checked_at"]) > now + timedelta(minutes=5):
            raise ValueError("Remote check is in the future")
        if old and timestamp(row["checked_at"]) < timestamp(old["checked_at"]):
            raise ValueError("Stale remote publication")
        evidence_id = row.get("evidence_id")
        if evidence_id is not None and (
            not isinstance(evidence_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence_id)
            or evidence_id not in checks
            and not (root / "evidence" / ("attempt-" + evidence_id + ".json")).is_file()
        ):
            raise ValueError("Remote check evidence is missing")
        if row["dataset_id"] is None:
            if old and old["dataset_id"] is not None:
                raise ValueError("Existing remote imagery cannot be cleared")
            continue
        value = (
            supplied[row["dataset_id"]][0]
            if row["dataset_id"] in supplied
            else load_dataset(row["dataset_id"], root, seed_root, target)
        )
        current = (
            load_dataset(old["dataset_id"], root, seed_root, target) if old and old["dataset_id"] else target
        )
        if row["dataset_id"] in supplied:
            _, image, evidence = supplied[row["dataset_id"]]
            if "image_preserved" in evidence:
                baseline = evidence.get("previous_dataset_id")
                if dataset_region(baseline) != region or current["dataset_id"] not in {
                    baseline,
                    value["dataset_id"],
                }:
                    raise ValueError("Preserved remote imagery needs its current trusted baseline")
                original = load_dataset(baseline, root, seed_root, target)
                method = original["method"] | {
                    k: v
                    for k, v in value["method"].items()
                    if k == "water_quality"
                    or k in {"source_item", "source_collection"}
                    and k not in original["method"]
                }
                changed = {
                    "dataset_id",
                    "image_file",
                    "image_sha256",
                    "features",
                    "method",
                    "version",
                    "water_quality",
                    "_image_path",
                }
                if (
                    evidence["image_preserved"] is not True
                    or evidence.get("previous_dataset_id") != original["dataset_id"]
                    or evidence.get("previous_version") != original["version"]
                    or digest(image) != digest(Path(original["_image_path"]).read_bytes())
                    or {k: v for k, v in value.items() if k not in changed}
                    != {k: v for k, v in original.items() if k not in changed}
                    or [{k: v for k, v in f.items() if k != "water_quality"} for f in value["features"]]
                    != [{k: v for k, v in f.items() if k != "water_quality"} for f in original["features"]]
                    or value["method"] != method
                ):
                    raise ValueError("Preserved remote imagery or candidate baseline differs")
        if timestamp(row["observed_at"]) != timestamp(value["observed_at"]):
            raise ValueError("Remote state and imagery date differ")
        if (
            current["observed_at"] is not None
            and timestamp(value["observed_at"]) < timestamp(current["observed_at"])
        ) or timestamp(value["observed_at"]) > now:
            raise ValueError("Remote imagery date moved backwards or into the future")
    for ident, (value, image, evidence) in supplied.items():
        immutable_file(root / "datasets" / (ident + ".webp"), image)
        immutable_file(root / "datasets" / (ident + ".json"), json_bytes(value))
        immutable_file(root / "evidence" / (ident + ".json"), json_bytes(evidence))
    for ident, evidence in checks.items():
        immutable_file(root / "evidence" / ("attempt-" + ident + ".json"), json_bytes(evidence))
    immutable_file(root / "evidence" / ("check-" + digest(json_bytes(state)) + ".json"), json_bytes(state))
    atomic_json(root / "current.json", state)
    return {"status": "PUBLISHED", "state_sha256": digest(json_bytes(state))}
