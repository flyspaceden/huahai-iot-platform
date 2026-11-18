"""仅归塘照片保留历史；不借后补轮次重挂，也不缩范围猜归属。"""

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from huahai_iot_farm import media, models
from huahai_iot_farm.api import PREFIX, install_farm_routes
from huahai_iot_farm.repository import FarmError, fail
from huahai_iot_farm.service import FarmService


class Tx:
    def __init__(self, *, cycles=(), unresolved=False, old=None, geometries=1):
        self.org, self.actor, self.unit, self.station = (uuid4() for _ in range(4))
        self.cycles, self.unresolved, self.old = list(cycles), unresolved, old
        self.geometry = {"geometry_id": uuid4(), "unit_id": self.unit, "station_id": self.station}
        self.geometries = [self.geometry] * geometries
        self.writes, self.queries, self.resources, self.frozen = [], [], [], []
        self.scope_denied = False

    def one(self, query, params=()):
        self.queries.append((query, params))
        if "photo_assignment_revisions" in query:
            return self.old
        raise AssertionError(query)

    def all(self, query, params=()):
        self.queries.append((query, params))
        if "unit_geometry_versions" in query:
            return self.geometries
        if "cardinality(date_issue_codes)" in query:
            return [{"cycle_id": uuid4()}] if self.unresolved else []
        if "FROM farm.unit_cycles" in query:
            return self.cycles
        if "photo_batch_contexts" in query or "cycle_batch_links" in query:
            return []
        raise AssertionError(query)

    def resource(self, kind, identity, lock=False):
        self.resources.append((kind, identity, lock))
        if self.scope_denied:
            fail("SCOPE_FORBIDDEN", "不在塘口授权范围", 403)
        assert kind == "unit" and identity == self.unit
        return {"unit_id": self.unit, "station_id": self.station}

    def cycle(self, identity):
        return next(row for row in self.cycles if row["cycle_id"] == identity)

    def insert(self, table, body):
        self.writes.append((table, body))
        return {"assignment_id": uuid4(), **body}

    def execute(self, query, params=()):
        self.writes.append((query, params))


def photo(**extra):
    return {"photo_id": uuid4(), "capture_at": datetime(2026, 10, 9, 8, tzinfo=UTC),
        "time_source": "USER_REPORTED", "latitude": 30, "longitude": 120,
        "coordinate_system": "WGS84", "accuracy_m": "1", **extra}


@pytest.fixture(autouse=True)
def archive_boundaries(monkeypatch):
    monkeypatch.setattr(media, "location_matches", lambda *_: True)
    monkeypatch.setattr(
        media.photo_dates, "freeze", lambda tx, identity, cause: tx.frozen.append((identity, cause)),
    )


def cycle(tx, **extra):
    return {"cycle_id": uuid4(), "unit_id": tx.unit, "station_id": tx.station,
        "state": "OPEN", "opened_at": datetime(2026, 1, 1, tzinfo=UTC), "closed_at": None, **extra}


def test_manual_no_registered_cycle_archives_to_unit_and_uses_existing_date_freeze():
    tx = Tx()
    picture = photo(latitude=None, longitude=None, accuracy_m=None)
    assigned = media.assign(tx, picture, manual=True, unit_id=tx.unit, revision_id=uuid4(),
                            capture_date_cause="EXPLICIT_CORRECTION")
    assert assigned["state"] == "UNIT_ONLY"
    assert (assigned["unit_id"], assigned["station_id"], assigned["cycle_id"]) == (tx.unit, tx.station, None)
    assert assigned["method"] == "MANUAL"
    assert assigned["reason"] == "已确认所属塘，未关联养殖轮次"
    assert tx.resources == [("unit", tx.unit, True)]
    assert tx.frozen == [(picture["photo_id"], "EXPLICIT_CORRECTION")]
    assert not any(table == "photo_batch_contexts" for table, _ in tx.writes)


def test_auto_no_registered_cycle_uses_all_company_candidates_without_operator_scope():
    tx = Tx()
    assigned = media.assign(tx, photo())
    assert assigned["state"] == "UNIT_ONLY" and assigned["cycle_id"] is None
    assert assigned["geometry_version_id"] == tx.geometry["geometry_id"]
    geometry_query, params = next(item for item in tx.queries if "unit_geometry_versions" in item[0])
    assert "g.organization_id=%s" in geometry_query and params[0] == tx.org
    assert "scope" not in geometry_query and tx.resources == []
    assert tx.frozen and not any(table == "photo_batch_contexts" for table, _ in tx.writes)


@pytest.mark.parametrize("manual", [False, True])
def test_existing_pond_only_archive_ignores_later_and_backfilled_rounds(manual):
    tx = Tx()
    tx.cycles = [cycle(tx)]
    tx.old = {"assignment_id": uuid4(), "assignment_version": 1, "state": "UNIT_ONLY",
              "method": "MANUAL" if manual else "AUTO", "cycle_id": None}
    assert media.assign(tx, photo(current_assignment_id=tx.old["assignment_id"])) == tx.old
    assert tx.writes == tx.frozen == []
    assert not any("FROM farm.unit_cycles" in query for query, _ in tx.queries)


def test_present_raw_timestamp_with_unknown_source_keeps_previous_manual_validation_contract():
    tx = Tx()
    picture = photo(time_source="UNKNOWN")
    original = dict(picture)
    with pytest.raises(FarmError, match="可靠的拍摄时间") as failure:
        media.assign(tx, picture, manual=True, unit_id=tx.unit)
    assert failure.value.status == 422 and tx.writes == tx.frozen == []
    assert picture == original


@pytest.mark.parametrize("source", ["UNKNOWN", "USER_REPORTED"])
def test_manual_pond_only_archive_accepts_missing_capture_time_without_inventing_one(source):
    tx = Tx(unresolved=True)
    tx.cycles = [cycle(tx)]
    picture = photo(capture_at=None, time_source=source)
    original = dict(picture)
    assigned = media.assign(tx, picture, manual=True, unit_id=tx.unit, revision_id=uuid4(),
                            capture_date_cause="EXPLICIT_CORRECTION")
    assert assigned["state"] == "UNIT_ONLY" and assigned["cycle_id"] is None
    assert assigned["unit_id"] == tx.unit and assigned["station_id"] == tx.station
    assert picture == original and picture["capture_at"] is None
    assert tx.frozen == [(picture["photo_id"], "EXPLICIT_CORRECTION")]
    assert not any("FROM farm.unit_cycles" in query for query, _ in tx.queries)


def test_auto_without_capture_time_cannot_choose_historical_geometry_or_cycle():
    tx = Tx()
    tx.cycles = [cycle(tx)]
    assigned = media.assign(tx, photo(capture_at=None, time_source="UNKNOWN"))
    assert assigned["state"] == "UNASSIGNED" and assigned["unit_id"] is None
    assert assigned["station_id"] is None and assigned["cycle_id"] is None
    assert not any("unit_geometry_versions" in query or "FROM farm.unit_cycles" in query
                   for query, _ in tx.queries)


def test_explicit_cycle_without_capture_time_keeps_original_rejection():
    tx = Tx()
    tx.cycles = [cycle(tx)]
    with pytest.raises(FarmError, match="照片时间不在所选轮次内") as failure:
        media.assign(tx, photo(capture_at=None), manual=True, unit_id=tx.unit,
                     cycle_id=tx.cycles[0]["cycle_id"])
    assert failure.value.status == 422 and tx.writes == []


def test_manual_target_still_uses_original_pond_permission_boundary():
    tx = Tx()
    tx.scope_denied = True
    with pytest.raises(FarmError) as failure:
        media.assign(tx, photo(), manual=True, unit_id=tx.unit)
    assert failure.value.status == 403 and tx.writes == []


def test_round_exists_requires_explicit_cycle_instead_of_unit_only_archive():
    tx = Tx()
    tx.cycles = [cycle(tx)]
    with pytest.raises(FarmError, match="选择对应轮次") as failure:
        media.assign(tx, photo(), manual=True, unit_id=tx.unit)
    assert failure.value.code == "VALIDATION_FAILED" and tx.writes == []
    assigned = media.assign(tx, photo(), manual=True, unit_id=tx.unit, cycle_id=tx.cycles[0]["cycle_id"])
    assert assigned["state"] == "UNIT_CYCLE"


@pytest.mark.parametrize("manual", [False, True])
def test_unresolved_dates_are_not_proof_of_unit_only_context_if_time_query_returns_no_round(manual):
    tx = Tx(unresolved=True)
    if manual:
        with pytest.raises(FarmError, match="日期存在矛盾") as failure:
            media.assign(tx, photo(), manual=True, unit_id=tx.unit)
        assert failure.value.status == 409 and tx.writes == []
    else:
        assigned = media.assign(tx, photo())
        assert assigned["state"] == "UNASSIGNED" and assigned["unit_id"] == tx.unit
        assert "日期存在矛盾" in assigned["reason"] and assigned["cycle_id"] is None


@pytest.mark.parametrize("count,state", [(1, "CONFLICT"), (2, "OPEN")])
def test_ambiguous_or_conflicting_matching_rounds_remain_unassigned(count, state):
    tx = Tx()
    tx.cycles = [cycle(tx, state=state) for _ in range(count)]
    assigned = media.assign(tx, photo())
    assert assigned["state"] == "UNASSIGNED" and assigned["cycle_id"] is None
    assert not any(table == "photo_batch_contexts" for table, _ in tx.writes)


def test_geometry_ambiguity_is_not_narrowed_to_operator_pond_scope():
    tx = Tx(geometries=2)
    assigned = media.assign(tx, photo())
    assert assigned["state"] == "UNASSIGNED" and assigned["unit_id"] is None
    assert not any("FROM farm.unit_cycles" in query for query, _ in tx.queries)


def test_retry_query_excludes_existing_pond_only_archives():
    class RetryTx:
        org = uuid4()

        def all(self, query, params):
            assert "a.state<>'UNIT_ONLY'" in query and "a.method='AUTO'" in query
            assert params == (self.org,)
            return []
    media.retry_auto_archive(RetryTx())


class CorrectionTx(Tx):
    def __init__(self):
        super().__init__()
        self.picture = photo(record_id=uuid4(), assignment_version=1, category_code="OTHER", note="原备注",
                             current_version=1, cycle_id=None, assignment_state="UNIT_ONLY")

    def command(self, _route, _body, apply):
        return apply()

    def photo(self, _identity):
        return self.picture

    def record(self, *_args):
        return {"record_id": self.picture["record_id"], "current_version": 1,
                "operation": "CREATE", "occurred_at": self.picture["capture_at"]}

    def require(self, code):
        assert code == "photos.rearchive"

    def new_revision(self, *_args, **_kwargs):
        return self.picture["record_id"], {"revision_id": uuid4(), "revision_no": 2}

    def finish(self, *_args):
        return {"revision": 2}


def test_note_correction_does_not_rearchive_or_refreeze_known_pond_only_photo():
    tx = CorrectionTx()
    body = models.PhotoCorrection(
        client_command_id=uuid4(), expected_version=1, reason="核对备注", note="新备注",
    )
    assert media.correct_photo(tx, tx.picture["photo_id"], body)["revision"] == 2
    assert [table for table, _ in tx.writes] == ["photo_content_revisions"]
    assert tx.frozen == []


def test_unit_only_manual_correction_keeps_assignment_compare_and_swap():
    tx = CorrectionTx()
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="核对塘口",
                                  unit_id=tx.unit, expected_assignment_version=2)
    with pytest.raises(FarmError, match="照片归属已有新版"):
        media.correct_photo(tx, tx.picture["photo_id"], body)
    assert tx.writes == []


def test_manual_correction_accepts_pond_without_cycle_and_appends_assignment_history():
    tx = CorrectionTx()
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="确认照片仅归塘口",
                                  unit_id=tx.unit, expected_assignment_version=1)
    response = media.correct_photo(tx, tx.picture["photo_id"], body)
    assert response["revision"] == 2 and response["photo_id"] == tx.picture["photo_id"]
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert assigned["state"] == "UNIT_ONLY" and assigned["cycle_id"] is None
    assert assigned["unit_id"] == tx.unit and assigned["revision_id"] is not None
    assert tx.frozen and all(item == (tx.picture["photo_id"], "EXPLICIT_CORRECTION") for item in tx.frozen)


def known_pond_tx(method="MANUAL"):
    tx = CorrectionTx()
    tx.old = {"assignment_id": uuid4(), "assignment_version": 1, "state": "UNIT_ONLY", "method": method,
              "unit_id": tx.unit, "station_id": tx.station, "cycle_id": None, "geometry_version_id": None}
    tx.picture.update(current_assignment_id=tx.old["assignment_id"], unit_id=tx.unit)
    return tx


class StatefulCorrectionTx(CorrectionTx):
    def __init__(self):
        super().__init__()
        self.version = 1
        self.old = {"assignment_id": uuid4(), "assignment_version": 1, "state": "UNIT_ONLY",
                    "method": "MANUAL", "unit_id": self.unit, "station_id": self.station,
                    "cycle_id": None, "geometry_version_id": None}
        self.picture.update(current_assignment_id=self.old["assignment_id"], unit_id=self.unit)
        self.assignments = [dict(self.old)]
        self.contents = []

    def photo(self, _identity):
        return dict(self.picture)

    def one(self, query, params=()):
        if "ORDER BY assignment_version DESC LIMIT 1" in query:
            self.queries.append((query, params))
            assert params[:2] == (self.org, self.picture["photo_id"])
            previous = [row for row in self.assignments if row["assignment_version"] < params[2]
                        and row["state"] in {"UNIT_ONLY", "UNIT_CYCLE"}]
            return max(previous, key=lambda row: row["assignment_version"]) if previous else None
        return super().one(query, params)

    def record(self, *_args):
        return {"record_id": self.picture["record_id"], "current_version": self.version,
                "operation": "CREATE" if self.version == 1 else "CORRECT",
                "occurred_at": datetime(2026, 10, 9, 8, tzinfo=UTC)}

    def new_revision(self, *_args, **_kwargs):
        return self.picture["record_id"], {"revision_id": uuid4(), "revision_no": self.version + 1}

    def insert(self, table, body):
        result = super().insert(table, body)
        if table == "photo_content_revisions":
            self.contents.append(dict(body))
        elif table == "photo_assignment_revisions":
            self.assignments.append(dict(result))
        return result

    def finish(self, _record, revision):
        self.version = revision["revision_no"]
        self.picture.update(
            current_version=self.version, capture_at=self.contents[-1]["effective_capture_at"],
            time_source=self.contents[-1]["time_basis"],
        )
        return {"revision": self.version}

    def execute(self, query, params=()):
        super().execute(query, params)
        if query.startswith("UPDATE farm.photo_records SET current_assignment_id="):
            self.old = next(row for row in self.assignments if row["assignment_id"] == params[0])
            self.picture.update(current_assignment_id=self.old["assignment_id"],
                                assignment_version=self.old["assignment_version"],
                                assignment_state=self.old["state"], unit_id=self.old["unit_id"],
                                cycle_id=self.old["cycle_id"])


def correct_time(tx, when):
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=tx.version,
                                  reason="主动核对照片实际拍摄时间", capture_at=when,
                                  time_source="USER_REPORTED" if when else "UNKNOWN")
    return media.correct_photo(tx, tx.picture["photo_id"], body)


def test_continuous_time_corrections_recover_unit_only_origin_after_ambiguous_round():
    tx = StatefulCorrectionTx()
    tx.cycles = [cycle(tx), cycle(tx)]
    assert correct_time(tx, "2026-10-10T08:00:00Z")["revision"] == 2
    assert tx.picture["assignment_state"] == "UNIT_ONLY" and tx.picture["unit_id"] == tx.unit
    first_pending = dict(tx.assignments[-1])
    tx.cycles = [cycle(tx)]
    assert correct_time(tx, "2026-10-11T08:00:00Z")["revision"] == 3
    assert tx.picture["assignment_state"] == "UNIT_CYCLE"
    assert tx.picture["cycle_id"] == tx.cycles[0]["cycle_id"]
    assert tx.picture["assignment_version"] == 3 and tx.assignments[1] == first_pending
    assert len(tx.contents) == 2 and len(tx.assignments) == 3 and tx.resources == []


def test_continuous_time_corrections_recover_unit_only_origin_after_unknown_capture_time():
    tx = StatefulCorrectionTx()
    assert correct_time(tx, None)["revision"] == 2
    assert tx.picture["assignment_state"] == "UNIT_ONLY" and tx.picture["unit_id"] == tx.unit
    tx.cycles = [cycle(tx)]
    assert correct_time(tx, "2026-10-11T08:00:00Z")["revision"] == 3
    assert tx.picture["assignment_state"] == "UNIT_CYCLE" and tx.picture["assignment_version"] == 3
    assert [row["effective_capture_at"] for row in tx.contents] == [
        None, datetime(2026, 10, 11, 8, tzinfo=UTC),
    ]
    assert len(tx.assignments) == 3 and tx.resources == []


def test_pending_unit_only_origin_can_be_explicitly_moved_to_another_authorized_pond():
    tx = StatefulCorrectionTx()
    tx.cycles = [cycle(tx), cycle(tx)]
    correct_time(tx, "2026-10-10T08:00:00Z")
    original_pond = tx.unit
    tx.unit, tx.station = uuid4(), uuid4()
    tx.cycles = [cycle(tx)]
    body = models.PhotoCorrection(
        client_command_id=uuid4(), expected_version=2, expected_assignment_version=2,
        unit_id=tx.unit, reason="主动更正为实际拍摄塘口",
    )
    assert media.correct_photo(tx, tx.picture["photo_id"], body)["revision"] == 3
    assert tx.picture["assignment_state"] == "UNIT_CYCLE"
    assert tx.picture["unit_id"] == tx.unit and tx.picture["unit_id"] != original_pond
    assert tx.picture["cycle_id"] == tx.cycles[0]["cycle_id"]
    assert tx.resources == [("unit", tx.unit, True)]


def test_pending_manual_pond_only_origin_is_not_resolved_by_ordinary_background_retry():
    tx = StatefulCorrectionTx()
    tx.cycles = [cycle(tx), cycle(tx)]
    correct_time(tx, "2026-10-10T08:00:00Z")
    before, history_reads = list(tx.assignments), len(tx.queries)
    tx.cycles = [cycle(tx)]
    assert media.assign(tx, tx.photo(tx.picture["photo_id"])) == tx.old
    assert tx.assignments == before and tx.picture["assignment_state"] == "UNIT_ONLY"
    assert not any("ORDER BY assignment_version DESC LIMIT 1" in query
                   for query, _ in tx.queries[history_reads:])


def test_manual_clear_blocks_unit_only_origin_recovery_on_later_time_correction():
    tx = StatefulCorrectionTx()
    clear = models.PhotoCorrection(
        client_command_id=uuid4(), expected_version=1, expected_assignment_version=1,
        clear_assignment=True, reason="主动清空照片归属",
    )
    assert media.correct_photo(tx, tx.picture["photo_id"], clear)["revision"] == 2
    assert tx.picture["assignment_state"] == "UNASSIGNED" and tx.picture["unit_id"] is None
    tx.cycles = [cycle(tx)]
    assert correct_time(tx, "2026-10-11T08:00:00Z")["revision"] == 3
    assert tx.picture["assignment_state"] == "UNASSIGNED" and tx.picture["unit_id"] is None
    assert len(tx.assignments) == 2
    assert not any("ORDER BY assignment_version DESC LIMIT 1" in query for query, _ in tx.queries)


def test_active_time_correction_uses_current_known_pond_and_preserves_prior_cycle_history():
    tx = StatefulCorrectionTx()
    tx.cycles = [cycle(tx)]
    correct_time(tx, "2026-10-10T08:00:00Z")
    assert tx.picture["assignment_state"] == "UNIT_CYCLE"
    pending = {**tx.old, "assignment_id": uuid4(), "assignment_version": 3,
               "state": "UNASSIGNED", "cycle_id": None}
    tx.assignments.append(pending)
    tx.old = pending
    tx.picture.update(current_assignment_id=pending["assignment_id"], assignment_version=3,
                      assignment_state="UNASSIGNED", cycle_id=None)
    original = [dict(row) for row in tx.assignments]
    tx.cycles = [cycle(tx)]
    assert correct_time(tx, "2026-10-11T08:00:00Z")["revision"] == 3
    assert tx.picture["assignment_state"] == "UNIT_CYCLE" and len(tx.assignments) == 4
    assert tx.picture["cycle_id"] == tx.cycles[0]["cycle_id"]
    assert tx.assignments[:3] == original


def test_current_known_pond_does_not_require_inventing_past_unit_only_history():
    tx = StatefulCorrectionTx()
    tx.old.update(state="UNASSIGNED")
    tx.assignments = [dict(tx.old)]
    tx.picture["assignment_state"] = "UNASSIGNED"
    original = dict(tx.old)
    tx.cycles = [cycle(tx)]
    assert correct_time(tx, "2026-10-11T08:00:00Z")["revision"] == 2
    assert tx.picture["assignment_state"] == "UNIT_CYCLE" and len(tx.assignments) == 2
    assert tx.assignments[0] == original
    assert tx.picture["cycle_id"] == tx.cycles[0]["cycle_id"]


@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_explicit_time_correction_resolves_existing_pond_without_adding_pond_or_rearchive_permission(method):
    tx = known_pond_tx(method)
    tx.cycles = [cycle(tx)]
    tx.scope_denied = True

    def no_extra_permission(_code):
        raise AssertionError("时间更正不可新增归档功能权限")

    tx.require = no_extra_permission
    before = dict(tx.old)
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="核对实际拍摄时间",
                                  capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    response = media.correct_photo(tx, tx.picture["photo_id"], body)
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert response["revision"] == 2 and assigned["assignment_version"] == 2
    assert assigned["state"] == "UNIT_CYCLE" and assigned["cycle_id"] == tx.cycles[0]["cycle_id"]
    assert assigned["unit_id"] == tx.unit and tx.resources == []
    assert assigned["method"] == method and tx.old == before
    assert tx.frozen and all(cause == "EXPLICIT_CORRECTION" for _, cause in tx.frozen)


@pytest.mark.parametrize("method", ["MANUAL", "AUTO"])
def test_explicit_pond_change_derives_its_unique_cycle_with_original_scope_check(method):
    tx = known_pond_tx(method)
    tx.old["unit_id"], tx.old["station_id"] = uuid4(), uuid4()
    tx.picture["unit_id"] = tx.old["unit_id"]
    tx.cycles = [cycle(tx)]
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="更正实际所属塘口",
                                  unit_id=tx.unit, expected_assignment_version=1)
    media.correct_photo(tx, tx.picture["photo_id"], body)
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert assigned["state"] == "UNIT_CYCLE" and assigned["cycle_id"] == tx.cycles[0]["cycle_id"]
    assert assigned["unit_id"] == tx.unit and assigned["station_id"] == tx.station
    assert assigned["method"] == "MANUAL" and tx.resources == [("unit", tx.unit, True)]


def test_explicit_pond_change_still_requires_rearchive_action_before_writing():
    tx = known_pond_tx()

    def denied(code):
        assert code == "photos.rearchive"
        fail("SCOPE_FORBIDDEN", "没有更正照片归属权限", 403)

    tx.require = denied
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="更正塘口",
                                  unit_id=tx.unit, expected_assignment_version=1)
    with pytest.raises(FarmError) as failure:
        media.correct_photo(tx, tx.picture["photo_id"], body)
    assert failure.value.status == 403 and tx.writes == []


def test_time_only_internal_resolution_cannot_choose_a_different_pond():
    tx = known_pond_tx()
    with pytest.raises(FarmError, match="照片原来的塘口") as failure:
        media.assign(tx, tx.picture, unit_id=uuid4(), revision_id=uuid4())
    assert failure.value.status == 403 and tx.writes == []


def test_unique_time_candidate_remains_valid_when_only_another_period_has_date_issue():
    tx = known_pond_tx()
    tx.cycles = [cycle(tx, date_issue_codes=["CYCLE_DATE_OVERLAP"])]
    tx.unresolved = True
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="核对实际拍摄时间",
                                  capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    media.correct_photo(tx, tx.picture["photo_id"], body)
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert assigned["state"] == "UNIT_CYCLE" and assigned["cycle_id"] == tx.cycles[0]["cycle_id"]
    assert not any("cardinality(date_issue_codes)" in query for query, _ in tx.queries)


@pytest.mark.parametrize("count,state", [(2, "OPEN"), (1, "CONFLICT")])
def test_explicit_time_correction_keeps_fact_and_known_pond_when_round_is_ambiguous(count, state):
    tx = known_pond_tx()
    tx.cycles = [cycle(tx, state=state) for _ in range(count)]
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="核对实际拍摄时间",
                                  capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    response = media.correct_photo(tx, tx.picture["photo_id"], body)
    content = next(value for table, value in tx.writes if table == "photo_content_revisions")
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert response["revision"] == 2 and content["effective_capture_at"] == body.capture_at
    assert assigned["state"] == "UNIT_ONLY" and assigned["unit_id"] == tx.unit
    assert assigned["cycle_id"] is None and "冲突轮次" in assigned["reason"]
    assert not any(table == "photo_batch_contexts" for table, _ in tx.writes)


@pytest.mark.parametrize("unresolved", [False, True])
def test_explicit_time_correction_keeps_pond_and_explains_unresolved_date_gap(unresolved):
    tx = known_pond_tx()
    tx.unresolved = unresolved
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="核对实际拍摄时间",
                                  capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    media.correct_photo(tx, tx.picture["photo_id"], body)
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert (assigned["state"], assigned["unit_id"], assigned["cycle_id"]) == ("UNIT_ONLY", tx.unit, None)
    assert ("轮次日期存在矛盾" in assigned["reason"]) is unresolved
    assert tx.frozen and all(cause == "EXPLICIT_CORRECTION" for _, cause in tx.frozen)


def test_clearing_time_keeps_explicit_correction_without_manufacturing_round_or_date():
    tx = known_pond_tx()
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="原拍摄时间不可靠",
                                  capture_at=None, time_source="UNKNOWN")
    assert media.correct_photo(tx, tx.picture["photo_id"], body)["revision"] == 2
    assigned = next(value for table, value in tx.writes if table == "photo_assignment_revisions")
    assert assigned["state"] == "UNIT_ONLY" and assigned["cycle_id"] is None
    assert assigned["unit_id"] == tx.unit and tx.picture["capture_at"] is not None
    content = next(value for table, value in tx.writes if table == "photo_content_revisions")
    assert content["effective_capture_at"] is None and content["time_basis"] == "UNKNOWN"
    assert not any("FROM farm.unit_cycles" in query for query, _ in tx.queries)


def test_position_metadata_does_not_override_existing_manual_pond_only_assignment():
    tx = known_pond_tx()
    tx.cycles = [cycle(tx)]
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="补充定位",
                                  latitude=30.1, longitude=120.1, coordinate_system="WGS84", accuracy_m="1")
    assert media.correct_photo(tx, tx.picture["photo_id"], body)["revision"] == 2
    assert [table for table, _ in tx.writes] == ["photo_content_revisions"]
    assert tx.frozen == [] and tx.resources == []


def test_existing_manual_cycle_time_correction_uses_unique_round_and_appends_context():
    tx = known_pond_tx()
    tx.old.update(state="UNIT_CYCLE", cycle_id=uuid4())
    tx.picture.update(assignment_state="UNIT_CYCLE", cycle_id=tx.old["cycle_id"])
    target = cycle(tx, cycle_id=tx.old["cycle_id"])
    tx.cycles = [target]
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1, reason="核对原照片时间",
                                  capture_at="2026-10-10T08:00:00Z", time_source="USER_REPORTED")
    assert media.correct_photo(tx, tx.picture["photo_id"], body)["revision"] == 2
    assignments = [values for table, values in tx.writes if table == "photo_assignment_revisions"]
    assert len(assignments) == 1
    assert (assignments[0]["unit_id"], assignments[0]["cycle_id"], assignments[0]["method"]) == (
        tx.unit, target["cycle_id"], "MANUAL",
    )
    assert tx.old["assignment_version"] == 1
    assert not any("unit_geometry_versions" in query for query, _ in tx.queries)


def test_assigned_virtual_filter_and_both_photo_and_date_queries_cover_new_state(tmp_path):
    org, user = str(uuid4()), str(uuid4())
    rows = [{"photo_id": "pond-only", "state": "UNIT_ONLY", "day": date(2026, 10, 9)},
            {"photo_id": "round", "state": "UNIT_CYCLE", "day": date(2026, 10, 10)},
            {"photo_id": "pending", "state": "UNASSIGNED", "day": None}]
    state = SimpleNamespace(queries=[])

    class Listing:
        def __init__(self):
            self.org, self.actor = org, user

        def membership(self):
            return {"status": "ACTIVE"}

        def require(self, code):
            assert code == "photos.read"

        def selected(self, query, params):
            state.queries.append((query, params))
            assert "a.state=ANY(%s::text[])" in query
            return [row for row in rows if params[1] is None or row["state"] in params[1]]

        def page(self, query, params):
            return self.selected(query, params)

        def all(self, query, params):
            if "SELECT DISTINCT u.unit_id" in query:
                return []
            return [{"capture_local_date": row["day"]} for row in self.selected(query, params)]

        def photo(self, identity):
            return next(row for row in rows if row["photo_id"] == identity)

    class Repository:
        def authenticate(self, _token):
            return {"user_id": user, "organization_id": org, "scope_kind": "COMPANY"}

        def run(self, _user, _org, apply, **_kwargs):
            return apply(Listing())

    service = FarmService(
        Repository(), private_storage_root=tmp_path, load_alert_provider_from_environment=False,
    )
    client = TestClient(install_farm_routes(FastAPI(), service=service))
    path = f"{PREFIX}/organizations/{org}/photos"
    auth = {"Authorization": "Bearer local-only"}
    for value, expected in [("ASSIGNED", ["pond-only", "round"]), ("UNIT_ONLY", ["pond-only"]),
                            ("UNIT_CYCLE", ["round"]), ("UNASSIGNED", ["pending"])]:
        response = client.get(path, params={"assignment_state": value}, headers=auth)
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert [row["photo_id"] for row in data["items"]] == expected
        assert len(data["date_options"]) == len(expected)
    assert client.get(path, params={"assignment_state": "INVALID"}, headers=auth).status_code == 422


def test_migration_only_expands_state_check_without_data_or_permission_changes():
    sql = (Path(__file__).resolve().parents[2] / "sql/postgresql/farm/106_photo_unit_only.sql").read_text()
    assert "photo_assignment_revisions_state_check" in sql and "'UNIT_ONLY'" in sql
    assert "cycle_id IS NULL" in sql and "station_id IS NOT NULL" in sql and "unit_id IS NOT NULL" in sql
    for statement in [
        "INSERT ", "UPDATE ", "DELETE ", "GRANT ", "REVOKE ", "CREATE FUNCTION", "ALTER FUNCTION",
    ]:
        assert statement not in sql.upper()


def test_missing_capture_time_uses_existing_unknown_date_and_unproven_group_functions():
    root = Path(__file__).resolve().parents[2]
    dates = (root / "sql/postgresql/farm/022_photo_auto_capture_dates.sql").read_text()
    groups = (root / "sql/postgresql/farm/027_unit_group_history.sql").read_text()
    assert "IF p.effective_capture_at IS NULL THEN why:='CAPTURE_TIME_UNKNOWN'" in dates
    photo_branch = groups.split("ELSIF TG_TABLE_NAME='photo_assignment_revisions' THEN", 1)[1].split(
        "ELSIF TG_TABLE_NAME='inventory_line_versions' THEN", 1,
    )[0]
    assert "SELECT c.effective_capture_at INTO selected_time" in photo_branch
    assert "h.effective_at<=selected_time" in groups
    assert "NEW.frozen_group_id IS NULL THEN 'UNPROVEN'" in groups
    assert "received_at" not in photo_branch and "now()" not in photo_branch

@pytest.mark.parametrize('count', [0, 1, 2])
@pytest.mark.parametrize('time_changed', [False, True])
def test_assigned_cycle_explicit_pond_change_rejudges_instead_of_requiring_cycle_pick(count, time_changed):
    tx = StatefulCorrectionTx()
    old_cycle = cycle(tx)
    tx.old.update(state='UNIT_CYCLE', cycle_id=old_cycle['cycle_id'])
    tx.picture.update(assignment_state='UNIT_CYCLE', cycle_id=old_cycle['cycle_id'])
    old_pond = tx.unit
    tx.unit, tx.station = uuid4(), uuid4()
    tx.cycles = [cycle(tx) for _ in range(count)]
    changes = {'capture_at': '2026-10-10T08:00:00Z', 'time_source': 'USER_REPORTED'} if time_changed else {}
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1,
        expected_assignment_version=1, unit_id=tx.unit, reason='核对实际拍摄塘', **changes)
    media.correct_photo(tx, tx.picture['photo_id'], body)
    assert tx.picture['unit_id'] == tx.unit != old_pond
    assert tx.picture['assignment_state'] == ('UNIT_CYCLE' if count == 1 else 'UNIT_ONLY')
    assert tx.picture['cycle_id'] == (tx.cycles[0]['cycle_id'] if count == 1 else None)
    assert tx.resources == [('unit', tx.unit, True)]

@pytest.mark.parametrize('when,count', [(None, 1), ('2026-10-10T08:00:00Z', 1), ('2026-10-10T08:00:00Z', 2)])
def test_explicit_pond_time_correction_does_not_reuse_stale_selected_cycle(when, count):
    tx = StatefulCorrectionTx()
    old_cycle = cycle(tx)
    tx.old.update(state='UNIT_CYCLE', cycle_id=old_cycle['cycle_id'])
    tx.picture.update(assignment_state='UNIT_CYCLE', cycle_id=old_cycle['cycle_id'])
    tx.unit, tx.station = uuid4(), uuid4()
    tx.cycles = [cycle(tx) for _ in range(count)]
    body = models.PhotoCorrection(client_command_id=uuid4(), expected_version=1,
        expected_assignment_version=1, unit_id=tx.unit, cycle_id=old_cycle['cycle_id'],
        capture_at=when, time_source='USER_REPORTED' if when else 'UNKNOWN', reason='原表单轮次已不适用')
    media.correct_photo(tx, tx.picture['photo_id'], body)
    expected = tx.cycles[0]['cycle_id'] if when and count == 1 else None
    assert tx.picture['unit_id'] == tx.unit and tx.picture['cycle_id'] == expected
    assert tx.picture['assignment_state'] == ('UNIT_CYCLE' if expected else 'UNIT_ONLY')
