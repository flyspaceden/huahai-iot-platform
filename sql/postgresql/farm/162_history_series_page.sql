-- 复用现有分桶和归属证明，在验证原始数据之前先截取当前页及一条续页记录。
BEGIN;

DO $migration$
DECLARE
    original text;
    definition text;
    signature constant text := 'farm.history_index_series(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)';
BEGIN
    SELECT prosrc, pg_get_functiondef(oid) INTO original, definition
    FROM pg_proc WHERE oid = to_regprocedure(signature);
    IF md5(original) IS DISTINCT FROM '3709de75e83bfb2370b2e5d4b7860a4c'
        OR NOT farm._history_contract_ok() THEN
        RAISE EXCEPTION '162 历史读数基线不匹配';
    END IF;

    definition := replace(definition, 'farm.history_index_series(', 'farm.history_index_series_page(');
    definition := replace(definition, 'unregistered_source boolean)',
        'unregistered_source boolean, selected_after text, selected_limit integer, allow_synthetic boolean, selected_identity jsonb DEFAULT NULL)');
    original := replace(original, 'IF latest_only IS DISTINCT FROM false',
        'IF selected_limit IS NULL OR selected_limit NOT BETWEEN 1 AND (CASE WHEN selected_identity IS NULL THEN 200 ELSE 500 END)
        OR selected_after IS NULL OR length(selected_after) > 256 OR allow_synthetic IS NULL
        OR latest_only IS DISTINCT FROM false');
    original := replace(original, '  IF selected_gateway IS NOT NULL AND selected_channel IS NOT NULL AND selected_point IS NOT NULL',
        '  IF selected_identity IS NOT NULL THEN
   identity_value:=selected_identity;
  ELSIF selected_gateway IS NOT NULL AND selected_channel IS NOT NULL AND selected_point IS NOT NULL');
    original := replace(original, '), picked AS MATERIALIZED(', '), bucket_winners AS MATERIALIZED(');
    original := replace(original, '), selected AS MATERIALIZED(', $page$), picked AS MATERIALIZED(
     SELECT winner.* FROM bucket_winners winner
     LEFT JOIN iot.channel_ingest event ON event.event_id = winner.event_id
     WHERE (allow_synthetic OR event.frozen->>'source_type' IS DISTINCT FROM 'TEST_GENERATOR')
      AND (selected_after = '' OR (
       to_char(to_timestamp(winner.observed_at_ms / 1000.0) AT TIME ZONE 'UTC', 'YYYYMMDD"T"HH24MISS.US"Z"')
       || '|channel-' || winner.event_id::text) COLLATE "C" > selected_after COLLATE "C")
     ORDER BY winner.observed_at_ms, winner.event_id LIMIT selected_limit + 1
  ), selected AS MATERIALIZED($page$);
    EXECUTE replace(definition, (SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(signature)), original);
END $migration$;

ALTER FUNCTION farm.history_index_series_page(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean,text,integer,boolean,jsonb)
    OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.history_index_series_page(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean,text,integer,boolean,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.history_index_series_page(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean,text,integer,boolean,jsonb) TO huahai_farm_runtime;

COMMIT;
