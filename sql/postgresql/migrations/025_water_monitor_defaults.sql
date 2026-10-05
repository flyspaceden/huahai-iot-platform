\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='024_water_monitor_commissioning' AND status='APPLIED') THEN RAISE EXCEPTION '025 requires 024'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='025_water_monitor_defaults' AND contract_checksum<>encode(public.digest('025_water_monitor_defaults:v1:2026-10-04','sha256'),'hex')) THEN RAISE EXCEPTION '025 checksum mismatch'; END IF;
END $$;

-- Only fixed system defaults can be created through a read-scoped refresh.
-- Existing administrator configurations, including paused rules, are immutable here.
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
  WHERE value->>'metric_code' IN ('41201','41202','41204','41206')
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
 WHERE c.binding->>'unit'=CASE c.code WHEN 41201 THEN '℃' WHEN 41202 THEN '—' WHEN 41204 THEN 'μS/cm' WHEN 41206 THEN 'mg/L' END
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
ALTER FUNCTION admin_rpc.water_monitor_initialize(UUID) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.water_monitor_initialize(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.water_monitor_initialize(UUID) TO huahai_admin_login;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('025_water_monitor_defaults',encode(public.digest('025_water_monitor_defaults:v1:2026-10-04','sha256'),'hex'),'APPLIED',now(),now(),'{"fixed_defaults_only":true,"preserve_existing":true}')
ON CONFLICT(migration_key) DO UPDATE SET last_verified_at=excluded.last_verified_at WHERE schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
