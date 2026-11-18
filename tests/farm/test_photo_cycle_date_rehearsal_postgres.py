"""日期冲突的真实多轮照片回归；只使用显式临时库及随机UUID公司。"""

from uuid import uuid4

import pytest
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401
from test_stock_summary_rehearsal_postgres import rehearsal_dsns


@pytest.fixture
def photo_cycle_scene(request):
    rehearsal_dsns()
    return request.getfixturevalue("isolated_scene")


def geometry(post, unit):
    post(
        "/units/" + unit + "/geometry-versions",
        {
            "expected_version": 1,
            "coordinate_system": "WGS84",
            "accuracy_m": "1",
            "source": "日期冲突照片独立合成范围",
            "valid_from": "2026-01-01T00:00:00Z",
            "polygon": [[120, 30], [120.002, 30], [120.002, 30.002], [120, 30.002], [120, 30]],
        },
        200,
    )


def create_photo(photo, at, **extra):
    return photo(at, latitude=30.001, longitude=120.001, coordinate_system="WGS84", accuracy_m="1", **extra)


def read(client, base, identifier):
    response = client.get(base + "/photos/" + identifier)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def correct(post, identifier, version, body, at):
    return post(
        "/records/" + identifier + "/corrections",
        {
            "expected_version": version,
            "reason": "核对首放实际日期，保留现场照片",
            "production": {**body, "client_command_id": str(uuid4()), "occurred_at": at},
        },
        200,
    )


def unchanged_assignment(before, after):
    fields = [
        "current_assignment_id",
        "assignment_version",
        "unit_id",
        "cycle_id",
        "assignment_state",
        "method",
        "current_capture_date_id",
        "date_version",
        "capture_local_date",
        "time_zone",
        "category_code",
        "current_version",
        "batch_contexts",
    ]
    assert {key: before[key] for key in fields} == {key: after[key] for key in fields}


def test_multiround_date_conflict_preserves_old_photos_and_only_holds_ambiguous_new_photos(photo_cycle_scene):
    ids, _, _, clients, base, post, photo = photo_cycle_scene
    geometry(post, ids["ua"])
    workspace = clients[0].get(base + "/units/" + ids["ua"] + "/workspace").json()["data"]
    first_cycle = workspace["current_cycle"]["cycle_id"]
    old_auto = create_photo(photo, "2026-10-09T08:00:00Z")
    old_manual = photo("2026-10-09T08:00:00Z", base_key="a")
    before_auto, before_manual = read(clients[0], base, old_auto), read(clients[0], base, old_manual)
    post(
        "/production/events",
        {"event_type": "CLOSE_CYCLE", "cycle_id": first_cycle, "occurred_at": "2026-10-10T08:00:00Z"},
    )
    body = {
        "event_type": "STOCK",
        "unit_id": ids["ua"],
        "cycle_id": str(uuid4()),
        "species_id": ids["species"],
        "count": "10",
        "occurred_at": "2026-10-12T08:00:00Z",
    }
    second = post("/production/events", body)
    correct(post, second["record_id"], 1, body, "2026-10-08T08:00:00Z")
    for identifier, before in [(old_auto, before_auto), (old_manual, before_manual)]:
        current = read(clients[0], base, identifier)
        unchanged_assignment(before, current)
        assert current["cycle_date_state"] == "NEEDS_REVIEW"
        assert "CYCLE_DATE_OVERLAP" in current["cycle_date_issue_codes"]
        # 同公司照片共享不能额外要求生产单元权限，也不泄出其他轮次作业。
        shared = read(clients[1], base, identifier)
        assert shared["cycle_date_state"] == "NEEDS_REVIEW"
    pending = create_photo(photo, "2026-10-09T08:00:00Z")
    unknown = read(clients[0], base, pending)
    assert unknown["assignment_state"] == "UNASSIGNED" and unknown["cycle_id"] is None
    assert unknown["unit_id"] == ids["ua"] and unknown["station_id"] == ids["a"]
    assert unknown["batch_contexts"] == []
    unique = create_photo(photo, "2026-10-14T08:00:00Z")
    clear_period = read(clients[0], base, unique)
    assert clear_period["assignment_state"] == "UNIT_CYCLE" and clear_period["cycle_id"] == second["cycle_id"]
    correct(post, second["record_id"], 2, body, body["occurred_at"])
    retried = read(clients[0], base, pending)
    assert retried["assignment_state"] == "UNIT_CYCLE" and retried["cycle_id"] == first_cycle
    assert retried["cycle_date_state"] == "CLEAR"
    for identifier, before in [(old_auto, before_auto), (old_manual, before_manual)]:
        current = read(clients[0], base, identifier)
        unchanged_assignment(before, current)
        assert current["cycle_date_state"] == "CLEAR"
    assert read(clients[0], base, unique)["cycle_date_state"] == "CLEAR"


def test_photo_only_outside_changed_round_preserves_assignment_without_inventing_production_conflict(
    photo_cycle_scene,
):
    ids, _, _, clients, base, post, photo = photo_cycle_scene
    geometry(post, ids["ua"])
    workspace = clients[0].get(base + "/units/" + ids["ua"] + "/workspace").json()["data"]
    cycle = workspace["current_cycle"]
    original_record = clients[0].get(base + "/records/" + cycle["open_record_id"]).json()["data"]
    pid = create_photo(photo, "2026-10-15T08:00:00Z")
    before = read(clients[0], base, pid)
    correct(post, cycle["open_record_id"], 1, original_record["payload"], "2026-10-16T08:00:00Z")
    updated = clients[0].get(base + "/units/" + ids["ua"] + "/workspace").json()["data"]
    assert updated["current_cycle"]["date_issue_codes"] == []
    after = read(clients[0], base, pid)
    unchanged_assignment(before, after)
    assert after["cycle_date_state"] == "NEEDS_REVIEW"
    assert after["cycle_date_issue_codes"] == ["ASSIGNMENT_TIME_OUTSIDE_CURRENT_CYCLE"]
    pending = create_photo(photo, "2026-10-15T08:00:00Z")
    pond_only = read(clients[0], base, pending)
    assert pond_only["assignment_state"] == "UNIT_ONLY" and pond_only["cycle_id"] is None
    assert pond_only["unit_id"] == ids["ua"]
    correct(
        post,
        cycle["open_record_id"],
        2,
        original_record["payload"],
        original_record["payload"]["occurred_at"],
    )
    restored = read(clients[0], base, pid)
    unchanged_assignment(before, restored)
    assert restored["cycle_date_state"] == "CLEAR"
    unchanged_assignment(pond_only, read(clients[0], base, pending))


def test_voiding_conflicting_round_retries_new_unassigned_photo(photo_cycle_scene):
    ids, _, _, clients, base, post, photo = photo_cycle_scene
    geometry(post, ids["ua"])
    workspace = clients[0].get(base + "/units/" + ids["ua"] + "/workspace").json()["data"]
    first_cycle = workspace["current_cycle"]["cycle_id"]
    post(
        "/production/events",
        {"event_type": "CLOSE_CYCLE", "cycle_id": first_cycle, "occurred_at": "2026-10-10T08:00:00Z"},
    )
    body = {
        "event_type": "STOCK",
        "unit_id": ids["ua"],
        "cycle_id": str(uuid4()),
        "species_id": ids["species"],
        "count": "10",
        "occurred_at": "2026-10-12T08:00:00Z",
    }
    second = post("/production/events", body)
    correct(post, second["record_id"], 1, body, "2026-10-08T08:00:00Z")
    pending = create_photo(photo, "2026-10-09T08:00:00Z")
    assert read(clients[0], base, pending)["assignment_state"] == "UNASSIGNED"
    post(
        "/records/" + second["record_id"] + "/voids",
        {"expected_version": 2, "reason": "第二轮首次放养完全误填，保留照片原件"},
        200,
    )
    archived = read(clients[0], base, pending)
    assert archived["assignment_state"] == "UNIT_CYCLE" and archived["cycle_id"] == first_cycle
    assert archived["cycle_date_state"] == "CLEAR"
