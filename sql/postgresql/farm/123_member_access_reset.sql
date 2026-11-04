-- 停用清理与恢复区分旧授权、新手动配置；不回填任何既有成员。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.company_memberships ADD COLUMN access_reset_at timestamptz;
DO $$
DECLARE found_name text;matches integer;
BEGIN
 SELECT count(*),min(conname) INTO matches,found_name FROM pg_constraint
 WHERE conrelid='farm.company_reviewers'::regclass AND contype='c'
 AND pg_get_expr(conbin,conrelid)='((valid_until IS NULL) OR (valid_until > valid_from))';
 IF matches<>1 THEN RAISE EXCEPTION '123 复核任命有效期约束不匹配，已停止更新'; END IF;
 EXECUTE format('ALTER TABLE farm.company_reviewers DROP CONSTRAINT %I',found_name);
END $$;
ALTER TABLE farm.company_reviewers ADD CONSTRAINT company_reviewers_valid_interval
 CHECK(valid_until IS NULL OR valid_until>=valid_from);
-- 申请人尚无成员关系时，普通用户RLS不允许直接JOIN其姓名。
GRANT SELECT(request_id,organization_id,user_id) ON farm.company_join_requests TO huahai_admin_rpc_owner;
CREATE FUNCTION farm.current_company_join_request_display_name(target_request uuid) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE result text;
BEGIN
 IF NOT farm.current_actor_is_company_permission_owner() THEN
  RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
 END IF;
 SELECT b.display_name INTO result FROM farm.company_join_requests q
 JOIN farm.business_users b ON b.user_id=q.user_id
 WHERE q.organization_id=farm.company() AND q.request_id=target_request;
 RETURN result;
END $$;
ALTER FUNCTION farm.current_company_join_request_display_name(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_company_join_request_display_name(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_company_join_request_display_name(uuid) TO huahai_farm_runtime;
COMMIT;
