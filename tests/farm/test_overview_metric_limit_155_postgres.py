"""迁移 155：farm.overview_iot 一次能查的指标从最多 12 项放宽到最多 100 项，别的都不变。

本机审计库（HUAI_FARM_REHEARSAL_*，见 scripts/dev/live_test_db.sh）。场景沿用 collection_scene；
执行和回退都在一个不提交的事务里做，结束整体回滚，库里原来是不是已执行过 155 都能跑。
"""

# ruff: noqa: F811 -- pytest 显式导入的受控 fixture。

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_reads_postgres import store
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import collection_models as models
from huahai_iot_farm import collection_service as service

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "155_overview_metric_limit.sql"
DOWN = NEXT / "rollback/155_overview_metric_limit_down.sql"
TARGET = "farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[])"


def run_file(c, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    c.execute("DROP TABLE IF EXISTS _m155_contract")  # 正式执行时随提交消失
    lines = [line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")]
    with c.transaction():
        c.execute("\n".join(lines))


@pytest.fixture
def owner():
    connect, _runtime = guarded_connections()
    with connect() as c:
        try:
            yield c
        finally:
            c.rollback()


def definition(c):
    return c.execute("SELECT md5(pg_get_functiondef(%s::regprocedure))", (TARGET,)).fetchone()[0]


def overview(c, scene, units, codes):
    """照线上：运行账号、设好人和公司后调 farm.overview_iot，返回原始文本。"""
    with c.transaction():
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (scene.s.ids["user"], scene.s.ids["org"]),
        )
        text = c.execute(
            "SELECT farm.overview_iot(%s::uuid[],'{}'::uuid[],%s::int[])::text", (units, codes)
        ).fetchone()[0]
        c.execute("RESET ROLE")
    return text


def test_up_to_100_metrics_in_one_call_with_the_same_rows(collection_scene, owner):
    scene, c, now = collection_scene, owner, datetime.now(UTC)
    gateway = scene.gateways[0]
    scene.deploy(gateway, when=now - timedelta(days=2))
    body = scene.command(
        models.SensorRegistration,
        [("GATEWAY", gateway)],
        gateway_id=gateway,
        config_revision=1,
        technical_asset_id=scene.payloads[gateway]["config"]["devices"][0]["asset_id"],
        occurred_at=now - timedelta(days=2),
        name="155 探头",
    )
    scene.run(lambda tx: service.register(tx, body))
    store(scene, now - timedelta(minutes=5), 5.1)
    units = [scene.s.ids[name] for name in ("ua", "ua2", "ub")]
    codes = [41201, 41206, *range(90001, 90099)]  # 正好 100 项，只有前两项有探头

    run_file(c, DOWN)
    few = overview(c, scene, units, codes[:12])
    with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"):
        overview(c, scene, units, codes[:13])
    run_file(c, UP)
    assert overview(c, scene, units, codes[:12]) == few
    assert overview(c, scene, units, codes) == few  # 逐字相同
    assert [r["value_text"] for r in json.loads(few)["readings"] if r["metric_code"] == 41206] == ["5.1"]
    for refused in ([units, [*codes, 90099]], [[*units, scene.s.ids["org"]], codes]):  # 101 项；看不到的塘
        with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"):
            overview(c, scene, *refused)


def test_repeatable_reversible_and_refuses_unknown_definition_or_grants(owner):
    c = owner
    run_file(c, DOWN)
    before = definition(c)
    run_file(c, UP)
    after = definition(c)
    assert after != before
    run_file(c, UP)
    assert definition(c) == after
    run_file(c, DOWN)
    run_file(c, DOWN)
    assert definition(c) == before
    for change in (
        f"ALTER FUNCTION {TARGET} SET work_mem='8MB'",
        f"GRANT EXECUTE ON FUNCTION {TARGET} TO huahai_farm_runtime",
        f"ALTER FUNCTION {TARGET} OWNER TO huahai_owner",
    ):
        for path in (UP, DOWN):
            with c.transaction(force_rollback=True):
                c.execute(change)
                changed = definition(c)
                with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="155 (回退)?被拒绝"):
                    run_file(c, path)
                assert definition(c) == changed
