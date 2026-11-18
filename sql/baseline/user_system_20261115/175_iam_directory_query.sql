BEGIN;
-- 独立候选函数，不替换旧list_function_users，也不改变其资格及公司边界。
CREATE FUNCTION admin_rpc.query_function_users(
 org uuid, search_text text, status_filter text, role_filter text, sort_mode text,
 after_value text, after_user uuid, page_limit integer
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; rows jsonb; expression text; value_cast text; direction text; comparison text;
BEGIN
 actor:=iam.require_capability('function.permissions.manage');
 IF NOT iam.function_actor_can_manage(actor,actor,org) THEN
  RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN';
 END IF;
 IF page_limit IS NULL OR page_limit NOT BETWEEN 1 AND 201
 OR length(coalesce(search_text,''))>200
 OR (status_filter IS NOT NULL AND status_filter NOT IN ('ACTIVE','PENDING','LOCKED','DISABLED'))
 OR (role_filter IS NOT NULL AND role_filter NOT IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR','INSPECTOR','AI_ANALYST','REVIEWER','CONTROL_OPERATOR','AUDITOR','VIEWER'))
 OR sort_mode IS NULL OR sort_mode NOT IN ('name','-name','created_at','-created_at','user_id','-user_id')
 OR ((after_value IS NULL)<>(after_user IS NULL)) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 expression:=CASE WHEN sort_mode IN ('name','-name') THEN 'lower(u.display_name)'
  WHEN sort_mode IN ('created_at','-created_at') THEN 'u.created_at' ELSE 'u.user_id' END;
 value_cast:=CASE WHEN sort_mode IN ('name','-name') THEN 'text'
  WHEN sort_mode IN ('created_at','-created_at') THEN 'timestamptz' ELSE 'uuid' END;
 direction:=CASE WHEN left(sort_mode,1)='-' THEN 'DESC' ELSE 'ASC' END;
 comparison:=CASE WHEN direction='DESC' THEN '<' ELSE '>' END;
 EXECUTE 'SELECT coalesce(jsonb_agg(to_jsonb(r)),''[]''::jsonb) FROM (
 SELECT u.user_id,u.login_name,u.display_name,u.status,u.version AS user_version,u.created_at,$1::uuid AS organization_id,
 coalesce(p.version,0) AS version,coalesce(p.grants,''[]''::jsonb) AS grants,
 coalesce(p.surface_mode,''BACKEND_AND_SCREEN'') AS surface_mode,
 coalesce(p.inherit_role_permissions,true) AS inherit_role_permissions,
 iam.company_permission_owner_active(u.user_id,$1) AS is_company_permission_owner,
 '||expression||'::text AS directory_sort_value,
 coalesce((SELECT jsonb_agg(r.role_code ORDER BY r.role_code) FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=u.user_id AND r.status=''ACTIVE'' AND ur.valid_from<=now()
  AND (ur.valid_until IS NULL OR ur.valid_until>now())),''[]''::jsonb) AS roles
 FROM iam.admin_users u LEFT JOIN iam.function_permission_sets p ON p.user_id=u.user_id AND p.organization_id=$1
 WHERE (iam.linked_company_member_exists(u.user_id,$1) OR EXISTS(
  SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=$1
  AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))
 AND ($2 IS NULL OR strpos(lower(concat_ws('' '',u.display_name,u.login_name,u.user_id::text)),lower($2))>0)
 AND ($3 IS NULL OR u.status=$3)
 AND ($4 IS NULL OR EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=u.user_id AND r.role_code=$4 AND r.status=''ACTIVE'' AND ur.valid_from<=now()
  AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 AND ($5 IS NULL OR ('||expression||',u.user_id)'||comparison||'($5::'||value_cast||',$6::uuid))
 ORDER BY '||expression||' '||direction||',u.user_id '||direction||' LIMIT $7) r'
 INTO rows USING org,search_text,status_filter,role_filter,after_value,after_user,page_limit;
 RETURN rows;
END $$;
ALTER FUNCTION admin_rpc.query_function_users(uuid,text,text,text,text,text,uuid,integer) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.query_function_users(uuid,text,text,text,text,text,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.query_function_users(uuid,text,text,text,text,text,uuid,integer) TO huahai_admin_login;
COMMIT;
