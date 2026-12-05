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
