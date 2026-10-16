from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import numpy as np
import pytest
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

from huahai_iot import pond_analysis as analysis
from huahai_iot import pond_catalog as ponds
from huahai_iot import remote_sensing_refresh as refresh
from huahai_iot import remote_sensing_store as store

NOW = datetime(2026, 10, 16, 12, tzinfo=UTC)


def signed(entry):
    value = entry["data"]
    value.pop("version", None)
    value["version"] = store.digest(store.json_bytes(value))[:16]
    return entry


def root(tmp_path):
    for name in ("datasets", "evidence"):
        (tmp_path / name).mkdir()
    return tmp_path


def target(entry, manual=()):
    region = store.dataset_region(entry["data"]["dataset_id"])
    return {region: store.seeds()[region] | {"manual_ponds": list(manual)}}


def test_matching_keeps_identity_with_water_level_change_but_not_adjacent_pond(pond_entry):
    p = pond_entry()["data"]["ponds"][0]
    seed = {"_previous_ponds": [p], "_scope_key": "pinggang", "_observed_at": "2026-10-15T03:00:00Z"}
    moved = deepcopy(p["boundary"])
    for point in moved["coordinates"][0]:
        point[0] += 0.00005
    next_door = deepcopy(p["boundary"])
    for point in next_door["coordinates"][0]:
        point[0] += 0.0011
    result = analysis.reconcile(
        seed,
        [
            {"label": "same", "source": "SATELLITE10", "boundary": moved},
            {"label": "next", "source": "SATELLITE10", "boundary": next_door},
        ],
    )
    assert len(result) == 2
    assert result[0]["pond_id"] == p["pond_id"] and result[0]["boundary"] == p["boundary"]


@pytest.mark.parametrize("tamper", ["downgrade", "move", "alias", "omit", "source", "input_hash"])
def test_root_rejects_confirmed_boundary_tampering_before_pointer_change(
    tmp_path, pond_entry, pond_packet, tamper
):
    initial = pond_entry()
    p = initial["data"]["ponds"][0]
    manual = [
        {k: p[k] for k in ("pond_id", "label", "boundary")}
        | {"source": "SATELLITE_CONFIRMED", "created_by": str(uuid4()), "created_at": "2026-10-14T02:00:00Z"}
    ]
    first = pond_entry(manual=manual)
    previous = pond_packet(first)
    root(tmp_path)
    store.install_packet(previous, tmp_path, now=NOW, expected_targets=target(first, manual))
    before = (tmp_path / "current.json").read_bytes()
    next_entry = pond_entry(day="2026-10-15", previous=first["data"]["ponds"][0], manual=manual)
    entry = next_entry["data"]["ponds"][0]
    if tamper == "downgrade":
        entry["verification"] = "UNVERIFIED"
    if tamper == "move":
        entry["boundary"]["coordinates"][0][0][0] += 0.0001
    if tamper == "alias":
        entry["superseded_by"] = entry["pond_id"]
    if tamper == "omit":
        next_entry["data"]["ponds"] = []
    if tamper == "source":
        entry["source"] = "SATELLITE10"
    if tamper == "input_hash":
        next_entry["data"]["pond_inputs_hash"] = "0" * 64
    signed(next_entry)
    with pytest.raises(ValueError):
        store.install_packet(
            pond_packet(next_entry, previous["state"]),
            tmp_path,
            now=NOW,
            expected_targets=target(first, manual),
        )
    assert (tmp_path / "current.json").read_bytes() == before


def test_worker_preview_extent_cannot_expand_company_monitoring_scope(tmp_path, pond_entry, pond_packet):
    entry = pond_entry()
    seed = target(entry)
    entry["data"]["image_bbox_wgs84"][2] += 0.005
    for point in entry["data"]["ponds"][0]["boundary"]["coordinates"][0]:
        point[0] += 0.1
    root(tmp_path)
    with pytest.raises(ValueError):
        store.install_packet(pond_packet(signed(entry)), tmp_path, now=NOW, expected_targets=seed)
    assert not (tmp_path / "current.json").exists()


def test_every_published_period_is_retained_and_missing_period_is_null(tmp_path, pond_entry, pond_packet):
    first = pond_entry()
    packet = pond_packet(first)
    root(tmp_path)
    store.install_packet(packet, tmp_path, now=NOW, expected_targets=target(first))
    second = pond_entry(day="2026-10-15", previous=first["data"]["ponds"][0])
    p = second["data"]["ponds"][0]
    p["last_observed_at"] = first["data"]["observed_at"]
    p["observation"].update(
        status="NOT_EFFECTIVELY_OBSERVED", water_area_m2=None, water_quality=None, reason="NO_RELIABLE_WATER"
    )
    next_packet = pond_packet(signed(second), packet["state"])
    store.install_packet(next_packet, tmp_path, now=NOW, expected_targets=target(first))
    for entry in (first, second):
        assert (tmp_path / "datasets" / entry["data"]["image_file"]).is_file()
        assert (tmp_path / "history" / (entry["data"]["dataset_id"] + ".json")).is_file()
    bad = deepcopy(next_packet)
    bad["state"]["regions"]["pinggang"].pop("history_head")
    with pytest.raises(ValueError):
        store.install_packet(bad, tmp_path, now=NOW, expected_targets=target(first))
    assert store.load_state(tmp_path)["regions"]["pinggang"]["dataset_id"] == second["data"]["dataset_id"]


def test_native_ten_metre_auxiliary_discovers_small_water_without_changing_primary_statistics():
    transform = from_origin(590000, 2410000, 20, 20)
    crs = CRS.from_epsg(32649)
    extent = (590000, 2409600, 590400, 2410000)
    bbox = list(transform_bounds(crs, "EPSG:4326", *extent))
    dry = np.full((40, 40), 0.3, np.float32)
    native = {"green": dry.copy(), "red": np.full_like(dry, 0.12), "nir": dry.copy()}
    native["green"][12:15, 12:15] = 0.08
    native["red"][12:15, 12:15] = 0.02
    native["nir"][12:15, 12:15] = 0.01
    coarse = np.ones((20, 20), dtype=bool)
    result = analysis.catalogue(
        {"bbox_wgs84": bbox, "_previous_ponds": [], "_scope_key": "pinggang", "_region": "pinggang"},
        {"properties": {"datetime": "2026-10-14T03:00:00Z"}},
        [],
        transform=transform,
        crs=crs,
        valid=coarse,
        water=~coarse,
        native=native,
        native_valid=np.ones((40, 40), dtype=bool),
        red=np.full((20, 20), 0.02),
        rededge=np.full((20, 20), 0.03),
        rededge_valid=coarse,
        ratio=refresh.ratio,
        screen_metric=refresh.screen_water_metric,
    )
    assert len(result) == 1 and result[0]["source"] == "SATELLITE10"
    assert result[0]["observation"]["water_area_m2"] == 900
    assert result[0]["observation"]["water_quality"]["turbidity"]["status"] == "DATA_INSUFFICIENT"
    # 历史塘下一期漏检，边界及ID保留，面积和水质不能沿用。
    native["nir"][:] = 0.3
    next_seed = {
        "bbox_wgs84": bbox,
        "_previous_ponds": result,
        "_scope_key": "pinggang",
        "_region": "pinggang",
    }
    next_result = analysis.catalogue(
        next_seed,
        {"properties": {"datetime": "2026-10-15T03:00:00Z"}},
        [],
        transform=transform,
        crs=crs,
        valid=coarse,
        water=~coarse,
        native=native,
        native_valid=np.ones((40, 40), dtype=bool),
        red=np.full((20, 20), 0.02),
        rededge=np.full((20, 20), 0.03),
        rededge_valid=coarse,
        ratio=refresh.ratio,
        screen_metric=refresh.screen_water_metric,
    )
    assert next_result[0]["pond_id"] == result[0]["pond_id"]
    assert next_result[0]["observation"]["status"] == "NOT_EFFECTIVELY_OBSERVED"
    assert next_result[0]["observation"]["water_quality"] is None
    assert next_result[0]["last_observed_at"] == result[0]["last_observed_at"]


@pytest.mark.parametrize("change", ["bowtie", "outside", "nonfinite"])
def test_manual_polygon_rejects_crossing_out_of_scope_and_invalid_numbers(pond_entry, change):
    entry = pond_entry()
    boundary = entry["data"]["ponds"][0]["boundary"]
    if change == "bowtie":
        boundary["coordinates"][0][1:3] = boundary["coordinates"][0][1:3][::-1]
    if change == "outside":
        boundary["coordinates"][0][1][0] = 112
    if change == "nonfinite":
        boundary["coordinates"][0][1][0] = float("nan")
    with pytest.raises(ValueError):
        ponds.validate_drawing(boundary, entry["data"]["bbox_wgs84"])


def test_approved_archive_cannot_be_the_current_dataset_or_poison_immutable_index(
    tmp_path, pond_entry, pond_packet
):
    entry = pond_entry()
    packet = pond_packet(entry)
    root(tmp_path)
    packet["datasets"] = []
    packet["archives"] = [entry]
    approval = {entry["data"]["dataset_id"]: store.digest(store.json_bytes(entry))}
    with pytest.raises(ValueError, match="current dataset"):
        store.install_packet(
            packet, tmp_path, now=NOW, expected_targets=target(entry), approved_archives=approval
        )
    assert not (tmp_path / "current.json").exists()
    assert list((tmp_path / "datasets").iterdir()) == []
    assert not (tmp_path / "history-index").exists()


def test_root_archives_remote_change_notes_and_exact_same_scene_replay(tmp_path, pond_entry, pond_packet):
    first = pond_entry()
    a = pond_packet(first)
    root(tmp_path)
    store.install_packet(a, tmp_path, now=NOW, expected_targets=target(first))
    second = pond_entry(day="2026-10-15", previous=first["data"]["ponds"][0])
    second["data"]["ponds"][0]["observation"]["water_quality"]["turbidity"]["value"] = 0.06
    b = pond_packet(signed(second), a["state"])
    store.install_packet(b, tmp_path, now=NOW, expected_targets=target(first))
    ident = second["data"]["dataset_id"]
    saved = (tmp_path / "history" / (ident + ".json")).read_bytes()
    notes = store.read_json(tmp_path / "history" / (ident + ".json"))["ponds"][0]["risk_notes"]
    assert any("红光反射率较上期升高" in n and "不是国标超标结论" in n for n in notes)
    store.install_packet(b, tmp_path, now=NOW, expected_targets=target(first))
    assert (tmp_path / "history" / (ident + ".json")).read_bytes() == saved


def test_due_batch_does_not_touch_another_base_or_load_its_catalog(pond_entry, pond_packet):
    first = pond_entry()
    second = pond_entry("maoming")
    previous = pond_packet(second, pond_packet(first)["state"])["state"]
    seeds = store.targets()
    seeds["pinggang"]["_ready_for_processing"] = False
    seeds["maoming"]["_ready_for_processing"] = True
    from datetime import timedelta

    seen = []
    result = refresh.build_packet(
        previous, NOW + timedelta(days=6), seeds, find=lambda seed, *_: seen.append(seed["dataset_id"]) or []
    )
    assert result["state"]["regions"]["pinggang"] == previous["regions"]["pinggang"]
    assert result["state"]["regions"]["maoming"]["status"] == "NO_NEW_IMAGE"
    assert len(result["checks"]) == 1 and len(seen) == 1 and not result["datasets"]
