"""迁移 154：塘读数函数里，每个基地的采集通道只算一次，返回内容和先后不变。

本机审计库（HUAI_FARM_REHEARSAL_*，见 scripts/dev/live_test_db.sh）。场景沿用 collection_scene；
执行和回退都在一个不提交的事务里做，结束整体回滚，库里原来是不是已执行过 154 都能跑。
"""

# ruff: noqa: F811 -- pytest 显式导入的受控 fixture。

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from test_collection_postgres import collection_scene  # noqa: F401
from test_collection_reads_postgres import store
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot_farm import collection_models as models
from huahai_iot_farm import collection_service as service

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "154_overview_channels_per_station.sql"
DOWN = NEXT / "rollback/154_overview_channels_per_station_down.sql"
TARGET = "farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])"
CHANNELS = "farm.collection_current_channels(uuid)"


def run_file(c, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    c.execute("DROP TABLE IF EXISTS _m154_contract")  # 正式执行时随提交消失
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


def two_boxes_in_one_pond(scene):
    """a 基地的 ua 塘装两台盒子、各一支同样的探头，两路溶解氧是同一时刻的；ua2 同基地，ub 在另一个基地。"""
    now = datetime.now(UTC)
    first, second = scene.gateways
    config = json.loads(json.dumps(scene.payloads[first]["config"]).replace(first, second))
    raw = json.dumps(config, separators=(",", ":"), ensure_ascii=False)
    sha = hashlib.sha256(raw.encode()).hexdigest()
    with scene.s.owner() as c:  # 第二台盒子在 collection_scene 里没有探头，补一支
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(
            "UPDATE iot.sensor_configuration_versions SET canonical_payload=%s,payload_hash=%s"
            " WHERE gateway_id=%s",
            (raw, sha, second),
        )
        c.execute(
            "UPDATE iot.sensor_configuration_state SET reported_hash=%s WHERE gateway_id=%s", (sha, second)
        )
    scene.payloads[second] = {"raw": raw, "hash": sha, "config": config}
    for gateway in (first, second):
        scene.deploy(gateway, when=now - timedelta(days=2))
        body = scene.command(
            models.SensorRegistration,
            [("GATEWAY", gateway)],
            gateway_id=gateway,
            config_revision=1,
            technical_asset_id=scene.payloads[gateway]["config"]["devices"][0]["asset_id"],
            occurred_at=now - timedelta(days=2),
            name="154 探头",
        )
        scene.run(lambda tx, body=body: service.register(tx, body))
    for gateway, value in ((first, 5.1), (second, 6.2)):
        scene.gateways[0] = gateway  # store 只认第一台
        store(scene, now - timedelta(minutes=5), value)
    scene.gateways[:] = [first, second]


def overview(c, scene, units, user=None):
    """照线上：运行账号、设好人和公司后调 farm.overview_iot，返回 (原始文本, 这次算了几遍采集通道)。"""
    calls = "SELECT coalesce(pg_stat_get_xact_function_calls(%s::regprocedure),0)"
    before = c.execute(calls, (CHANNELS,)).fetchone()[0]
    with c.transaction():
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute(
            "SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)",
            (user or scene.s.ids["user"], scene.s.ids["org"]),
        )
        text = c.execute(
            "SELECT farm.overview_iot(%s::uuid[],'{}'::uuid[],ARRAY[41206,41201])::text", (units,)
        ).fetchone()[0]
        c.execute("RESET ROLE")
    return text, c.execute(calls, (CHANNELS,)).fetchone()[0] - before


def test_same_text_and_one_channel_scan_per_station(collection_scene, owner):
    scene, c = collection_scene, owner
    two_boxes_in_one_pond(scene)
    units = [scene.s.ids[name] for name in ("ua", "ua2", "ub")]
    c.execute("SET LOCAL track_functions='all'")
    run_file(c, DOWN)
    old, old_calls = overview(c, scene, units)
    run_file(c, UP)
    new, new_calls = overview(c, scene, units)
    assert new == old  # 逐字相同，读数先后也算
    assert (old_calls, new_calls) == (3, 2)  # 三口塘、两个基地
    oxygen = [r for r in json.loads(new)["readings"] if r["metric_code"] == 41206]
    assert sorted(r["value_text"] for r in oxygen) == ["5.1", "6.2"]
    assert {r["unit_id"] for r in oxygen} == {units[0]} and len({r["observed_at"] for r in oxygen}) == 1


def test_scoped_member_sees_only_own_pond_and_runtime_cannot_call_inner_function(collection_scene, owner):
    scene, c = collection_scene, owner
    two_boxes_in_one_pond(scene)
    run_file(c, UP)
    org, ua, ua2 = (scene.s.ids[name] for name in ("org", "ua", "ua2"))
    user, member = str(uuid4()), str(uuid4())
    c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'只管一口塘')", (user,))
    c.execute(
        "INSERT INTO farm.company_memberships(membership_id,organization_id,user_id,role_code,scope_mode)"
        " VALUES(%s,%s,%s,'FARMER','SCOPED')",
        (member, org, user),
    )
    c.execute(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)"
        " VALUES(%s,%s,%s,%s)",
        (org, member, ua, scene.s.ids["user"]),
    )
    assert len(json.loads(overview(c, scene, [ua], user)[0])["readings"]) == 4
    with pytest.raises(psycopg.errors.RaiseException, match="RESOURCE_NOT_FOUND"):
        overview(c, scene, [ua, ua2], user)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SET LOCAL ROLE huahai_farm_runtime")
        c.execute("SELECT farm.overview_iot_pre_legacy_alert_102('{}','{}','{}')")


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
                with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="154 (回退)?被拒绝"):
                    run_file(c, path)
                assert definition(c) == changed
