\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE
 migration_key='016_demo_multisite_test_metadata' AND status='APPLIED') THEN
 RAISE EXCEPTION '016 multisite test metadata is not applied'; END IF;
END $$;

-- Stop the multi-site generator before running this rollback.
UPDATE iot.sensors SET status='INACTIVE' WHERE sensor_code LIKE 'test-%_station_01-%'
 AND status IN ('ACTIVE','CALIBRATION_DUE','FAULT');
UPDATE iot.gateways SET auth_status='QUARANTINED' WHERE gateway_code IN
 ('demo-gateway-yangjiang-01','demo-gateway-maoming-01',
  'demo-gateway-guizhou-01','demo-gateway-guilin-01') AND auth_status='ACTIVE';
UPDATE iot.stations SET status='INACTIVE',truth_label='测试数据源已停用'
 WHERE station_code IN ('yangjiang_station_01','maoming_station_01',
 'guizhou_station_01','guilin_station_01') AND status IN ('ACTIVE','MAINTENANCE');

CREATE OR REPLACE FUNCTION iot.enforce_sensor_state()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path=pg_catalog,iot AS $$
BEGIN
 IF TG_OP='INSERT' AND NEW.status<>'INACTIVE' THEN RAISE EXCEPTION 'sensor initial status must be INACTIVE'; END IF;
 IF TG_OP='UPDATE' AND NEW.status IS DISTINCT FROM OLD.status AND NOT (
  (OLD.status='INACTIVE' AND NEW.status='ACTIVE') OR
  (OLD.status='ACTIVE' AND NEW.status IN ('INACTIVE','CALIBRATION_DUE','FAULT')) OR
  (OLD.status IN ('CALIBRATION_DUE','FAULT') AND NEW.status IN ('ACTIVE','INACTIVE'))
 ) THEN RAISE EXCEPTION 'invalid sensor state transition % -> %',OLD.status,NEW.status; END IF;
 IF NEW.status='ACTIVE' AND NOT EXISTS(SELECT 1 FROM iot.sensor_calibrations calibration
  WHERE calibration.sensor_id=NEW.sensor_id AND calibration.revoked_at IS NULL
  AND calibration.source_type<>'LEGACY_IMPORT'
  AND calibration.calibration_purpose='SENSOR_MEASUREMENT'
  AND calibration.quality_status='VERIFIED' AND calibration.valid_from<=now()
  AND calibration.due_at>now()) THEN
  RAISE EXCEPTION 'ACTIVE sensor requires a current calibration version'; END IF;
 RETURN NEW;
END $$;

UPDATE iam.schema_migrations SET status='ROLLED_BACK_PRESERVED',last_verified_at=now(),
 details=details||jsonb_build_object('rolled_back_at',now(),'history_preserved',true)
WHERE migration_key='016_demo_multisite_test_metadata';
COMMIT;
