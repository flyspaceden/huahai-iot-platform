\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='015_admin_password_change' AND status='APPLIED'
      AND contract_checksum=encode(public.digest(
        '015_admin_password_change:v1:2026-09-03','sha256'),'hex')) THEN
    RAISE EXCEPTION '016 requires exact APPLIED 015v1'; END IF;
  IF EXISTS(SELECT 1 FROM iam.schema_migrations
    WHERE migration_key='016_demo_multisite_test_metadata'
      AND contract_checksum<>encode(public.digest(
        '016_demo_multisite_test_metadata:v1:2026-09-04','sha256'),'hex')) THEN
    RAISE EXCEPTION '016 demo multisite checksum mismatch'; END IF;
END $$;

-- Production sensors still require formal VERIFIED calibration. This narrow
-- branch permits only explicitly TEST_ONLY stations with an immutable,
-- unverified TEST_GENERATOR calibration marker.
CREATE OR REPLACE FUNCTION iot.enforce_sensor_state()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
BEGIN
  IF TG_OP='INSERT' AND NEW.status<>'INACTIVE' THEN
    RAISE EXCEPTION 'sensor initial status must be INACTIVE'; END IF;
  IF TG_OP='UPDATE' AND NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status='INACTIVE' AND NEW.status='ACTIVE') OR
    (OLD.status='ACTIVE' AND NEW.status IN ('INACTIVE','CALIBRATION_DUE','FAULT')) OR
    (OLD.status IN ('CALIBRATION_DUE','FAULT') AND NEW.status IN ('ACTIVE','INACTIVE'))
  ) THEN RAISE EXCEPTION 'invalid sensor state transition % -> %',OLD.status,NEW.status; END IF;
  IF NEW.status='ACTIVE' AND NOT (
    EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
      WHERE calibration.sensor_id=NEW.sensor_id AND calibration.revoked_at IS NULL
        AND calibration.source_type<>'LEGACY_IMPORT'
        AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
        AND calibration.quality_status='VERIFIED'
        AND calibration.valid_from<=now() AND calibration.due_at>now())
    OR EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
      JOIN iot.gateways gateway ON gateway.gateway_id=NEW.gateway_id
      JOIN iot.stations station ON station.station_id=gateway.station_id
      WHERE calibration.sensor_id=NEW.sensor_id AND calibration.revoked_at IS NULL
        AND station.data_truth='TEST_ONLY' AND station.source_type='TEST_GENERATOR'
        AND station.field_telemetry_verified=false
        AND calibration.source_type='LEGACY_IMPORT'
        AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
        AND calibration.quality_status='UNVERIFIED'
        AND calibration.parameters @> '{"test_generator":true}'::jsonb
        AND calibration.valid_from<=now()
        AND (calibration.due_at IS NULL OR calibration.due_at>now()))
  ) THEN RAISE EXCEPTION 'ACTIVE sensor requires a current calibration version'; END IF;
  RETURN NEW;
END $$;

INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,
 province,city,latitude,longitude,status,source_type,data_truth,truth_label,field_telemetry_verified)
VALUES
('00000000-0000-0000-0000-000000000015','00000000-0000-0000-0000-000000000001','yangjiang_station_01','阳江海水养殖基地','AQUACULTURE','广东省','阳江市',21.857900,111.982600,'INACTIVE','TEST_GENERATOR','TEST_ONLY','测试数据（非现场传感器事实）',false),
('00000000-0000-0000-0000-000000000016','00000000-0000-0000-0000-000000000001','maoming_station_01','茂名特色种植基地','CROP','广东省','茂名市',21.662700,110.925500,'INACTIVE','TEST_GENERATOR','TEST_ONLY','测试数据（非现场传感器事实）',false),
('00000000-0000-0000-0000-000000000017','00000000-0000-0000-0000-000000000001','guizhou_station_01','贵阳山地农业基地','CROP','贵州省','贵阳市',26.647000,106.630200,'INACTIVE','TEST_GENERATOR','TEST_ONLY','测试数据（非现场传感器事实）',false),
('00000000-0000-0000-0000-000000000018','00000000-0000-0000-0000-000000000001','guilin_station_01','桂林稻渔综合基地','MIXED','广西壮族自治区','桂林市',25.273600,110.290200,'INACTIVE','TEST_GENERATOR','TEST_ONLY','测试数据（非现场传感器事实）',false)
ON CONFLICT DO NOTHING;

UPDATE iot.stations SET source_type='TEST_GENERATOR',data_truth='TEST_ONLY',
 truth_label='测试数据（非现场传感器事实）',field_telemetry_verified=false
WHERE station_code IN ('yangjiang_station_01','maoming_station_01',
 'guizhou_station_01','guilin_station_01') AND data_truth='TEST_ONLY';

INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status)
VALUES
('00000000-0000-0000-0000-000000000101','00000000-0000-0000-0000-000000000015','demo-gateway-yangjiang-01','yangjiang_station_01','TEST-YANGJIANG-NOT-REAL','PENDING'),
('00000000-0000-0000-0000-000000000102','00000000-0000-0000-0000-000000000016','demo-gateway-maoming-01','maoming_station_01','TEST-MAOMING-NOT-REAL','PENDING'),
('00000000-0000-0000-0000-000000000103','00000000-0000-0000-0000-000000000017','demo-gateway-guizhou-01','guizhou_station_01','TEST-GUIZHOU-NOT-REAL','PENDING'),
('00000000-0000-0000-0000-000000000104','00000000-0000-0000-0000-000000000018','demo-gateway-guilin-01','guilin_station_01','TEST-GUILIN-NOT-REAL','PENDING')
ON CONFLICT DO NOTHING;

INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until)
SELECT gateway_id,1,encode(public.digest('TEST_GENERATOR:'||gateway_code,'sha256'),'hex'),
 'test-generator-v1',TIMESTAMPTZ '2026-09-01 00:00:00+00',TIMESTAMPTZ '2099-12-31 23:59:59+00'
FROM iot.gateways WHERE gateway_code IN ('demo-gateway-yangjiang-01',
 'demo-gateway-maoming-01','demo-gateway-guizhou-01','demo-gateway-guilin-01')
ON CONFLICT DO NOTHING;

WITH requested(gateway_id,code) AS (VALUES
('00000000-0000-0000-0000-000000000101'::uuid,41206),('00000000-0000-0000-0000-000000000101'::uuid,41201),('00000000-0000-0000-0000-000000000101'::uuid,41202),
('00000000-0000-0000-0000-000000000102'::uuid,41302),('00000000-0000-0000-0000-000000000102'::uuid,41301),('00000000-0000-0000-0000-000000000102'::uuid,41105),
('00000000-0000-0000-0000-000000000103'::uuid,41101),('00000000-0000-0000-0000-000000000103'::uuid,41102),('00000000-0000-0000-0000-000000000103'::uuid,41302),
('00000000-0000-0000-0000-000000000104'::uuid,41201),('00000000-0000-0000-0000-000000000104'::uuid,41302),('00000000-0000-0000-0000-000000000104'::uuid,41102))
INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,install_position,
 calibration_version,calibration_due_at,status)
SELECT requested.gateway_id,'test-'||gateway.node_id||'-'||requested.code,
 requested.code,definition.name||'测试传感器','test-generator-v1',
 TIMESTAMPTZ '2099-12-31 23:59:59+00','INACTIVE'
FROM requested JOIN iot.gateways gateway USING(gateway_id)
JOIN iot.stations station ON station.station_id=gateway.station_id
JOIN iot.metric_definitions definition ON definition.code=requested.code
WHERE station.station_type=ANY(definition.allowed_station_types)
ON CONFLICT DO NOTHING;

UPDATE iot.sensors SET calibration_version='test-generator-v1',
 calibration_due_at=TIMESTAMPTZ '2099-12-31 23:59:59+00'
WHERE sensor_code LIKE 'test-%_station_01-%'
 AND (calibration_version IS NULL OR calibration_due_at IS NULL);

INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,
 calibrated_by,calibrated_at,valid_from,due_at,source_type,calibration_purpose,
 quality_status,evidence_hash)
SELECT sensor.sensor_id,1,'test-generator-v1',
 jsonb_build_object('test_generator',true,'not_field_calibration',true),
 '系统测试生成器',TIMESTAMPTZ '2026-09-01 00:00:00+00',
 TIMESTAMPTZ '2026-09-01 00:00:00+00',TIMESTAMPTZ '2099-12-31 23:59:59+00',
 'LEGACY_IMPORT','SENSOR_MEASUREMENT','UNVERIFIED',
 encode(public.digest('TEST_CALIBRATION:'||sensor.sensor_code,'sha256'),'hex')
FROM iot.sensors sensor
WHERE sensor.sensor_code LIKE 'test-%_station_01-%'
ON CONFLICT DO NOTHING;

UPDATE iot.stations SET status='ACTIVE' WHERE station_code IN
 ('yangjiang_station_01','maoming_station_01','guizhou_station_01','guilin_station_01')
 AND status='INACTIVE';
UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_code IN
 ('demo-gateway-yangjiang-01','demo-gateway-maoming-01',
  'demo-gateway-guizhou-01','demo-gateway-guilin-01')
 AND auth_status IN ('PENDING','QUARANTINED');
UPDATE iot.sensors SET status='ACTIVE' WHERE sensor_code LIKE 'test-%_station_01-%'
 AND status IN ('INACTIVE','CALIBRATION_DUE','FAULT');

DO $$ DECLARE bad integer; BEGIN
 SELECT count(*) INTO bad FROM iot.stations WHERE station_code IN
 ('yangjiang_station_01','maoming_station_01','guizhou_station_01','guilin_station_01')
 AND (status<>'ACTIVE' OR source_type<>'TEST_GENERATOR' OR data_truth<>'TEST_ONLY'
      OR field_telemetry_verified); IF bad<>0 THEN RAISE EXCEPTION '016 station truth assertion failed'; END IF;
 SELECT count(*) INTO bad FROM iot.gateways WHERE gateway_code LIKE 'demo-gateway-%-01'
 AND auth_status='ACTIVE'; IF bad<>4 THEN RAISE EXCEPTION '016 gateway count assertion failed'; END IF;
 SELECT count(*) INTO bad FROM iot.sensors WHERE sensor_code LIKE 'test-%_station_01-%'
 AND status='ACTIVE'; IF bad<>12 THEN RAISE EXCEPTION '016 sensor count assertion failed'; END IF;
END $$;

INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('016_demo_multisite_test_metadata',encode(public.digest(
 '016_demo_multisite_test_metadata:v1:2026-09-04','sha256'),'hex'),'APPLIED',now(),now(),
 jsonb_build_object('test_only',true,'stations',4,'sensors',12,'field_verified',false))
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at,
 details=excluded.details WHERE iam.schema_migrations.contract_checksum=excluded.contract_checksum;
COMMIT;
