"""仅显式临时审计库：原始冻结引用经过实际业务归属投影，不能从当前目录补造。"""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from psycopg.rows import dict_row
import pytest
from test_collection_reads_postgres import reads_scene, register, store  # noqa: F401
from test_collection_postgres import collection_scene, strict_configuration_scene  # noqa: F401
from test_pond_maps_postgres import iam_client, isolated_scene, maps_scene  # noqa: F401

from huahai_iot.metric_catalog import build_snapshot
from huahai_iot.metrics import METRIC_REGISTRY

KEYS = {'metric_version_id', 'metric_version', 'catalog_hash', 'metric_semantic_hash',
        'metric_name', 'metric_unit', 'metric_source_family', 'rule_sources'}


def reference():
    builtin = METRIC_REGISTRY[41206]
    return build_snapshot([{
        'code': 41206, 'name': builtin.name, 'unit': builtin.unit,
        'value_type': 'NUMBER', 'registry_status': 'ACTIVE', 'version_id': str(uuid4()),
        'version_no': 1, 'valid_min': 0, 'valid_max': 100,
        'metadata': {'execution_contract': {'measurement_object': 'SYNTHETIC_TEST_ONLY',
            'measurement_basis': 'SYNTHETIC_BASIS', 'source_family': 'WATER',
            'wire_schema': 'HH-MQTT-v2', 'decoder': 'MODBUS_RTU_NUMERIC_V1'}},
    }]).get(41206).freeze()


@pytest.mark.parametrize('kind', ['VERSIONED', 'MISSING', 'NULL', 'PARTIAL'])
def test_managed_projection_preserves_exact_frozen_reference(reads_scene, kind):
    scene = reads_scene
    now = datetime.now(UTC)
    register(scene, now - timedelta(hours=1))
    metadata = reference() if kind == 'VERSIONED' else {'metric_version_id': None} if kind == 'NULL' else {'metric_name': '归档时指标名'} if kind == 'PARTIAL' else {}
    event = store(scene, now - timedelta(seconds=20), 5.1, metric_reference=metadata)
    before = scene.sql('SELECT frozen,payload_hash FROM iot.channel_ingest WHERE event_id=%s', (event,))[0]
    # 内部投影只授予数据读取owner；不为测试扩大runtime权限。
    with scene.s.owner() as connection:
        connection.row_factory = dict_row
        connection.execute("SELECT set_config('farm.actor_id',%s,true),set_config('farm.organization_id',%s,true)", (scene.s.ids['user'], scene.s.ids['org']))
        rows = connection.execute(
            'SELECT frozen,provenance FROM farm.collection_channel_rows(%s,%s,NULL,NULL,false,%s,%s,NULL)',
            (scene.s.ids['a'], scene.s.ids['ua'], scene.gateways[0], before['frozen']['channel_id'])).fetchall()
    assert len(rows) == 1
    frozen = rows[0]['frozen']
    assert {key: frozen[key] for key in KEYS if key in frozen} == {key: before['frozen'][key] for key in KEYS if key in before['frozen']}
    assert frozen['value'] == before['frozen']['value']
    assert frozen['quality'] == 'SUSPECT' and frozen['calibration_state'] == 'UNVERIFIED'
    assert frozen['control_eligible'] is False
    assert rows[0]['provenance']['unit_id'] == scene.s.ids['ua']
    assert scene.sql('SELECT frozen,payload_hash FROM iot.channel_ingest WHERE event_id=%s', (event,))[0] == before
    overview = scene.run(lambda tx: tx.one('SELECT farm.overview_iot(%s::uuid[],ARRAY[]::uuid[],ARRAY[41206]) AS value', ([scene.s.ids['ua']],))['value'])
    reading = next(row for row in overview['readings'] if row['gateway_id'] == scene.gateways[0])
    assert reading['metric_binding'] == ({key: before['frozen'].get(key) for key in KEYS | {'metric_code'}} if 'metric_version_id' in before['frozen'] else None)


def test_gateway_history_read_variables_do_not_collide_with_target_columns(reads_scene):
    scene = reads_scene
    register(scene, datetime.now(UTC) - timedelta(hours=1))
    with scene.s.owner() as connection:
        connection.execute("SELECT set_config('farm.request_unit_id',%s,true),set_config('farm.request_read_operation_kind','CONFIGURATION',true),set_config('farm.request_read_operation_id','missing-operation',true)", (scene.s.ids['ua'],))
        # 未提供IAM人员上下文仍拒绝；非空塘上下文必须实际执行历史操作查询。
        assert connection.execute("SELECT admin_rpc.pond_can_gateway(%s,'gateway.read')", (scene.gateways[0],)).fetchone()[0] is False
