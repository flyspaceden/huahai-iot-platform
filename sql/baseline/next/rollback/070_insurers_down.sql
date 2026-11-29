-- 回退 070_insurers：删 admin_rpc.insurer_*（11 个对外函数 + 5 个内部函数）、farm.insurer_grant_unit_rows /
-- farm.person_is_active_insurer，以及五张表 farm.insurer_grant_units / insurer_grant_stations / insurer_grants /
-- insurer_members / insurers；收回 070 给 huahai_admin_rpc_owner 的补充授权
-- （farm.production_units 的 SELECT (name, code, unit_type, status)、EXECUTE farm.person_fully_stopped(uuid)）。
-- 注意：删表会丢掉全部保险公司、人员和授权（审计日志 iot.audit_logs 里的记录保留）；为保险人员新建的
-- farm.business_users 行不删（可能已被别处引用）。
-- 回退顺序：071 / 072 / 073 等在 070 之上引用保险公司表或函数的迁移必须先回退，否则本脚本拒绝执行。
-- 不涉及历史投影函数指纹契约。可重复执行（070 未执行时什么都不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：070 之外的函数若引用了保险公司的表或函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'admin_rpc' AND p.proname IN (
      'insurer_command_key', 'insurer_write_audit', 'insurer_json', 'insurer_member_json', 'insurer_grant_json',
      'insurer_list', 'insurer_create', 'insurer_update', 'insurer_member_list', 'insurer_member_add',
      'insurer_member_update', 'insurer_grant_list', 'insurer_grant_save', 'insurer_grant_revoke',
      'insurer_unit_matrix', 'insurer_grant_options'))
    AND NOT (n.nspname = 'farm' AND p.proname IN ('insurer_grant_unit_rows', 'person_is_active_insurer'))
    AND (p.prosrc LIKE '%farm.insurer%' OR p.prosrc LIKE '%person_is_active_insurer%'
         OR p.prosrc LIKE '%admin_rpc.insurer_%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '070 回退被拒绝：这些函数仍依赖保险公司表或函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS admin_rpc.insurer_grant_options(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_unit_matrix(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_grant_revoke(uuid, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_grant_save(uuid, uuid, jsonb, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_grant_list(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_member_update(uuid, jsonb, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_member_add(uuid, text, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_member_list(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_update(uuid, jsonb, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_create(text, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_list();
DROP FUNCTION IF EXISTS admin_rpc.insurer_grant_json(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_member_json(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_json(uuid);
DROP FUNCTION IF EXISTS admin_rpc.insurer_write_audit(uuid, text, character, jsonb, text, uuid, uuid, jsonb, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.insurer_command_key(text, jsonb);
DROP FUNCTION IF EXISTS farm.person_is_active_insurer(uuid);
DROP FUNCTION IF EXISTS farm.insurer_grant_unit_rows(uuid);

-- 删表会一并删掉其上的索引、约束与授权
DROP TABLE IF EXISTS farm.insurer_grant_units;
DROP TABLE IF EXISTS farm.insurer_grant_stations;
DROP TABLE IF EXISTS farm.insurer_grants;
DROP TABLE IF EXISTS farm.insurer_members;
DROP TABLE IF EXISTS farm.insurers;

-- 收回补充授权（070 之前 huahai_admin_rpc_owner 没有这些权限）
REVOKE SELECT (name, code, unit_type, status) ON TABLE farm.production_units FROM huahai_admin_rpc_owner;
REVOKE EXECUTE ON FUNCTION farm.person_fully_stopped(uuid) FROM huahai_admin_rpc_owner;

COMMIT;
