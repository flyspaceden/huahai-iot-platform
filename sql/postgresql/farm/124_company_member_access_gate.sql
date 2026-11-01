-- 明确停用的本公司成员不可借旧IAM票或新岗位预设提前访问；旧无农事成员的IAM保持原规则。
BEGIN;
SET LOCAL lock_timeout='10s';
-- 内部身份已有成员表读取权；此查询不依赖尚未建立的Farm请求GUC。
CREATE POLICY company_member_access_lookup ON farm.company_memberships
 FOR SELECT TO huahai_admin_rpc_owner USING(true);
CREATE FUNCTION iam.company_member_access_allowed(actor_iam uuid,org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT org IS NULL OR EXISTS(
  SELECT 1 FROM iam.admin_users a WHERE a.user_id=actor_iam AND a.status='ACTIVE'
  AND a.mfa_status='ENROLLED' AND EXISTS(
   SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id=a.user_id
   AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL)
  AND EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id)
   WHERE ur.user_id=a.user_id AND r.role_code='PLATFORM_SUPER_ADMIN' AND r.status='ACTIVE'
   AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())))
 OR NOT EXISTS(SELECT 1 FROM farm.business_users b JOIN farm.company_memberships m USING(user_id)
  WHERE b.linked_admin_user_id=actor_iam AND m.organization_id=org AND m.status<>'ACTIVE')
$$;
ALTER FUNCTION iam.company_member_access_allowed(uuid,uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION iam.company_member_access_allowed(uuid,uuid) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION iam.company_member_access_allowed(uuid,uuid) TO huahai_admin_data_rpc_owner;
-- 三个布尔资格函数保留原表达式及原权限属性，额外AND当前公司状态。
DO $$
DECLARE sig text;expected text;actor_expression text;body text;definition text;rewritten text;fn oid;
BEGIN
 FOR sig,expected,actor_expression IN VALUES
  ('iam.company_permission_owner_active(uuid,uuid)','3809d603625eff5d89202f7573f54223','target'),
  ('iam.function_row_allows(uuid,uuid,text)','5ee04ddb36912c1ba2ad4b5b9fb8cd26','actor'),
  ('iam.function_action_eligible(uuid,uuid,uuid,text,text[])','57c5fc3c59cd49e89126398b964b81b2','target')
 LOOP
  fn:=to_regprocedure(sig);
  SELECT p.prosrc INTO body FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
   WHERE p.oid=fn AND p.prosecdef AND l.lanname='sql'
    AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner';
  IF body IS NULL OR md5(body)<>expected THEN
   RAISE EXCEPTION '124 公司权限函数定义不匹配，已停止更新：%',sig;
  END IF;
  rewritten:=regexp_replace(btrim(body,E' \t\r\n'),'^SELECT[[:space:]]+','');
  IF rewritten=btrim(body,E' \t\r\n') THEN RAISE EXCEPTION '124 公司权限函数不是预期的单条查询：%',sig; END IF;
  rewritten:=regexp_replace(rewritten,';[[:space:]]*$','');
  definition:=pg_get_functiondef(fn);
  EXECUTE replace(definition,body,E'\n SELECT iam.company_member_access_allowed('||actor_expression||',org) AND ('||rewritten||E')\n');
 END LOOP;
END $$;
DO $$
DECLARE body text;definition text;marker text;replacement text;
BEGIN
 SELECT p.prosrc INTO body FROM pg_proc p WHERE p.oid=to_regprocedure('iam.authorize_request(character,text,uuid,uuid)')
  AND p.prosecdef AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner';
 IF body IS NULL OR md5(body)<>'8799ce2913f72d292a351479b95a189c' THEN
  RAISE EXCEPTION '124 请求授权函数定义不匹配，已停止更新';
 END IF;
 marker:=$m$  highest := iam.company_permission_allows(session_row.user_id,permission_org,required_permission_code)$m$;
 replacement:=$m$  IF NOT iam.company_member_access_allowed(session_row.user_id,permission_org) THEN
    RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
  END IF;
$m$||marker;
 IF (length(body)-length(replace(body,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '124 请求授权公司检查位置不匹配，已停止更新';
 END IF;
 definition:=pg_get_functiondef('iam.authorize_request(character,text,uuid,uuid)'::regprocedure);
 EXECUTE replace(definition,body,replace(body,marker,replacement));
 SELECT p.prosrc INTO body FROM pg_proc p WHERE p.oid='iam.capability_allows(uuid,uuid)'::regprocedure
  AND p.prosecdef AND pg_get_userbyid(p.proowner)='huahai_admin_rpc_owner';
 IF body IS NULL OR md5(body)<>'8bb3f3565bde5de366f488d15e20fff7' THEN
  RAISE EXCEPTION '124 行级授权函数定义不匹配，已停止更新';
 END IF;
 marker:=$m$WHERE capability.backend_pid = pg_backend_pid()$m$;
 replacement:=$m$WHERE iam.company_member_access_allowed(capability.actor_id,row_organization_id)
      AND capability.backend_pid = pg_backend_pid()$m$;
 IF (length(body)-length(replace(body,marker,'')))/length(marker)<>1 THEN
  RAISE EXCEPTION '124 行级公司检查位置不匹配，已停止更新';
 END IF;
 definition:=pg_get_functiondef('iam.capability_allows(uuid,uuid)'::regprocedure);
 EXECUTE replace(definition,body,replace(body,marker,replacement));
END $$;
COMMIT;
