\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='017_demo_sensor_expansion'
 AND status='APPLIED' AND contract_checksum=encode(public.digest('017_demo_sensor_expansion:v1:2026-09-05','sha256'),'hex'))
 THEN RAISE EXCEPTION '018 requires exact applied 017'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='018_demo_planned_sites'
 AND contract_checksum<>encode(public.digest('018_demo_planned_sites:v1:2026-09-05','sha256'),'hex'))
 THEN RAISE EXCEPTION '018 checksum mismatch'; END IF;
END $$;
CREATE TEMP TABLE planned(node_id text PRIMARY KEY,station_type text,station_id uuid,gateway_id uuid) ON COMMIT DROP;
INSERT INTO planned VALUES
('crop_station_01','CROP','00000000-0000-0000-0000-000000000011','00000000-0000-0000-0000-000000000106'),
('livestock_station_01','LIVESTOCK','00000000-0000-0000-0000-000000000013','00000000-0000-0000-0000-000000000107'),
('poultry_station_01','POULTRY','00000000-0000-0000-0000-000000000012','00000000-0000-0000-0000-000000000108'),
('mixed_station_01','MIXED','00000000-0000-0000-0000-000000000014','00000000-0000-0000-0000-000000000109');
CREATE TEMP TABLE requested(node_id text,code integer, PRIMARY KEY(node_id,code)) ON COMMIT DROP;
INSERT INTO requested VALUES
('crop_station_01',41302),
('crop_station_01',41301),
('crop_station_01',41105),
('crop_station_01',41101),
('crop_station_01',41102),
('crop_station_01',41107),
('crop_station_01',41108),
('crop_station_01',41303),
('crop_station_01',41304),
('crop_station_01',41307),
('crop_station_01',41308),
('crop_station_01',41309),
('livestock_station_01',42203),
('livestock_station_01',42216),
('livestock_station_01',41102),
('livestock_station_01',41101),
('livestock_station_01',41105),
('livestock_station_01',41107),
('livestock_station_01',41108),
('livestock_station_01',42201),
('livestock_station_01',42211),
('livestock_station_01',42215),
('poultry_station_01',42301),
('poultry_station_01',42310),
('poultry_station_01',41102),
('poultry_station_01',41101),
('poultry_station_01',41105),
('poultry_station_01',41107),
('poultry_station_01',41108),
('poultry_station_01',42304),
('poultry_station_01',42305),
('poultry_station_01',42306),
('poultry_station_01',42312),
('mixed_station_01',41206),
('mixed_station_01',41302),
('mixed_station_01',41101),
('mixed_station_01',41102),
('mixed_station_01',41105),
('mixed_station_01',41107),
('mixed_station_01',41201),
('mixed_station_01',41202),
('mixed_station_01',41207),
('mixed_station_01',41301),
('mixed_station_01',41303),
('mixed_station_01',41304);

-- Adopt only the four original, unused planning records (or our own test records).
DO $$ BEGIN
 IF (SELECT count(*) FROM planned p JOIN iot.stations s ON s.station_id=p.station_id
 AND s.station_code=p.node_id AND s.station_type=p.station_type
 AND s.organization_id='00000000-0000-0000-0000-000000000001'
 WHERE NOT s.field_telemetry_verified AND (
 (s.status='INACTIVE' AND s.source_type='ADMIN_MANAGED' AND s.data_truth='FIELD_UNVERIFIED')
 OR (s.status IN ('INACTIVE','ACTIVE') AND s.source_type='TEST_GENERATOR' AND s.data_truth='TEST_ONLY')))<>4
 THEN RAISE EXCEPTION '018 refuses non-planning or field station identities'; END IF;
 IF EXISTS(SELECT 1 FROM planned p JOIN iot.gateways g ON g.station_id=p.station_id
 WHERE g.gateway_id<>p.gateway_id OR g.node_id<>p.node_id
 OR g.gateway_code<>'demo-gateway-'||split_part(p.node_id,'_',1)||'-01'
 OR g.serial_no<>'TEST-'||upper(split_part(p.node_id,'_',1))||'-NOT-REAL')
 THEN RAISE EXCEPTION '018 refuses existing unrelated devices'; END IF;
 IF EXISTS(SELECT 1 FROM planned p JOIN iot.production_batches b ON b.station_id=p.station_id
 WHERE NOT (p.node_id IN ('livestock_station_01','poultry_station_01')
 AND b.batch_code='test-batch-'||p.node_id
 AND b.traceability @> '{"source_type":"TEST_GENERATOR","data_truth":"TEST_ONLY","not_field_batch":true}'::jsonb))
 THEN RAISE EXCEPTION '018 refuses a station with existing production batches'; END IF;
END $$;
UPDATE iot.stations s SET source_type='TEST_GENERATOR',data_truth='TEST_ONLY',
 truth_label='联调数据（非现场传感器事实）',field_telemetry_verified=false
FROM planned p WHERE s.station_id=p.station_id AND s.data_truth<>'TEST_ONLY';

INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status)
SELECT gateway_id,station_id,'demo-gateway-'||split_part(node_id,'_',1)||'-01',
 node_id,'TEST-'||upper(split_part(node_id,'_',1))||'-NOT-REAL','PENDING'
FROM planned ON CONFLICT DO NOTHING;
DO $$ BEGIN
 IF (SELECT count(*) FROM planned p JOIN iot.gateways g ON g.gateway_id=p.gateway_id
 AND g.station_id=p.station_id AND g.node_id=p.node_id
 AND g.gateway_code='demo-gateway-'||split_part(p.node_id,'_',1)||'-01'
 AND g.serial_no='TEST-'||upper(split_part(p.node_id,'_',1))||'-NOT-REAL')<>4
 THEN RAISE EXCEPTION '018 fixed gateway identity conflict'; END IF;
 IF (SELECT count(*) FROM requested r JOIN planned p USING(node_id)
 JOIN iot.metric_definitions m ON m.code=r.code AND p.station_type=ANY(m.allowed_station_types))<>45
 THEN RAISE EXCEPTION '018 metric applicability mismatch'; END IF;
END $$;
INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until)
SELECT gateway_id,1,encode(public.digest('TEST_GENERATOR:demo-gateway-'||split_part(node_id,'_',1)||'-01','sha256'),'hex'),
 'test-generator-v1','2026-09-01 00:00:00+00','2099-12-31 23:59:59+00'
FROM planned ON CONFLICT DO NOTHING;

INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,install_position,calibration_version,calibration_due_at,status)
SELECT p.gateway_id,'test-'||r.node_id||'-'||r.code,m.code,m.name||'测试传感器',
 'test-generator-v1','2099-12-31 23:59:59+00','INACTIVE'
FROM requested r JOIN planned p USING(node_id) JOIN iot.metric_definitions m ON m.code=r.code
ON CONFLICT DO NOTHING;
INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,calibrated_by,
 calibrated_at,valid_from,due_at,source_type,calibration_purpose,quality_status,evidence_hash)
SELECT s.sensor_id,1,'test-generator-v1','{"test_generator":true,"not_field_calibration":true}'::jsonb,
 '系统测试生成器','2026-09-01 00:00:00+00','2026-09-01 00:00:00+00','2099-12-31 23:59:59+00',
 'LEGACY_IMPORT','SENSOR_MEASUREMENT','UNVERIFIED',
 encode(public.digest('TEST_CALIBRATION:'||s.sensor_code,'sha256'),'hex')
FROM requested r JOIN planned p USING(node_id) JOIN iot.sensors s
 ON s.gateway_id=p.gateway_id AND s.metric_code=r.code AND s.sensor_code='test-'||r.node_id||'-'||r.code
ON CONFLICT DO NOTHING;

UPDATE iot.stations s SET status='ACTIVE' FROM planned p WHERE s.station_id=p.station_id AND s.status='INACTIVE';
-- 422/423 telemetry requires exactly one active batch. These are explicitly
-- test objects; start_date is the test period, never an animal birth date.
INSERT INTO iot.production_batches(station_id,batch_code,species,start_date,
 initial_quantity,current_quantity,traceability,status)
SELECT p.station_id,'test-batch-'||p.node_id,
 CASE WHEN p.node_id='livestock_station_01' THEN '联调畜群' ELSE '联调禽群' END,
 DATE '2026-09-01',
 CASE WHEN p.node_id='livestock_station_01' THEN 300 ELSE 5000 END,
 CASE WHEN p.node_id='livestock_station_01' THEN 300 ELSE 5000 END,
 '{"source_type":"TEST_GENERATOR","data_truth":"TEST_ONLY","not_field_batch":true,"start_date_meaning":"integration_test_period_not_birth_date"}'::jsonb,
 'PLANNED'
FROM planned p WHERE p.node_id IN ('livestock_station_01','poultry_station_01')
ON CONFLICT DO NOTHING;
DO $$ BEGIN
 IF (SELECT count(*) FROM planned p JOIN iot.production_batches b ON b.station_id=p.station_id
 AND b.batch_code='test-batch-'||p.node_id
 AND b.traceability @> '{"source_type":"TEST_GENERATOR","data_truth":"TEST_ONLY","not_field_batch":true}'::jsonb
 WHERE p.node_id IN ('livestock_station_01','poultry_station_01')
 AND b.status IN ('PLANNED','ACTIVE')
 AND b.species=CASE WHEN p.node_id='livestock_station_01' THEN '联调畜群' ELSE '联调禽群' END
 AND b.start_date=DATE '2026-09-01' AND b.end_date IS NULL
 AND b.initial_quantity=CASE WHEN p.node_id='livestock_station_01' THEN 300 ELSE 5000 END
 AND b.traceability->>'start_date_meaning'='integration_test_period_not_birth_date'
 AND b.current_quantity=CASE WHEN p.node_id='livestock_station_01' THEN 300 ELSE 5000 END)<>2
 THEN RAISE EXCEPTION '018 test batch identity or quantity mismatch'; END IF;
END $$;
UPDATE iot.production_batches b SET status='ACTIVE' FROM planned p
WHERE b.station_id=p.station_id AND b.batch_code='test-batch-'||p.node_id AND b.status='PLANNED';
UPDATE iot.gateways g SET auth_status='ACTIVE' FROM planned p WHERE g.gateway_id=p.gateway_id AND g.auth_status='PENDING';
UPDATE iot.sensors s SET status='ACTIVE' FROM requested r,planned p
WHERE p.node_id=r.node_id AND s.gateway_id=p.gateway_id AND s.metric_code=r.code
AND s.sensor_code='test-'||r.node_id||'-'||r.code AND s.status='INACTIVE';
DO $$ BEGIN
 IF (SELECT count(*) FROM requested r JOIN planned p USING(node_id) JOIN iot.sensors s
 ON s.gateway_id=p.gateway_id AND s.metric_code=r.code AND s.sensor_code='test-'||r.node_id||'-'||r.code
 WHERE s.status='ACTIVE')<>45 THEN RAISE EXCEPTION '018 expected 45 active test sensors'; END IF;
 IF (SELECT count(*) FROM planned p JOIN iot.gateways g USING(gateway_id) WHERE g.auth_status='ACTIVE')<>4
 THEN RAISE EXCEPTION '018 expected 4 active test gateways'; END IF;
END $$;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('018_demo_planned_sites',encode(public.digest('018_demo_planned_sites:v1:2026-09-05','sha256'),'hex'),
 'APPLIED',now(),now(),'{"test_only":true,"stations":4,"sensors":45,"wuhan_unchanged":true}'::jsonb)
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at;
COMMIT;
