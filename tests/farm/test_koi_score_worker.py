"""锦鲤品相评分 Task 5：领任务进程的子进程管理与检查模式（不需要数据库，用假子进程）。只测主要约定。"""

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from huahai_iot_farm import koi_score_worker
from huahai_iot_farm.koi_score_worker import ScorerProcess, main

FAKE = Path(__file__).resolve().parent / "fixtures" / "fake_koi_scorer.py"


def fake(mode):
    """假子进程的启动命令。"""
    return [sys.executable, str(FAKE), mode]


def JOB(job_id):  # noqa: N802
    return {"id": job_id, "path": "/x", "variety": "KOHAKU", "length_cm": 45.0}


@pytest.fixture
def scorers():
    """用例里拉起的子进程在结束时一律关掉，不留进程。"""
    made = []

    def make(*args, **kwargs):
        made.append(ScorerProcess(*args, **kwargs))
        return made[-1]

    yield make
    for scorer in made:
        scorer.close()
        assert scorer.process is None


def test_scorer_process_roundtrip(scorers):
    p = scorers(fake("ok"))
    hello = p.start()
    assert hello["model_version"] == "koi-rank-20261205"
    assert p.score({"id": "a", "path": "/x", "variety": "KOHAKU", "length_cm": 45.0})["state"] == "SUCCEEDED"


def test_child_crash_fails_job_and_restarts(scorers):  # Review Focus 3
    p = scorers(fake("crash_on=2"))
    p.start()
    assert p.score(JOB("a"))["state"] == "SUCCEEDED"
    assert p.score(JOB("b")) == {"state": "FAILED", "failure_code": "SCORER_ERROR"}
    assert p.score(JOB("c"))["state"] == "SUCCEEDED"  # 已自动重新拉起


def test_child_hang_times_out(scorers):
    p = scorers(fake("hang"), request_timeout=1)
    p.start()
    child = p.process
    assert p.score(JOB("a")) == {"state": "FAILED", "failure_code": "TIMEOUT"}
    assert child.poll() is not None  # 卡住的子进程已被杀掉


class _Repository:
    def run(self, actor, organization_id, operation, **_):
        FakeService.calls.append("check")
        assert (actor, organization_id) == (None, None)


class FakeService:
    calls: list = []
    repository = _Repository()


def dir_with_manifest(tmp_path):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "manifest.json").write_text(json.dumps({"model_version": "koi-rank-20261205"}))
    return model_dir


def test_check_mode_starts_nothing(tmp_path, capsys, monkeypatch):
    package = tmp_path / "huahai_koi_scoring"  # 评分包由 Task 2 提供，这里只放一个 serve.py 占位
    package.mkdir()
    (package / "serve.py").write_text("")
    monkeypatch.setattr(koi_score_worker, "PACKAGE", package)
    spawned = []
    monkeypatch.setattr(koi_score_worker.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    FakeService.calls = []
    assert (
        main(
            ["--scorer-python", sys.executable, "--model-dir", str(dir_with_manifest(tmp_path))],
            service_factory=lambda **_: FakeService(),
        )
        == 0
    )
    assert "检查通过" in capsys.readouterr().out and FakeService.calls == ["check"]
    assert spawned == []


class _Tx:
    def __init__(self, calls):
        self.calls = calls

    def one(self, sql, params):
        name = sql.split("farm.koi_score_", 1)[1].split("(", 1)[0]
        self.calls.append(name)
        if name == "claim":
            job = {"score_id": "s1", "lease_token": "t1", "asset_id": str(uuid4()), "variety": "KOHAKU"}
            return {"value": {**job, "length_cm": 45.0}}
        return {"value": True}


def test_beats_while_job_in_flight(scorers, monkeypatch, tmp_path):
    """一张评得慢时，等回应期间仍按报到间隔报到（服务不会因为一张慢图显示不可用）。"""
    monkeypatch.setattr(koi_score_worker, "BEAT_SECONDS", 0.2)
    monkeypatch.setattr(koi_score_worker, "WAIT_SLICE_SECONDS", 0.1)
    calls = []
    repository = SimpleNamespace(run=lambda actor, org, operation, **_: operation(_Tx(calls)))
    service = SimpleNamespace(repository=repository, private_storage_root=tmp_path)
    assert koi_score_worker.run_once(service, scorers(fake("delay=1.5")), {}) is True
    assert calls[:2] == ["beat", "claim"] and calls[-1] == "finish"
    assert calls[2:-1].count("beat") >= 2  # 领取之后、写结果之前（子进程还在评）报到过


def test_child_env_has_no_dsn_or_pythonpath(scorers, monkeypatch, tmp_path):
    """子进程只拿白名单环境变量：看不到连接串 / 口令文件路径，也没有 PYTHONPATH。"""
    monkeypatch.setenv("HUAI_FARM_POSTGRES_DSN_FILE", str(tmp_path / "dsn"))
    monkeypatch.setenv("HUAI_FARM_POSTGRES_PASSWORD_FILE", str(tmp_path / "password"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    seen = set(scorers(fake("env")).start()["env"])
    assert not {"HUAI_FARM_POSTGRES_DSN_FILE", "HUAI_FARM_POSTGRES_PASSWORD_FILE", "PYTHONPATH"} & seen
    assert {"PATH", "LC_ALL", "OMP_NUM_THREADS", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"} <= seen


def test_stop_requested_skips_claim(scorers, tmp_path):
    """收到停止信号（含重新拉起子进程期间）后不再领取任务。"""
    calls = []
    repository = SimpleNamespace(run=lambda actor, org, operation, **_: operation(_Tx(calls)))
    service = SimpleNamespace(repository=repository, private_storage_root=tmp_path)
    stopping = threading.Event()
    stopping.set()
    assert koi_score_worker.run_once(service, scorers(fake("ok")), {}, stopping) is False
    assert "claim" not in calls


# ── 用量计量（收费第一期 Task 7）──────────────────────────────────────────────


class _StubScorer:
    """不拉子进程的评分器替身：hello 固定，score 返回给定结果（或抛给定异常）。"""

    hello = {"ready": True, "model_version": "koi-rank-20261205", "supported": {}}

    def __init__(self, result):
        self.result = result
        self.requests = []

    def ensure_started(self):
        return self.hello

    def score(self, request, *, on_wait=None):
        self.requests.append(request)
        if isinstance(self.result, BaseException):
            raise self.result
        return dict(self.result)


class _MeteredTx:
    """claim 返回带 fish_id / unit_id 的任务（112 之后的形状），记下 finish 写回的结果。"""

    def __init__(self, written, unit_id):
        self.written = written
        self.unit_id = unit_id

    def one(self, sql, params):
        if "koi_score_claim" in sql:
            job = {
                "score_id": "11111111-1111-1111-1111-111111111111",
                "organization_id": "22222222-2222-2222-2222-222222222222",
                "lease_token": "t1",
                "asset_id": str(uuid4()),
                "variety": "KOHAKU",
                "length_cm": 45.0,
                "fish_id": "33333333-3333-3333-3333-333333333333",
                "unit_id": self.unit_id,
            }
            return {"value": job}
        if "koi_score_finish" in sql:
            self.written.append(params[2].obj)
        return {"value": True}


def _metered_service(tmp_path, written, unit_id="44444444-4444-4444-4444-444444444444"):
    tx = _MeteredTx(written, unit_id)
    repository = SimpleNamespace(run=lambda actor, org, operation, **_: operation(tx))
    return SimpleNamespace(repository=repository, private_storage_root=tmp_path)


@pytest.fixture
def meter():
    from huahai_billing.meter import configure

    yield configure
    configure(None)


def test_score_is_metered(meter, tmp_path):
    from billing_fakes import Recorder

    from huahai_billing.client import CallKey, Usage

    rec = Recorder()
    meter(rec)
    written = []
    result = {
        "state": "SUCCEEDED",
        "score": 82,
        "band": "TOP25",
        "reference_count": 153,
        "raw_score": 0.91,
        "elapsed_ms": 12000,
    }
    service = _metered_service(tmp_path, written)
    assert koi_score_worker.run_once(service, _StubScorer(result), {}) is True
    score_id = "11111111-1111-1111-1111-111111111111"
    key = CallKey("IOT", "KOI_SCORING", score_id, 1, 1)
    assert rec.authorized == [
        (
            key,
            "22222222-2222-2222-2222-222222222222",
            ["44444444-4444-4444-4444-444444444444"],
            "koi-rank-20261205",
        )
    ]
    assert rec.reports == [(key, "SUCCEEDED", Usage(calls=1, seconds=12.0))]
    assert rec.report_calls[0]["model"] == "koi-rank-20261205"
    assert written == [result]  # 计量不改评分结果


def test_scorer_timeout_is_metered_unknown(meter, tmp_path):
    from billing_fakes import Recorder

    from huahai_billing.client import Usage

    rec = Recorder()
    meter(rec)
    written = []
    service = _metered_service(tmp_path, written, unit_id=None)  # 鱼没有池：object_ids 为空
    assert koi_score_worker.run_once(service, _StubScorer({"state": "FAILED", "failure_code": "TIMEOUT"}), {})
    assert rec.authorize_calls[0]["object_ids"] == []
    assert [(r[1], r[2]) for r in rec.reports] == [("UNKNOWN", Usage(calls=1, seconds=None))]
    assert written == [{"state": "FAILED", "failure_code": "TIMEOUT"}]


@pytest.mark.parametrize(
    ("result", "outcome"),
    [
        ({"state": "REJECTED", "reasons": ["BLURRY"], "elapsed_ms": 300}, "REJECTED"),
        ({"state": "FAILED", "failure_code": "SCORER_ERROR"}, "FAILED"),
    ],
)
def test_score_outcomes_map(meter, tmp_path, result, outcome):
    from billing_fakes import Recorder

    rec = Recorder()
    meter(rec)
    koi_score_worker.run_once(_metered_service(tmp_path, []), _StubScorer(result), {})
    assert [r[1] for r in rec.reports] == [outcome]


def test_exploding_billing_does_not_change_scoring(meter, tmp_path):
    """收费客户端 authorize / report 都抛异常：评分照常完成，写回的结果不变。"""
    from billing_fakes import Exploding

    meter(Exploding())
    written = []
    result = {
        "state": "SUCCEEDED",
        "score": 82,
        "band": "TOP25",
        "reference_count": 153,
        "raw_score": 0.91,
        "elapsed_ms": 12000,
    }
    assert koi_score_worker.run_once(_metered_service(tmp_path, written), _StubScorer(result), {}) is True
    assert written == [result]


def test_denied_score_is_not_run_and_not_a_scorer_error(meter, tmp_path):
    from billing_fakes import Recorder

    rec = Recorder(deny="QUOTA_EXHAUSTED")
    meter(rec)
    written = []
    scorer = _StubScorer({"state": "SUCCEEDED", "score": 82})
    assert koi_score_worker.run_once(_metered_service(tmp_path, written), scorer, {}) is True
    assert scorer.requests == []  # 没评分
    assert written == [{"state": "FAILED", "failure_code": "AI_QUOTA_EXHAUSTED"}]
    assert len(rec.authorize_calls) == 1 and rec.reports == []  # 被拒的这一笔不报用量
