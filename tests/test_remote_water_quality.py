import base64
import io
from copy import deepcopy

import numpy as np
import pytest
from PIL import Image
from test_remote_sensing_refresh import NOW, item, state_for

from huahai_iot import remote_sensing_refresh as job
from huahai_iot import remote_sensing_store as store


def fixture(size=7):
    labels = np.zeros((15, 15), dtype=np.int32)
    labels[3 : 3 + size, 3 : 3 + size] = 1
    valid = np.ones_like(labels, dtype=bool)
    red = np.full(labels.shape, 0.02, dtype=np.float32)
    edge = np.full(labels.shape, 0.03, dtype=np.float32)
    return labels, valid, red, edge, valid.copy()


def run(values):
    labels, valid, red, edge, edge_valid = values
    return job.screen_water_quality(labels, [1], valid, red, edge, edge_valid)[1]


def test_core_medians_use_real_reflectance_exclude_shore_and_are_not_concentrations():
    values = fixture()
    values[2][3, 3:10] = 0.8
    values[3][3, 3:10] = 0.001
    result = run(values)
    assert result["core_pixels"] == 25
    assert result["chlorophyll"] == {"status": "ESTIMATED", "value": 0.2, "valid_pixels": 25, "reason": None}
    assert result["turbidity"] == {"status": "ESTIMATED", "value": 0.02, "valid_pixels": 25, "reason": None}
    assert store.WATER_QUALITY_POLICY["label"] == "遥感估算、未实测校准"
    assert "concentration" not in result


def test_small_candidate_never_gets_a_value_and_zero_ndci_is_a_valid_estimate():
    result = run(fixture(3))
    assert result["core_pixels"] == 1
    assert all(
        result[key]["status"] == "DATA_INSUFFICIENT" and result[key]["value"] is None
        for key in ["chlorophyll", "turbidity"]
    )
    values = fixture()
    values[3][:] = values[2]
    result = run(values)
    assert result["chlorophyll"]["value"] == 0 and result["chlorophyll"]["status"] == "ESTIMATED"


def test_invalid_rededge_does_not_fabricate_chlorophyll_or_remove_valid_red_proxy():
    values = fixture()
    values[4][4:9, 4:9] = False
    result = run(values)
    assert result["chlorophyll"]["status"] == "DATA_INSUFFICIENT"
    assert result["chlorophyll"]["value"] is None and result["chlorophyll"]["valid_pixels"] == 0
    assert result["turbidity"]["status"] == "ESTIMATED"


@pytest.mark.parametrize("bad", [0.0, -0.1, float("nan"), float("inf"), 1.1, 1e-9])
def test_invalid_or_noise_level_reflectance_is_data_insufficient(bad):
    values = fixture()
    values[2][:] = bad
    result = run(values)
    assert result["chlorophyll"]["value"] is None and result["turbidity"]["value"] is None


def test_sample_coverage_needs_eighty_percent_as_well_as_nine_pixels():
    values = fixture()
    values[4][4:6, 4:9] = False
    result = run(values)
    assert result["chlorophyll"]["valid_pixels"] == 15
    assert result["chlorophyll"]["status"] == "DATA_INSUFFICIENT"
    values[4][4:5, 4:9] = True
    assert run(values)["chlorophyll"]["status"] == "ESTIMATED"


def test_required_rededge_fetch_failure_preserves_images_and_retries_without_insufficient_publication(
    monkeypatch,
):
    labels, valid, _, _, _ = fixture()
    bands = {}
    for name, background, water in [
        ("blue", 0.05, 0.02),
        ("green", 0.04, 0.08),
        ("red", 0.08, 0.02),
        ("nir", 0.15, 0.015),
        ("swir16", 0.12, 0.005),
    ]:
        bands[name] = np.where(labels == 1, water, background).astype(np.float32)

    def read(scene, name, *args):
        if name == "rededge1":
            raise OSError("provider unavailable")
        return valid, bands[name]

    monkeypatch.setattr(job, "read_band", read)
    seeds = store.seeds()
    packet = job.build_packet(
        None,
        NOW,
        seeds,
        find=lambda seed, *_: [item(seed) | {"collection": job.COLLECTION}],
        classify=lambda *_: (labels, None, None, None, valid, valid),
    )
    assert packet["datasets"] == []
    for region, row in packet["state"]["regions"].items():
        assert row["status"] == "FAILED" and row["dataset_id"] == seeds[region]["dataset_id"]
        assert row["error_type"] == "OSError" and store.timestamp(row["next_check_at"]).day == 16


def dataset():
    value = deepcopy(store.seeds()["pinggang"])
    value["features"] = value["features"][:1]
    feature = value["features"][0]
    feature["water_quality"] = run(fixture(3))
    value["candidate_count"] = 1
    value["water_area_m2"] = feature["area_m2"]
    value["water_area_mu"] = feature["area_mu"]
    value["water_quality"] = deepcopy(store.WATER_QUALITY_POLICY)
    return value


def test_root_validation_rejects_forged_numbers_pixel_counts_and_unlabelled_results():
    original = dataset()
    store.validate_water_quality(original)
    mutations = [
        lambda v: v["water_quality"].update(label="已校准"),
        lambda v: v["features"][0]["water_quality"].update(core_pixels=100000),
        lambda v: v["features"][0]["water_quality"]["chlorophyll"].update(value=1),
        lambda v: v["features"][0]["water_quality"]["chlorophyll"].update(valid_pixels=True),
        lambda v: v.pop("water_quality"),
        lambda v: v["features"][0].pop("water_quality"),
    ]
    for mutate in mutations:
        value = deepcopy(original)
        mutate(value)
        with pytest.raises(ValueError):
            store.validate_water_quality(value)


def test_root_validates_positive_estimates_and_rejects_nonfinite_or_out_of_range_values():
    original = dataset()
    original["features"][0]["area_m2"] = 19600
    original["features"][0]["water_quality"] = run(fixture())
    store.validate_water_quality(original)
    for name, bad in [
        ("chlorophyll", float("nan")),
        ("chlorophyll", 1.01),
        ("turbidity", -0.1),
        ("turbidity", True),
    ]:
        value = deepcopy(original)
        value["features"][0]["water_quality"][name]["value"] = bad
        with pytest.raises(ValueError):
            store.validate_water_quality(value)


def enrichment(monkeypatch, region="pinggang"):
    seed = store.seeds()[region]
    analyzed = deepcopy(seed)
    analyzed.update(
        dataset_id=seed["dataset_id"] + "-abcdef01",
        image_file=seed["dataset_id"] + "-abcdef01.webp",
        water_quality=deepcopy(store.WATER_QUALITY_POLICY),
    )
    for feature in analyzed["features"]:
        feature["water_quality"] = run(fixture(3))
    analyzed["method"].update(
        source_item=seed["method"].get("source_item", "real-scene"),
        source_collection=job.COLLECTION,
        water_quality="spectral screening",
    )
    monkeypatch.setattr(
        job,
        "analyze",
        lambda *_: {"data": analyzed, "evidence": {"source": {"id": analyzed["method"]["source_item"]}}},
    )
    return seed, job.enrich_existing(seed, {})


@pytest.mark.parametrize("region", ["pinggang", "maoming"])
def test_first_enrichment_preserves_protected_image_and_every_old_feature_and_is_idempotent(
    tmp_path, monkeypatch, region
):
    seed, result = enrichment(monkeypatch, region)
    image = (store.SEED_ROOT / seed["image_file"]).read_bytes()
    assert base64.b64decode(result["image"]) == image
    assert [{k: v for k, v in f.items() if k != "water_quality"} for f in result["data"]["features"]] == seed[
        "features"
    ]
    state = state_for(store.seeds())
    state["regions"][region]["dataset_id"] = result["data"]["dataset_id"]
    packet = {"state": state, "datasets": [result]}
    store.install_packet(packet, tmp_path, now=NOW)
    store.install_packet(packet, tmp_path, now=NOW)
    assert (
        next(v for v in store.catalog(tmp_path) if v["dataset_id"].startswith(region))["candidate_count"]
        == seed["candidate_count"]
    )
    changed = deepcopy(seed)
    changed["features"][0]["label"] = "changed"
    with pytest.raises(ValueError, match="protected original"):
        job.enrich_existing(changed, {})


@pytest.mark.parametrize("mutation", ["image", "feature", "version", "summary"])
def test_root_rejects_self_consistent_enrichment_that_changes_trusted_baseline(
    tmp_path, monkeypatch, mutation
):
    seed, result = enrichment(monkeypatch)
    state = state_for(store.seeds())
    store.install_packet({"state": state, "datasets": []}, tmp_path, now=NOW)
    before = (tmp_path / "current.json").read_bytes()
    value = result["data"]
    if mutation == "image":
        image = io.BytesIO()
        Image.new("RGB", tuple(seed["image_size"]), "black").save(image, "WEBP")
        result["image"] = base64.b64encode(image.getvalue()).decode()
        value["image_sha256"] = store.digest(image.getvalue())
    elif mutation == "feature":
        value["features"][0]["label"] = "changed"
    elif mutation == "version":
        result["evidence"]["previous_version"] = "wrong"
    else:
        value["conclusions"] = ["changed"]
    value["version"] = store.digest(store.json_bytes({k: v for k, v in value.items() if k != "version"}))[:16]
    state["regions"]["pinggang"]["dataset_id"] = value["dataset_id"]
    with pytest.raises(ValueError, match="baseline differs"):
        store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    assert (tmp_path / "current.json").read_bytes() == before
    assert not (tmp_path / "datasets").exists()


def test_existing_maoming_source_identity_cannot_be_changed_even_with_resigned_evidence(
    tmp_path, monkeypatch
):
    _, result = enrichment(monkeypatch, "maoming")
    value = result["data"]
    value["method"]["source_item"] = "different-source"
    result["evidence"]["source"]["id"] = "different-source"
    value["version"] = store.digest(store.json_bytes({k: v for k, v in value.items() if k != "version"}))[:16]
    state = state_for(store.seeds())
    state["regions"]["maoming"]["dataset_id"] = value["dataset_id"]
    with pytest.raises(ValueError, match="baseline differs"):
        store.install_packet({"state": state, "datasets": [result]}, tmp_path, now=NOW)
    assert not (tmp_path / "current.json").exists() and not (tmp_path / "datasets").exists()
