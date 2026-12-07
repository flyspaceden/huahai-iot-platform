"""锦鲤品相评分 Task 5：领任务进程对本机专用测试库走一遍主流程（假子进程，不依赖真实模型）。

Task 4 的 HTTP 接口不在本分支：排队用公司上下文直接插 QUEUED 行（同 048 用例），结果直接读表核对。
库与清理沿用 048 用例的 world 夹具（开始、结束都清空评分表和报到表）。
"""

from types import SimpleNamespace

import psycopg
from test_koi_photo_scores_048_postgres import ORG_A, RUNTIME_DSN, _insert, world  # noqa: F401
from test_koi_score_worker import fake

from huahai_iot_farm.koi_score_worker import ScorerProcess, run_once
from huahai_iot_farm.repository import PostgresFarmRepository


def test_queued_job_gets_scored(world, tmp_path):  # noqa: F811
    dsn = RUNTIME_DSN.read_text().strip()
    service = SimpleNamespace(
        repository=PostgresFarmRepository(lambda: psycopg.connect(dsn)), private_storage_root=tmp_path
    )
    scorer = ScorerProcess(fake("ok"))
    state = {}
    try:
        assert run_once(service, scorer, state) is False  # 第一次：报心跳，没有任务
        ready = world.owner.execute("SELECT farm.koi_score_service() AS r").fetchone()["r"]
        assert ready["ready"] is True and ready["model_version"] == "koi-rank-20261205"
        score_id = _insert(world.runtime, world.a, as_company=ORG_A)
        assert run_once(service, scorer, state) is True
    finally:
        scorer.close()
    got = world.owner.execute(
        "SELECT state,score,band,reference_count FROM farm.koi_photo_scores WHERE score_id=%s", (score_id,)
    ).fetchone()
    assert got["state"] == "SUCCEEDED" and got["score"] == 82 and got["band"] == "TOP25"
    assert got["reference_count"] == 153
