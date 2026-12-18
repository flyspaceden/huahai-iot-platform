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

from . import pond_catalog as ponds
from . import remote_monitoring as monitoring

SEED_ROOT = Path(__file__).parents[1] / "huahai_iot_admin/data/remote_sensing"
LIVE_ROOT = Path("/var/lib/huahai-remote-sensing")
SEEDS = {"pinggang": "pinggang-20261010", "maoming": "maoming-20260930"}
STATUSES = {"UPDATED", "NO_NEW_IMAGE", "NO_USABLE_IMAGE", "FAILED"}
MAX_JSON = 8_000_000
MAX_TRANSFER = 32_000_000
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


# 小数秒补齐 6 位：物联网主机的导出入口用系统 Python 3.10，它的 fromisoformat 只认 3 或 6 位；
# 数据库把 jsonb 时间末尾的 0 去掉后会出现 5 位（如 04.01029），曾让整个遥感流程从 2026-11-30 起每轮失败。
_FRACTION = re.compile(r"\.(\d{1,6})(?=[+-]\d{2}:\d{2}$)")


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Invalid remote timestamp")
    text = _FRACTION.sub(lambda m: "." + m.group(1).ljust(6, "0"), value.replace("Z", "+00:00"))
    result = datetime.fromisoformat(text)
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
    if len(json_bytes(value)) > MAX_JSON:
        raise ValueError("Remote dataset exceeds its storage bound")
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
    ponds.validate_catalog(value, seed)
    return value


def seeds(seed_root=SEED_ROOT):
    return {key: read_json(seed_root / (ident + ".json")) for key, ident in SEEDS.items()}


def targets(registry=None, seed_root=SEED_ROOT):
    initial = seeds(seed_root)
    if registry is None:
        return {k: v | {"manual_ponds": []} for k, v in initial.items()}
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
    scopes = registry.get("pond_boundaries", [])
    if not isinstance(scopes, list) or len(scopes) > 1002:
        raise ValueError("Invalid confirmed pond registry")
    for target in result.values():
        target["manual_ponds"] = []
    used = set()
    for row in scopes:
        key = row["scope_key"]
        if key in used:
            raise ValueError("Duplicate confirmed pond scope")
        used.add(key)
        target = next(
            (
                v
                for k, v in result.items()
                if k + (f"-r{v['config_revision']}" if v.get("job_id") else "") == key
            ),
            None,
        )
        if target is None:
            continue
        if target["station_id"] != row["station_id"]:
            raise ValueError("Confirmed pond base differs")
        target["manual_ponds"] = ponds.validate_manual(row["entries"], target["bbox_wgs84"])
    ready = registry.get("ready_regions")
    if ready is not None:
        if not isinstance(ready, list) or len(ready) > 1 or not set(ready).issubset(result):
            raise ValueError("Invalid due remote batch")
        for region, target in result.items():
            target["_ready_for_processing"] = region in ready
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
    # 已安装的历史不可变文件不受后来新增的人工塘界版本影响。
    validate_dataset(value, {k: v for k, v in baseline.items() if k != "manual_ponds"})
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
        if row.get("history_head") is not None and row["history_head"] != row["dataset_id"]:
            raise ValueError("Invalid published pond history head")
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


def install_packet(
    packet, root=LIVE_ROOT, seed_root=SEED_ROOT, now=None, expected_targets=None, approved_archives=None
):
    """只接受当前基地配置对应的结果；失败不移动当前指针。"""
    now = now or datetime.now(UTC)
    if (
        not root.is_dir()
        or root.is_symlink()
        or any((root / name).is_symlink() for name in ("datasets", "evidence", "history", "history-index"))
    ):
        raise ValueError("Remote store must not contain symlink directories")
    state = validate_state(packet["state"])
    initial = expected_targets if expected_targets is not None else targets(None, seed_root)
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
    archives = packet.get("archives", [])
    if not isinstance(archives, list) or len(archives) > 6:
        raise ValueError("Invalid historic observation import")
    approved_archives = approved_archives or {}
    if set(approved_archives) != {e["data"]["dataset_id"] for e in archives} or any(
        approved_archives[e["data"]["dataset_id"]] != digest(json_bytes(e)) for e in archives
    ):
        raise ValueError("Historic observations need their trusted frozen approval")
    archival_ids = set(approved_archives)
    if archival_ids & {r["dataset_id"] for r in state["regions"].values()}:
        raise ValueError("Historic archives cannot include the current dataset")
    indices = {}
    snapshots = {}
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
    for entry in [*packet["datasets"], *archives]:
        value = entry["data"]
        ident = value["dataset_id"]
        region = dataset_region(ident)
        if region not in initial:
            raise ValueError("Unknown monitoring base")
        if (
            ident != state["regions"][region]["dataset_id"] and ident not in archival_ids
        ) or ident in supplied:
            raise ValueError("Unexpected remote dataset")
        if ident in archival_ids and (
            timestamp(value["observed_at"]) > timestamp(state["regions"][region]["observed_at"])
        ):
            raise ValueError("Historic observation escaped its approved current scope")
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
    for ident in archival_ids:
        primary = state["regions"][dataset_region(ident)]["dataset_id"]
        if primary not in supplied or not supplied[primary][0].get("pond_catalog_version"):
            raise ValueError("Historic observations require a current pond catalogue")
    for region, row in state["regions"].items():
        old = previous["regions"].get(region) if previous else None
        target = initial[region]
        if row.get("config_revision") != target.get("config_revision"):
            raise ValueError("Stale monitoring configuration")
        if old and old.get("config_revision") != target.get("config_revision"):
            old = None
        if old is not None and row == old and row["dataset_id"] not in supplied:
            continue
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
        if old and row["dataset_id"] != old["dataset_id"] and row["dataset_id"] not in supplied:
            raise ValueError("A new current pointer requires its validated publication input")
        if value.get("pond_catalog_version"):
            if row.get("history_head") != value["dataset_id"]:
                raise ValueError("Every published pond observation needs its authoritative history head")
            parent = None
            if (
                current.get("pond_catalog_version")
                and (old or {}).get("history_head") != current["dataset_id"]
            ):
                raise ValueError("Previous pond history head is missing")
            region_archives = sorted(
                (e["data"] for e in archives if dataset_region(e["data"]["dataset_id"]) == region),
                key=lambda v: timestamp(v["observed_at"]),
            )
            if current.get("pond_catalog_version") and current["dataset_id"] != value["dataset_id"]:
                if region_archives:
                    raise ValueError("Historic backfill is only allowed before the first pond catalogue")
                parent = current["dataset_id"]
                read_history_index(parent, root, ponds.scope_key(value), value["station_id"])
            for archive in region_archives:
                snapshot = observation_snapshot(archive, snapshots.get(parent))
                snapshots[archive["dataset_id"]] = snapshot
                indices[archive["dataset_id"]] = make_history_index(archive, parent, snapshot)
                parent = archive["dataset_id"]
            if current.get("pond_catalog_version") and current["dataset_id"] == value["dataset_id"]:
                existing_index = read_history_index(
                    value["dataset_id"], root, ponds.scope_key(value), value["station_id"]
                )
                if region_archives and parent != existing_index["previous_dataset_id"]:
                    raise ValueError("Historic replay parent differs")
                parent = existing_index["previous_dataset_id"]
            existing_path = root / "history" / (value["dataset_id"] + ".json")
            if existing_path.is_file():
                snapshot = read_json(existing_path)
                if [{k: p[k] for k in ("pond_id", "observation")} for p in snapshot["ponds"]] != [
                    {k: p[k] for k in ("pond_id", "observation")} for p in value["ponds"]
                ]:
                    raise ValueError("Immutable pond observations differ")
            else:
                previous_snapshot = snapshots.get(parent)
                if parent and previous_snapshot is None:
                    previous_snapshot = read_json(root / "history" / (parent + ".json"))
                    parent_index = read_history_index(
                        parent, root, ponds.scope_key(value), value["station_id"]
                    )
                    if digest(json_bytes(previous_snapshot)) != parent_index["observations_sha256"]:
                        raise ValueError("Previous pond observation integrity differs")
                snapshot = observation_snapshot(value, previous_snapshot)
            snapshots[value["dataset_id"]] = snapshot
            indices[value["dataset_id"]] = make_history_index(value, parent, snapshot)
        if current.get("pond_catalog_version") and not value.get("pond_catalog_version"):
            raise ValueError("Existing pond catalogue cannot be cleared")
        if value.get("pond_catalog_version"):
            new_ponds = {p["pond_id"]: p for p in value["ponds"]}
            manual = {p["pond_id"]: p for p in target.get("manual_ponds", [])}
            for old_pond in current.get("ponds", []):
                updated = new_ponds.get(old_pond["pond_id"])
                if updated is None:
                    raise ValueError("Existing pond boundary cannot be omitted")
                if old_pond["pond_id"] not in manual and any(
                    updated[k] != old_pond[k] for k in ("boundary", "label", "source", "first_seen_at")
                ):
                    raise ValueError("Existing pond boundary is immutable")
                if updated["first_seen_at"] != old_pond["first_seen_at"]:
                    raise ValueError("Pond discovery date is immutable")
                if (
                    old_pond.get("superseded_by") is not None
                    and updated.get("superseded_by") != old_pond["superseded_by"]
                ):
                    raise ValueError("Pond merge history is immutable")
                if old_pond.get("last_observed_at") and (
                    updated.get("last_observed_at") is None
                    or timestamp(updated["last_observed_at"]) < timestamp(old_pond["last_observed_at"])
                ):
                    raise ValueError("Pond last observation moved backwards")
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
        if value.get("pond_catalog_version"):
            immutable_file(root / "history" / (ident + ".json"), json_bytes(snapshots[ident]))
    for ident, index in indices.items():
        immutable_file(root / "history-index" / (ident + ".json"), json_bytes(index))
    for ident, evidence in checks.items():
        immutable_file(root / "evidence" / ("attempt-" + ident + ".json"), json_bytes(evidence))
    immutable_file(root / "evidence" / ("check-" + digest(json_bytes(state)) + ".json"), json_bytes(state))
    atomic_json(root / "current.json", state)
    return {"status": "PUBLISHED", "state_sha256": digest(json_bytes(state))}


def observation_snapshot(value, previous=None):
    from .pond_standards import remote_changes

    prior = {p["pond_id"]: p["observation"] for p in (previous or {}).get("ponds", [])}
    return {
        "dataset_id": value["dataset_id"],
        "observed_at": value["observed_at"],
        "ponds": [
            {
                "pond_id": p["pond_id"],
                "observation": p["observation"],
                "risk_notes": remote_changes([p["observation"], prior[p["pond_id"]]])
                if p["pond_id"] in prior
                else ["历史有效观测尚不足两期，暂不判断变化风险。"],
            }
            for p in value["ponds"]
        ],
    }


def make_history_index(value, parent, snapshot=None):
    if parent == value["dataset_id"]:
        raise ValueError("Pond history cannot reference itself")
    return {
        "dataset_id": value["dataset_id"],
        "observed_at": value["observed_at"],
        "previous_dataset_id": parent,
        "scope_key": ponds.scope_key(value),
        "station_id": value["station_id"],
        "observations_sha256": digest(json_bytes(snapshot or observation_snapshot(value))),
    }


def read_history_index(ident, root, scope, station_id):
    dataset_region(ident)
    index = read_json(root / "history-index" / (ident + ".json"))
    if index["dataset_id"] != ident or index["scope_key"] != scope or index["station_id"] != station_id:
        raise ValueError("Pond history scope differs")
    timestamp(index["observed_at"])
    parent = index["previous_dataset_id"]
    if parent is not None and (parent == ident or dataset_region(parent) != dataset_region(ident)):
        raise ValueError("Invalid pond history parent")
    if not isinstance(index["observations_sha256"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", index["observations_sha256"]
    ):
        raise ValueError("Invalid pond observation digest")
    return index
