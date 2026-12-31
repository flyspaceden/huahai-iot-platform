from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


# 两层测试共用真实结果格式，原始影像和正式目录不写入。
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_weather_rows_cache(monkeypatch):
    """各用例自己造气象读数，进程内的气象读数缓存会把上一个用例的读数带过来：默认关掉。
    测缓存本身的用例（tests/test_weather_rows_cache.py）自己打开。"""
    from huahai_iot_farm import weather_rows_cache

    monkeypatch.setattr(weather_rows_cache, "ENABLED", False)
    weather_rows_cache.clear()


@pytest.fixture
def frozen_ed1_launcher():
    import subprocess

    return subprocess.check_output(["git", "show", "5a2951c:firmware/ed1_v2/main.py"], cwd=ROOT)


@pytest.fixture
def mqtt_base_schema():
    base = ROOT / "sql/postgresql"
    # The later channel and unified-onboarding migrations need separate screen/catalog fixtures.
    return [base / "001_schema.sql", base / "002_demo_seed.sql", *(
        path for path in sorted((base / "migrations").glob("*.sql"))
        if path.name[:3].isdigit() and int(path.name[:3]) <= 25 and not path.name.endswith("_rollback.sql")
    )]


@pytest.fixture
def pond_entry():
    import base64
    import io
    from copy import deepcopy
    from uuid import NAMESPACE_URL, uuid5

    from PIL import Image

    from huahai_iot import pond_catalog
    from huahai_iot import remote_sensing_store as store

    def create(region="pinggang", day="2026-10-14", previous=None, manual=()):
        seed = deepcopy(store.seeds()[region])
        west, south, _, _ = seed["bbox_wgs84"]
        boundary = {"type": "Polygon", "coordinates": [[
            [west+.01, south+.01], [west+.011, south+.01], [west+.011, south+.011],
            [west+.01, south+.011], [west+.01, south+.01],
        ]]}
        at = day + "T03:00:00Z"
        quality = {name: {"status": "ESTIMATED", "value": value, "valid_pixels": 12,
                          "core_pixels": 12, "reason": None}
                   for name, value in (("chlorophyll", .2), ("turbidity", .04))}
        observation = {"status": "WATER_OBSERVED", "observed_at": at, "water_area_m2": 9000,
                       "screening_area_m2": 12000, "water_quality": quality, "reason": None}
        pond = deepcopy(previous) if previous else {
            "pond_id": str(uuid5(NAMESPACE_URL, region+"-test-pond")), "label": region+"-pond",
            "boundary": boundary, "source": "SATELLITE10", "verification": "UNVERIFIED",
            "first_seen_at": at,
        }
        pond.update(last_observed_at=at, observation=observation)
        for record in manual:
            if record["pond_id"] == pond["pond_id"]:
                pond.update({k: record[k] for k in ("label", "boundary", "source")})
                pond["verification"] = "CONFIRMED"
        value = seed | {"pond_catalog_version": pond_catalog.VERSION, "ponds": [pond],
                        "pond_inputs_hash": store.digest(store.json_bytes(list(manual))),
                        "image_bbox_wgs84": deepcopy(seed["bbox_wgs84"]), "observed_at": at,
                        "features": [], "candidate_count": 0, "water_area_m2": 0,
                        "water_area_mu": 0, "valid_area_pct": 100,
                        "water_quality": deepcopy(store.WATER_QUALITY_POLICY), "image_size": [50, 50]}
        signature = store.digest(store.json_bytes({"day": day, "pond": pond, "manual": list(manual)}))[:8]
        value["dataset_id"] = region+"-"+day.replace("-", "")+"-"+signature
        value["image_file"] = value["dataset_id"]+".webp"
        image = io.BytesIO(); Image.new("RGB", (50, 50), "blue").save(image, "WEBP")
        value["image_sha256"] = store.digest(image.getvalue())
        value["method"]["source_item"] = "source-"+day
        value.pop("version", None)
        value["version"] = store.digest(store.json_bytes(value))[:16]
        return {"data": value, "image": base64.b64encode(image.getvalue()).decode(),
                "evidence": {"source": {"id": value["method"]["source_item"]}}}

    return create


@pytest.fixture
def pond_packet():
    from copy import deepcopy
    from datetime import UTC, datetime, timedelta

    from huahai_iot import remote_sensing_store as store

    def create(entry, previous=None):
        value = entry["data"]; region = store.dataset_region(value["dataset_id"])
        state = deepcopy(previous) if previous else {"schema_version": 2, "regions": {}}
        now = datetime(2026, 10, 16, 12, tzinfo=UTC)
        state["regions"][region] = {
            "dataset_id": value["dataset_id"], "observed_at": value["observed_at"],
            "checked_at": store.utc_text(now), "next_check_at": store.utc_text(now+timedelta(days=5)),
            "status": "UPDATED", "message": "已更新", "history_head": value["dataset_id"],
        }
        return {"state": state, "datasets": [entry], "checks": []}

    return create


@pytest.fixture(autouse=True)
def no_whole_machine_sync(monkeypatch):
    """盒子程序存盘后调 os.sync()，在电脑上会让整台机器都落盘，很慢。要查落盘次序的测试自己再替换。"""
    monkeypatch.setattr(os, "sync", lambda: None, raising=False)


BOX_MODULES = [path.stem for path in (ROOT / "firmware/ed1_v2").glob("*.py")]


@pytest.fixture(autouse=True)
def same_box_modules():
    """盒子的 main.py 一跑就清掉整组程序模块再重装；测完放回原样，不然后面的测试换的不是盒子用的那份。"""
    path = list(sys.path)
    before = {name: sys.modules[name] for name in BOX_MODULES if name in sys.modules}
    yield
    sys.path[:] = path
    for name in BOX_MODULES:
        sys.modules.pop(name, None)
    sys.modules.update(before)
