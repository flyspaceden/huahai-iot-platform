"""Read-only metadata/query acceptance against the explicit isolated test DB."""
import json
import subprocess

from huahai_iot.demo_generator import MULTI_SITE_CODES
from huahai_iot.metadata import PostgresMetadataResolver


def query(sql):
    result = subprocess.run(
        ['docker', 'exec', '-i', 'huahai-iam009-v2fresh-review-pg16', 'psql',
         '-U', 'postgres', '-d', 'huahai_expansion_20260905', '-v', 'ON_ERROR_STOP=1', '-At'],
        input=sql, text=True, capture_output=True, check=True,
    )
    return json.loads(result.stdout)


count = 0
for node, codes in MULTI_SITE_CODES.items():
    if node == 'aquaculture_station_01':
        continue
    for code in codes:
        sql = PostgresMetadataResolver._TD_QUERY.replace('%s', "'" + node + "'", 1).replace('%s', str(code), 1)
        rows = query('SELECT coalesce(json_agg(row_to_json(t)),\'[]\'::json) FROM (' + sql + ') t;')
        assert len(rows) == 1, (node, code, rows)
        row = rows[0]
        assert row['sensor_code'] == f'test-{node}-{code}'
        assert row['gateway_code'] == 'demo-gateway-' + node.split('_')[0] + '-01'
        if code // 100 in (422, 423):
            sql = PostgresMetadataResolver._BATCH_QUERY.replace('%s', "'" + row['station_id'] + "'", 1)
            batches = query('SELECT coalesce(json_agg(row_to_json(t)),\'[]\'::json) FROM (' + sql + ') t;')
            assert len(batches) == 1 and batches[0]['batch_code'] == 'test-batch-' + node
        count += 1
assert count == 105
print('VERIFIED: 105 exact station/sensor bindings and required livestock/poultry batches')
