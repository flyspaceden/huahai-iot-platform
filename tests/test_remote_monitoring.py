import base64
import io
import runpy
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from PIL import Image
from test_remote_sensing_refresh import item, prepared

from huahai_iot import remote_monitoring as monitoring
from huahai_iot import remote_sensing_refresh as job
from huahai_iot import remote_sensing_store as store

NOW = datetime(2026, 10, 15, 3, tzinfo=UTC)
STATION = "10000000-0000-0000-0000-000000000001"


def request(status="UNCONFIRMED"):
    return {"enabled": True, "bbox_wgs84": monitoring.default_bbox(111.9, 21.73), "ownership_status": status}


def registry(revision=1, status="UNCONFIRMED", enabled=True):
    config = monitoring.configure(request(status), None, 111.9, 21.73, NOW)
    config.update(revision=revision, enabled=enabled)
    return {
        "schema_version": 1,
        "generated_at": store.utc_text(NOW),
        "stations": [
            {
                "station_id": STATION,
                "name": "新基地",
                "longitude": 111.9,
                "latitude": 21.73,
                "remote_monitoring": config,
            }
        ],
    }


def dynamic_result(seed):
    value = deepcopy(seed)
    ident = seed["job_id"] + f"-r{seed['config_revision']}-20261014-abcdef12"
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "blue").save(image, "WEBP")
    value.update(
        dataset_id=ident,
        observed_at="2026-10-14T03:20:00Z",
        image_file=ident + ".webp",
        image_size=[10, 10],
        valid_area_pct=95,
        image_sha256=store.digest(image.getvalue()),
    )
    value["method"]["source_item"] = "test-scene"
    value["version"] = store.digest(store.json_bytes(value))[:16]
    return {
        "data": value,
        "image": base64.b64encode(image.getvalue()).decode(),
        "evidence": {"source": {"id": "test-scene"}},
    }


@pytest.mark.parametrize("fault", ["wrong_revision_id", "wrong_job", "noncanonical_id"])
def test_hashed_valid_webp_with_invalid_dynamic_identity_never_moves_pointer(tmp_path, fault):
    ident = monitoring.job_id(STATION)
    targets = {ident: store.targets(registry())[ident]}
    live = tmp_path / "live"
    live.mkdir()
    pending = job.build_packet(None, NOW, targets, find=lambda *_: [])
    store.install_packet(pending, live, now=NOW, expected_targets=targets)
    before = (live / "current.json").read_bytes()
    packet = job.build_packet(
        None,
        NOW,
        targets,
        find=lambda seed, *_: [item(seed)],
        classify=lambda *_: prepared(95),
        process=lambda seed, *_: dynamic_result(seed),
    )
    value = packet["datasets"][0]["data"]
    if fault == "wrong_job":
        value["job_id"] = monitoring.job_id(str(uuid4()))
    else:
        value["dataset_id"] = ident + (
            "-r999-20261014-abcdef12" if fault == "wrong_revision_id" else "-20261014-abcdef12"
        )
        value["image_file"] = value["dataset_id"] + ".webp"
        packet["state"]["regions"][ident]["dataset_id"] = value["dataset_id"]
    value.pop("version")
    value["version"] = store.digest(store.json_bytes(value))[:16]
    with pytest.raises(ValueError, match="identity differs|version differs"):
        store.install_packet(packet, live, now=NOW, expected_targets=targets)
    assert (live / "current.json").read_bytes() == before


def test_request_requires_bounded_scope_with_the_selected_location_and_server_confirmation():
    config = monitoring.configure(request(), None, 111.9, 21.73, NOW, can_confirm=False)
    assert config["revision"] == 1
    assert monitoring.configure(request(), config, 111.9, 21.73, NOW + timedelta(hours=1)) == config
    for invalid in [
        {},
        None,
        {**request(), "bbox_wgs84": [111, 20, 113, 23]},
        {**request(), "bbox_wgs84": [111.8, float("nan"), 111.9, 22]},
    ]:
        with pytest.raises(ValueError):
            monitoring.configure(invalid, config, 111.9, 21.73, NOW)
    with pytest.raises(ValueError, match="OUTSIDE_RANGE"):
        monitoring.configure(request(), None, 112, 22, NOW)
    with pytest.raises(ValueError, match="CONFIRMATION_FORBIDDEN"):
        monitoring.configure(request("CONFIRMED"), config, 111.9, 21.73, NOW, can_confirm=False)
    confirmed = monitoring.configure(request("CONFIRMED"), config, 111.9, 21.73, NOW)
    assert confirmed["revision"] == 2
    assert (
        monitoring.configure(request("CONFIRMED"), confirmed, 111.9, 21.73, NOW, can_confirm=False)
        == confirmed
    )
    changed = request("CONFIRMED")
    changed["bbox_wgs84"][0] -= 0.001
    with pytest.raises(ValueError, match="CONFIRMATION_FORBIDDEN"):
        monitoring.configure(changed, confirmed, 111.9, 21.73, NOW, can_confirm=False)


def test_new_base_is_queued_then_follows_its_own_five_day_clock_and_revision():
    targets = store.targets(registry())
    ident = monitoring.job_id(STATION)
    pending = job.build_packet(None, NOW, targets, find=lambda *_: [])
    row = pending["state"]["regions"][ident]
    assert row["dataset_id"] is None and row["observed_at"] is None and row["config_revision"] == 1
    assert store.validate_state(pending["state"]) == pending["state"]
    assert (
        job.build_packet(
            pending["state"], NOW + timedelta(minutes=5), targets, find=lambda *_: pytest.fail("not due")
        )
        is None
    )
    calls = []
    revised = store.targets(registry(revision=2))
    next_packet = job.build_packet(
        pending["state"],
        NOW + timedelta(minutes=5),
        revised,
        find=lambda seed, *_: calls.append(seed.get("job_id")) or [],
    )
    assert calls == [ident] and next_packet["state"]["regions"][ident]["config_revision"] == 2
    assert next_packet["state"]["regions"][ident]["next_check_at"].startswith("2026-10-20")


def test_registry_override_does_not_reuse_the_temporary_regional_sample_and_disabled_job_is_removed():
    value = registry()
    value["stations"][0]["station_id"] = store.seeds()["pinggang"]["station_id"]
    targets = store.targets(value)
    assert "pinggang" not in targets and "maoming" in targets
    value["stations"][0]["remote_monitoring"]["enabled"] = False
    assert list(store.targets(value)) == ["maoming"]
    first = job.build_packet(None, NOW, store.targets(registry()), find=lambda *_: [])
    removed = job.build_packet(
        first["state"],
        NOW + timedelta(minutes=5),
        store.targets(registry(enabled=False)),
        find=lambda *_: pytest.fail("not due"),
    )
    assert monitoring.job_id(STATION) not in removed["state"]["regions"]


def test_pending_state_publishes_atomically_and_stale_or_disabled_scope_is_rejected(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    targets = store.targets(registry())
    packet = job.build_packet(None, NOW, targets, find=lambda *_: [])
    receipt = store.install_packet(packet, live, now=NOW, expected_targets=targets)
    before = (live / "current.json").read_bytes()
    assert receipt["status"] == "PUBLISHED" and len(store.catalog(live)) == 2
    with pytest.raises(ValueError, match="Stale monitoring"):
        store.install_packet(packet, live, now=NOW, expected_targets=store.targets(registry(revision=2)))
    with pytest.raises(ValueError):
        store.install_packet(packet, live, now=NOW, expected_targets=store.targets(registry(enabled=False)))
    assert (live / "current.json").read_bytes() == before


def test_many_new_bases_are_bounded_without_losing_queued_work():
    value = registry()
    for _ in range(10):
        row = deepcopy(value["stations"][0])
        row["station_id"] = str(uuid4())
        value["stations"].append(row)
    targets = store.targets(value)
    first = job.build_packet(None, NOW, targets, find=lambda *_: [])
    assert len(first["state"]["regions"]) == 8
    calls = []
    second = job.build_packet(
        first["state"],
        NOW + timedelta(minutes=5),
        targets,
        find=lambda seed, *_: calls.append(seed["job_id"]) or [],
    )
    assert len(calls) == 5 and len(second["state"]["regions"]) == 13


def test_ninth_changed_revision_is_pruned_before_budget_and_cannot_deadlock_publication(tmp_path):
    value = registry()
    for _ in range(8):
        station = deepcopy(value["stations"][0])
        station["station_id"] = str(uuid4())
        value["stations"].append(station)
    targets = {key: seed for key, seed in store.targets(value).items() if key.startswith("base-")}
    live = tmp_path / "live"
    live.mkdir()
    first = job.build_packet(None, NOW, targets, find=lambda *_: [])
    store.install_packet(first, live, now=NOW, expected_targets=targets)
    second = job.build_packet(first["state"], NOW + timedelta(minutes=5), targets, find=lambda *_: [])
    store.install_packet(second, live, now=NOW + timedelta(minutes=5), expected_targets=targets)
    tail = value["stations"][-1]
    tail["remote_monitoring"]["revision"] = 2
    revised = {key: seed for key, seed in store.targets(value).items() if key.startswith("base-")}
    later = NOW + timedelta(days=6)
    packet = job.build_packet(second["state"], later, revised, find=lambda *_: [])
    assert (
        len(packet["checks"]) == 8 and monitoring.job_id(tail["station_id"]) not in packet["state"]["regions"]
    )
    store.install_packet(packet, live, now=later, expected_targets=revised)
    final = job.build_packet(packet["state"], later + timedelta(minutes=5), revised, find=lambda *_: [])
    assert len(final["checks"]) == 1
    store.install_packet(final, live, now=later + timedelta(minutes=5), expected_targets=revised)
    assert store.load_state(live)["regions"][monitoring.job_id(tail["station_id"])]["config_revision"] == 2


def test_publication_cannot_omit_an_unchanged_existing_job(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    targets = store.targets(registry())
    packet = job.build_packet(None, NOW, targets, find=lambda *_: [])
    store.install_packet(packet, live, now=NOW, expected_targets=targets)
    before = (live / "current.json").read_bytes()
    omitted = deepcopy(packet)
    omitted["state"]["schema_version"] = 2
    omitted["state"]["regions"] = {}
    omitted["checks"] = []
    with pytest.raises(ValueError, match="cannot be omitted"):
        store.install_packet(omitted, live, now=NOW, expected_targets=targets)
    assert (live / "current.json").read_bytes() == before


def test_renaming_a_station_does_not_change_immutable_analysis_inputs():
    before = registry()
    after = deepcopy(before)
    after["stations"][0]["name"] = "新的基地名称"
    key = monitoring.job_id(STATION)
    assert store.targets(before)[key] == store.targets(after)[key]


def test_sync_recovers_authoritative_heads_after_lost_ack_then_advances_new_jobs(tmp_path, monkeypatch):
    value = registry()
    for index in range(2, 9):
        row = deepcopy(value["stations"][0])
        row["station_id"] = f"10000000-0000-0000-0000-{index:012d}"
        value["stations"].append(row)
    targets = {k: v for k, v in store.targets(value).items() if k.startswith("base-")}
    authoritative = tmp_path / "iot"
    authoritative.mkdir()
    first = job.build_packet(
        None,
        NOW,
        targets,
        find=lambda seed, *_: [item(seed)],
        classify=lambda *_: prepared(95),
        process=lambda seed, *_: dynamic_result(seed),
    )
    store.install_packet(first, authoritative, now=NOW, expected_targets=targets)
    edge = tmp_path / "edge"
    edge.mkdir()
    earlier = deepcopy(value["stations"][0])
    earlier["station_id"] = "00000000-0000-0000-0000-000000000001"
    value["stations"].insert(0, earlier)
    live_targets = store.targets(value)
    original_load = store.load_state
    monkeypatch.setattr(store, "LIVE_ROOT", edge)
    publisher = runpy.run_path(str(Path(__file__).parents[1] / "deploy/remote-sensing/publish.py"))
    monkeypatch.setattr(sys, "argv", ["publish.py", "--sync"])
    monkeypatch.setattr(publisher["os"], "geteuid", lambda: 0)
    monkeypatch.setattr(
        publisher["subprocess"],
        "run",
        lambda *a, **kw: SimpleNamespace(
            stdout=store.json_bytes({"registry": value, "state": store.load_state(authoritative), "pond_catalogs": {}})
        ),
    )
    # load_state的默认参数绑定正式常量，显式替换入口来模拟网站侧。
    monkeypatch.setattr(store, "load_state", lambda root=edge: original_load(root))
    publisher["main"]()
    assert original_load(edge) == original_load(authoritative)
    packet = job.build_packet(
        original_load(edge), NOW + timedelta(minutes=5), live_targets, find=lambda *_: []
    )
    store.install_packet(packet, authoritative, now=NOW + timedelta(minutes=5), expected_targets=live_targets)
    state = original_load(authoritative)
    assert monitoring.job_id(earlier["station_id"]) in state["regions"]
    assert all(
        state["regions"][key]["dataset_id"] == first["state"]["regions"][key]["dataset_id"] for key in targets
    )
