-- 158：取盒子程序文件，给“插 USB 给装过的盒子换程序”用（计划 BOX_NETWORK_SWITCH_PLAN_20261231.md Task 16）。
--
--   admin_rpc.sensor_app_release_files(p_version text) RETURNS jsonb
--     {version, target_hardware, vendor_firmware, manifest_raw, package_sha256, files: [{path, size, sha256, content_b64}]}
--     manifest_raw 是登记时的原文，盒子按原字节验指纹，不能重新排版。
--     只给现在能装的版本：登记过、有安装包、对应的“型号 + 厂家固件”没停用（和 admin_rpc.gateway_install_bundles() 同一条件）。
--     码：RESOURCE_NOT_FOUND（没有这一版，或不能装）、FUNCTION_FORBIDDEN
--   权限：同一家公司里“加盒子”（gateway.create）和“改盒子”（gateway.update）都要有，因为写之前要先登记一次升级。
--     本事务的授权是 gateway.create，gateway.update 在函数里另查。
--
-- 只加一个只读函数，不建表、不改数据、不动 farm.history_projection_contract 登记的对象。先执行本迁移，再上新后台。可重复执行。
-- 回退：sql/baseline/next/rollback/158_sensor_app_release_files_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m158_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

DO $$
BEGIN
  IF to_regclass('iot.gateway_hardware_profiles') IS NULL THEN
    RAISE EXCEPTION '158 被拒绝：130 尚未执行（盒子型号名单不存在）' USING ERRCODE = '55000';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_release_files(p_version text) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  actor constant uuid := iam.require_capability('gateway.create');
  result jsonb;
BEGIN
  -- capability_allows 管“这家公司归不归他、能不能加盒子”；两项要落在同一家公司，不能甲公司一项乙公司一项
  IF NOT EXISTS (SELECT 1 FROM iot.organizations o
                 WHERE iam.capability_allows(o.organization_id, NULL)
                   AND iam.function_row_allows(actor, o.organization_id, 'gateway.update')) THEN
    RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN';
  END IF;
  SELECT jsonb_build_object('version', r.version, 'target_hardware', b.hardware, 'vendor_firmware', b.vendor_firmware,
    'manifest_raw', r.manifest_raw, 'package_sha256', r.package_sha256,
    -- encode 每 76 个字符折一行，去掉换行
    'files', (SELECT jsonb_agg(jsonb_build_object('path', f.path, 'size', f.size, 'sha256', f.sha256,
        'content_b64', translate(encode(f.body, 'base64'), E'\n', '')) ORDER BY f.path)
      FROM iot.sensor_app_release_files f WHERE f.release_id = r.release_id))
  INTO result
  FROM iot.sensor_app_releases r
  JOIN iot.gateway_install_bundles b ON b.release_id = r.release_id AND b.hardware = r.target_hardware
  JOIN iot.gateway_hardware_profiles p
    ON p.hardware = b.hardware AND p.vendor_firmware = b.vendor_firmware AND p.status = 'ACTIVE'
  WHERE r.version = p_version
  ORDER BY b.created_at DESC, b.bundle_id DESC LIMIT 1;
  IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.sensor_app_release_files(text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_app_release_files(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_app_release_files(text) TO huahai_admin_login;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m158_contract) THEN
    RAISE EXCEPTION '158 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
