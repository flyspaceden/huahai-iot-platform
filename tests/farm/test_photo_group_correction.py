"""实际照片更正路由；仓储及组冻结/日期SQL仅内存模拟，不连接PG或原件。"""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from itertools import permutations
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_photo_unit_only import StatefulCorrectionTx, cycle

from huahai_iot_farm import media
from huahai_iot_farm.api import install_farm_routes


class PhotoTimeline(StatefulCorrectionTx):
    def __init__(self, method="MANUAL", state="UNIT_CYCLE"):
        super().__init__()
        self.before_group, self.after_group = uuid4(), uuid4()
        self.cutover = datetime(2026, 10, 9, 12, tzinfo=UTC)
        self.round_row = cycle(self)
        self.cycles = [self.round_row]
        self.geometry.update(
            shape=[(119, 29), (121, 29), (121, 31), (119, 31), (119, 29)],
            coordinate_system="WGS84",
            accuracy_m="0",
        )
        self.old.update(
            state=state,
            method=method,
            cycle_id=self.round_row["cycle_id"] if state == "UNIT_CYCLE" else None,
            geometry_version_id=self.geometry["geometry_id"] if method == "AUTO" else None,
            frozen_group_id=self.before_group,
            group_context_basis="PERIOD_FROZEN",
        )
        self.assignments = [deepcopy(self.old)]
        self.picture.update(
            cycle_id=self.old["cycle_id"],
            assignment_state=state,
            frozen_group_id=self.before_group,
            group_context_basis="PERIOD_FROZEN",
        )
        self.before_batch, self.after_batch = uuid4(), uuid4()
        self.batch_contexts = [
            {
                "assignment_id": self.old["assignment_id"],
                "organization_id": self.org,
                "batch_id": self.before_batch,
                "basis": "CAPTURE_TIME_LINEAGE",
            }
        ]
        self.link_calls = []
        self.linked_cycles = []
        self.revisions_created = 0

    def new_revision(self, *args, **kwargs):
        self.revisions_created += 1
        return super().new_revision(*args, **kwargs)

    def all(self, query, params=()):
        if "SELECT DISTINCT l.batch_id FROM farm.cycle_batch_links l" in query:
            assert params[0] == self.org and params[1] in {row["cycle_id"] for row in self.cycles}
            assert params[2] == params[3]
            self.queries.append((query, params))
            self.link_calls.append(params[2])
            self.linked_cycles.append(params[1])
            if params[1] != self.round_row["cycle_id"]:
                return [{"batch_id": self.after_batch}]
            return [{"batch_id": self.before_batch}] + (
                [{"batch_id": self.after_batch}] if params[2] >= self.cutover else []
            )
        if "FROM farm.unit_cycles" in query and "opened_at<=%s" in query:
            self.queries.append((query, params))
            return [
                row
                for row in self.cycles
                if row["unit_id"] == params[1]
                and row["state"] != "VOIDED"
                and row["opened_at"] <= params[2]
                and (row["closed_at"] is None or params[2] <= row["closed_at"])
            ]
        return super().all(query, params)

    def insert(self, table, body):
        if table == "photo_assignment_revisions":
            # 对应027 freeze_fact_group；真实SQL另由显式PG用例验证。
            when = self.picture["capture_at"]
            group = (
                None if when is None else (self.after_group if when >= self.cutover else self.before_group)
            )
            body = {
                **body,
                "frozen_group_id": group,
                "group_context_basis": "PERIOD_FROZEN" if group else "UNPROVEN",
            }
        if table == "photo_batch_contexts":
            self.batch_contexts.append(dict(body))
        return super().insert(table, body)

    def execute(self, query, params=()):
        super().execute(query, params)
        if query.startswith("UPDATE farm.photo_records SET current_assignment_id="):
            self.picture.update(
                frozen_group_id=self.old["frozen_group_id"],
                group_context_basis=self.old["group_context_basis"],
            )


@pytest.fixture
def scene(monkeypatch):
    opened = []

    def make(method="MANUAL", state="UNIT_CYCLE"):
        tx = PhotoTimeline(method, state)
        monkeypatch.setattr(
            media.photo_dates, "freeze", lambda _tx, identity, cause: tx.frozen.append((identity, cause))
        )

        service = SimpleNamespace(
            context=lambda *_: {"user_id": tx.actor}, run=lambda _actor, _org, operation: operation(tx)
        )
        client = TestClient(install_farm_routes(FastAPI(), service=service))
        opened.append(client)
        base = f"/api/iot/farm/v1/organizations/{tx.org}/photos/{tx.picture['photo_id']}/corrections"

        def correct(**changes):
            return client.post(
                base,
                json={
                    "client_command_id": str(uuid4()),
                    "expected_version": tx.version,
                    "reason": "核对实际拍摄资料",
                    **changes,
                },
            )

        return tx, correct

    yield make
    for client in opened:
        client.close()


def test_manual_cycle_time_correction_appends_occurrence_group_and_replays_batch_lineage(scene):
    tx, correct = scene()
    original, old_contexts = deepcopy(tx.assignments), deepcopy(tx.batch_contexts)
    result = correct(capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    assert result.status_code == 200, result.text
    assert len(tx.assignments) == 2
    assert tx.assignments[0] == original[0]
    current = tx.assignments[-1]
    assert (current["unit_id"], current["cycle_id"], current["method"]) == (
        tx.unit,
        tx.round_row["cycle_id"],
        "MANUAL",
    )
    assert current["frozen_group_id"] == tx.after_group
    assert current["assignment_version"] == 2
    assert tx.batch_contexts[:1] == old_contexts
    assert {
        row["batch_id"] for row in tx.batch_contexts if row["assignment_id"] == current["assignment_id"]
    } == {tx.before_batch, tx.after_batch}
    assert tx.link_calls == [datetime(2026, 10, 10, 8, tzinfo=UTC)]
    assert all(cause == "EXPLICIT_CORRECTION" for _, cause in tx.frozen)
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


def test_note_only_keeps_manual_cycle_group_and_does_not_refreeze_capture_day(scene):
    tx, correct = scene()
    original = deepcopy(tx.assignments)
    result = correct(note="只改现场说明")
    assert result.status_code == 200, result.text
    assert tx.assignments == original and tx.old["frozen_group_id"] == tx.before_group
    assert tx.link_calls == tx.frozen == []


def test_same_instant_with_another_offset_is_not_a_group_context_change(scene):
    tx, correct = scene()
    original = deepcopy(tx.assignments)
    result = correct(capture_at="2026-10-09T16:00:00+08:00", time_source="USER_REPORTED")
    assert result.status_code == 200, result.text
    assert tx.assignments == original and tx.link_calls == []


@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_same_instant_echo_with_note_and_category_does_not_refreeze_existing_capture_day(scene, method):
    tx, correct = scene(method)
    original = deepcopy(tx.assignments)
    result = correct(
        capture_at="2026-10-09T16:00:00+08:00",
        time_source="USER_REPORTED",
        note="仅更正说明",
        category_code="FEED",
    )
    assert result.status_code == 200, result.text
    assert tx.assignments == original and tx.link_calls == []
    assert tx.contents[-1]["note"] == "仅更正说明" and tx.contents[-1]["category_code"] == "FEED"
    assert tx.frozen == []


def test_auto_time_correction_appends_same_cycle_without_reusing_old_geometry_proof(scene):
    tx, correct = scene("AUTO")
    original = deepcopy(tx.assignments)
    result = correct(capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    assert result.status_code == 200, result.text
    assert len(tx.assignments) == 2 and tx.assignments[0] == original[0]
    assert tx.old["cycle_id"] == tx.round_row["cycle_id"] and tx.old["method"] == "AUTO"
    assert tx.old["geometry_version_id"] is None
    assert tx.old["frozen_group_id"] == tx.after_group
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


def test_active_time_correction_selects_the_unique_other_round_in_the_original_pond(scene):
    tx, correct = scene()
    tx.round_row["closed_at"] = datetime(2026, 10, 9, 16, tzinfo=UTC)
    second = cycle(tx, opened_at=datetime(2026, 10, 10, tzinfo=UTC))
    tx.cycles.append(second)
    old = deepcopy(tx.assignments)
    result = correct(capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    assert result.status_code == 200, result.text
    assert tx.old["unit_id"] == tx.unit and tx.old["cycle_id"] == second["cycle_id"]
    assert tx.assignments[0] == old[0] and tx.linked_cycles == [second["cycle_id"]]
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


@pytest.mark.parametrize("uncertain", ["unknown", "overlap", "conflict"])
@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_unknown_or_conflicting_time_keeps_only_pond_and_does_not_follow_future_rounds(
    scene,
    uncertain,
    method,
):
    tx, correct = scene(method)
    if uncertain == "overlap":
        tx.cycles.append(cycle(tx))
    elif uncertain == "conflict":
        tx.round_row["state"] = "CONFLICT"
    before = deepcopy(tx.assignments)
    result = correct(
        capture_at=None if uncertain == "unknown" else "2026-10-10T08:00:00Z",
        time_source="UNKNOWN" if uncertain == "unknown" else "USER_REPORTED",
    )
    assert result.status_code == 200, result.text
    assert tx.old["state"] == "UNIT_ONLY" and tx.old["unit_id"] == tx.unit
    assert tx.old["cycle_id"] is None and tx.assignments[0] == before[0]
    assert tx.link_calls == []
    assert not [row for row in tx.batch_contexts if row["assignment_id"] == tx.old["assignment_id"]]
    if uncertain != "unknown":
        assert "冲突" in tx.old["reason"]
    current = deepcopy(tx.old)
    tx.cycles = [cycle(tx)]
    assert media.assign(tx, tx.picture) == current
    assert tx.old == current and len(tx.assignments) == 2


def test_time_change_with_unchanged_gps_normalizes_numbers_and_anchors_original_auto_pond(scene):
    tx, correct = scene("AUTO")
    tx.picture.update(latitude=Decimal("30.000000"), longitude=Decimal("120.000000"))
    result = correct(
        capture_at="2026-10-10T08:00:00Z",
        time_source="USER_REPORTED",
        latitude=30,
        longitude=120,
        coordinate_system="WGS84",
        accuracy_m="1.000",
    )
    assert result.status_code == 200, result.text
    assert tx.old["cycle_id"] == tx.round_row["cycle_id"] and tx.old["unit_id"] == tx.unit
    assert tx.old["geometry_version_id"] is None
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


def test_auto_same_instant_and_unchanged_gps_echo_does_not_rearchive(scene):
    tx, correct = scene("AUTO")
    before = deepcopy(tx.assignments)
    result = correct(
        capture_at="2026-10-09T16:00:00+08:00",
        time_source="USER_REPORTED",
        latitude=30,
        longitude=120,
        coordinate_system="WGS84",
        accuracy_m="1.000",
    )
    assert result.status_code == 200, result.text
    assert tx.assignments == before and tx.link_calls == []


@pytest.mark.parametrize("ambiguous", [False, True])
def test_auto_real_gps_correction_with_time_uses_new_proof_instead_of_old_pond(scene, ambiguous):
    tx, correct = scene("AUTO")
    new_unit, new_station = uuid4(), uuid4()
    new_geometry = {
        **tx.geometry,
        "geometry_id": uuid4(),
        "unit_id": new_unit,
        "station_id": new_station,
        "shape": [(112, 22), (114, 22), (114, 24), (112, 24), (112, 22)],
    }
    tx.geometries.append(new_geometry)
    new_cycle = cycle(tx, unit_id=new_unit, station_id=new_station)
    tx.cycles.append(new_cycle)
    if ambiguous:
        tx.geometries.append({**new_geometry, "geometry_id": uuid4(), "unit_id": uuid4()})
    result = correct(
        capture_at="2026-10-10T08:00:00Z",
        time_source="USER_REPORTED",
        latitude=23,
        longitude=113,
        coordinate_system="WGS84",
        accuracy_m="1",
    )
    assert result.status_code == 200, result.text
    if ambiguous:
        assert tx.old["unit_id"] is None and tx.old["state"] == "UNASSIGNED"
    else:
        assert (tx.old["unit_id"], tx.old["station_id"], tx.old["cycle_id"]) == (
            new_unit,
            new_station,
            new_cycle["cycle_id"],
        )
        assert tx.old["geometry_version_id"] == new_geometry["geometry_id"]


def test_manual_time_and_gps_correction_keeps_known_pond_but_rejudges_its_round(scene):
    tx, correct = scene()
    result = correct(
        capture_at="2026-10-10T08:00:00Z",
        time_source="USER_REPORTED",
        latitude=23,
        longitude=113,
        coordinate_system="WGS84",
        accuracy_m="1",
    )
    assert result.status_code == 200, result.text
    assert tx.old["unit_id"] == tx.unit and tx.old["cycle_id"] == tx.round_row["cycle_id"]
    assert tx.old["method"] == "MANUAL"
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


@pytest.mark.parametrize(
    "metadata",
    [
        {"capture_at": "2026-10-10T08:00:00Z", "time_source": "USER_REPORTED"},
        {"latitude": 30, "longitude": 120, "coordinate_system": "WGS84"},
    ],
)
def test_explicit_stale_assignment_version_rejects_metadata_before_any_revision(scene, metadata):
    tx, correct = scene()
    tx.old = {**tx.old, "assignment_id": uuid4(), "assignment_version": 2}
    tx.assignments.append(deepcopy(tx.old))
    tx.picture.update(current_assignment_id=tx.old["assignment_id"], assignment_version=2)
    result = correct(expected_assignment_version=1, **metadata)
    assert result.status_code == 409, result.text
    assert result.json()["error"]["reason_code"] == "VERSION_CONFLICT"
    assert tx.revisions_created == 0 and tx.writes == tx.frozen == []


def test_current_assignment_version_and_existing_unit_only_resolution_remain_usable(scene):
    tx, correct = scene(state="UNIT_ONLY")
    result = correct(
        expected_assignment_version=1, capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED"
    )
    assert result.status_code == 200, result.text
    assert tx.old["state"] == "UNIT_CYCLE" and tx.old["cycle_id"] == tx.round_row["cycle_id"]
    assert tx.old["frozen_group_id"] == tx.after_group


def clock_state(tx, source, when):
    tx.picture.update(time_source=source, capture_at=when)
    if when is None:
        tx.old.update(frozen_group_id=None, group_context_basis="UNPROVEN", geometry_version_id=None)
        tx.picture.update(frozen_group_id=None, group_context_basis="UNPROVEN")
    tx.assignments = [deepcopy(tx.old)]


@pytest.mark.parametrize("before,after", list(permutations(["DEVICE", "EXIF", "USER_REPORTED"], 2)))
@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
@pytest.mark.parametrize("state", ["UNIT_ONLY", "UNIT_CYCLE"])
def test_reliable_label_matrix_is_content_only_with_same_instant_and_normalized_gps(
    scene,
    before,
    after,
    method,
    state,
):
    tx, correct = scene(method, state)
    clock_state(tx, before, datetime(2026, 10, 9, 8, tzinfo=UTC))
    tx.picture.update(latitude=Decimal("30.000000"), longitude=Decimal("120.000000"))
    original = deepcopy(tx.assignments)
    result = correct(
        capture_at="2026-10-09T16:00:00+08:00",
        time_source=after,
        latitude=30,
        longitude=120,
        coordinate_system="WGS84",
        accuracy_m="1.000",
        note="只改可靠来源标签",
        category_code="FEED",
    )
    assert result.status_code == 200, result.text
    assert tx.assignments == original and tx.frozen == tx.link_calls == []
    assert tx.contents[-1]["time_basis"] == after and tx.contents[-1]["note"] == "只改可靠来源标签"


@pytest.mark.parametrize("before,after", [("UNKNOWN", "USER_REPORTED"), ("EXIF", "UNKNOWN")])
@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_without_any_instant_source_labels_cannot_invent_a_time_context(scene, before, after, method):
    tx, correct = scene(method, "UNIT_ONLY")
    clock_state(tx, before, None)
    original = deepcopy(tx.assignments)
    result = correct(capture_at=None, time_source=after, note="没有拍摄时刻，不猜时间")
    assert result.status_code == 200, result.text
    assert tx.assignments == original and tx.frozen == tx.link_calls == []
    assert tx.contents[-1]["effective_capture_at"] is None and tx.contents[-1]["time_basis"] == after


@pytest.mark.parametrize("before,after", [("UNKNOWN", "USER_REPORTED"), ("USER_REPORTED", "UNKNOWN")])
@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
@pytest.mark.parametrize("state", ["UNIT_ONLY", "UNIT_CYCLE"])
def test_reliability_change_with_same_nonempty_raw_instant_rejudges_and_authorizes_explicit_date(
    scene,
    before,
    after,
    method,
    state,
):
    tx, correct = scene(method, state)
    raw = datetime(2026, 10, 9, 8, tzinfo=UTC)
    clock_state(tx, before, raw)
    original = deepcopy(tx.assignments)
    result = correct(capture_at=raw.isoformat(), time_source=after)
    assert result.status_code == 200, result.text
    assert len(tx.assignments) == 2 and tx.assignments[0] == original[0]
    assert tx.old["unit_id"] == tx.unit
    assert tx.old["state"] == ("UNIT_ONLY" if after == "UNKNOWN" else "UNIT_CYCLE")
    assert tx.contents[-1]["effective_capture_at"] == raw and tx.contents[-1]["time_basis"] == after
    assert tx.frozen and all(cause == "EXPLICIT_CORRECTION" for _, cause in tx.frozen)
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_raw_unknown_instant_change_is_not_lost_when_both_effective_instants_are_none(scene, method):
    tx, correct = scene(method)
    clock_state(tx, "UNKNOWN", datetime(2026, 10, 9, 8, tzinfo=UTC))
    tx.round_row["closed_at"] = datetime(2026, 10, 9, 12, tzinfo=UTC)
    result = correct(capture_at="2026-10-10T08:00:00Z", time_source="UNKNOWN")
    assert result.status_code == 200, result.text
    assert len(tx.assignments) == 2 and tx.old["state"] == "UNIT_ONLY" and tx.old["cycle_id"] is None
    assert tx.old["unit_id"] == tx.unit
    assert tx.contents[-1]["effective_capture_at"] == datetime(2026, 10, 10, 8, tzinfo=UTC)
    assert tx.frozen and all(cause == "EXPLICIT_CORRECTION" for _, cause in tx.frozen)


@pytest.mark.parametrize("state", ["UNIT_ONLY", "UNIT_CYCLE"])
def test_manual_same_instant_reliable_label_and_only_real_position_change_keeps_manual_choice(scene, state):
    tx, correct = scene("MANUAL", state)
    clock_state(tx, "EXIF", datetime(2026, 10, 9, 8, tzinfo=UTC))
    original = deepcopy(tx.assignments)
    result = correct(
        capture_at="2026-10-09T16:00:00+08:00",
        time_source="USER_REPORTED",
        latitude=23,
        longitude=113,
        coordinate_system="WGS84",
        accuracy_m="1",
    )
    assert result.status_code == 200, result.text
    assert tx.assignments == original and tx.frozen == tx.link_calls == []
    assert tx.contents[-1]["location_override"].obj["latitude"] == 23


def test_explicit_manual_selection_still_confirms_date_with_same_reliable_time(scene):
    tx, correct = scene()
    result = correct(
        capture_at="2026-10-09T16:00:00+08:00",
        time_source="USER_REPORTED",
        expected_assignment_version=1,
        unit_id=str(tx.unit),
        cycle_id=str(tx.round_row["cycle_id"]),
    )
    assert result.status_code == 200, result.text
    assert len(tx.assignments) == 2 and tx.old["method"] == "MANUAL"
    assert tx.frozen and all(cause == "EXPLICIT_CORRECTION" for _, cause in tx.frozen)
