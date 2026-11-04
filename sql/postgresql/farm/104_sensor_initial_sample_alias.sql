-- 101真实ACK触发发现state行变量与样本列同名；查询列统一显式限定，不改变任何判据。
BEGIN;
SET LOCAL lock_timeout='10s';
DO $$ DECLARE definition text;marker text;replacement text;BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
  WHERE p.oid=to_regprocedure('farm.sensor_initial_complete_gateway(uuid)') AND p.prosecdef AND r.rolname='huahai_farm_iot_read_owner')
 THEN RAISE EXCEPTION '104 baseline owner/signature mismatch'; END IF;
 definition:=pg_get_functiondef('farm.sensor_initial_complete_gateway(uuid)'::regprocedure);
 marker:=$m$FOR e IN SELECT * FROM iot.channel_ingest WHERE gateway_id=target AND state='STORED' AND stored_at IS NOT NULL
   AND frozen->>'asset_id'=j.asset_id AND frozen->>'config_revision'=v.revision::text
   AND observed_at_ms>=ceil(extract(epoch FROM greatest(v.created_at,j.configured_at))*1000)::bigint
   ORDER BY observed_at_ms,event_id LOOP$m$;
 replacement:=$m$FOR e IN SELECT sample_row.* FROM iot.channel_ingest sample_row
   WHERE sample_row.gateway_id=target AND sample_row.state='STORED' AND sample_row.stored_at IS NOT NULL
   AND sample_row.frozen->>'asset_id'=j.asset_id AND sample_row.frozen->>'config_revision'=v.revision::text
   AND sample_row.observed_at_ms>=ceil(extract(epoch FROM greatest(v.created_at,j.configured_at))*1000)::bigint
   ORDER BY sample_row.observed_at_ms,sample_row.event_id LOOP$m$;
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '104 exact sample query baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,replacement);
END $$;
COMMIT;
