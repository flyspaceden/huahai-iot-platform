BEGIN;
-- 沿既有申请姓名RPC的授权边界，只读本公司待处理申请需要的身份状态。
CREATE FUNCTION farm.current_company_join_request_applicant(target_request uuid)
RETURNS TABLE(user_id uuid,business_user_status text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NOT farm.current_actor_is_company_permission_owner() THEN
  RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
 END IF;
 RETURN QUERY SELECT q.user_id,b.status FROM farm.company_join_requests q
 JOIN farm.business_users b ON b.user_id=q.user_id
 WHERE q.organization_id=farm.company() AND q.request_id=target_request AND q.status='PENDING';
END $$;
ALTER FUNCTION farm.current_company_join_request_applicant(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.current_company_join_request_applicant(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.current_company_join_request_applicant(uuid) TO huahai_farm_runtime;
COMMIT;
