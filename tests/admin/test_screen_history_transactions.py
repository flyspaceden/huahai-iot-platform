"""历史大读与首次派生排队分事务；只用内存Tx，不连接供应商/数据库。"""

from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import psycopg
import pytest
from test_screen_ponds import (
    ASSET,
    BASE,
    CONFIG,
    GATEWAY,
    NOW,
    ORG,
    POINT,
    STATION,
    UNIT,
    USER,
    Tx,
    channel,
    reading,
)

from huahai_iot_admin import screen_ponds as p
from huahai_iot_farm import history_projection as hp
from huahai_iot_farm.repository import FarmError, serializable

HASH = "a" * 64
MISSING = {
    "state": "BUILDING",
    "items": [],
    "contract_hash": HASH,
    "reason_code": "HISTORY_INDEX_MISSING_COVERAGE",
}


class HistoryTx(Tx):
    def __init__(self, repo, readonly, *, queue=False):
        super().__init__()
        self.repo, self.readonly = repo, readonly
        self.queue = queue
        self.member = repo.member
        self.allowed = set(repo.queue_permissions if not readonly else repo.read_permissions)
        if not readonly and repo.queue_hidden:
            self.units = []

    def one(self, sql, params=()):
        if "to_regprocedure(%s)" in sql:
            self.queries.append((sql, params))
            return {"available": self.repo.request_available if params == (hp.REQUEST_SIGNATURE,) else True}
        if "history_index_catalog(" in sql or "history_index_series(" in sql:
            self.queries.append((sql, params))
            if self.repo.read_error:
                raise self.repo.read_error
            if self.queue:
                self.repo.probes.append(params)
                return {"value": deepcopy(self.repo.probe_value)}
            return {"value": deepcopy(self.repo.value)}
        if "transaction_read_only" in sql:
            self.queries.append((sql, params))
            return {"writable": not self.readonly}
        if "history_request_window(" in sql:
            assert not self.readonly, "长读事务不得写派生进度"
            self.queries.append((sql, params))
            self.repo.requests.append(params)
            if self.repo.queue_errors:
                error = self.repo.queue_errors.pop(0)
                if error:
                    raise error
            return {"queued": self.repo.queued}
        if "SELECT set_config('lock_timeout'" in sql:
            self.queries.append((sql, params))
            return {}
        return super().one(sql, params)


class Repository:
    def __init__(self, value):
        self.value = value
        self.member = Tx().member
        self.events, self.requests, self.transactions = [], [], []
        self.read_permissions = {"iot.telemetry.read"}
        self.queue_permissions = {"iot.telemetry.read"}
        self.queue_hidden, self.request_available = False, True
        self.queue_errors, self.queued = [], 1
        self.read_error = None
        self.probes, self.probe_value = [], deepcopy(MISSING)
        self.link_calls = 0
        self.active = False

    def linked_actor(self, _):
        self.link_calls += 1
        return {"user_id": "linked"}

    def run(self, actor, org, callback, *, read_only=False, **options):
        assert not self.active, "排队必须等只读事务结束后再执行"
        assert (actor, str(org)) == ("linked", ORG)
        assert options.get("admin_id") == USER.user_id and options.get("iam_stations") == [BASE]
        assert not options.get("platform_super_admin") and not options.get("platform_permission_admin")
        self.events.append(("begin", read_only))
        self.active = True
        tx = HistoryTx(self, read_only, queue=not read_only)
        self.transactions.append(tx)
        try:
            return serializable(callback(tx))
        finally:
            self.active = False
            self.events.append(("end", read_only))

    def service(self):
        def legacy(actor, org, callback):
            self.events.append(("legacy_serializable", False))
            return serializable(callback(HistoryTx(self, False)))

        return SimpleNamespace(repository=self, run=legacy)


def call(repo, route="catalog"):
    args = (repo.service(), USER, STATION, "published", CONFIG, UNIT)
    if route == "catalog":
        return p.history_channels(*args, start=NOW - timedelta(days=7), end=NOW)
    return p.series(
        *args,
        start=NOW - timedelta(days=7),
        end=NOW,
        gateway=GATEWAY,
        channel="oxygen",
        metric=41206,
        point=POINT,
        physical=ASSET,
        asset="technical-asset",
        output_unit="mg/L",
        buckets=48,
    )


@pytest.mark.parametrize("route", ["catalog", "series"])
def test_missing_first_read_finishes_readonly_then_authenticated_short_queue(route):
    repo = Repository(MISSING)
    value = call(repo, route)
    assert value["module_status"] == "UPDATING" and value["complete"] is False and value["items"] == []
    assert repo.events == [("begin", True), ("end", True), ("begin", False), ("end", False)]
    assert repo.link_calls == 2 and len(repo.requests) == 1
    assert repo.probes == []
    assert repo.requests[0][0] == UNIT
    assert not any("history_request_window(" in sql for sql, _ in repo.transactions[0].queries)
    assert not any("history_index_" in sql for sql, _ in repo.transactions[1].queries)


@pytest.mark.parametrize("route", ["catalog", "series"])
def test_only_short_queue_busy_is_updating_and_next_fixed_window_retries(route):
    repo = Repository(MISSING)
    repo.queue_errors = [FarmError("RETRYABLE_UNAVAILABLE", "繁忙", 503), None]
    first, second = call(repo, route), call(repo, route)
    assert first == second and first["module_status"] == "UPDATING" and not first["complete"]
    assert len(repo.requests) == 2 and repo.requests[0] == repo.requests[1]


@pytest.mark.parametrize(
    "code,status",
    [
        ("SCOPE_FORBIDDEN", 403),
        ("RESOURCE_NOT_FOUND", 404),
        ("HISTORY_INDEX_RESPONSE_INVALID", 503),
        ("HISTORY_INDEX_UNAVAILABLE", 503),
    ],
)
def test_queue_authority_or_contract_errors_are_not_swallowed(code, status):
    repo = Repository(MISSING)
    denied = FarmError(code, "拒绝", status)
    repo.queue_errors = [denied]
    with pytest.raises(FarmError) as error:
        call(repo)
    assert error.value is denied


@pytest.mark.parametrize("revoked", ["function", "pond"])
def test_scope_is_rechecked_before_any_bootstrap_after_long_read(revoked):
    repo = Repository(MISSING)
    if revoked == "function":
        repo.queue_permissions = set()
    else:
        repo.queue_hidden = True
    with pytest.raises(FarmError) as error:
        call(repo)
    assert error.value.status in {403, 404} and repo.requests == []


@pytest.mark.parametrize(
    "value",
    [
        {"state": "CONTRACT_MISMATCH", "items": []},
        {"state": "READY", "items": [], "contract_hash": "invalid"},
    ],
)
def test_read_contract_errors_never_create_a_write_transaction(value):
    repo = Repository(value)
    with pytest.raises(FarmError) as error:
        call(repo)
    assert error.value.status == 503 and repo.requests == []
    assert repo.events == [("begin", True), ("end", True)]


@pytest.mark.parametrize("route", ["catalog", "series"])
def test_ready_full_json_matches_legacy_execution_without_any_queue(monkeypatch, route):
    item = (
        {**channel(), "physical_asset_id": ASSET, "source_types": ["DEVICE"]}
        if route == "catalog"
        else reading(observed_at=(NOW - timedelta(minutes=1)).isoformat())
    )
    repo = Repository({"state": "READY", "items": [item], "contract_hash": HASH})
    actual = call(repo, route)
    helper = p._run_history_read

    def legacy(service, user, station, revision_id, config, unit_id, operation):
        return service.run(p._actor(service, user, station), station.organization_id, operation)

    monkeypatch.setattr(p, "_run_history_read", legacy)
    expected = call(repo, route)
    monkeypatch.setattr(p, "_run_history_read", helper)
    assert actual == expected and actual["complete"] is True and actual["items"]
    assert repo.requests == [] and repo.events[:2] == [("begin", True), ("end", True)]


def test_missing_request_rpc_is_not_silently_reported_as_successful_initialization():
    repo = Repository(MISSING)
    repo.request_available = False
    with pytest.raises(FarmError) as error:
        call(repo)
    assert error.value.status == 503 and repo.requests == []


def test_zero_new_bootstrap_does_not_turn_missing_read_into_ready():
    repo = Repository(MISSING)
    repo.queued = 0
    value = call(repo)
    assert not value["complete"] and value["module_status"] == "UPDATING" and repo.requests
    unit, since, _ = repo.requests[0]
    assert repo.probes == [(unit, since, since + 1)]


@pytest.mark.parametrize("state", ["READY", "BUILDING", "STALE"])
def test_zero_new_bootstrap_accepts_only_valid_current_contract(state):
    repo = Repository(MISSING)
    repo.queued = 0
    repo.probe_value = {**MISSING, "state": state}
    assert call(repo)["module_status"] == "UPDATING" and len(repo.probes) == 1


@pytest.mark.parametrize(
    "probe",
    [
        {"state": "CONTRACT_MISMATCH", "items": [], "contract_hash": None},
        {"state": "UNAVAILABLE", "items": []},
        {"state": "READY", "items": [], "contract_hash": "bad"},
        {"state": "READY", "items": "bad", "contract_hash": HASH},
        {"state": "BUILDING", "items": ["partial"], "contract_hash": HASH},
        None,
    ],
)
def test_zero_from_actual_request_response_cannot_hide_contract_or_format_failure(probe):
    repo = Repository(MISSING)
    repo.queued, repo.probe_value = 0, probe
    with pytest.raises(FarmError) as error:
        call(repo)
    assert error.value.status == 503 and error.value.code != "RETRYABLE_UNAVAILABLE"
    assert len(repo.requests) == len(repo.probes) == 1


@pytest.mark.parametrize("queued", [None, False, "1", {}, -1])
def test_invalid_queue_response_is_not_treated_as_transient_busy(queued):
    repo = Repository(MISSING)
    repo.queued = queued
    with pytest.raises(FarmError) as error:
        call(repo)
    assert error.value.code == "HISTORY_INDEX_RESPONSE_INVALID" and error.value.status == 503


@pytest.mark.parametrize("route", ["catalog", "series"])
@pytest.mark.parametrize(
    "message,code,status",
    [
        ("HUAI_REASON:RESOURCE_NOT_FOUND", "RESOURCE_NOT_FOUND", 404),
        ("HUAI_REASON:VALIDATION_FAILED", "VALIDATION_FAILED", 422),
    ],
)
def test_read_sql_scope_race_is_translated_without_any_queue(route, message, code, status):
    class ReadRace(psycopg.errors.RaiseException):
        @property
        def diag(self):
            return SimpleNamespace(message_primary=message)

    repo = Repository(MISSING)
    repo.read_error = ReadRace()
    with pytest.raises(FarmError) as error:
        call(repo, route)
    assert (error.value.code, error.value.status) == (code, status)
    assert repo.requests == [] and repo.events == [("begin", True), ("end", True)]


def test_unknown_read_sql_failure_is_not_masked_as_updating():
    class UnknownRead(psycopg.errors.RaiseException):
        @property
        def diag(self):
            return SimpleNamespace(message_primary="unrecognized database error")

    repo = Repository(MISSING)
    repo.read_error = UnknownRead()
    with pytest.raises(UnknownRead):
        call(repo)
    assert repo.requests == []






