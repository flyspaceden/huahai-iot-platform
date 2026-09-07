"""Exercise real PostgreSQL JSON checks, RLS and idempotent scenario writes."""
import json
import subprocess

from huahai_iot.demo_capabilities import STATIONS, build_snapshots
from huahai_iot.demo_generator import MULTI_SITE_CODES

CMD = ['docker','exec','-i','huahai-iam009-v2fresh-review-pg16','psql','-U','postgres',
       '-d','huahai_expansion_20260905','-v','ON_ERROR_STOP=1','-At']


def sql(value, succeeds=True):
    result = subprocess.run(CMD, input=value, text=True, capture_output=True)
    assert (result.returncode == 0) == succeeds, result.stderr
    return result.stdout


ids = {'yangjiang_station_01':'015','huizhou_station_01':'019','maoming_station_01':'016'}
statements = []
for station in STATIONS:
    for record in build_snapshots(station, 1800000000, set(MULTI_SITE_CODES[station])):
        uuid = '00000000-0000-0000-0000-000000000' + ids[station]
        payload = json.dumps(record, ensure_ascii=False)
        statements.append(f"INSERT INTO iot.demo_capability_snapshots VALUES('{uuid}','{record['category']}',"
                          f"'{record['observed_at']}',$payload${payload}$payload$::jsonb) "
                          "ON CONFLICT(station_id,category) DO UPDATE SET observed_at=excluded.observed_at,payload=excluded.payload "
                          "WHERE demo_capability_snapshots.observed_at<excluded.observed_at;")
write = 'BEGIN; SET LOCAL ROLE huahai_runtime;' + '\n'.join(statements) + 'COMMIT;'
sql(write)
repeat = sql(write)
assert 'INSERT 0 1' not in repeat
assert sql('SET ROLE huahai_runtime; SELECT count(*) FROM iot.demo_capability_snapshots;').strip().endswith('24')
assert sql('SET ROLE huahai_admin_rpc_owner; SELECT count(*) FROM iot.demo_capability_snapshots;').strip().endswith('0')
sql('SET ROLE huahai_runtime; UPDATE iot.demo_capability_snapshots SET payload=jsonb_set(payload,\'{source_type}\',\'"DEVICE"\');', False)
sql("SET ROLE huahai_runtime; INSERT INTO iot.demo_capability_snapshots SELECT '00000000-0000-0000-0000-000000000018',category,observed_at,payload FROM iot.demo_capability_snapshots LIMIT 1;", False)
assert sql("SET ROLE huahai_runtime; SELECT jsonb_array_length(iot.demo_capabilities_for_station('00000000-0000-0000-0000-000000000015')); ").strip().endswith('8')
print('PASS real PG: 24 snapshots; 8 categories; same-bucket no-op; wrong source/cross-station denied; admin without scope sees 0')
