"""root固定入口共用的只读配置导出；不接受SQL或路径参数。"""

import json
import re
import subprocess

QUERY = """BEGIN READ ONLY;
SET LOCAL statement_timeout='10s';
WITH current_ponds AS (
 SELECT p.* FROM iot.remote_pond_boundaries p JOIN iot.stations t USING(station_id)
 JOIN iot.organizations o USING(organization_id) WHERE t.status='ACTIVE' AND o.status='ACTIVE'
 AND ((t.remote_monitoring IS NULL AND
   ((p.scope_key='pinggang' AND p.station_id='8a8f96a4-ca51-409a-8ac2-418db39b3785'::uuid)
    OR (p.scope_key='maoming' AND p.station_id='00000000-0000-0000-0000-000000000016'::uuid)))
  OR (t.remote_monitoring->>'enabled'='true' AND p.scope_key=
   'base-'||replace(t.station_id::text,'-','')||'-r'||(t.remote_monitoring->>'revision')))
)
SELECT jsonb_build_object('schema_version',1,'generated_at',
 to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
 'pond_boundaries',(SELECT coalesce(jsonb_agg(jsonb_build_object('station_id',p.station_id,
 'scope_key',p.scope_key,'entries',p.state->'entries') ORDER BY p.station_id,p.scope_key),'[]'::jsonb)
 FROM current_ponds p WHERE p.scope_key IN (SELECT jsonb_array_elements_text(:'pond_scopes'::jsonb))),
 'stations',coalesce(jsonb_agg(jsonb_build_object('station_id',s.station_id,
 'longitude',s.longitude,'latitude',s.latitude,'remote_monitoring',s.remote_monitoring)
 ORDER BY s.station_id),'[]'::jsonb))
FROM (SELECT s.station_id,s.longitude,s.latitude,s.remote_monitoring FROM iot.stations s
 JOIN iot.organizations o USING(organization_id)
 WHERE s.remote_monitoring IS NOT NULL AND o.status='ACTIVE' ORDER BY s.station_id LIMIT 1001) s;
COMMIT;"""


def registry(scopes=()):
    if len(scopes) > 8 or any(
        not isinstance(s, str) or not re.fullmatch(r"pinggang|maoming|base-[0-9a-f]{32}-r[1-9][0-9]{0,9}", s)
        for s in scopes
    ):
        raise ValueError("Invalid pond export scope")
    command = (
        'IFS= read -r PGPASSWORD < "$POSTGRES_PASSWORD_FILE"; export PGPASSWORD; '
        'exec psql -X -q -t -A -w -v ON_ERROR_STOP=1 -v "pond_scopes=$1" '
        '-U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    )
    result = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "huahai-iot-postgres-1",
            "sh",
            "-c",
            command,
            "registry",
            json.dumps(list(scopes)),
        ],
        input=QUERY.encode(),
        capture_output=True,
        timeout=20,
        check=True,
    )
    if len(result.stdout) > 8_000_000:
        raise ValueError("Monitoring registry exceeds its bound")
    return json.loads(result.stdout)


def evaluate_standards():
    """五分钟守卫读取最新冻结实测值；仅独立归档提示，不写旧告警、不控制设备。"""
    import base64
    import time
    from datetime import datetime

    from huahai_iot.pond_standards import checked_reading

    started = time.monotonic()

    def query(sql, payload=None):
        remaining = 60 - (time.monotonic() - started)
        if remaining <= 1:
            raise TimeoutError("Pond standard check budget exhausted")
        sql = "SET statement_timeout='" + str(min(20000, int((remaining - 0.5) * 1000))) + "ms'; " + sql
        command = (
            'IFS= read -r PGPASSWORD < "$POSTGRES_PASSWORD_FILE"; export PGPASSWORD; '
            "exec psql -X -q -t -A -w -v ON_ERROR_STOP=1 "
            '-U "$POSTGRES_USER" -d "$POSTGRES_DB"'
        )
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "huahai-iot-postgres-1",
                "sh",
                "-c",
                command,
                "standards",
            ],
            input=(
                (r"\set pond_batch '" + base64.b64encode(json.dumps(payload).encode()).decode() + "'\n")
                if payload is not None
                else ""
            ).encode()
            + sql.encode(),
            capture_output=True,
            timeout=min(30, remaining),
            check=True,
        )
        if len(result.stdout) > 8_000_000:
            raise ValueError("Standard batch exceeds its bound")
        return json.loads(result.stdout)

    while True:
        if time.monotonic() - started > 60:
            raise TimeoutError("Pond standard backlog remains for the next guard")
        payload = query("SELECT iot.pond_standard_inputs();")
        if not payload["ponds"]:
            return
        now = datetime.fromisoformat(payload["checked_at"])
        for pond in payload["ponds"]:
            if len(pond["readings"]) > 32:
                raise ValueError("Too many standard channels at one pond")
            readings = []
            for item in pond["readings"]:
                raw = item["original"] or {}
                since = datetime.fromisoformat(pond["profile"]["updated_at"].replace("Z", "+00:00"))
                if raw.get("observed_at_ms", 0) < since.timestamp() * 1000:
                    raw = raw | {"invalidated": True}
                readings.append(checked_reading(raw, item["expected"], pond["profile"]["water_type"], now))
            pond["readings"] = readings
        query(
            "SELECT iot.pond_standard_record(convert_from(decode(:'pond_batch','base64'),'UTF8')::jsonb);",
            payload,
        )
