BEGIN;
CREATE FUNCTION admin_rpc.query_admin_users(search_text text,status_filter text,role_filter text,org_filter uuid,sort_mode text,after_value text,after_user uuid,page_limit integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid; expression text; value_cast text; direction text; comparison text; result jsonb;
BEGIN
 actor:=iam.require_capability('iam.user.read');
 IF page_limit IS NULL OR page_limit NOT BETWEEN 1 AND 201 OR length(coalesce(search_text,''))>200
 OR (status_filter IS NOT NULL AND status_filter NOT IN ('ACTIVE','PENDING','LOCKED','DISABLED'))
 OR (role_filter IS NOT NULL AND role_filter NOT IN ('PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR','INSPECTOR','AI_ANALYST','REVIEWER','CONTROL_OPERATOR','AUDITOR','VIEWER'))
 OR sort_mode IS NULL OR sort_mode NOT IN ('name','-name','created_at','-created_at','user_id','-user_id')
 OR ((after_value IS NULL)<>(after_user IS NULL)) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 expression:=CASE WHEN sort_mode IN ('name','-name') THEN 'lower(u.display_name)' WHEN sort_mode IN ('created_at','-created_at') THEN 'u.created_at' ELSE 'u.user_id' END;
 value_cast:=CASE WHEN sort_mode IN ('name','-name') THEN 'text' WHEN sort_mode IN ('created_at','-created_at') THEN 'timestamptz' ELSE 'uuid' END;
 direction:=CASE WHEN left(sort_mode,1)='-' THEN 'DESC' ELSE 'ASC' END;
 comparison:=CASE WHEN direction='DESC' THEN '<' ELSE '>' END;
 EXECUTE 'SELECT coalesce(jsonb_agg(r.value),''[]''::jsonb) FROM (
 SELECT admin_rpc.managed_user_json(u.user_id)||jsonb_build_object(''directory_sort_value'','||expression||'::text) AS value
 FROM iam.admin_users u WHERE iam.iam_actor_can_manage($1,u.user_id,now())
 AND ($2 IS NULL OR strpos(lower(concat_ws('' '',u.display_name,u.login_name,u.user_id::text)),lower($2))>0)
 AND ($3 IS NULL OR u.status=$3)
 AND ($4 IS NULL OR EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE ur.user_id=u.user_id AND r.role_code=$4 AND r.status=''ACTIVE'' AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 AND ($5 IS NULL OR EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=u.user_id AND s.organization_id=$5 AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))
 AND ($6 IS NULL OR ('||expression||',u.user_id)'||comparison||'($6::'||value_cast||',$7::uuid))
 ORDER BY '||expression||' '||direction||',u.user_id '||direction||' LIMIT $8) r'
 INTO result USING actor,search_text,status_filter,role_filter,org_filter,after_value,after_user,page_limit;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.query_admin_users(text,text,text,uuid,text,text,uuid,integer) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.query_admin_users(text,text,text,uuid,text,text,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.query_admin_users(text,text,text,uuid,text,text,uuid,integer) TO huahai_admin_login;
COMMIT;
