"""停用基地只看还装着的盒子（迁移 137）。只连本机任务专用测试库，每个用例最后回滚。"""

from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_company_opening_postgres import DSN_FILE, call_as
from test_gateway_rename_postgres import new_base, new_box, new_pond, scene
from test_station_create_owner_postgres import TRANSITION, command

pytestmark = pytest.mark.skipif(
    not DSN_FILE.exists(), reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）"
)


@pytest.fixture
def s():
    with scene() as value:
        value.base = new_base(value.c, value.org, value.owner)["station_id"]
        value.pond = new_pond(value.c, value.org, value.base)
        yield value


def stop(s):
    """返回停用后的状态；被拒时返回原因。"""
    version = s.c.execute("SELECT version FROM iot.stations WHERE station_id=%s", (s.base,)).fetchone()[0]
    change = command(s.org, "station.transition", "STATION_STATUS_CHANGED", s.base)
    try:
        with s.c.transaction():
            params = (s.base, version, "INACTIVE", change)
            return call_as(s.c, s.owner, "station.transition", s.org, TRANSITION, params)["value"]["status"]
    except psycopg.errors.RaiseException as error:
        return error.diag.message_primary.removeprefix("HUAI_REASON:")


def edit(s, sql, params):
    """直接摆出历史状态：跳过触发器和外键。"""
    s.c.execute("SET LOCAL session_replication_role=replica")
    s.c.execute(sql, params)
    s.c.execute("SET LOCAL session_replication_role=origin")


def onboarding(s, box, phase):
    edit(
        s,
        "INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,phase) "
        "VALUES(%s,%s,%s,%s,%s)",
        (box, s.base, s.owner, uuid4().hex * 2, phase),
    )


def retire(s, box, *, record=None, revision=1, operation="CREATE"):
    """拆回或报废的登记，内容同 collection_service._retire 写的；返回登记编号。"""
    record = record or uuid4()
    edit(
        s,
        "INSERT INTO farm.collection_changes(organization_id,record_id,revision,operation,change_kind,"
        "occurred_at,submitted_by,original_author_id,reason,payload,resources,before_value,after_value,"
        "review_requirement) VALUES(%s,%s,%s,%s,'RETIRE',now()-interval '1 day',%s,%s,'测试',%s,%s,"
        "'{}','{}','EXEMPT')",
        (
            s.org, record, revision, operation, uuid4(), uuid4(),
            Jsonb({"gateway_id": str(box), "disposition": "SCRAPPED", "closed_plan": None}),
            Jsonb([{"kind": "GATEWAY", "id": str(box)}]),
        ),
    )
    return record


def deployed(s, box, station, pond, *, ended=False):
    """换一段部署记录：装在这口塘，ended 表示已经拆回。"""
    edit(s, "DELETE FROM farm.gateway_deployment_periods WHERE gateway_id=%s", (box,))
    edit(
        s,
        "INSERT INTO farm.collection_resources(organization_id,kind,id,version,timeline_version) "
        "VALUES(%s,'GATEWAY',%s,1,1) ON CONFLICT DO NOTHING",
        (s.org, box),
    )
    edit(
        s,
        "INSERT INTO farm.gateway_deployment_periods(organization_id,gateway_id,version,station_id,unit_id,"
        "valid_from,valid_until,basis_change_id) VALUES(%s,%s,1,%s,%s,now()-interval '2 days',"
        "CASE WHEN %s THEN now()-interval '1 day' END,%s)",
        (s.org, box, station, pond, ended, uuid4()),
    )
    if ended:
        retire(s, box)


def test_removed_box_does_not_block(s):
    box = new_box(s.c, s.org, s.base, s.owner, s.pond)
    edit(s, "UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (box,))
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"
    deployed(s, box, s.base, s.pond, ended=True)
    # 旧版探头登记还在，但盒子已经拆回，也不挡
    edit(
        s,
        "INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,status) VALUES(%s,%s,41206,'ACTIVE')",
        (box, "OLD-" + uuid4().hex),
    )
    assert stop(s) == "INACTIVE"


def test_registered_box_that_never_came_online_blocks(s):
    onboarding(s, new_box(s.c, s.org, s.base, s.owner, s.pond), "WAITING_DEVICE")
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"


def test_cancelled_box_blocks_only_if_it_ever_reported(s):
    box = new_box(s.c, s.org, s.base, s.owner, s.pond)
    onboarding(s, box, "CANCELLED")
    edit(s, "UPDATE iot.gateways SET last_seen_at=now() WHERE gateway_id=%s", (box,))
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"
    edit(s, "UPDATE iot.gateways SET last_seen_at=NULL WHERE gateway_id=%s", (box,))
    assert stop(s) == "INACTIVE"


def test_box_in_a_stopped_pond_still_blocks(s):
    new_box(s.c, s.org, s.base, s.owner, s.pond)
    edit(s, "UPDATE farm.production_units SET status='INACTIVE' WHERE unit_id=%s", (s.pond,))
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"


def test_box_installed_on_the_base_itself_blocks(s):
    unit = s.c.execute("SELECT farm.ensure_station_unit(%s)", (s.base,)).fetchone()[0]
    assert stop(s) == "INACTIVE"  # 只有一个空的基地单元不挡
    edit(s, "UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (s.base,))
    new_box(s.c, s.org, s.base, s.owner, unit)
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"


def test_box_registered_here_but_installed_in_another_base_blocks_until_removed(s):
    box = new_box(s.c, s.org, s.base, s.owner, s.pond)
    other = new_base(s.c, s.org, s.owner)["station_id"]
    pond = new_pond(s.c, s.org, other)
    deployed(s, box, other, pond)
    assert stop(s) == "STATION_GATEWAYS_INSTALLED_ELSEWHERE"
    deployed(s, box, other, pond, ended=True)
    assert stop(s) == "INACTIVE"


def test_box_never_installed_blocks_until_scrapped(s):
    box = new_box(s.c, s.org, s.base, s.owner)
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"
    voided = retire(s, box)
    retire(s, box, record=voided, revision=2, operation="VOID")  # 作废了的报废不算
    assert stop(s) == "STATION_ACTIVE_GATEWAYS_PRESENT"
    retire(s, box)  # 没装过就没有部署记录，认证状态也还是 PENDING
    assert stop(s) == "INACTIVE"
