"""多公司有界轮转纯测试；不连接数据库或供应商。"""

import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from huahai_iot_farm import repository, runtime_tasks, task_scopes
from huahai_iot_farm.permissions import OWNER_ONLY, PERMISSION_CODES


def scope(number, station=None):
    return {"organization_id": str(UUID(int=number)), "station_id": station}


def service(rows, actors=None):
    calls = []

    class Tx:
        def one(self, sql, params=()):
            calls.append((sql, params))
            if "runtime_task_session" in sql:
                return {"allowed": True}
            return {"actor_id": (actors or {}).get(str(params[0]), str(uuid4()))}

        def all(self, sql, params=()):
            calls.append((sql, params))
            return rows

    return SimpleNamespace(
        repository=SimpleNamespace(run=lambda actor, company, operation, **kwargs: operation(Tx()))
    ), calls


def test_scope_read_is_readonly_and_default_check_does_not_ensure_or_execute():
    runtime, calls = service([scope(1)])
    task_scopes.check(runtime)
    assert all("runtime_task_session" in sql for sql, _ in calls)
    assert task_scopes.page(runtime, "quality-reports") == [scope(1)]
    assert calls[-1][1] == ("quality-reports", None, None, 32)
    assert not any("ensure_runtime" in sql for sql, _ in calls)


@pytest.mark.parametrize("rows", [[scope(2), scope(1)], [scope(1), scope(1)], [scope(1)] * 33])
def test_scope_page_rejects_nonadvancing_or_unbounded_result(rows):
    runtime, _ = service(rows)
    with pytest.raises(RuntimeError):
        task_scopes.page(runtime, "evaluate")


def test_scope_cursor_preserves_station_dimension():
    station = str(UUID(int=3))
    runtime, calls = service([scope(2, station)])
    task_scopes.page(runtime, "weather", (str(UUID(int=2)), str(UUID(int=1))))
    assert calls[-1][1][1:3] == (str(UUID(int=2)), str(UUID(int=1)))
    with pytest.raises(RuntimeError):
        task_scopes.page(runtime, "weather", (str(UUID(int=2)), station))


def test_actor_ensure_and_context_are_isolated_per_work_item_and_reset_on_error():
    runtime, _ = service([], {str(UUID(int=1)): "actor-one", str(UUID(int=2)): None})

    def operation(actor, company, station):
        assert task_scopes.current_scope.get() == (company, "actor-one")
        raise ValueError("synthetic failure")

    with pytest.raises(ValueError):
        task_scopes.execute(runtime, scope(1), operation)
    assert task_scopes.current_scope.get() is None
    assert task_scopes.execute(runtime, scope(2), operation)["state"] == "SCOPE_UNAVAILABLE"


def test_one_failed_company_does_not_stop_next_company():
    runtime, _ = service([scope(1), scope(2)])
    visited = []

    def operation(actor, company, station):
        visited.append(company)
        if company == str(UUID(int=1)):
            raise RuntimeError("one company failed")
        return {"processed": True}

    result = task_scopes.run_once(runtime, "quality-reports", operation)
    assert result["scopes"] == 2 and result["failed"] == 1 and result["processed"]
    assert set(visited) == {str(UUID(int=1)), str(UUID(int=2))}


def test_slow_company_does_not_prevent_next_page_or_other_company_next_round(monkeypatch):
    stop, slow_started, release, done = (threading.Event() for _ in range(4))
    counts, cursors = {}, []
    monkeypatch.setattr(task_scopes, "PAGE_SIZE", 1)

    def page(runtime, task, cursor=None):
        cursors.append(cursor)
        if cursor is None:
            return [scope(1)]
        if cursor[0] == str(UUID(int=1)):
            return [scope(2)]
        return []

    monkeypatch.setattr(task_scopes, "page", page)
    runtime, _ = service([])

    def operation(actor, company, station):
        counts[company] = counts.get(company, 0) + 1
        if company == str(UUID(int=1)):
            slow_started.set()
            assert release.wait(5)
        elif counts[company] >= 2:
            done.set()
            stop.set()
            release.set()
        return {"processed": True}

    runner = threading.Thread(
        target=task_scopes.run_forever,
        args=(runtime, "quality-reports", operation),
        kwargs={"interval_seconds": 0.01, "stopping": stop},
    )
    runner.start()
    try:
        assert slow_started.wait(2)
        assert done.wait(3)
    finally:
        stop.set()
        release.set()
        runner.join(5)
    assert not runner.is_alive()
    assert counts[str(UUID(int=1))] == 1
    assert counts[str(UUID(int=2))] >= 2
    assert any(cursor and cursor[0] == str(UUID(int=1)) for cursor in cursors)


@pytest.mark.parametrize("task", sorted(task_scopes.TASKS))
def test_all_company_cli_uses_existing_worker_without_fixed_user_input(monkeypatch, task):
    from test_runtime_tasks import configured_service

    runtime = configured_service()
    checks, operations = [], []
    monkeypatch.setattr(task_scopes, "check", lambda service: checks.append("check"))
    monkeypatch.setattr(
        task_scopes,
        "run_once",
        lambda service, kind, operation: operations.append(kind) or {"processed": False},
    )
    args = ["--task", task, "--interval-seconds", "5", "--all-companies"]
    assert runtime_tasks.main(args, service_factory=lambda: runtime) == 0
    assert checks == ["check"] and not operations
    assert runtime_tasks.main([*args, "--execute", "--once"], service_factory=lambda: runtime) == 0
    assert operations == [task]
    assert runtime_tasks.main([*args, "--company-id", str(uuid4())], service_factory=lambda: runtime) == 1


def test_all_evaluation_uses_one_generic_loop_not_threads_per_company(monkeypatch):
    """新评价器一公司一个事务、每轮一次调用：不再有旧的 base/short/window 三条车道。"""
    from test_runtime_tasks import configured_service

    runtime, stop, calls = configured_service(), threading.Event(), []
    monkeypatch.setattr(
        task_scopes, "run_forever", lambda service, task, operation, **kw: operation("actor", "company", None)
    )
    monkeypatch.setattr(runtime_tasks, "evaluate_once", lambda *args, **kw: calls.append(args[1:]) or {})
    runtime_tasks.run_forever(runtime, "evaluate", interval_seconds=5, all_companies=True, stop_event=stop)
    assert calls == [({"user_id": "actor", "_independent_runtime_task": True}, "company")]
    assert task_scopes.WORKERS == 2


@pytest.mark.parametrize("active,company", [(False, "company"), (True, "wrong-company")])
def test_repository_rechecks_company_and_task_actor_before_business_callback(monkeypatch, active, company):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, *args):
            pass

    class Tx:
        def __init__(self, *args):
            pass

        def one(self, sql, params):
            assert "runtime_task_validate" in sql
            assert params == ("company", "worker")
            return {"allowed": active}

    monkeypatch.setattr(repository, "Tx", Tx)
    token = task_scopes.current_scope.set(("company", "worker"))
    try:
        with pytest.raises(repository.FarmError, match="公司或独立任务身份"):
            repository.PostgresFarmRepository(Connection).run(
                "original-requester", company, lambda tx: pytest.fail("停用后不得再领取或发布")
            )
    finally:
        task_scopes.current_scope.reset(token)


def test_154_permission_list_covers_current_baseline_without_owner_or_switch_grants():
    sql = (
        Path(__file__).resolve().parents[2] / "sql/postgresql/farm/154_runtime_task_scopes.sql"
    ).read_text()
    # 拒绝清单以最新定义为准：013 给新码（iot.alerts.handle / repairs.report / inventory.reconcile）补了拒绝，
    # 041 再补锦鲤“填手工水质”（koi.water.submit），044 再补锦鲤“管理鱼档案”（koi.fish.manage），
    # 091 再补 AI 拍照识别两码（kb_recognition.create / kb_recognition.review）
    latest = (
        Path(__file__).resolve().parents[2] / "sql/baseline/next/091_kb_recognition_permissions.sql"
    ).read_text()
    denied_catalog = latest.split("FOREACH code IN ARRAY ARRAY[", 1)[1].split("] LOOP", 1)[0]
    assert set(value.strip("'") for value in denied_catalog.split(",")) == PERMISSION_CODES - OWNER_ONLY
    grants = sql.split("code=ANY(ARRAY[", 1)[1].split("]),a)", 1)[0]
    assert "lab.external_configure" not in grants and "members." not in grants
    assert "report_standards." not in grants and "production." not in grants
    assert "session_user<>'huahai_farm_runtime'" in sql and "r.rolcanlogin" in sql
    assert "91efd8a6-6c7f-5bf8-90e2-61b46ff68b5d" in sql
    assert "UPDATE farm.business_users" not in sql and "UPDATE farm.member_permission_overrides" not in sql
    assert "ON CONFLICT" not in sql


@pytest.mark.parametrize(
    "task,target,name",
    [
        ("quality-reports", runtime_tasks.quality_report_worker, "run_once"),
        ("lab-documents", runtime_tasks.lab_document_worker, "run_once"),
        ("evaluate", runtime_tasks, "evaluate_once"),
        ("notifications", runtime_tasks, "notify_once"),
        ("weather", runtime_tasks, "refresh_weather_once"),
        ("ai-reports", runtime_tasks, "ai_reports_once"),
        ("camera-routine", runtime_tasks.camera_routine, "camera_routine_once"),
        ("camera-ai", runtime_tasks.camera_ai_worker, "camera_ai_once"),
    ],
)
def test_two_new_scopes_reach_original_runners_with_own_fixed_actor(monkeypatch, task, target, name):
    from test_runtime_tasks import configured_service

    rows = [scope(1), scope(2)]
    if task == "weather":
        for row in rows:
            row["station_id"] = str(uuid4())
    actors = {row["organization_id"]: str(uuid4()) for row in rows}
    runtime, _ = service(rows, actors)
    actual = configured_service()
    actual.repository = runtime.repository
    seen = []

    def run(service, actor, company, *args, **kwargs):
        identity = actor["user_id"] if isinstance(actor, dict) else actor
        assert identity == actors[company]
        assert task_scopes.current_scope.get() == (company, identity)
        if task == "weather":
            assert args[0] == next(row["station_id"] for row in rows if row["organization_id"] == company)
        seen.append(company)
        return {"processed": True}

    monkeypatch.setattr(target, name, run)
    result = runtime_tasks.run_once(actual, task, interval_seconds=5, all_companies=True)
    assert result["scopes"] == 2 and result["failed"] == 0 and result["processed"]
    assert set(seen) == set(actors) and task_scopes.current_scope.get() is None


def test_all_company_preflight_wait_and_deferred_rules_still_report_incomplete():
    runtime, _ = service([scope(1)])
    for result in [{"state": "PREFLIGHT_WAIT"}, {"company_rules": {"deferred_rules": 1}}]:
        value = task_scopes.run_once(runtime, "lab-documents", lambda *args, result=result: result)
        assert value["pending"] == 1 and runtime_tasks.incomplete(value)


def test_responsibility_candidates_use_same_human_boundary_without_deleting_task_membership():
    from huahai_iot_farm import overview

    seen = []

    def all_rows(sql, params):
        seen.append(sql)
        return []

    tx = SimpleNamespace(
        org="company", require=lambda code: None, all=all_rows, one=lambda sql, params: {"fn": "installed"}
    )
    assert overview.responsibility_resources(tx) == {"units": [], "members": []}
    assert "NOT farm.runtime_task_member(m.membership_id)" in seen[-1]
    assert task_scopes.human_member_sql(SimpleNamespace(one=lambda *args: {"fn": None})) == "true"


def test_delivery_clone_guard_uses_exact_database_oid_not_port_as_identity():
    from copy import deepcopy

    from test_task_scopes_postgres import validate_clone_target

    metadata = {
        "host": "127.0.0.1",
        "port": 55241,
        "target": "huahai_farm_audit_photo_alias_delivery_20261108",
        "oid": 42369,
        "source": "huahai_pre_release_20261107",
    }
    configs = [
        {"host": metadata["host"], "port": "55241", "dbname": metadata["target"], "user": role}
        for role in ["owner", "huahai_farm_runtime", "huahai_farm_api"]
    ]
    assert validate_clone_target(configs, metadata)[2] == metadata["target"]
    for invalid in ["huahai_pre_release_20261107", "history150", "another_database"]:
        changed = deepcopy(configs)
        for config in changed:
            config["dbname"] = invalid
        with pytest.raises(AssertionError):
            validate_clone_target(changed, metadata)
    with pytest.raises(AssertionError):
        validate_clone_target(configs, {**metadata, "oid": 42370})
