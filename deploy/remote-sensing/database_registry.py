"""root固定入口共用的只读配置导出；不接受SQL或路径参数。"""

import json
import subprocess

QUERY = """BEGIN READ ONLY;
SET LOCAL statement_timeout='10s';
SELECT jsonb_build_object('schema_version',1,'generated_at',
 to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
 'stations',coalesce(jsonb_agg(jsonb_build_object('station_id',s.station_id,
 'longitude',s.longitude,'latitude',s.latitude,'remote_monitoring',s.remote_monitoring)
 ORDER BY s.station_id),'[]'::jsonb))
FROM (SELECT s.station_id,s.longitude,s.latitude,s.remote_monitoring FROM iot.stations s
 JOIN iot.organizations o USING(organization_id)
 WHERE s.remote_monitoring IS NOT NULL AND o.status='ACTIVE' ORDER BY s.station_id LIMIT 1001) s;
COMMIT;"""


def registry():
    command = (
        'IFS= read -r PGPASSWORD < "$POSTGRES_PASSWORD_FILE"; export PGPASSWORD; '
        'exec psql -X -q -t -A -w -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    )
    result = subprocess.run(
        ["docker", "exec", "-i", "huahai-iot-postgres-1", "sh", "-c", command],
        input=QUERY.encode(),
        capture_output=True,
        timeout=20,
        check=True,
    )
    if len(result.stdout) > 2_000_000:
        raise ValueError("Monitoring registry exceeds its bound")
    return json.loads(result.stdout)
