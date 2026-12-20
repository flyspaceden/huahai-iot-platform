-- 回退 149：删两张新表、新函数和两个触发器，视角表去掉 5 个 ptz_ 列，文件用途去掉 CAMERA_PREVIEW，收回补的读权限和策略，
-- 删 hello 表上按盒子查的索引。
-- 指令行是审计记录、视角版本只追加，所以两张新表里有任何数据、或还有 CAMERA_PREVIEW 资产时拒绝回退
-- （有过存预置位就有带 ptz_ 列的视角版本，指令表也一定有行，同样拒绝）。
-- 回退前先停调球机的下发和预览图接口。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m149_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $guard$
BEGIN
  IF NOT (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION '149 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（新表强制行级安全，看不全会误判）'; END IF;
  IF to_regclass('farm.camera_ptz_commands') IS NOT NULL THEN
    LOCK TABLE farm.camera_ptz_commands, farm.camera_ptz_previews IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM farm.camera_ptz_commands) OR EXISTS (SELECT 1 FROM farm.camera_ptz_previews) THEN
      RAISE EXCEPTION '149 回退被拒绝：调球机指令表或预览图表里已有数据' USING ERRCODE = '55000',
        DETAIL = '指令行是审计记录，不删；存过预置位的还加了视角版本。'; END IF;
  END IF;
  IF EXISTS (SELECT 1 FROM farm.media_assets WHERE upload_purpose = 'CAMERA_PREVIEW') THEN
    RAISE EXCEPTION '149 回退被拒绝：还有用途为 CAMERA_PREVIEW 的资产' USING ERRCODE = '55000'; END IF;
END $guard$;

DROP FUNCTION IF EXISTS farm.camera_preview_purge(integer);
DROP FUNCTION IF EXISTS farm.camera_preview_reject(text, uuid, text, text);
DROP FUNCTION IF EXISTS farm.camera_preview_complete(text, uuid, integer, integer);
DROP FUNCTION IF EXISTS farm.camera_preview_target(text, uuid, text);
DROP FUNCTION IF EXISTS farm.camera_preview_begin(text, text, uuid, text, bigint, text, text);
DROP FUNCTION IF EXISTS service_rpc.camera_ptz_record(uuid, text, bigint, text, text, bigint, text, text, text,
  numeric, numeric, numeric, bigint);
DROP FUNCTION IF EXISTS service_rpc.camera_ptz_for_result(uuid, text);
DROP FUNCTION IF EXISTS service_rpc.camera_ptz_mark(uuid, bigint, text, text, text);
DROP FUNCTION IF EXISTS service_rpc.camera_ptz_claim();
DROP FUNCTION IF EXISTS farm._camera_ptz_saved(uuid);
DROP FUNCTION IF EXISTS farm.camera_ptz_box_state(uuid);

DROP TABLE IF EXISTS farm.camera_ptz_previews;
DROP TABLE IF EXISTS farm.camera_ptz_commands;
DROP FUNCTION IF EXISTS farm.camera_ptz_commands_guard();

DROP TRIGGER IF EXISTS camera_views_ptz_guard ON farm.camera_views;
DROP FUNCTION IF EXISTS farm.camera_views_ptz_guard();
ALTER TABLE farm.camera_views
  DROP COLUMN IF EXISTS ptz_pan_deg,
  DROP COLUMN IF EXISTS ptz_tilt_deg,
  DROP COLUMN IF EXISTS ptz_zoom,
  DROP COLUMN IF EXISTS ptz_before,
  DROP COLUMN IF EXISTS ptz_command_id;

ALTER TABLE farm.media_assets DROP CONSTRAINT IF EXISTS media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check CHECK (
  upload_purpose IS NULL OR upload_purpose = ANY (ARRAY['POND_MAP', 'ALERT_RULE_IMPORT', 'LAB_REPORT', 'QUALITY_REPORT',
    'REPORT_STANDARD_SOURCE', 'KB_RECOGNITION', 'AI_REPORT_INSURER', 'AI_REPORT_COMPANY', 'KOI_MONTHLY_REPORT',
    'CAMERA_PHOTO', 'CAMERA_THUMB', 'SAMPLE_TREE_PHOTO']::text[]));

DROP POLICY IF EXISTS ptz_dispatch_read ON farm.cameras;
REVOKE SELECT (camera_id, organization_id, gateway_id, slot_no, status) ON farm.cameras FROM huahai_config_dispatch_owner;
DROP POLICY IF EXISTS farm_ptz_capability_read ON iot.sensor_control_hello_events;
REVOKE SELECT (gateway_id, control_epoch, boot_nonce, boot_id, capabilities, received_at)
  ON iot.sensor_control_hello_events FROM huahai_farm_iot_read_owner;
DROP INDEX IF EXISTS iot.sensor_control_hello_events_gateway_received_idx;
-- 132 给的 gateway_id、last_hello_at 保留
REVOKE SELECT (control_epoch, current_boot_nonce, boot_id) ON iot.sensor_control_state FROM huahai_farm_iot_read_owner;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m149_contract) THEN
    RAISE EXCEPTION '149 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
