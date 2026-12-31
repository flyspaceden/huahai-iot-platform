-- 158：给“插 USB 给装过的盒子换程序”用的两个函数：取程序文件、顶掉卡住的升级（计划 BOX_NETWORK_SWITCH_PLAN_20261231.md Task 16）。
--
--   admin_rpc.sensor_app_release_files(p_version text) RETURNS jsonb
--     {version, target_hardware, vendor_firmware, manifest_raw, package_sha256, files: [{path, size, sha256, content_b64}]}
--     manifest_raw 是登记时的原文，盒子按原字节验指纹，不能重新排版。
--     只给现在能装的版本：登记过、有安装包、对应的“型号 + 厂家固件”没停用（和 admin_rpc.gateway_install_bundles() 同一条件）。
--     码：RESOURCE_NOT_FOUND（没有这一版，或不能装）、FUNCTION_FORBIDDEN
--   权限：同一家公司里“加盒子”（gateway.create）和“改盒子”（gateway.update）都要有，因为写之前要先登记一次升级。
--     本事务的授权是 gateway.create，gateway.update 在函数里另查。
--
--   admin_rpc.sensor_app_deployment_replace(p_gateway uuid, p_version text, p_expected bigint, p_key_hash text,
--                                           p_request_hash text, p_trace uuid, p_offline interval) RETURNS jsonb
--     登记升级，规则、返回和错误码都同 admin_rpc.sensor_app_deployment_create；只多一条：上一次升级还没收尾、
--     盒子又离线时，先把那次收尾成 RECOVERY_REQUIRED（last_error=REPLACED_BY_USB），再登记这一次。
--     只有 4G 的地方，盒子退回只会 WiFi 的旧程序后永远报不了结果，不这样就再也换不了程序。
--     盒子没离线（最后联系不到 p_offline 以前）照旧回 APP_RELEASE_DEPLOYMENT_CONFLICT。最后联系时间取
--     farm.platform_gateway_facts，和后台盒子页同一口径；p_offline 由后台传它自己的离线时限。
--     被顶掉的那次之后才到的回执，由 service_rpc.sensor_app_record_ack 按“不是当前这次”处理，只记下、不改状态。
--     权限同上，两项都要：本事务的授权是 gateway.update，gateway.create 在函数里另查。
--
--   为它给属主 huahai_admin_data_rpc_owner 补一项列授权：更新 iot.sensor_app_deployments 的 status、last_error、
--   updated_at（原来只能新增，不能改）。行级策略不变，仍只到得了本人有权限的盒子。
--
-- 只加两个函数和这项列授权，不建表、不改已有函数和数据、不动 farm.history_projection_contract 登记的对象。先执行本迁移，再上新后台。可重复执行。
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
  IF to_regprocedure('farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid)') IS NULL THEN
    RAISE EXCEPTION '158 被拒绝：141 尚未执行（查不到盒子最后联系时间）' USING ERRCODE = '55000';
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

GRANT UPDATE (status, last_error, updated_at) ON iot.sensor_app_deployments TO huahai_admin_data_rpc_owner;
CREATE OR REPLACE FUNCTION admin_rpc.sensor_app_deployment_replace(p_gateway uuid, p_version text, p_expected bigint,
    p_key_hash text, p_request_hash text, p_trace uuid, p_offline interval) RETURNS jsonb
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  actor constant uuid := iam.require_capability('gateway.update');
  station iot.stations%ROWTYPE;
  state iot.sensor_app_gateway_state%ROWTYPE;
  contact timestamptz;
BEGIN
  -- 盒子的打招呼、下发、回执也都先锁这一行，互相排队
  PERFORM 1 FROM iot.gateways g WHERE g.gateway_id = p_gateway FOR UPDATE;
  IF NOT FOUND OR NOT iam.capability_allows_gateway(p_gateway) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  SELECT s.* INTO station FROM iot.stations s JOIN iot.gateways g USING (station_id) WHERE g.gateway_id = p_gateway;
  IF NOT iam.function_row_allows(actor, station.organization_id, 'gateway.create') THEN
    RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN';
  END IF;
  IF p_offline IS NULL OR p_offline <= interval '0' THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_INVALID'; END IF;
  SELECT * INTO state FROM iot.sensor_app_gateway_state t WHERE t.gateway_id = p_gateway FOR UPDATE;
  -- 重发的命令、版本对不上、没有卡住的，都交给原来的函数按原规则处理
  IF state.desired_deployment_id IS NOT NULL AND state.deployment_version = p_expected
     AND state.status NOT IN ('EMPTY','HEALTHY','DOWNLOAD_FAILED','VERIFY_FAILED','BOOT_FAILED','ROLLED_BACK','RECOVERY_REQUIRED')
     AND NOT EXISTS (SELECT 1 FROM iot.sensor_app_deployment_writes w WHERE w.actor_id = actor AND w.key_hash = p_key_hash)
  THEN
    SELECT f.last_contact_at INTO contact
      FROM farm.platform_gateway_facts(NULL, NULL, false, p_offline, NULL, 1, p_gateway) f;
    IF contact >= now() - p_offline THEN RAISE EXCEPTION 'HUAI_REASON:APP_RELEASE_DEPLOYMENT_CONFLICT'; END IF;
    UPDATE iot.sensor_app_deployments d SET status = 'RECOVERY_REQUIRED', last_error = 'REPLACED_BY_USB', updated_at = now()
      WHERE d.deployment_id = state.desired_deployment_id;
    UPDATE iot.sensor_app_gateway_state t SET status = 'RECOVERY_REQUIRED', updated_at = now() WHERE t.gateway_id = p_gateway;
    PERFORM admin_rpc.write_success_audit(actor, jsonb_build_object('route_key', 'gateway.app_release.replace',
      'idempotency_key_hash', p_key_hash, 'audit_event', jsonb_build_object('trace_id', p_trace,
        'occurred_at', clock_timestamp(), 'organization_id', station.organization_id, 'station_id', station.station_id,
        'reason_code', 'REPLACED_BY_USB')), 'gateway', p_gateway::text,
      jsonb_build_object('deployment_id', state.desired_deployment_id, 'status', state.status),
      jsonb_build_object('deployment_id', state.desired_deployment_id, 'status', 'RECOVERY_REQUIRED'));
  END IF;
  -- 登记不成（版本不适合等）会整个回滚，卡住的那次原样留着
  RETURN admin_rpc.sensor_app_deployment_create(p_gateway, p_version, p_expected, p_key_hash, p_request_hash, p_trace);
END
$$;
ALTER FUNCTION admin_rpc.sensor_app_deployment_replace(uuid, text, bigint, text, text, uuid, interval)
  OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_app_deployment_replace(uuid, text, bigint, text, text, uuid, interval) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_app_deployment_replace(uuid, text, bigint, text, text, uuid, interval)
  TO huahai_admin_login;

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m158_contract) THEN
    RAISE EXCEPTION '158 被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
