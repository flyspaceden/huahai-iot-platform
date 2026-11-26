-- 040：公司类型（锦鲤通道第 1 步，设计见 docs/plans/KOI_CHANNEL_DESIGN_20261125.md §6）。
--   iot.organizations.business_type：AQUACULTURE（水产养殖，默认）/ KOI（锦鲤养殖场）。
--   已有公司一律按默认值成为 AQUACULTURE，行为不变；后续任务按类型分流小程序界面与预警默认值。
--   admin_rpc.open_company 换签名：末尾加 p_business_type text DEFAULT 'AQUACULTURE'
--     （原 6 参数版本删掉，原 6 参数调用照样落到新版本）；返回值多 business_type；
--     幂等摘要 payload_hash 把类型算进去——只在非 AQUACULTURE 时加这一项，
--     这样水产养殖的摘要与 040 之前逐字一致，部署前后同一操作编号的重试照样重放。
--   admin_rpc.update_organization changes 多认 business_type（只能是上面两个值）。
--   admin_rpc.organization_json / admin_rpc.query_company_management 每行多 business_type。
--   farm.company_business_type()：当前公司（farm.company()）的类型，没有公司上下文时为 NULL；
--     调用者身份执行（行级规则照旧），只授 huahai_farm_runtime。
-- 改动的已有函数均以当前定义（open_company 取自 011，query_company_management 取自 176，
-- 其余取自 live_schema_before_20261114）原样复制后只加类型字段；属主、search_path、授权不变。
-- 不涉及历史投影函数指纹契约（以上函数都不在 sql/postgresql/farm/150*、159*、160* 的契约清单内）。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/040_org_business_type_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 列 ───────────────────────────────────────────────────────────────────────
ALTER TABLE iot.organizations ADD COLUMN IF NOT EXISTS business_type text NOT NULL DEFAULT 'AQUACULTURE'
  CONSTRAINT organizations_business_type_check CHECK (business_type IN ('AQUACULTURE', 'KOI'));
-- 011 头部给开通函数属主的是列级 INSERT 授权，补上新列
GRANT INSERT (business_type) ON TABLE iot.organizations TO huahai_admin_rpc_owner;

-- ── 组织 JSON（原定义 + business_type） ─────────────────────────────────────────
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
    'version', row_value.version,
    'business_type', row_value.business_type
  )
$$;

-- ── 改组织（原定义 + business_type 一支） ─────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.update_organization(identifier uuid, expected_version bigint, changes jsonb, command_value jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'admin_rpc', 'iam', 'iot'
    AS $$
DECLARE actor UUID; DECLARE before_item iot.organizations%ROWTYPE;
DECLARE item iot.organizations%ROWTYPE; DECLARE result JSONB;
BEGIN
  actor := iam.require_capability('organization.update');
  IF changes ? 'business_type' AND coalesce(changes ->> 'business_type', '') NOT IN ('AQUACULTURE', 'KOI') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  SELECT * INTO before_item FROM iot.organizations WHERE organization_id = identifier FOR UPDATE;
  IF before_item.organization_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF before_item.version <> expected_version THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
  UPDATE iot.organizations SET
    name = CASE WHEN changes ? 'name' THEN changes ->> 'name' ELSE name END,
    credit_subject_ref = CASE WHEN changes ? 'credit_subject_ref'
      THEN changes ->> 'credit_subject_ref' ELSE credit_subject_ref END,
    business_type = CASE WHEN changes ? 'business_type' THEN changes ->> 'business_type' ELSE business_type END
  WHERE organization_id = identifier RETURNING * INTO item;
  result := admin_rpc.organization_json(item);
  PERFORM admin_rpc.write_success_audit(actor, command_value, 'organization',
    identifier::text, admin_rpc.organization_json(before_item), result);
  RETURN jsonb_build_object('value', result, 'replayed', false);
END
$$;

-- ── 平台超管一步开通公司（011 原定义 + p_business_type） ─────────────────────────────
DROP FUNCTION IF EXISTS admin_rpc.open_company(text, text, text, text, text, uuid);
CREATE OR REPLACE FUNCTION admin_rpc.open_company(
    p_name text, p_display_name text, p_phone text, p_phone_hash text, p_password_hash text,
    p_command_id uuid, p_business_type text DEFAULT 'AQUACULTURE') RETURNS jsonb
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
  IF p_command_id IS NULL OR p_name IS NULL OR btrim(p_name) = ''
     OR p_business_type IS NULL OR p_business_type NOT IN ('AQUACULTURE', 'KOI') THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 幂等：同一操作编号重放返回第一次结果；参数不同报 IDEMPOTENCY_KEY_REUSED。
  -- 口令摘要不参与比对（argon2 每次加盐不同，重试时上游会重新计算）。
  -- 公司类型参与比对；AQUACULTURE 不写进摘要，与 040 之前的摘要逐字一致。
  key_hash := encode(public.digest('organization.open:' || p_command_id::text, 'sha256'), 'hex');
  payload_hash := encode(public.digest((jsonb_build_object('name', btrim(p_name),
    'display_name', btrim(coalesce(p_display_name, '')), 'phone', p_phone, 'phone_hash', p_phone_hash)
    || CASE WHEN p_business_type = 'AQUACULTURE' THEN '{}'::jsonb
            ELSE jsonb_build_object('business_type', p_business_type) END)::text,
    'sha256'), 'hex');
  cached := admin_rpc.begin_idempotent_write(actor, 'organization.open', key_hash, payload_hash);
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 组织状态触发器要求新建为 INACTIVE；同一事务内按合法迁移 INACTIVE → ACTIVE 直接启用
  INSERT INTO iot.organizations(name, credit_subject_ref, status, source_type, data_truth,
    truth_label, field_telemetry_verified, business_type)
  VALUES (btrim(p_name), NULL, 'INACTIVE', 'ADMIN_MANAGED', 'FIELD_UNVERIFIED',
    '管理建档（现场遥测未验收）', false, p_business_type)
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
    'status', item.status, 'version', item.version, 'business_type', item.business_type,
    'super_admin', super_admin);
  PERFORM admin_rpc.write_success_audit(actor,
    jsonb_build_object('route_key', 'organization.open', 'idempotency_key_hash', key_hash,
      'audit_event', jsonb_build_object('trace_id', p_command_id, 'organization_id', item.organization_id,
        'occurred_at', now())),
    'organization', item.organization_id::text, NULL, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'organization.open', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid, text) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.open_company(text, text, text, text, text, uuid, text) TO huahai_admin_login;

-- ── 公司管理目录（176 原定义 + business_type） ───────────────────────────────────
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
 SELECT jsonb_build_object(''organization_id'',o.organization_id,''name'',o.name,''status'',o.status,''credit_subject_ref'',o.credit_subject_ref,''source_type'',o.source_type,''data_truth'',o.data_truth,''truth_label'',o.truth_label,''field_telemetry_verified'',o.field_telemetry_verified,''version'',o.version,''business_type'',o.business_type)||jsonb_build_object(''directory_sort_value'','||expression||'::text,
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

-- ── 小程序：当前公司类型 ─────────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.company_business_type() RETURNS text
    LANGUAGE sql STABLE
    SET search_path TO 'pg_catalog'
    AS $$ SELECT o.business_type FROM iot.organizations o WHERE o.organization_id = farm.company() $$;
ALTER FUNCTION farm.company_business_type() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.company_business_type() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.company_business_type() TO huahai_farm_runtime;

COMMIT;
