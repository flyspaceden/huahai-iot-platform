\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='025_water_monitor_defaults' AND status='APPLIED')
 OR to_regprocedure('admin_rpc.screen_channel_catalog(uuid)') IS NULL
 OR to_regclass('iot.sensor_template_versions') IS NULL THEN RAISE EXCEPTION '026 requires water defaults and screen/template catalog'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='026_water_sensor_channels' AND contract_checksum<>encode(public.digest('026_water_sensor_channels:v1:2026-10-12','sha256'),'hex')) THEN RAISE EXCEPTION '026 checksum mismatch'; END IF;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.screen_channel_catalog(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE result JSONB;
BEGIN
 IF to_regclass('iot.sensor_configuration_versions') IS NULL THEN RETURN '[]'::jsonb; END IF;
 EXECUTE $catalog$
 SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',g.gateway_id,'channel_id',ch->>'channel_id',
 'gateway_code',g.gateway_code,'model_name',t.model_name,'template_id',device#>>'{template,template_id}',
 'bus_id',device->>'bus_id','modbus_address',(device->>'modbus_address')::int,
 'asset_id',device->>'asset_id','point_id',device->>'point_id','metric_code',(o->>'metric_code')::int,
 'unit',o->>'unit','name',coalesce(m.name,o->>'channel_key'),'config_revision',v.revision,
 'binding_revision',(ch->>'binding_revision')::bigint) ORDER BY g.gateway_id,ch->>'channel_id'),'[]'::jsonb)
 FROM iot.gateways g JOIN iot.sensor_configuration_state st USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=st.reported_revision
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
 CROSS JOIN LATERAL jsonb_array_elements(device->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(device->'template'->'outputs') o
 JOIN iot.stations s ON s.station_id=g.station_id
 LEFT JOIN iot.sensor_template_versions t ON t.organization_id=s.organization_id
 AND t.template_id=device#>>'{template,template_id}' AND t.version=(device#>>'{template,version}')::bigint
 LEFT JOIN iot.metric_definitions m ON m.code=(o->>'metric_code')::int
 WHERE g.station_id=$1 AND g.auth_status='ACTIVE' AND v.station_id=g.station_id AND v.node_id=g.node_id
 AND st.reported_hash=v.payload_hash AND (device->>'enabled')::boolean AND (ch->>'enabled')::boolean
 AND o->>'channel_key'=ch->>'channel_key'
 $catalog$ INTO result USING target;
 RETURN result;
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.water_monitor_configure(target UUID,expected BIGINT,proposed JSONB,command_value JSONB)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE actor UUID;cached JSONB;old_row iot.water_monitor_commissioning%ROWTYPE;rule JSONB;result JSONB;reset_state JSONB;catalog JSONB;
BEGIN
 actor:=admin_rpc.disease_demo_assert(target,TRUE);
 IF actor IS DISTINCT FROM (command_value->>'actor_id')::uuid THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF length(coalesce(command_value->>'idempotency_key_hash',''))<>64 OR length(coalesce(command_value->>'request_hash',''))<>64 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended(target::text||':water-monitor',0));
 cached:=admin_rpc.begin_idempotent_write(actor,command_value->>'route_key',(command_value->>'idempotency_key_hash')::char(64),(command_value->>'request_hash')::char(64));
 IF cached IS NOT NULL THEN
  IF cached->>'station_id' IS DISTINCT FROM target::text THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
  RETURN jsonb_build_object('value',cached,'replayed',TRUE);
 END IF;
 SELECT * INTO old_row FROM iot.water_monitor_commissioning WHERE station_id=target FOR UPDATE;
 IF coalesce(old_row.version,0)<>expected THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF jsonb_typeof(proposed) IS DISTINCT FROM 'object' OR length(proposed::text)>32000
  OR jsonb_typeof(proposed->'enabled') IS DISTINCT FROM 'boolean'
  OR btrim(coalesce(proposed->>'unit_name',''))='' OR length(proposed->>'unit_name')>100
  OR jsonb_typeof(proposed->'rules') IS DISTINCT FROM 'array'
  OR jsonb_array_length(proposed->'rules') NOT BETWEEN 1 AND 16
  OR proposed - ARRAY['enabled','unit_name','note','rules','configured_at']<>'{}'::jsonb
 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 IF (SELECT count(DISTINCT value->>'channel_id') FROM jsonb_array_elements(proposed->'rules')) <> jsonb_array_length(proposed->'rules') THEN
  RAISE EXCEPTION 'HUAI_REASON:CHANNEL_BINDING_INVALID';
 END IF;
 catalog:=admin_rpc.screen_channel_catalog(target);
 FOR rule IN SELECT value FROM jsonb_array_elements(proposed->'rules') LOOP
  IF (rule->>'metric_code')::integer NOT IN(41201,41202,41204,41206,41207,41208,41209)
   OR rule->>'channel_id' IS DISTINCT FROM rule#>>'{binding,channel_id}'
   OR rule#>>'{binding,metric_code}' IS DISTINCT FROM rule->>'metric_code'
   OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(catalog) c
    WHERE c->>'channel_id'=rule->>'channel_id'
    AND c->>'gateway_id'=rule#>>'{binding,gateway_id}'
    AND c->>'metric_code'=rule->>'metric_code'
    AND c->>'unit'=rule#>>'{binding,unit}'
    AND c->>'config_revision'=rule#>>'{binding,config_revision}'
    AND c->>'binding_revision'=rule#>>'{binding,binding_revision}')
   OR NOT EXISTS(SELECT 1 FROM iot.gateways WHERE station_id=target AND gateway_id=(rule#>>'{binding,gateway_id}')::uuid)
  THEN RAISE EXCEPTION 'HUAI_REASON:CHANNEL_BINDING_INVALID'; END IF;
 END LOOP;
 SELECT jsonb_build_object('channels','{}'::jsonb,'events',coalesce(jsonb_agg(
  CASE WHEN value->>'status'='OPEN' THEN value||jsonb_build_object('status','CLOSED_CONFIG_CHANGE','resolved_at',now()) ELSE value END),'[]'::jsonb))
 INTO reset_state FROM jsonb_array_elements(coalesce(old_row.state->'events','[]'::jsonb));
 INSERT INTO iot.water_monitor_commissioning(station_id,version,config,state,state_version)
 VALUES(target,expected+1,proposed,reset_state,0)
 ON CONFLICT(station_id) DO UPDATE SET version=excluded.version,config=excluded.config,state=excluded.state,state_version=0,updated_at=now();
 result:=jsonb_build_object('station_id',target::text,'version',expected+1,'config',proposed);
 PERFORM admin_rpc.write_success_audit(actor,command_value,'water_monitor',target::text,old_row.config,proposed);
 PERFORM admin_rpc.finish_idempotent_write(actor,command_value->>'route_key',(command_value->>'idempotency_key_hash')::char(64),result);
 RETURN jsonb_build_object('value',result,'replayed',FALSE);
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.water_monitor_state(target UUID,config_version BIGINT,expected BIGINT,proposed JSONB)
RETURNS BOOLEAN LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM admin_rpc.disease_demo_assert(target,FALSE);
 IF jsonb_typeof(proposed) IS DISTINCT FROM 'object' OR jsonb_typeof(proposed->'channels') IS DISTINCT FROM 'object'
  OR jsonb_typeof(proposed->'events') IS DISTINCT FROM 'array' OR jsonb_array_length(proposed->'events')>100
  OR length(proposed::text)>524288 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 UPDATE iot.water_monitor_commissioning SET state=proposed,state_version=state_version+1,updated_at=now()
 WHERE station_id=target AND version=config_version AND state_version=expected;
 RETURN FOUND;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.water_monitor_initialize(target UUID)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE defaults JSONB;unit_label TEXT;
BEGIN
 PERFORM admin_rpc.disease_demo_assert(target,FALSE);
 IF EXISTS(SELECT 1 FROM iot.water_monitor_commissioning WHERE station_id=target) THEN
  RETURN admin_rpc.water_monitor_read(target);
 END IF;
 SELECT left(name||' · 水体环境预警',100) INTO unit_label FROM iot.stations
 WHERE station_id=target AND source_type='DEVICE';
 IF unit_label IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:DEVICE_STATION_REQUIRED'; END IF;
 WITH channels AS (
  SELECT value AS binding,(value->>'metric_code')::integer AS code
  FROM jsonb_array_elements(admin_rpc.screen_channels(target))
  WHERE value->>'metric_code' IN ('41201','41202','41204','41206','41207','41208','41209')
 ), unique_metrics AS (
  SELECT code FROM channels GROUP BY code HAVING count(*)=1
 )
 SELECT jsonb_agg(jsonb_build_object(
  'metric_code',c.code,'channel_id',c.binding->>'channel_id','binding',c.binding,
  'minimum',CASE c.code WHEN 41202 THEN 6.5 WHEN 41206 THEN 5.0 ELSE NULL END,
  'maximum',CASE c.code WHEN 41202 THEN 8.5 ELSE NULL END,
  'duration_seconds',60,'recovery_seconds',60,'freshness_seconds',120,
  'max_gap_seconds',90,'min_samples',2,
  'hysteresis',CASE WHEN c.code IN (41202,41206) THEN 0.1 ELSE 0 END
 ) ORDER BY c.code) INTO defaults FROM channels c JOIN unique_metrics u USING(code)
 WHERE c.binding->>'unit'=CASE c.code WHEN 41201 THEN '℃' WHEN 41202 THEN '—' WHEN 41204 THEN 'μS/cm' WHEN 41206 THEN 'mg/L' WHEN 41207 THEN 'mg/L' WHEN 41208 THEN 'mg/L' WHEN 41209 THEN 'cells/mL' END
 AND c.binding->>'channel_id' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
 AND EXISTS(SELECT 1 FROM iot.gateways g WHERE g.station_id=target AND g.gateway_id=(c.binding->>'gateway_id')::uuid);
 IF defaults IS NOT NULL THEN
  INSERT INTO iot.water_monitor_commissioning(station_id,version,config)
  VALUES(target,1,jsonb_build_object('enabled',TRUE,'unit_name',unit_label,
   'note','系统自动初始化：水体环境联调参考；用途和测量标定待核验；可在后台修改',
   'configured_at',now(),'rules',defaults))
  ON CONFLICT(station_id) DO NOTHING;
 END IF;
 RETURN admin_rpc.water_monitor_read(target);
END $$;

ALTER FUNCTION admin_rpc.screen_channel_catalog(UUID) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.water_monitor_configure(UUID,BIGINT,JSONB,JSONB) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.water_monitor_state(UUID,BIGINT,BIGINT,JSONB) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.water_monitor_initialize(UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_catalog(UUID),admin_rpc.water_monitor_configure(UUID,BIGINT,JSONB,JSONB),admin_rpc.water_monitor_state(UUID,BIGINT,BIGINT,JSONB),admin_rpc.water_monitor_initialize(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.water_monitor_configure(UUID,BIGINT,JSONB,JSONB),admin_rpc.water_monitor_state(UUID,BIGINT,BIGINT,JSONB),admin_rpc.water_monitor_initialize(UUID) TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('026_water_sensor_channels',encode(public.digest('026_water_sensor_channels:v1:2026-10-12','sha256'),'hex'),'APPLIED',now(),now(),'{"existing_config_unchanged":true,"metric_registration":"approval_api"}')
ON CONFLICT(migration_key) DO UPDATE SET last_verified_at=excluded.last_verified_at WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
