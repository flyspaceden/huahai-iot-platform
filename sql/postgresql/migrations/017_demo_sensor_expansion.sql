\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='5min';
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='016_demo_multisite_test_metadata'
 AND status='APPLIED' AND contract_checksum=encode(public.digest('016_demo_multisite_test_metadata:v1:2026-09-04','sha256'),'hex'))
 THEN RAISE EXCEPTION '017 requires exact applied 016'; END IF;
 IF EXISTS(SELECT 1 FROM iam.schema_migrations WHERE migration_key='017_demo_sensor_expansion'
 AND contract_checksum<>encode(public.digest('017_demo_sensor_expansion:v1:2026-09-05','sha256'),'hex'))
 THEN RAISE EXCEPTION '017 checksum mismatch'; END IF;
END $$;

CREATE TEMP TABLE requested(node_id text,code integer, PRIMARY KEY(node_id,code)) ON COMMIT DROP;
INSERT INTO requested VALUES
('yangjiang_station_01',41206),
('yangjiang_station_01',41201),
('yangjiang_station_01',41202),
('yangjiang_station_01',41203),
('yangjiang_station_01',41204),
('yangjiang_station_01',41207),
('yangjiang_station_01',41208),
('yangjiang_station_01',41101),
('yangjiang_station_01',41102),
('yangjiang_station_01',41105),
('yangjiang_station_01',41107),
('yangjiang_station_01',41108),
('maoming_station_01',41302),
('maoming_station_01',41301),
('maoming_station_01',41105),
('maoming_station_01',41101),
('maoming_station_01',41102),
('maoming_station_01',41107),
('maoming_station_01',41108),
('maoming_station_01',41303),
('maoming_station_01',41304),
('maoming_station_01',41307),
('maoming_station_01',41308),
('maoming_station_01',41309),
('guizhou_station_01',41101),
('guizhou_station_01',41102),
('guizhou_station_01',41302),
('guizhou_station_01',41105),
('guizhou_station_01',41107),
('guizhou_station_01',41108),
('guizhou_station_01',41301),
('guizhou_station_01',41303),
('guizhou_station_01',41304),
('guizhou_station_01',41307),
('guizhou_station_01',41308),
('guizhou_station_01',41309),
('guilin_station_01',41201),
('guilin_station_01',41302),
('guilin_station_01',41102),
('guilin_station_01',41101),
('guilin_station_01',41105),
('guilin_station_01',41107),
('guilin_station_01',41202),
('guilin_station_01',41206),
('guilin_station_01',41207),
('guilin_station_01',41301),
('guilin_station_01',41303),
('guilin_station_01',41304),
('huizhou_station_01',41302),
('huizhou_station_01',41101),
('huizhou_station_01',41206),
('huizhou_station_01',41102),
('huizhou_station_01',41105),
('huizhou_station_01',41107),
('huizhou_station_01',41201),
('huizhou_station_01',41202),
('huizhou_station_01',41207),
('huizhou_station_01',41301),
('huizhou_station_01',41303),
('huizhou_station_01',41304);

INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type,province,city,
 latitude,longitude,status,source_type,data_truth,truth_label,field_telemetry_verified)
VALUES('00000000-0000-0000-0000-000000000019','00000000-0000-0000-0000-000000000001',
 'huizhou_station_01','惠州综合农业基地','MIXED','广东省','惠州市',23.1115,114.4162,
 'INACTIVE','TEST_GENERATOR','TEST_ONLY','联调基地（城市级示意点位，非现场传感器事实）',false)
ON CONFLICT DO NOTHING;
DO $$ BEGIN
 IF (SELECT count(*) FROM iot.stations WHERE station_code IN (SELECT node_id FROM requested)
 AND data_truth='TEST_ONLY' AND source_type='TEST_GENERATOR' AND field_telemetry_verified=false)<>5
 THEN RAISE EXCEPTION '017 refuses missing/non-test stations'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.stations WHERE station_id='00000000-0000-0000-0000-000000000019'
 AND station_code='huizhou_station_01' AND station_type='MIXED')
 THEN RAISE EXCEPTION '017 Huizhou identity conflict'; END IF;
END $$;
INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,serial_no,auth_status)
VALUES('00000000-0000-0000-0000-000000000105','00000000-0000-0000-0000-000000000019',
 'demo-gateway-huizhou-01','huizhou_station_01','TEST-HUIZHOU-NOT-REAL','PENDING') ON CONFLICT DO NOTHING;

DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM iot.gateways WHERE gateway_id='00000000-0000-0000-0000-000000000105'
 AND station_id='00000000-0000-0000-0000-000000000019' AND node_id='huizhou_station_01'
 AND gateway_code='demo-gateway-huizhou-01' AND serial_no='TEST-HUIZHOU-NOT-REAL')
 THEN RAISE EXCEPTION '017 Huizhou gateway identity conflict'; END IF;
 IF (SELECT count(*) FROM requested r JOIN iot.gateways g ON g.node_id=r.node_id
 JOIN iot.stations s ON s.station_id=g.station_id AND s.station_code=r.node_id
 JOIN iot.metric_definitions m ON m.code=r.code AND s.station_type=ANY(m.allowed_station_types)
 WHERE g.gateway_code='demo-gateway-'||split_part(r.node_id,'_',1)||'-01')<>60
 THEN RAISE EXCEPTION '017 gateway identity or metric applicability mismatch'; END IF;
END $$;
INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version,valid_from,valid_until)
SELECT gateway_id,1,encode(public.digest('TEST_GENERATOR:'||gateway_code,'sha256'),'hex'),
 'test-generator-v1','2026-09-01 00:00:00+00','2099-12-31 23:59:59+00'
FROM iot.gateways WHERE gateway_id='00000000-0000-0000-0000-000000000105'
ON CONFLICT DO NOTHING;

INSERT INTO iot.sensors(gateway_id,sensor_code,metric_code,install_position,calibration_version,calibration_due_at,status)
SELECT g.gateway_id,'test-'||r.node_id||'-'||r.code,m.code,m.name||'测试传感器',
 'test-generator-v1','2099-12-31 23:59:59+00','INACTIVE'
FROM requested r JOIN iot.gateways g ON g.node_id=r.node_id
JOIN iot.metric_definitions m ON m.code=r.code
ON CONFLICT DO NOTHING;

INSERT INTO iot.sensor_calibrations(sensor_id,version_no,version_label,parameters,calibrated_by,
 calibrated_at,valid_from,due_at,source_type,calibration_purpose,quality_status,evidence_hash)
SELECT s.sensor_id,1,'test-generator-v1',
 '{"test_generator":true,"not_field_calibration":true}'::jsonb,'系统测试生成器',
 '2026-09-01 00:00:00+00','2026-09-01 00:00:00+00','2099-12-31 23:59:59+00',
 'LEGACY_IMPORT','SENSOR_MEASUREMENT','UNVERIFIED',
 encode(public.digest('TEST_CALIBRATION:'||s.sensor_code,'sha256'),'hex')
FROM requested r JOIN iot.gateways g ON g.node_id=r.node_id
JOIN iot.sensors s ON s.gateway_id=g.gateway_id AND s.metric_code=r.code
 AND s.sensor_code='test-'||r.node_id||'-'||r.code
ON CONFLICT DO NOTHING;

UPDATE iot.stations SET status='ACTIVE' WHERE station_code='huizhou_station_01' AND status='INACTIVE';
UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id='00000000-0000-0000-0000-000000000105' AND auth_status='PENDING';
UPDATE iot.sensors s SET status='ACTIVE'
FROM requested r,iot.gateways g
WHERE g.node_id=r.node_id AND s.gateway_id=g.gateway_id AND s.metric_code=r.code
 AND s.sensor_code='test-'||r.node_id||'-'||r.code AND s.status='INACTIVE';

DO $$ BEGIN
 IF (SELECT count(*) FROM requested r JOIN iot.gateways g ON g.node_id=r.node_id
 JOIN iot.sensors s ON s.gateway_id=g.gateway_id AND s.metric_code=r.code
 AND s.sensor_code='test-'||r.node_id||'-'||r.code
 WHERE s.status='ACTIVE' AND g.auth_status='ACTIVE')<>60
 THEN RAISE EXCEPTION '017 expected 60 active test sensors'; END IF;
END $$;
INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
VALUES('017_demo_sensor_expansion',encode(public.digest('017_demo_sensor_expansion:v1:2026-09-05','sha256'),'hex'),
 'APPLIED',now(),now(),'{"test_only":true,"stations":5,"sensors":60,"wuhan_unchanged":true}'::jsonb)
ON CONFLICT(migration_key) DO UPDATE SET status='APPLIED',last_verified_at=excluded.last_verified_at;
COMMIT;
