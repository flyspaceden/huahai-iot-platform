-- 沿用小程序精确来源校验和读数展示字段，只替换分桶采样入口。
BEGIN;

DO $migration$
DECLARE
    original text;
    definition text;
    candidate text;
    start_marker constant text := ' WITH rows AS MATERIALIZED (';
    end_marker constant text := ' -- 与140保持同一补字段规则';
BEGIN
    SELECT prosrc, pg_get_functiondef(oid) INTO original, definition
    FROM pg_proc WHERE oid = to_regprocedure('farm.iot_unit_source_telemetry(uuid,jsonb,bigint,bigint,integer)');
    IF md5(original) IS DISTINCT FROM '0aa34bd6d30071209243e34a0e258757'
        OR to_regprocedure('farm.history_index_series_page(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean,text,integer,boolean,jsonb)') IS NULL THEN
        RAISE EXCEPTION '163 小程序读数基线不匹配';
    END IF;

    definition := replace(definition, 'farm.iot_unit_source_telemetry(', 'farm.iot_unit_indexed_source_telemetry(');
    candidate := left(original, position(start_marker IN original) - 1)
        || $indexed$
 indexed:=farm.history_index_series_page(selected_unit,metric_value,since_ms,until_ms,false,
  gateway_value,selected_source->>'channel_id',point_value,physical_value,NULL,
  selected_buckets,NULL,physical_value IS NULL,'',500,true,
  selected_source || jsonb_build_object('gateway_id',gateway_value,'point_id',point_value,'physical_asset_id',physical_value));
 IF indexed->>'state'<>'READY' THEN RETURN indexed; END IF;
 readings:=indexed->'items';
$indexed$
        || substr(original, position(end_marker IN original));
    candidate := replace(candidate, 'DECLARE readings jsonb;result jsonb;',
        'DECLARE readings jsonb;result jsonb;indexed jsonb;');
    candidate := replace(candidate, 'RETURN result;', 'RETURN indexed || jsonb_build_object(''items'', result);');
    EXECUTE replace(definition, original, candidate);
END $migration$;

ALTER FUNCTION farm.iot_unit_indexed_source_telemetry(uuid,jsonb,bigint,bigint,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_unit_indexed_source_telemetry(uuid,jsonb,bigint,bigint,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_unit_indexed_source_telemetry(uuid,jsonb,bigint,bigint,integer) TO huahai_farm_runtime;

COMMIT;
