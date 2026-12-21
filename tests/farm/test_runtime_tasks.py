"""显式运行门和真实天气状态机的纯测试；不连接数据库或外部服务。"""

import importlib
import threading
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_farm import alert_weather
from huahai_iot_farm import runtime_tasks as tasks
from huahai_iot_farm.repository import FarmError

ORG, ACTOR, STATION = uuid4(), uuid4(), uuid4()
NOW = datetime(2026, 10, 27, 12, 1, tzinfo=UTC)


def configured_service():
    # business_type：锦鲤例行任务的单公司检查要求公司是锦鲤
    tx = SimpleNamespace(org=ORG, require=lambda code: None,
                         one=lambda *_: {"version": 1, "business_type": "KOI"},
                         resource=lambda *_: {"station_id": STATION, "status": "ACTIVE"},
                         is_company_permission_owner=lambda: False)
    return SimpleNamespace(
        iot_reader=object(), alert_channels={}, pond_map_provider=object(),
        weather_provider=SimpleNamespace(configured=True, get_forecast=lambda **_: None),
        run=lambda actor, org, operation: operation(tx),
    )


def arguments(task="evaluate", *extra):
    result = ["--task", task, "--interval-seconds", "5"]
    if task not in {"pond-map", "kb-recognition"}:  # 这两个任务按持久队列逐笔授权，不接受公司或人员参数
        result += ["--company-id", str(ORG), "--actor-id", str(ACTOR)]
    if task == "weather":
        result += ["--station-id", str(STATION)]
    return [*result, *extra]


def test_import_and_default_check_do_not_run_any_task(monkeypatch, capsys):
    for module, name in [
        (tasks, "evaluate_once"), (tasks, "notify_once"),
        (tasks.pond_map_worker, "run_once"), (tasks.weather_forecast, "for_station"),
        (tasks.quality_report_worker, "run_once"), (tasks.lab_document_worker, "run_once"),
        (tasks.koi_alerts, "seed_unit_items"), (tasks.koi_summary, "run_once"),
        (tasks.ai_report_worker, "schedule"), (tasks.ai_report_worker, "run_once"),
        (tasks.kb_recognition_worker, "run_once"), (tasks.camera_routine, "camera_routine_once"),
        (tasks.camera_ai_worker, "camera_ai_once"),
    ]:
        monkeypatch.setattr(module, name, lambda *a, **k: pytest.fail("未允许执行不能处理任务"))
    importlib.reload(tasks)
    for task in tasks.TASKS:
        assert tasks.main(arguments(task), service_factory=configured_service) == 0
    assert "没有领取任务" in capsys.readouterr().out


@pytest.mark.parametrize("task", list(tasks.TASKS))
def test_default_factory_receives_only_selected_task(monkeypatch, task):
    from huahai_iot_farm import runtime

    calls = []

    def build(**values):
        calls.append(values)
        return configured_service()

    monkeypatch.setattr(runtime, "build_farm_service", build)
    assert tasks.main(arguments(task)) == 0
    assert calls == [{"task": task}]


def test_default_evaluation_factory_ignores_unrelated_bad_supplier_settings(monkeypatch):
    from huahai_iot_farm import runtime

    monkeypatch.setenv("HUAI_FARM_TENCENT_WEATHER_KEY_FILE", "/bad-weather")
    monkeypatch.setenv("HUAI_FARM_WECHAT_LOGIN_FILE", "/bad-wechat")
    monkeypatch.setenv("HUAI_FARM_ALERT_SETTINGS_FILE", "/bad-alerts")
    monkeypatch.setenv("HUAI_SENSOR_VISION_ENABLED", "true")
    monkeypatch.setenv("HUAI_POND_MAP_EXTERNAL_PROCESSING_APPROVED", "true")
    monkeypatch.setattr(runtime, "protected_file", lambda *_a, **_k: pytest.fail("预警评估不能读无关密钥"))

    def build(*, task):
        assert runtime.provider_options(task=task) == {}
        return configured_service()

    monkeypatch.setattr(runtime, "build_farm_service", build)
    assert tasks.main(arguments()) == 0


@pytest.mark.parametrize("task", list(tasks.TASKS))
def test_explicit_once_uses_only_selected_existing_runner(monkeypatch, task):
    calls = []
    monkeypatch.setattr(tasks, "evaluate_once", lambda *a, **k: calls.append("evaluate") or {})
    monkeypatch.setattr(tasks, "notify_once", lambda *a, **k: calls.append("notifications") or {})
    monkeypatch.setattr(tasks.pond_map_worker, "run_once", lambda *a, **k: calls.append("pond-map") or False)
    monkeypatch.setattr(tasks, "refresh_weather_once", lambda *a, **k: calls.append("weather") or {})
    monkeypatch.setattr(
        tasks.quality_report_worker, "run_once", lambda *a, **k: calls.append("quality-reports") or {}
    )
    monkeypatch.setattr(
        tasks.lab_document_worker, "run_once", lambda *a, **k: calls.append("lab-documents") or {}
    )
    monkeypatch.setattr(tasks, "koi_routine_once", lambda *a, **k: calls.append("koi-routine") or {})
    monkeypatch.setattr(
        tasks.kb_recognition_worker, "run_once", lambda *a, **k: calls.append("kb-recognition") or False
    )
    monkeypatch.setattr(tasks, "ai_reports_once", lambda *a, **k: calls.append("ai-reports") or {})
    monkeypatch.setattr(
        tasks.camera_routine, "camera_routine_once", lambda *a, **k: calls.append("camera-routine") or {}
    )
    monkeypatch.setattr(
        tasks.camera_ai_worker, "camera_ai_once", lambda *a, **k: calls.append("camera-ai") or {}
    )
    assert tasks.main(arguments(task, "--execute", "--once"), service_factory=configured_service) == 0
    assert calls == [task]


def test_ai_reports_round_schedules_before_claiming(monkeypatch):
    monkeypatch.setattr(tasks, "_ai_schedule_last", {})
    calls = []
    monkeypatch.setattr(tasks.ai_report_worker, "schedule",
                        lambda service, actor, company, **k: calls.append(("schedule", actor, company)) or 2)
    monkeypatch.setattr(tasks.ai_report_worker, "run_once",
                        lambda service, actor, company, **k: calls.append(("run", actor, company)) or True)
    result = tasks.run_once(configured_service(), "ai-reports", interval_seconds=5,
                            actor_id=ACTOR, company_id=ORG)
    assert calls == [("schedule", ACTOR, ORG), ("run", ACTOR, ORG)]
    assert result == {"scheduled": 2, "processed": True} and not tasks.incomplete(result)


def test_ai_reports_schedule_failure_still_claims(monkeypatch, caplog):
    monkeypatch.setattr(tasks, "_ai_schedule_last", {})

    def broken(*_a, **_k):
        raise FarmError("RETRYABLE_UNAVAILABLE", "数据服务暂时不可用", 503)

    monkeypatch.setattr(tasks.ai_report_worker, "schedule", broken)
    monkeypatch.setattr(tasks.ai_report_worker, "run_once", lambda *a, **k: True)
    assert tasks.ai_reports_once(configured_service(), ACTOR, ORG) == {"scheduled": 0, "processed": True}
    assert "RETRYABLE_UNAVAILABLE" in caplog.text


def test_ai_reports_schedule_is_throttled_per_company(monkeypatch):
    from huahai_iot_farm.ai_report_periods import LOCAL

    monkeypatch.setattr(tasks, "_ai_schedule_last", {})
    clock = {"now": datetime(2026, 12, 17, 6, 1, tzinfo=LOCAL)}
    monkeypatch.setattr(tasks, "_ai_schedule_clock", lambda: clock["now"])
    scheduled = []
    monkeypatch.setattr(tasks.ai_report_worker, "schedule",
                        lambda service, actor, company, **k: scheduled.append((company, k["now"])) or 0)
    monkeypatch.setattr(tasks.ai_report_worker, "run_once", lambda *a, **k: False)
    other = uuid4()

    def tick(minutes, company=ORG):
        clock["now"] += timedelta(minutes=minutes)
        before = len(scheduled)
        tasks.ai_reports_once(configured_service(), ACTOR, company)
        return len(scheduled) > before

    assert tick(0)                 # 启动后第一轮立即排
    assert not tick(3)             # 06:04，不到 10 分钟、同一钟点
    assert tick(0, other)          # 别的公司各算各的
    assert tick(8)                 # 06:12，满 10 分钟
    assert not tick(5)             # 06:17
    assert tick(38)                # 06:55
    assert tick(6)                 # 07:01，换了钟点（距上次只有 6 分钟也排）
    assert not tick(3)             # 07:04
    assert scheduled[0][1] == datetime(2026, 12, 17, 6, 1, tzinfo=LOCAL)


def test_ai_reports_factory_only_builds_its_own_model_client(monkeypatch):
    from huahai_iot_farm import ai_report_llm, runtime

    client = object()
    monkeypatch.setattr(ai_report_llm, "build_from_environment", lambda **_kw: client)
    assert runtime.provider_options(task="ai-reports", load_alert_provider_from_environment=False) == {
        "ai_report_provider": client}
    assert "ai_report_provider" not in runtime.provider_options(task="evaluate")


def test_camera_ai_factory_builds_its_client_only_when_enabled(monkeypatch, tmp_path):
    from huahai_iot_farm.runtime import provider_options

    key = tmp_path / "model.key"
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)
    for name, value in {
        "HUAI_CAMERA_AI_ENABLED": "false",
        "HUAI_CAMERA_AI_EXTERNAL_PROCESSING_APPROVED": "true",
        "HUAI_CAMERA_AI_PRICES": '{"qwen3.8-flash":{"input":0.8,"output":2.7},'
                                 '"qwen3.8-max-0902":{"input":12,"output":36}}',
        "HUAI_SENSOR_VISION_API": "bailian",
        "HUAI_SENSOR_VISION_ENDPOINT": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "HUAI_SENSOR_VISION_ALLOWED_ORIGIN": "https://dashscope.aliyuncs.com",
        "HUAI_SENSOR_VISION_KEY_FILE": str(key),
    }.items():
        monkeypatch.setenv(name, value)
    assert provider_options(task="camera-ai") == {}
    monkeypatch.setenv("HUAI_CAMERA_AI_ENABLED", "true")
    options = provider_options(task="camera-ai")
    assert set(options) == {"camera_ai_provider"}
    # 只有走计量外壳的才会计费
    assert hasattr(options["camera_ai_provider"]._provider.transport, "__wrapped__")
    key.unlink()
    with pytest.raises(RuntimeError):
        provider_options(task="camera-ai")


def test_task_preflight_checks_the_named_company_without_claiming_work(monkeypatch):
    service = configured_service()
    wrong_company = uuid4()
    visited = []

    def run(actor, org, operation):
        assert actor == {"user_id": ACTOR, "_independent_runtime_task": True}
        visited.append(org)
        if org == wrong_company:
            raise FarmError("SCOPE_FORBIDDEN", "任务身份不属于该公司", 403)
        return configured_service().run(actor, org, operation)

    service.run = run
    monkeypatch.setattr(tasks, "run_once", lambda *_a, **_k: pytest.fail("检查期间不处理任务"))
    assert tasks.main(arguments(), service_factory=lambda: service) == 0
    args = arguments()
    args[args.index("--company-id") + 1] = str(wrong_company)
    assert tasks.main(args, service_factory=lambda: service) == 1
    assert visited == [ORG, wrong_company]


def test_preflight_wait_is_incomplete_for_single_run_and_does_not_report_success(monkeypatch, capsys):
    monkeypatch.setattr(tasks.lab_document_worker, "run_once", lambda *_: {
        "processed": False, "state": "PREFLIGHT_WAIT"
    })
    result = tasks.main(arguments("lab-documents", "--execute", "--once"), service_factory=configured_service)
    assert result == 1
    output = capsys.readouterr().out
    assert "未完成" in output and "任务一轮已结束" not in output


@pytest.mark.parametrize("task,module,function", [
    ("evaluate", tasks, "evaluate_once"),
    ("notifications", tasks, "notify_once"),
    ("weather", tasks, "refresh_weather_once"),
])
def test_actor_tasks_explicitly_request_per_transaction_independent_identity_check(
    monkeypatch, task, module, function
):
    actors = []

    def run(service, actor, company, *args, **kwargs):
        assert company == ORG
        actors.append(actor)
        return {}

    monkeypatch.setattr(module, function, run)
    assert tasks.main(arguments(task, "--execute", "--once"), service_factory=configured_service) == 0
    assert actors == [{"user_id": ACTOR, "_independent_runtime_task": True}]


@pytest.mark.parametrize("task,attribute", [
    ("notifications", "alert_channels"),
    ("pond-map", "pond_map_provider"), ("weather", "weather_provider"),
])
def test_missing_dependency_fails_before_any_execution(monkeypatch, task, attribute):
    service = configured_service()
    setattr(service, attribute, None)
    monkeypatch.setattr(tasks, "run_once", lambda *a, **k: pytest.fail("缺少配置不能领取或执行"))
    assert tasks.main(arguments(task, "--execute", "--once"), service_factory=lambda: service) == 1


def test_disabled_service_or_factory_error_is_private_and_fail_closed(capsys):
    assert tasks.main(arguments(), service_factory=lambda: None) == 1

    def broken():
        raise RuntimeError("SECRET_DSN_AND_PROVIDER_KEY")

    assert tasks.main(arguments("notifications", "--execute"), service_factory=broken) == 1
    output = capsys.readouterr().out
    assert "SECRET_DSN" not in output and "私密错误" in output


@pytest.mark.parametrize("argv", [
    ["--task", "evaluate", "--interval-seconds", "5"],
    ["--task", "pond-map", "--interval-seconds", "0"],
    ["--task", "pond-map", "--interval-seconds", "5", "--once"],
])
def test_invalid_parameters_do_not_even_load_factory(argv):
    assert tasks.main(argv, service_factory=lambda: pytest.fail("参数错误不能读取运行配置或连接")) == 1


@pytest.mark.parametrize("changes", [
    {"interval_seconds": 0}, {"interval_seconds": True}, {"interval_seconds": 31},
    {"company_id": None}, {"actor_id": None}, {"station_id": STATION},
])
def test_invalid_evaluation_settings_are_rejected(changes):
    settings = {"actor_id": ACTOR, "company_id": ORG, "interval_seconds": 5} | changes
    with pytest.raises(ValueError):
        tasks.check_task(configured_service(), "evaluate", **settings)


def test_weather_requires_base_and_map_cannot_pretend_company_filter():
    with pytest.raises(ValueError, match="基地"):
        tasks.check_task(configured_service(), "weather", actor_id=ACTOR, company_id=ORG, interval_seconds=5)
    with pytest.raises(ValueError, match="过滤"):
        tasks.check_task(configured_service(), "pond-map", company_id=ORG, interval_seconds=5)


def test_forever_error_is_sanitized_and_waits_without_immediate_retry(monkeypatch, caplog):
    stopping = threading.Event()
    waits = []

    def wait(delay):
        waits.append(delay)
        stopping.set()

    def broken(*args, **kwargs):
        raise RuntimeError("SECRET_HTTP_BODY")

    monkeypatch.setattr(stopping, "wait", wait)
    monkeypatch.setattr(tasks, "run_once", broken)
    tasks.run_forever(
        configured_service(), "notifications", actor_id=ACTOR, company_id=ORG,
        interval_seconds=7, stop_event=stopping,
    )
    assert waits == [7] and "任务失败" in caplog.text and "SECRET_HTTP_BODY" not in caplog.text


def test_stop_signal_finishes_current_iteration_and_restores_handlers(monkeypatch):
    handlers, installed, calls = {}, {}, []
    for sig in (tasks.signal.SIGTERM, tasks.signal.SIGINT):
        handlers[sig] = object()
    monkeypatch.setattr(tasks.signal, "getsignal", lambda sig: handlers[sig])

    def register(sig, handler):
        installed[sig] = handler

    def finish(service, task, *, interval_seconds, actor_id, company_id, **_):
        assert task == "evaluate" and actor_id == ACTOR
        assert company_id == ORG and interval_seconds == 5
        calls.append("started")
        installed[tasks.signal.SIGTERM]()
        calls.append("persisted")
        return {}

    monkeypatch.setattr(tasks.signal, "signal", register)
    monkeypatch.setattr(tasks, "run_once", finish)
    tasks.run_forever(configured_service(), "evaluate", actor_id=ACTOR, company_id=ORG, interval_seconds=5)
    assert calls == ["started", "persisted"] and installed == handlers


def test_once_stop_signal_allows_durable_finish_before_exit(monkeypatch):
    installed, original, calls = {}, object(), []
    monkeypatch.setattr(tasks.signal, "getsignal", lambda sig: original)
    monkeypatch.setattr(tasks.signal, "signal", lambda sig, handler: installed.update({sig: handler}))

    def finish(*args, **kwargs):
        calls.append("started")
        installed[tasks.signal.SIGTERM]()
        calls.append("durable-finish")
        return {}

    monkeypatch.setattr(tasks, "run_once", finish)
    result = tasks.main(arguments("notifications", "--execute", "--once"), service_factory=configured_service)
    assert result == 0
    assert calls == ["started", "durable-finish"]
    assert set(installed.values()) == {original}


class WeatherScene:
    def __init__(self):
        self.active = False
        self.calls = 0
        self.callback = None
        self.codes = {"iot.weather.configure", "iot.weather.read"}
        self.org, self.actor = ORG, ACTOR
        self.station = {
            "organization_id": ORG, "station_id": STATION, "name": "本地合成基地",
            "latitude": 21.7, "longitude": 112.0, "version": 1,
            "source_type": "MANUAL", "data_truth": "REAL", "status": "ACTIVE",
        }
        self.source = {
            "version": 1, "provider": "TENCENT_LOCATION", "observed_point_ids": [],
            "station_snapshot": alert_weather._position(self.station),
            "location_proof": {**self.station, "coordinate_system": "WGS84"},
        }
        self.requests, self.receipts, self.batches = {}, {}, []
        self.service = configured_service()
        self.service.run = self.run
        self.service.weather_provider = SimpleNamespace(configured=True, get_forecast=self.provider)

    def provider(self, **params):
        assert not self.active, "外部调用不可持有业务事务"
        assert params["station_id"] == STATION and params["organization_id"] == ORG
        self.calls += 1
        if self.callback:
            self.callback()
        return {
            "state": "AVAILABLE", "items": [{"temperature_c": "25"}],
            "issued_at": NOW.isoformat(), "valid_from": NOW.isoformat(),
            "valid_until": (NOW + timedelta(hours=24)).isoformat(),
        }

    def run(self, actor, organization, operation):
        assert actor == {"user_id": ACTOR, "_independent_runtime_task": True}
        assert organization == ORG and not self.active
        self.active = True
        try:
            return operation(self)
        finally:
            self.active = False

    def permissions(self):
        return self.codes

    def is_company_permission_owner(self):
        return False

    def require(self, permission):
        if permission not in self.codes:
            raise FarmError("SCOPE_FORBIDDEN", "权限已收回", 403)

    def resource(self, kind, identifier):
        assert kind == "station" and identifier == STATION
        return self.station

    def one(self, sql, params=()):
        if "farm.alert_weather_sources" in sql:
            return self.source
        if "farm.alert_weather_refreshes" in sql:
            return self.requests.get(params[1])
        raise AssertionError(sql)

    def insert(self, table, values):
        row = {key: value.obj if hasattr(value, "obj") else value for key, value in values.items()}
        if table == "alert_weather_refreshes":
            self.requests[row["request_id"]] = row
        elif table == "alert_weather_batches":
            self.batches.append(row)
        else:
            raise AssertionError(table)
        return row

    def command(self, route, body, apply):
        if body.client_command_id not in self.receipts:
            self.receipts[body.client_command_id] = deepcopy(apply())
        return deepcopy(self.receipts[body.client_command_id])

    def execute(self, sql, params=()):
        if "SET status='FETCHING'" in sql:
            self.requests[params[1]]["status"] = "FETCHING"
        elif "SET status=%s,response=%s" in sql:
            self.requests[params[3]].update(status=params[0], response=params[1].obj)
        elif "SET status='STALE'" in sql:
            self.requests[params[1]]["status"] = "STALE"
        else:
            raise AssertionError(sql)

    def refresh(self, now=NOW):
        return tasks.run_once(
            self.service, "weather", actor_id=ACTOR, company_id=ORG,
            station_id=STATION, interval_seconds=3600, now=now,
        )


def test_weather_same_utc_slot_reuses_durable_command_after_restart():
    scene = WeatherScene()
    first = scene.refresh()
    second = scene.refresh(NOW.astimezone(timezone(timedelta(hours=-4))) + timedelta(minutes=10))
    assert first["status"] == "COMPLETED" and second["replayed"] is True
    assert first["request_id"] == second["request_id"]
    assert scene.calls == 1 and len(scene.receipts) == len(scene.batches) == 1


def test_weather_concurrent_same_slot_does_not_call_provider_twice():
    scene = WeatherScene()
    nested = []
    scene.callback = lambda: nested.append(scene.refresh())
    first = scene.refresh()
    assert first["status"] == "COMPLETED" and nested[0]["status"] == "FETCHING"
    assert nested[0]["request_id"] == first["request_id"] and scene.calls == 1


def test_weather_crash_after_claim_is_not_reissued_and_new_slot_is_new_capture():
    scene = WeatherScene()

    def crashed():
        raise KeyboardInterrupt

    scene.callback = crashed
    with pytest.raises(KeyboardInterrupt):
        scene.refresh()
    old = next(iter(scene.requests.values()))
    assert old["status"] == "FETCHING" and scene.calls == 1
    assert scene.refresh()["status"] == "FETCHING" and scene.calls == 1
    scene.callback = None
    new = scene.refresh(NOW + timedelta(hours=1))
    assert new["request_id"] != old["request_id"] and new["status"] == "COMPLETED"
    assert old["status"] == "FETCHING" and scene.calls == 2 and len(scene.requests) == 2


def test_weather_permission_removed_during_transport_cannot_save_or_retry_old_call():
    scene = WeatherScene()
    scene.callback = lambda: scene.codes.clear()
    with pytest.raises(FarmError):
        scene.refresh()
    assert not scene.batches and scene.calls == 1
    scene.codes = {"iot.weather.configure", "iot.weather.read"}
    scene.callback = None
    assert scene.refresh()["status"] == "FETCHING" and scene.calls == 1


def test_weather_changed_source_discards_result_and_changes_next_command():
    scene = WeatherScene()
    scene.callback = lambda: scene.source.update(version=2)
    first = scene.refresh()
    assert first["status"] == "STALE" and not scene.batches
    scene.callback = None
    second = scene.refresh()
    assert second["status"] == "COMPLETED" and first["request_id"] != second["request_id"]


def test_weather_failed_transport_is_saved_without_private_exception(capsys):
    scene = WeatherScene()

    def failed():
        raise RuntimeError("SECRET_WEATHER_URL")

    scene.callback = failed
    result = scene.refresh()
    assert result["status"] == "FAILED" and not scene.batches
    assert scene.requests[result["request_id"]]["response"]["reason_code"] == "WEATHER_PROVIDER_ERROR"
    assert "SECRET_WEATHER_URL" not in capsys.readouterr().out


def test_once_unfinished_result_is_nonzero_and_never_prints_response(monkeypatch, capsys):
    monkeypatch.setattr(tasks, "run_once", lambda *a, **k: {"status": "FETCHING", "secret": "PRIVATE"})
    assert tasks.main(arguments("weather", "--execute", "--once"), service_factory=configured_service) == 1
    output = capsys.readouterr().out
    assert "没有自动重发" in output and "PRIVATE" not in output
