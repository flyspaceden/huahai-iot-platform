import base64
import io
import json
import shutil
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
import rasterio
from PIL import Image
from rasterio.crs import CRS
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

from huahai_iot import remote_sensing_refresh as job
from huahai_iot import remote_sensing_store as store
from huahai_iot_admin import remote_sensing as api

NOW = datetime(2026, 10, 15, 3, tzinfo=UTC)


def state_for(seed_values, days=5):
    return {
        "schema_version": 1,
        "regions": {
            region: {
                "dataset_id": seed["dataset_id"],
                "observed_at": seed["observed_at"],
                "checked_at": store.utc_text(NOW),
                "next_check_at": store.utc_text(job.next_check(NOW, days)),
                "status": "NO_NEW_IMAGE",
                "message": "保留上一期",
            }
            for region, seed in seed_values.items()
        },
    }


def new_result(seed):
    value = deepcopy(seed)
    region = store.dataset_region(value["dataset_id"])
    ident = region + "-20261014-abcdef12"
    value.update(
        dataset_id=ident,
        observed_at="2026-10-14T03:20:00Z",
        image_file=ident + ".webp",
        candidate_count=1,
        features=value["features"][:1],
        valid_area_pct=95,
    )
    area = value["features"][0]["area_m2"]
    value.update(water_area_m2=area, water_area_mu=round(area / (2000 / 3), 2))
    value["method"]["source_item"] = "test-source"
    image = io.BytesIO()
    Image.new("RGB", tuple(value["image_size"]), "blue").save(image, "WEBP")
    value["image_sha256"] = store.digest(image.getvalue())
    value.pop("version")
    value["version"] = store.digest(store.json_bytes(value))[:16]
    return {
        "data": value,
        "image": base64.b64encode(image.getvalue()).decode(),
        "evidence": {"source": {"id": "test-source"}},
    }


def item(seed, ident="scene"):
    west, south, east, north = seed["bbox_wgs84"]
    return {
        "id": ident,
        "properties": {"datetime": "2026-10-14T03:20:00Z"},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
        },
    }


def prepared(percent):
    aoi = np.ones((10, 10), dtype=bool)
    valid = np.zeros((10, 10), dtype=bool)
    valid.flat[:percent] = True
    return None, None, None, None, aoi, valid


def test_due_guard_skips_network_and_only_processes_due_regions():
    seeds = store.seeds()
    state = state_for(seeds)

    def forbidden(*args):
        raise AssertionError("not due")

    assert job.build_packet(state, NOW + timedelta(days=1), seeds, find=forbidden) is None
    packet = job.build_packet(state, NOW + timedelta(days=5), seeds, find=lambda *args: [])
    assert all(row["status"] == "NO_NEW_IMAGE" for row in packet["state"]["regions"].values())
    assert all(store.timestamp(row["next_check_at"]).day == 25 for row in packet["state"]["regions"].values())


def test_cloudy_and_incomplete_new_scenes_preserve_each_current_image():
    seeds = store.seeds()

    def process(*args):
        raise AssertionError("cloudy scene must not be analyzed")

    packet = job.build_packet(
        None,
        NOW,
        seeds,
        find=lambda seed, *_: [item(seed)],
        classify=lambda *_: prepared(89),
        process=process,
    )
    assert not packet["datasets"]
    assert {r: v["dataset_id"] for r, v in packet["state"]["regions"].items()} == store.SEEDS
    assert all(v["diagnostics"][0]["valid_scl_pct"] == 89 for v in packet["state"]["regions"].values())
    partial = item(seeds["pinggang"])
    partial["geometry"]["coordinates"] = [[[0, 0], [1, 0], [1, 1], [0, 0]]]
    packet = job.build_packet(None, NOW, seeds, find=lambda *_: [partial], classify=process)
    assert all(
        v["diagnostics"][0]["reason"] == "INCOMPLETE_FOOTPRINT" for v in packet["state"]["regions"].values()
    )


def test_newest_usable_scene_wins_after_a_cloudy_scene_and_partial_failure_retries_next_day():
    seeds = store.seeds()

    def find(seed, *_):
        if seed["dataset_id"].startswith("maoming"):
            raise OSError("provider unavailable")
        return [item(seed, "cloudy"), item(seed, "clear")]

    packet = job.build_packet(
        None,
        NOW,
        seeds,
        find=find,
        classify=lambda scene, _: prepared(60 if scene["id"] == "cloudy" else 95),
        process=lambda seed, *_: new_result(seed),
    )
    assert len(packet["datasets"]) == 1
    good, bad = packet["state"]["regions"]["pinggang"], packet["state"]["regions"]["maoming"]
    assert good["status"] == "UPDATED" and good["dataset_id"] != store.SEEDS["pinggang"]
    assert bad["status"] == "FAILED" and bad["dataset_id"] == store.SEEDS["maoming"]
    assert store.timestamp(bad["next_check_at"]).day == 16


def test_radiometry_applies_a_product_offset_once_and_ratios_do_not_invent_zero_values():
    raw = np.array([1100, 3000], dtype=np.uint16)
    meta = {"scale": 0.0001, "offset": -0.1}
    np.testing.assert_allclose(job.reflectance(raw, meta, False), [0.01, 0.2], atol=1e-6)
    np.testing.assert_allclose(job.reflectance(raw, meta, True), [0.11, 0.3], atol=1e-6)
    np.testing.assert_allclose(
        job.reflectance(raw, meta, collection=job.COLLECTION, embedded=(0.0001, -0.1)), [0.01, 0.2], atol=1e-6
    )
    for flag in [None, "false", "true"]:
        with pytest.raises(ValueError):
            job.reflectance(raw, meta, flag)
    with pytest.raises(ValueError):
        job.reflectance(raw, meta, True, job.COLLECTION)
    with pytest.raises(ValueError):
        job.reflectance(raw, meta, collection=job.COLLECTION)
    assert np.isnan(job.ratio(np.array([0.0]), np.array([0.0]))[0])


def test_partial_tiles_do_not_consume_the_complete_scene_budget():
    seeds = store.seeds()

    def find(seed, *_):
        partial = item(seed, "partial")
        partial["geometry"]["coordinates"] = [[[0, 0], [1, 0], [1, 1], [0, 0]]]
        return [deepcopy(partial) for _ in range(8)] + [item(seed, "clear")]

    packet = job.build_packet(
        None,
        NOW,
        seeds,
        find=find,
        classify=lambda *_: prepared(95),
        process=lambda seed, *_: new_result(seed),
    )
    assert len(packet["datasets"]) == 2
    assert all(row["status"] == "UPDATED" for row in packet["state"]["regions"].values())


def test_candidates_keep_diagonally_touching_ponds_separate_and_reject_unknown_edges():
    water = np.zeros((30, 30), dtype=bool)
    water[8:11, 8:11] = True
    water[11:14, 11:14] = True
    valid = np.ones_like(water)
    labels, _, chosen = job.candidate_labels(water, valid)
    assert len(chosen) == 2 and labels[9, 9] != labels[12, 12]
    valid[8, 7] = False
    assert len(job.candidate_labels(water, valid)[2]) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/a.tif",
        "https://evil.example/a.tif",
        "file:///etc/passwd",
        "https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/sentinel-2-c1-l2a/../a.tif",
    ],
)
def test_satellite_assets_cannot_become_arbitrary_fetches(url):
    with pytest.raises(ValueError):
        job.asset_url({"assets": {"green": {"href": url}}}, "green")


def test_atomic_current_pointer_reloads_api_and_retains_the_old_immutable_image(tmp_path, monkeypatch):
    seed_values = store.seeds()
    state = state_for(seed_values)
    store.install_packet({"state": state, "datasets": []}, tmp_path, now=NOW)
    monkeypatch.setattr(api, "LIVE_ROOT", tmp_path)
    before = api.datasets()
    result = new_result(seed_values["pinggang"])
    state["regions"]["pinggang"].update(
        dataset_id=result["data"]["dataset_id"], observed_at=result["data"]["observed_at"], status="UPDATED"
    )
    receipt = store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    after = api.datasets()
    assert before[0]["dataset_id"] == store.SEEDS["pinggang"]
    assert after[0]["dataset_id"] == result["data"]["dataset_id"] and after[0]["automatic_refresh"] is True
    assert receipt["state_sha256"] == store.digest(store.json_bytes(state))
    assert store.load_dataset(store.SEEDS["pinggang"], tmp_path)["observed_at"].startswith("2026-10-10")
    assert len(list((tmp_path / "evidence").glob("check-*.json"))) == 2


@pytest.mark.parametrize(
    "field,value", [("station_id", "other-company-base"), ("visibility", "BASE"), ("water_area_m2", 7)]
)
def test_invalid_scope_or_area_does_not_move_the_current_pointer(tmp_path, field, value):
    seeds = store.seeds()
    state = state_for(seeds)
    store.install_packet({"state": state, "datasets": []}, tmp_path, now=NOW)
    original = (tmp_path / "current.json").read_bytes()
    result = new_result(seeds["pinggang"])
    result["data"][field] = value
    state["regions"]["pinggang"].update(
        dataset_id=result["data"]["dataset_id"], observed_at=result["data"]["observed_at"]
    )
    with pytest.raises(ValueError):
        store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    assert (tmp_path / "current.json").read_bytes() == original


def test_backwards_image_or_stale_check_cannot_replace_a_newer_version(tmp_path):
    seeds = store.seeds()
    state = state_for(seeds)
    result = new_result(seeds["pinggang"])
    state["regions"]["pinggang"].update(
        dataset_id=result["data"]["dataset_id"], observed_at=result["data"]["observed_at"]
    )
    store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    original = (tmp_path / "current.json").read_bytes()
    with pytest.raises(ValueError):
        store.install_packet({"state": state_for(seeds), "datasets": []}, tmp_path, now=NOW)
    stale = deepcopy(state)
    stale["regions"]["pinggang"]["checked_at"] = store.utc_text(NOW - timedelta(days=1))
    with pytest.raises(ValueError):
        store.install_packet({"state": stale, "datasets": []}, tmp_path, now=NOW)
    assert (tmp_path / "current.json").read_bytes() == original


def test_failed_pointer_write_leaves_previous_image_current_and_retry_is_idempotent(tmp_path, monkeypatch):
    seeds = store.seeds()
    state = state_for(seeds)
    store.install_packet({"state": state, "datasets": []}, tmp_path, now=NOW)
    result = new_result(seeds["pinggang"])
    state["regions"]["pinggang"].update(
        dataset_id=result["data"]["dataset_id"], observed_at=result["data"]["observed_at"]
    )
    packet = {"state": state, "datasets": [result]}
    original = store.atomic_json

    def interrupt(*args):
        raise OSError("simulated pointer interruption")

    monkeypatch.setattr(store, "atomic_json", interrupt)
    with pytest.raises(OSError):
        store.install_packet(packet, tmp_path, now=NOW)
    assert store.catalog(tmp_path)[0]["dataset_id"] == store.SEEDS["pinggang"]
    monkeypatch.setattr(store, "atomic_json", original)
    store.install_packet(packet, tmp_path, now=NOW)
    store.install_packet(packet, tmp_path, now=NOW)
    assert store.catalog(tmp_path)[0]["dataset_id"] == result["data"]["dataset_id"]


def test_asset_directory_entries_are_durable_before_current_moves(tmp_path, monkeypatch):
    seed_values = store.seeds()
    state = state_for(seed_values)
    result = new_result(seed_values["pinggang"])
    state["regions"]["pinggang"].update(
        dataset_id=result["data"]["dataset_id"], observed_at=result["data"]["observed_at"]
    )
    synced = []
    original_sync, original_atomic = store.sync_directory, store.atomic_json

    def sync(path):
        synced.append(path)
        original_sync(path)

    def move(path, value):
        assert tmp_path / "datasets" in synced and tmp_path / "evidence" in synced
        original_atomic(path, value)

    monkeypatch.setattr(store, "sync_directory", sync)
    monkeypatch.setattr(store, "atomic_json", move)
    store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    assert synced[-1] == tmp_path


def test_directory_sync_failure_does_not_publish_a_new_pointer(tmp_path, monkeypatch):
    seeds = store.seeds()
    state = state_for(seeds)
    store.install_packet({"state": state, "datasets": []}, tmp_path, now=NOW)
    before = (tmp_path / "current.json").read_bytes()
    result = new_result(seeds["pinggang"])
    state["regions"]["pinggang"].update(
        dataset_id=result["data"]["dataset_id"], observed_at=result["data"]["observed_at"]
    )
    original_sync = store.sync_directory

    def sync(path):
        if path == tmp_path / "datasets":
            raise OSError("simulated directory fsync failure")
        original_sync(path)

    monkeypatch.setattr(store, "sync_directory", sync)
    with pytest.raises(OSError):
        store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    assert (tmp_path / "current.json").read_bytes() == before


def test_a_truncated_band_cannot_be_stretched_into_full_valid_coverage(monkeypatch):
    scene = {
        "collection": job.COLLECTION,
        "properties": {},
        "assets": {
            "green": {
                "raster:bands": [{"nodata": 0, "scale": 0.0001, "offset": -0.1}],
            }
        },
    }
    crs = CRS.from_epsg(32649)
    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            width=10,
            height=10,
            count=1,
            dtype="uint16",
            crs=crs,
            transform=from_origin(500000, 2000200, 20, 20),
            nodata=0,
        ) as writer:
            writer.write(np.full((10, 10), 2000, dtype=np.uint16), 1)
            writer.scales, writer.offsets = (0.0001,), (-0.1,)
        monkeypatch.setattr(job, "asset_url", lambda *_: memory.name)
        with pytest.raises(ValueError, match="does not cover"):
            job.read_band(scene, "green", (499900, 2000000, 500100, 2000200), (10, 10), crs)


@pytest.mark.parametrize("dynamic", [False, True])
@pytest.mark.parametrize("pond_size", [3, 4, 7])
def test_known_water_pixels_run_through_analysis_image_and_atomic_install(
    tmp_path, monkeypatch, dynamic, pond_size
):
    seed_values = store.seeds()
    seed = seed_values["pinggang"]
    if dynamic:
        from huahai_iot import remote_monitoring as monitoring

        station_id = "10000000-0000-0000-0000-000000000001"
        config = monitoring.configure(
            {
                "enabled": True,
                "bbox_wgs84": monitoring.default_bbox(116.4, 39.9),
                "ownership_status": "CONFIRMED",
            },
            None,
            116.4,
            39.9,
            NOW,
        )
        seed_values = store.targets(
            {
                "schema_version": 1,
                "generated_at": store.utc_text(NOW),
                "stations": [
                    {
                        "station_id": station_id,
                        "name": "北京测试基地",
                        "longitude": 116.4,
                        "latitude": 39.9,
                        "remote_monitoring": config,
                    }
                ],
            }
        )
        seed = seed_values[monitoring.job_id(station_id)]
    crs = CRS.from_epsg(32650 if dynamic else 32649)
    west, south, east, north = transform_bounds("EPSG:4326", crs, *seed["bbox_wgs84"], densify_pts=21)
    west, south = np.floor([west / 20, south / 20]).astype(int) * 20 - 40
    east, north = np.ceil([east / 20, north / 20]).astype(int) * 20 + 40
    width, height = int((east - west) / 20), int((north - south) / 20)
    paths = {}
    scene = item(seed, "synthetic-clear") | {"collection": job.COLLECTION, "assets": {}}
    for band, background, wet in [
        ("scl", 4, 4),
        ("blue", 1800, 1300),
        ("green", 1800, 3000),
        ("red", 2000, 1200),
        ("rededge1", 2000, 1300),
        ("nir", 4000, 1200),
        ("swir16", 3000, 1100),
    ]:
        factor = 2 if band in ("green", "red", "nir") else 1
        data = np.full((height * factor, width * factor), background, dtype=np.uint16)
        data[
            (height // 2) * factor : (height // 2 + pond_size) * factor,
            (width // 2) * factor : (width // 2 + pond_size) * factor,
        ] = wet
        paths[band] = tmp_path / (band + ".tif")
        with rasterio.open(
            paths[band],
            "w",
            driver="GTiff",
            width=width * factor,
            height=height * factor,
            count=1,
            dtype="uint16",
            crs=crs,
            transform=from_origin(west, north, 20 / factor, 20 / factor),
            nodata=0,
            compress="deflate",
        ) as target:
            target.write(data, 1)
            target.scales, target.offsets = (0.0001,), (-0.1,)
        scene["assets"][band] = {"raster:bands": [{"nodata": 0, "scale": 0.0001, "offset": -0.1}]}
    monkeypatch.setattr(job, "asset_url", lambda _, band: str(paths[band]))
    packet = job.build_packet(
        None, NOW, seed_values, find=lambda current, *_: [scene] if current is seed else []
    )
    result = packet["datasets"][0]
    value = result["data"]
    assert value["candidate_count"] == 1
    area = pond_size**2 * 400
    assert value["water_area_m2"] == area and value["water_area_mu"] == pytest.approx(area / (2000 / 3))
    assert value["water_quality"]["label"] == "遥感估算、未实测校准"
    quality = value["features"][0]["water_quality"]
    assert (
        quality["chlorophyll"]["status"]
        == {3: "DATA_INSUFFICIENT", 4: "LOW_CONFIDENCE", 7: "ESTIMATED"}[pond_size]
    )
    assert quality["turbidity"]["status"] == "ESTIMATED"
    assert quality["turbidity"]["core_pixels"] == (pond_size * 2 - 2) ** 2
    if pond_size == 7:
        assert quality["chlorophyll"]["value"] == pytest.approx(0.2)
        assert quality["turbidity"]["value"] == pytest.approx(0.02)
    with Image.open(io.BytesIO(base64.b64decode(result["image"]))) as image:
        assert list(image.size) == value["image_size"]
    live = tmp_path / "live"
    live.mkdir()
    store.install_packet(packet, live, now=NOW, expected_targets=seed_values)
    loaded = next(item for item in store.catalog(live) if item["dataset_id"] == value["dataset_id"])
    assert loaded["water_area_mu"] == pytest.approx(area / (2000 / 3))
    if dynamic:
        assert loaded["job_id"] == monitoring.job_id(station_id)
        assert loaded["config_revision"] == 1 and loaded["ownership_status"] == "CONFIRMED"


def test_unmanaged_existing_catalog_entries_are_preserved(tmp_path, monkeypatch):
    seed_root = tmp_path / "seed"
    shutil.copytree(store.SEED_ROOT, seed_root)
    extra = deepcopy(store.seeds()["pinggang"])
    extra.update(dataset_id="additional-area", station_id=None)
    (seed_root / "additional-area.json").write_text(json.dumps(extra))
    monkeypatch.setattr(api, "DATA_ROOT", seed_root)
    monkeypatch.setattr(api, "LIVE_ROOT", tmp_path / "not-installed")
    assert {row["dataset_id"] for row in api.datasets()} == set(store.SEEDS.values()) | {"additional-area"}


@pytest.mark.parametrize("pixel_m", [10, 20])
def test_native_ten_metre_reader_never_upsamples_a_coarser_band(tmp_path, monkeypatch, pixel_m):
    path = tmp_path / "native-red.tif"
    raw = np.arange(100, dtype=np.uint16).reshape(10, 10) + 1100
    crs = CRS.from_epsg(32649)
    transform = from_origin(500000, 2000200, pixel_m, pixel_m)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="uint16",
        crs=crs,
        transform=transform,
        nodata=0,
    ) as writer:
        writer.write(raw, 1)
        writer.scales, writer.offsets = (0.0001,), (-0.1,)
    scene = {
        "collection": job.COLLECTION,
        "properties": {},
        "assets": {"red": {"raster:bands": [{"nodata": 0, "scale": 0.0001, "offset": -0.1}]}},
    }
    monkeypatch.setattr(job, "asset_url", lambda *_: str(path))
    extent = (500000, 2000200 - 10 * pixel_m, 500000 + 10 * pixel_m, 2000200)
    if pixel_m == 20:
        with pytest.raises(ValueError, match="unresampled native"):
            job.read_band(scene, "red", extent, (20, 20), crs, native_pixel_m=10)
    else:
        valid, data = job.read_band(scene, "red", extent, (10, 10), crs, native_pixel_m=10)
        assert valid.all() and data.shape == (10, 10)
        np.testing.assert_allclose(data, raw.astype(np.float32) * 0.0001 - 0.1, atol=1e-7)
        with pytest.raises(ValueError, match="unresampled native"):
            job.read_band(scene, "red", extent, (20, 20), crs, native_pixel_m=10)
