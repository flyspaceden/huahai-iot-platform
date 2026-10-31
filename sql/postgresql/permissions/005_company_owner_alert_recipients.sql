-- 最高身份不依赖普通农事成员关系；逐人发送前仍复验塘权与个人订阅。
BEGIN;
CREATE FUNCTION farm.alert_notification_candidates() RETURNS TABLE(user_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iam AS $$
 SELECT m.user_id FROM farm.company_memberships m JOIN farm.business_users b USING(user_id)
 WHERE farm.company() IS NOT NULL AND m.organization_id=farm.company()
  AND m.status='ACTIVE' AND b.status='ACTIVE'
 UNION
 SELECT b.user_id FROM farm.business_users b JOIN (
  SELECT o.user_id FROM iam.company_permission_owners o
  WHERE o.organization_id=farm.company() AND o.state='ACTIVE'
  UNION
  SELECT ur.user_id FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
  WHERE r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())
 ) highest ON highest.user_id=b.linked_admin_user_id
 WHERE farm.company() IS NOT NULL AND b.status='ACTIVE'
  AND iam.company_full_access_active(b.linked_admin_user_id,farm.company())
 ORDER BY user_id
$$;
ALTER FUNCTION farm.alert_notification_candidates() OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.alert_notification_candidates() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.alert_notification_candidates() TO huahai_farm_runtime;
COMMIT;
