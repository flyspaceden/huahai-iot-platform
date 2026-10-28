-- 首次安装时运行角色晚于013创建；只补齐013原有的两条角色策略。
BEGIN;
SET LOCAL lock_timeout='10s';
SET LOCAL statement_timeout='60s';
LOCK TABLE iot.ingest_messages,iot.ingest_rejections,iam.schema_migrations IN SHARE ROW EXCLUSIVE MODE;
DO $runtime_policies_bootstrap$
DECLARE runtime_oid oid; expected record; actual pg_proc%ROWTYPE; existing_policy pg_policy%ROWTYPE;
DECLARE installed iam.schema_migrations%ROWTYPE; marker_exists boolean; bounded jsonb;
BEGIN
 SELECT oid INTO runtime_oid FROM pg_roles WHERE rolname='huahai_runtime'
  AND NOT (rolcanlogin OR rolinherit OR rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication);
 IF NOT FOUND OR EXISTS(SELECT 1 FROM pg_roles elevated WHERE
  (elevated.rolsuper OR elevated.rolbypassrls OR elevated.rolcreaterole OR elevated.rolcreatedb OR elevated.rolreplication
   OR elevated.rolname IN('pg_read_all_data','pg_write_all_data','pg_read_server_files',
     'pg_write_server_files','pg_execute_server_program')) AND pg_has_role(runtime_oid,elevated.oid,'MEMBER'))
 THEN RAISE EXCEPTION '运行角色缺失或具有超出已核基线的权限'; END IF;
 IF (SELECT count(*) FROM iam.schema_migrations WHERE status='APPLIED' AND
  ((migration_key='013_admin_operations_bounded' AND contract_checksum='be775aa09a8f3c89597fd7bb287ccce5d2c66b901b8a5f2751909052eb30e39e')
   OR (migration_key='014_admin_ingest_scope_projection' AND contract_checksum='d2b992dd0f6d1fb85d123acb38e9cd15855472adb46e65c783702fccd293ff46')))<>2
 THEN RAISE EXCEPTION '缺少完整已核的013和014安装标记'; END IF;
 -- 066只重命名009原读函数；接受该原函数，不覆盖其后叠加的公开读口。
 FOR expected IN SELECT * FROM (VALUES
  (to_regprocedure('admin_rpc.operations_bounded_contract_status()'),
   'cb1a0931b78e28e8fbfd69cb6b0838b326f3bc03232dcb7c380d5423a6bed9d4','huahai_admin_rpc_owner','sql','s','search_path=pg_catalog, iam, iot'),
  (to_regprocedure('admin_rpc.ingest_scope_projection_contract_status()'),
   '47047aacb84a047c091ba3b675761afc01852c5dd0f8692295467f0cc586645a','huahai_admin_rpc_owner','sql','s','search_path=pg_catalog, iam, iot'),
  (coalesce(to_regprocedure('service_rpc.sensor_channel_public_read_pre_collection_066(text,integer)'),
    to_regprocedure('service_rpc.sensor_channel_public_read(text,integer)')),
   '1f5cd130f51576ed3acf2e68ff97a37585d2cf6ffa4d857cfab108a3d813b928','huahai_channel_read_rpc_owner','plpgsql','v','search_path=pg_catalog, service_rpc, iot')
 ) baseline(function_oid,body_sha256,owner_name,language_name,volatility,configuration) LOOP
  SELECT * INTO actual FROM pg_proc WHERE oid=expected.function_oid;
  IF NOT FOUND OR encode(public.digest(actual.prosrc,'sha256'),'hex') IS DISTINCT FROM expected.body_sha256
   OR pg_get_userbyid(actual.proowner) IS DISTINCT FROM expected.owner_name OR NOT actual.prosecdef
   OR actual.prolang IS DISTINCT FROM (SELECT oid FROM pg_language WHERE lanname=expected.language_name)
   OR actual.prorettype<>'jsonb'::regtype OR actual.prokind<>'f' OR actual.proretset
   OR actual.proparallel<>'u' OR actual.proisstrict OR actual.proleakproof
   OR actual.provolatile::text IS DISTINCT FROM expected.volatility
   OR actual.proconfig IS DISTINCT FROM ARRAY[expected.configuration]::text[]
  THEN RAISE EXCEPTION '013、014或009函数偏离完整已核基线，禁止补充策略'; END IF;
 END LOOP;
 bounded:=admin_rpc.operations_bounded_contract_status();
 IF bounded-'runtime_policies_present' IS DISTINCT FROM '{
  "bounded_status":"APPLIED","bounded_checksum":"be775aa09a8f3c89597fd7bb287ccce5d2c66b901b8a5f2751909052eb30e39e",
  "force_rls_table_count":3,"required_index_count":8,"untargeted_operations_policy_present":false,
  "admin_policies_target_data_owner":true,"ai_policy_isolated":true,"service_helper_execute":false,
  "summary_trigger_present":true,"rejection_page_uses_summary":true,"health_uses_exists":true,
  "health_uses_full_count":false,"login_direct_table_access":false,"retry_rpc_present":false,
  "outbox_rpc_present":false,"tdengine_rpc_present":false}'::jsonb
 OR admin_rpc.ingest_scope_projection_contract_status() IS DISTINCT FROM '{
  "projection_status":"APPLIED","projection_checksum":"d2b992dd0f6d1fb85d123acb38e9cd15855472adb46e65c783702fccd293ff46",
  "projection_force_rls":true,"projection_index_count":16,"projection_sync_trigger":true,
  "gateway_rebuild_trigger":true,"page_uses_projection":true,"page_uses_base_messages":false,
  "health_uses_projection":true,"login_direct_projection_access":false,"public_projection_helpers":false,
  "retry_rpc_present":false,"outbox_rpc_present":false}'::jsonb
 THEN RAISE EXCEPTION '预警后台隔离或只读契约偏离已核基线'; END IF;
 SELECT * INTO installed FROM iam.schema_migrations WHERE migration_key='bootstrap_002_runtime_operations_policies';
 marker_exists:=FOUND;
 IF marker_exists AND (installed.contract_checksum<>'18a7eb0b65532711a1d0b4fc538eacf8246d3c4a4c945c4bf5e0ac5a5b4c5315'
  OR installed.status<>'APPLIED') THEN RAISE EXCEPTION '运行策略补充标记不一致'; END IF;
 IF EXISTS(SELECT 1 FROM pg_policy WHERE runtime_oid=ANY(polroles)
  AND polrelid IN('iot.ingest_messages'::regclass,'iot.ingest_rejections'::regclass)
  AND polname NOT IN('operations_bounded_messages_runtime','operations_bounded_rejections_runtime_insert'))
 THEN RAISE EXCEPTION '已有其他运行策略，保留自定义限制并停止'; END IF;
 FOR expected IN SELECT * FROM (VALUES
  ('iot.ingest_messages'::regclass,'operations_bounded_messages_runtime','*','true','true',
   'CREATE POLICY operations_bounded_messages_runtime ON iot.ingest_messages TO huahai_runtime USING(true) WITH CHECK(true)'),
  ('iot.ingest_rejections'::regclass,'operations_bounded_rejections_runtime_insert','a',NULL,'true',
   'CREATE POLICY operations_bounded_rejections_runtime_insert ON iot.ingest_rejections FOR INSERT TO huahai_runtime WITH CHECK(true)')
 ) policies(table_oid,policy_name,command_code,using_expression,check_expression,create_sql) LOOP
  IF EXISTS(SELECT 1 FROM pg_policy WHERE polname=expected.policy_name AND polrelid<>expected.table_oid)
  THEN RAISE EXCEPTION '同名运行策略出现在其他表，不能自动补充'; END IF;
  SELECT * INTO existing_policy FROM pg_policy WHERE polrelid=expected.table_oid AND polname=expected.policy_name;
  IF FOUND THEN
   IF NOT existing_policy.polpermissive OR existing_policy.polcmd::text IS DISTINCT FROM expected.command_code
    OR existing_policy.polroles IS DISTINCT FROM ARRAY[runtime_oid]::oid[]
    OR pg_get_expr(existing_policy.polqual,existing_policy.polrelid) IS DISTINCT FROM expected.using_expression
    OR pg_get_expr(existing_policy.polwithcheck,existing_policy.polrelid) IS DISTINCT FROM expected.check_expression
   THEN RAISE EXCEPTION '已有运行策略与013不一致，保留原策略并停止'; END IF;
  ELSE
   IF marker_exists THEN RAISE EXCEPTION '已标记安装的运行策略缺失，请先核对'; END IF;
   EXECUTE expected.create_sql;
  END IF;
 END LOOP;
 IF (admin_rpc.operations_bounded_contract_status()->'runtime_policies_present') IS DISTINCT FROM 'true'::jsonb
 THEN RAISE EXCEPTION '运行策略补充后契约仍不完整'; END IF;
 IF NOT marker_exists THEN
  INSERT INTO iam.schema_migrations(migration_key,contract_checksum,status,applied_at,last_verified_at,details)
  VALUES('bootstrap_002_runtime_operations_policies','18a7eb0b65532711a1d0b4fc538eacf8246d3c4a4c945c4bf5e0ac5a5b4c5315',
   'APPLIED',now(),now(),jsonb_build_object('source_file','migrations/013_admin_operations_bounded.sql',
    'schema_only',true,'policy_count',2,'changes_role_or_table_privileges',false,'changes_functions',false));
 END IF;
END
$runtime_policies_bootstrap$;
COMMIT;
