"""新公开provenance helper按有效runtime角色验证缺租户、跨租户、正确租户。"""

# ruff: noqa: F401,F811 -- 显式隔离fixture导入，禁止日常库fallback。
from uuid import uuid4

import psycopg
import pytest
from test_collection_postgres import collection_scene
from test_legacy_pond_import_postgres import IMPORTER, document, import_scene
from test_pond_maps_postgres import guarded_connections, iam_client, isolated_scene, maps_scene

from huahai_iot_admin.security import canonical_json_hash


def test_runtime_plan_helpers_reject_missing_or_foreign_company_before_returning_metadata(import_scene):
    guarded_connections()
    with import_scene.s.owner() as connection:
        try:
            doc = document(connection, import_scene)
            IMPORTER.apply(connection, doc, canonical_json_hash(doc))
            row = connection.execute(
                'SELECT physical_asset_id,technical_asset_id FROM farm.sensor_config_pond_targets '
                'WHERE gateway_id=%s LIMIT 1', (import_scene.gateways[0],)).fetchone()
            assert row
            gateway, physical, asset = import_scene.gateways[0], row[0], row[1]
            queries = [
                ('SELECT farm.collection_pond_assignment(%s,clock_timestamp())', (gateway,)),
                ('SELECT farm.collection_pond_target(%s,%s,clock_timestamp())', (gateway, asset)),
                ("SELECT farm.collection_initial_binding('GATEWAY',%s,clock_timestamp())", (gateway,)),
                ("SELECT farm.collection_initial_binding('SENSOR',%s,clock_timestamp())", (physical,)),
            ]
            connection.execute('SET LOCAL ROLE huahai_farm_runtime')
            connection.execute("SELECT set_config('farm.actor_id',%s,true)", (import_scene.s.ids['user'],))
            for company in ('', str(uuid4())):
                connection.execute("SELECT set_config('farm.organization_id',%s,true)", (company,))
                for query, args in queries:
                    with (
                        pytest.raises(psycopg.errors.RaiseException, match='RESOURCE_NOT_FOUND'),
                        connection.transaction(),
                    ):
                        connection.execute(query, args).fetchone()
            connection.execute("SELECT set_config('farm.organization_id',%s,true)", (doc['organization_id'],))
            values = [connection.execute(query, args).fetchone()[0] for query, args in queries]
            assert all(value is not None for value in values)
            assert str(values[0]['unit_id']) == doc['unit_id']
            assert values[-1]['physical_asset_id'] == str(physical)
        finally:
            connection.rollback()
