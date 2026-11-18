"""批次和检测目录批量复用受控RPC，不改变范围、缺失值或分页。"""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import (
    DataTruth, InspectionRecord, InspectionStatus, OrganizationRecord,
    ProductionBatchRecord, StationRecord, SystemRole,
)
from huahai_iot_admin.permission_context import FunctionContext, current_function_context
from huahai_iot_admin.phase3 import install_phase3_routes
from huahai_iot_admin.postgres_phase3 import PostgresPhase3Mixin
from huahai_iot_admin.postgres_repository import PostgresAdminRepository
from huahai_iot_admin.repository import InMemoryAdminRepository


@pytest.mark.parametrize("code,surface,module", [
    (None, None, False), ("station:read", "BACKEND", False),
    ("inspection:read", "BACKEND", True), ("batch:read", "BACKEND", True),
    ("screen:read", "SCREEN", False), ("inspection:read", "SCREEN", True),
])
def test_station_bulk_preserves_single_lookup_capability_branch(code, surface, module):
    calls = []

    def rpc(action, statement, params=()):
        calls.append((action, statement, params))
        return {"a": {"station_id": "a"}, "missing": None} if "jsonb_object_agg" in statement else {"station_id": "a"}

    repo = SimpleNamespace(_protected_rpc=rpc, _station=lambda value: value)
    marker = current_function_context.set(FunctionContext("actor", code, surface, None) if code else None)
    try:
        PostgresAdminRepository.get_station(repo, "a")
        single = calls.pop()
        result = PostgresAdminRepository.get_stations(repo, ["missing", "a", "a"])
    finally:
        current_function_context.reset(marker)
    assert result == {"a": {"station_id": "a"}, "missing": None}
    assert len(calls) == 1 and calls[0][0] == single[0]
    assert ("function_station_context" in calls[0][1]) is module
    assert ("admin_rpc.get_station(identifier)" in calls[0][1]) is not module
    assert calls[0][2][-1] == ["a", "missing"]
    if module:
        assert calls[0][2][0] == single[2][0]


def test_batch_bulk_uses_original_assertion_and_keeps_missing():
    rpc = Mock(return_value={"a": {"batch_id": "a"}, "missing": None})
    repo = SimpleNamespace(_protected_rpc=rpc, _batch=lambda value: value)
    assert PostgresPhase3Mixin.get_batches(repo, ["missing", "a", "a"]) == {
        "a": {"batch_id": "a"}, "missing": None,
    }
    action, statement, params = rpc.call_args.args
    assert action == "batch.read" and "admin_rpc.get_batch(identifier)" in statement
    assert params == (["a", "missing"],)
    rpc.assert_called_once()


@pytest.mark.parametrize("method", [PostgresAdminRepository.get_stations, PostgresPhase3Mixin.get_batches])
def test_empty_bulk_does_not_issue_rpc(method):
    rpc = Mock()
    assert method(SimpleNamespace(_protected_rpc=rpc), []) == {}
    rpc.assert_not_called()


@pytest.mark.parametrize("method", [PostgresAdminRepository.get_stations, PostgresPhase3Mixin.get_batches])
def test_bulk_propagates_permission_denial(method):
    error = MetadataRepositoryError(403, "SCOPE_FORBIDDEN", "当前无权读取")
    rpc = Mock(side_effect=error)
    with pytest.raises(MetadataRepositoryError) as caught:
        method(SimpleNamespace(_protected_rpc=rpc), ["a"])
    assert caught.value is error and rpc.call_count == 1


def test_list_routes_bulk_matches_fallback_missing_scope_farm_visibility_and_cursor(monkeypatch):
    now = datetime(2026, 11, 10, tzinfo=UTC)
    org = OrganizationRecord("org", "公司", "ACTIVE", DataTruth.TEST_ONLY, "TEST_GENERATOR", "测试", False)
    stations = [StationRecord(code, "org", code, code, "ACTIVE", "TEST_GENERATOR", DataTruth.TEST_ONLY, "测试", False) for code in ("a", "b")]
    batches = [ProductionBatchRecord(code, station, code, "鱼", None, farm_managed=farm)
               for code, station, farm in [("b1", "a", False), ("b2", "a", False), ("b3", "b", False), ("b4", "a", True), ("b5", "a", True)]]
    inspections = [InspectionRecord("i" + str(n), batch.batch_id, 1, InspectionStatus.PENDING,
                                    {}, "digest", "actor", "MANUAL", now)
                   for n, batch in enumerate(batches)]
    repo = InMemoryAdminRepository(organizations=[org], stations=stations, batches=batches, inspections=inspections)
    original_station, original_batch = repo.get_station, repo.get_batch
    old_station, old_batch = Mock(side_effect=original_station), Mock(side_effect=original_batch)
    monkeypatch.setattr(repo, "get_station", old_station)
    monkeypatch.setattr(repo, "get_batch", old_batch)
    # RLS可使关联批次不可见；两条读取路径都应保留这个缺失结果。
    original_inspections = repo.list_inspections()
    from dataclasses import replace
    monkeypatch.setattr(repo, "list_inspections", lambda: original_inspections + [replace(inspections[0], inspection_id="missing", batch_id="absent")])
    bulk_stations = Mock(side_effect=lambda ids: {identity: original_station(identity) for identity in ids})
    bulk_batches = Mock(side_effect=lambda ids: {identity: original_batch(identity) for identity in ids})
    app = FastAPI()
    actor = SimpleNamespace(user=SimpleNamespace(user_id="actor", roles=frozenset({SystemRole.PLATFORM_SUPER_ADMIN})))
    async def authenticated():
        return actor
    install_phase3_routes(
        app, repo=repo, clock=lambda: now, authenticated_dependency=Depends(authenticated),
        write_dependency=Depends(authenticated), success=lambda request, value, **kwargs: JSONResponse({"data": value}, **kwargs),
        api_error=lambda status, reason, message: HTTPException(status, reason), record_event=lambda *args, **kwargs: None,
        can_access_station=lambda user, station: station.station_id == "a",
        farm_batch_visibility=lambda request, candidates, stations: {"b5"},
    )
    with TestClient(app) as client:
        for path in ("batches", "inspections"):
            monkeypatch.setattr(repo, "get_stations", None, raising=False)
            monkeypatch.setattr(repo, "get_batches", None, raising=False)
            old_station.reset_mock();old_batch.reset_mock()
            before = client.get("/api/iot/admin/v1/" + path + "?limit=1")
            assert before.status_code == 200 and before.headers.get("X-Next-Cursor")
            old_counts = (old_station.call_count, old_batch.call_count)
            monkeypatch.setattr(repo, "get_stations", bulk_stations)
            monkeypatch.setattr(repo, "get_batches", bulk_batches)
            bulk_stations.reset_mock();bulk_batches.reset_mock();old_station.reset_mock();old_batch.reset_mock()
            after = client.get("/api/iot/admin/v1/" + path + "?limit=1")
            assert after.status_code == 200 and after.json() == before.json()
            assert after.headers.get("X-Next-Cursor") == before.headers.get("X-Next-Cursor")
            assert old_station.call_count == old_batch.call_count == 0
            assert bulk_stations.call_count == 1 and old_counts[0] == 2
            assert bulk_batches.call_count == (1 if path == "inspections" else 0)
            if path == "inspections":
                assert old_counts[1] == 6
            full = client.get("/api/iot/admin/v1/" + path + "?limit=200").json()["data"]
            assert {row["batch_id"] for row in full} == {"b1", "b2", "b5"}
