-- 回退 040_org_business_type：删 farm.company_business_type()，open_company 删 7 参数新签名、恢复 011 的 6 参数原版，
-- organization_json / update_organization / query_company_management 恢复 040 之前的定义（逐字），
-- 收回补充的列级 INSERT 授权并删掉 iot.organizations.business_type 列。
-- 注意：删列会丢掉已设的公司类型（锦鲤公司回退后都按水产养殖使用）；公司本身与其他数据不动。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：042 的 farm.alert_seed_defaults / farm.runtime_task_scopes 用到 farm.company_business_type()
-- 和 iot.organizations.business_type；042 还在时先删它们，会让所有公司的默认阈值补齐与例行任务报错。
-- 必须先回退 042（再 041），最后才回退 040。
DO $$ BEGIN
  IF to_regclass('farm.koi_daily_summaries') IS NOT NULL
     OR to_regclass('farm.koi_alert_seeded') IS NOT NULL
     OR EXISTS (SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'farm' AND p.proname IN ('alert_seed_defaults', 'runtime_task_scopes')
                  AND pg_catalog.pg_get_functiondef(p.oid) LIKE '%business_type%') THEN
    RAISE EXCEPTION '040 回退被拒绝：042 仍在（锦鲤默认预警 / 每日摘要 / 例行任务范围仍依赖公司类型），先回退 042'
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.company_business_type();

DROP FUNCTION IF EXISTS admin_rpc.open_company(text, text, text, text, text, uuid, text);
CREATE OR REPLACE FUNCTION admin_rpc.open_company(
    p_name text, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text,
    p_command_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  payload_hash character(64);
  cached jsonb;
  item iot.organizations%ROWTYPE;
  super_admin jsonb;
  result jsonb;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  actor := iam.require_capability('organization.create');
  IF NOT EXISTS (
    SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
    WHERE ur.user_id = actor AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now())) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
  END IF;
  IF p_command_id IS NULL OR p_name IS NULL OR btrim(p_name) = '' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 幂等：同一操作编号重放返回第一次结果；参数不同报 IDEMPOTENCY_KEY_REUSED。
  -- 口令摘要不参与比对（argon2 每次加盐不同，重试时上游会重新计算）。
  key_hash := encode(public.digest('organization.open:' || p_command_id::text, 'sha256'), 'hex');
  payload_hash := encode(public.digest(jsonb_build_object('name', btrim(p_name),
    'display_name', btrim(coalesce(p_display_name, '')), 'phone', p_phone, 'phone_hash', p_phone_hash)::text,
    'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, 'organization.open', key_hash, payload_hash);
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 组织状态触发器要求新建为 INACTIVE；同一事务内按合法迁移 INACTIVE → ACTIVE 直接启用
  INSERT INTO iot.organizations(name, credit_subject_ref, status, source_type, data_truth,
    truth_label, field_telemetry_verified)
  VALUES (btrim(p_name), NULL, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false)
  RETURNING * INTO item;
  UPDATE iot.organizations o SET status = 'ACTIVE' WHERE o.organization_id = item.organization_id
  RETURNING * INTO item;

  PERFORM set_config('farm.organization_id', item.organization_id::text, true);
  INSERT INTO farm.company_directory_settings(organization_id, public_join_enabled)
  VALUES (item.organization_id, true);
  PERFORM set_config('farm.organization_id', coalesce(previous_company, ''), true);

  super_admin := admin_rpc.provision_company_super_admin(item.organization_id, p_display_name, p_phone,
    p_phone_hash, p_password_hash, actor);
  result := jsonb_build_object('organization_id', item.organization_id, 'name', item.name,
    'status', item.status, 'version', item.version, 'super_admin', super_admin);
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_build_object('route_key', 'organization.open', 'idempotency_key_hash', key_hash,
      'audit_event', jsonb_build_object('trace_id', p_command_id, 'organization_id', item.organization_id,
        'occurred_at', now())),
    'organization', item.organization_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'organization.open', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid) TO huahai_admin_login;

CREATE OR REPLACE FUNCTION admin_rpc.organization_json(row_value iot.organizations) RETURNS jsonb
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT jsonb_build_object(
    'organization_id', row_value.organization_id, 'name', row_value.name,
    'credit_subject_ref', row_value.credit_subject_ref, 'status', row_value.status,
    'source_type', row_value.source_type, 'data_truth', row_value.data_truth,
    'truth_label', row_value.truth_label,
    'field_telemetry_verified', row_value.field_telemetry_verified,
    'version', row_value.version
  )
$$;

CREATE OR REPLACE FUNCTION admin_rpc.update_organization(identifier uuid, expected_version bigint, changes jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
    AS $$
DECLARE actor UUID; DECLARE before_item iot.organizations%ROWTYPE;
DECLARE item iot.organizations%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('organization.update');
  SELECT * INTO before_item FROM iot.organizations WHERE organization_id = identifier FOR UPDATE;
  IF before_item.organization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  UPDATE iot.organizations SET
    name = CASE WHEN changes ? 'name' THEN changes ->> 'name' ELSE name END,
    credit_subject_ref = CASE WHEN changes ? 'credit_subject_ref'
      THEN changes ->> 'credit_subject_ref' ELSE credit_subject_ref END
  WHERE organization_id = identifier RETURNING * INTO item;
  result := admin_rpc.organization_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'organization',
    identifier::text, admin_rpc.organization_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.query_company_management(search_text text,status_filter text,sort_mode text,after_value text,after_org uuid,page_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; expression text; value_cast text; direction text; comparison text; result jsonb;
BEGIN
 actor:=iam.require_capability('organization.read');
 IF page_limit IS NULL OR page_limit NOT BETWEEN 1 AND 201 OR length(coalesce(search_text,''))>200
 OR (status_filter IS NOT NULL AND status_filter NOT IN ('ACTIVE','INACTIVE'))
 OR sort_mode IS NULL OR sort_mode NOT IN ('name','-name','created_at','-created_at','organization_id','-organization_id')
 OR ((after_value IS NULL)<>(after_org IS NULL)) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 expression:=CASE WHEN sort_mode IN ('name','-name') THEN 'lower(o.name)' WHEN sort_mode IN ('created_at','-created_at') THEN 'o.created_at' ELSE 'o.organization_id' END;
 value_cast:=CASE WHEN sort_mode IN ('name','-name') THEN 'text' WHEN sort_mode IN ('created_at','-created_at') THEN 'timestamptz' ELSE 'uuid' END;
 direction:=CASE WHEN left(sort_mode,1)='-' THEN 'DESC' ELSE 'ASC' END;
 comparison:=CASE WHEN direction='DESC' THEN '<' ELSE '>' END;
 EXECUTE 'SELECT coalesce(jsonb_agg(r.value),''[]''::jsonb) FROM (
 SELECT jsonb_build_object(''organization_id'',o.organization_id,''name'',o.name,''status'',o.status,''credit_subject_ref'',o.credit_subject_ref,''source_type'',o.source_type,''data_truth'',o.data_truth,''truth_label'',o.truth_label,''field_telemetry_verified'',o.field_telemetry_verified,''version'',o.version)||jsonb_build_object(''directory_sort_value'','||expression||'::text,
 ''management_summary'',jsonb_build_object(
  ''active_member_count'',(SELECT count(*) FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
   WHERE m.organization_id=o.organization_id AND m.status=''ACTIVE'' AND b.status=''ACTIVE'' AND NOT farm.runtime_task_member(m.membership_id)),
  ''station_count'',(SELECT count(*) FROM iot.stations s WHERE s.organization_id=o.organization_id),
  ''public_join_enabled'',EXISTS(SELECT 1 FROM farm.company_directory_settings d WHERE d.organization_id=o.organization_id AND d.public_join_enabled),
  ''permission_owners'',coalesce((SELECT jsonb_agg(to_jsonb(owners) ORDER BY owners.display_name,owners.user_id) FROM (
   SELECT b.user_id,b.display_name,b.linked_admin_user_id AS admin_user_id,
    CASE WHEN b.linked_admin_user_id IS NULL THEN ''APP_SEPARATE'' ELSE ''IAM_SEPARATE'' END AS identity_kind
   FROM farm.company_permission_owners p JOIN farm.business_users b USING(user_id)
   WHERE p.organization_id=o.organization_id AND p.state=''ACTIVE'' AND farm.business_user_is_company_permission_owner(b.user_id,o.organization_id)
   UNION
   SELECT coalesce(b.user_id,u.user_id),coalesce(b.display_name,u.display_name),u.user_id,''IAM_SEPARATE''
   FROM iam.company_permission_owners p JOIN iam.admin_users u USING(user_id)
   LEFT JOIN farm.business_users b ON b.linked_admin_user_id=u.user_id
   WHERE p.organization_id=o.organization_id AND iam.company_permission_owner_active(u.user_id,o.organization_id)
  ) owners),''[]''::jsonb))) AS value
 FROM iot.organizations o WHERE iam.function_actor_can_manage($1,$1,o.organization_id)
 AND ($2 IS NULL OR strpos(lower(concat_ws('' '',o.name,o.organization_id::text)),lower($2))>0)
 AND ($3 IS NULL OR o.status=$3)
 AND ($4 IS NULL OR ('||expression||',o.organization_id)'||comparison||'($4::'||value_cast||',$5::uuid))
 ORDER BY '||expression||' '||direction||',o.organization_id '||direction||' LIMIT $6) r'
 INTO result USING actor,search_text,status_filter,after_value,after_org,page_limit;
 RETURN result;
END $$;

-- 先恢复上面的函数再删列（删列会一并去掉该列的列级授权）
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
             WHERE attrelid = 'iot.organizations'::regclass AND attname = 'business_type' AND NOT attisdropped) THEN
    REVOKE INSERT (business_type) ON TABLE iot.organizations FROM huahai_admin_rpc_owner;
  END IF;
END $$;
ALTER TABLE iot.organizations DROP COLUMN IF EXISTS business_type;

COMMIT;
