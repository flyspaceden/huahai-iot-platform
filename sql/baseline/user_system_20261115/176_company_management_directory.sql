BEGIN;
-- 只给不可登录的既有RPC owner读取公开申请开关两列；不增减任何RLS策略。
DO $$ BEGIN
 IF has_column_privilege('huahai_admin_rpc_owner','farm.company_directory_settings','public_join_enabled','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.company_directory_settings','organization_id','SELECT') THEN
  RAISE EXCEPTION 'HUAI_REASON:SCHEMA_CONTRACT_CHANGED:请先核对既有列级授权，不能覆盖来源';
 END IF;
END $$;
GRANT SELECT(organization_id,public_join_enabled) ON farm.company_directory_settings TO huahai_admin_rpc_owner;
CREATE FUNCTION admin_rpc.query_company_management(search_text text,status_filter text,sort_mode text,after_value text,after_org uuid,page_limit integer)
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
ALTER FUNCTION admin_rpc.query_company_management(text,text,text,text,uuid,integer) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.query_company_management(text,text,text,text,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.query_company_management(text,text,text,text,uuid,integer) TO huahai_admin_login;
COMMIT;
