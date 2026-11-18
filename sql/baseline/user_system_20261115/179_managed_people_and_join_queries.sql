BEGIN;
-- 新查询只补NOLOGIN RPC owner所需列，原公司RLS不变；拒绝覆盖未知既有授权。
DO $$ BEGIN
 IF has_column_privilege('huahai_admin_rpc_owner','farm.company_join_requests','decided_at','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.company_join_requests','decided_by','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.company_join_requests','decision_note','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.member_permission_overrides','organization_id','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.member_permission_overrides','membership_id','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.member_permission_overrides','permission_code','SELECT')
 OR has_column_privilege('huahai_admin_rpc_owner','farm.member_permission_overrides','allowed','SELECT')
 THEN RAISE EXCEPTION 'HUAI_REASON:SCHEMA_CONTRACT_CHANGED:请核对179既有列授权来源'; END IF;
END $$;
GRANT SELECT(decided_at,decided_by,decision_note) ON farm.company_join_requests TO huahai_admin_rpc_owner;
GRANT SELECT(organization_id,membership_id,permission_code,allowed) ON farm.member_permission_overrides TO huahai_admin_rpc_owner;
CREATE FUNCTION farm.query_managed_join_requests(allowed_organizations uuid[],requested_organization uuid,status_group text,search_text text,sort_mode text,after_at timestamptz,after_request uuid,fetch_limit integer)
RETURNS TABLE(request_id uuid,organization_id uuid,organization_name text,user_id uuid,applicant_name text,contact_phone text,display_name text,note text,status text,version bigint,created_at timestamptz,decided_at timestamptz,decision_note text,decided_by uuid,identity_kind text,admin_user_id uuid)
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE org record; previous_company text:=current_setting('farm.organization_id',true);direction text;comparison text;
BEGIN
 IF NOT farm.managed_join_request_authorized() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF status_group IS NULL OR status_group NOT IN('PENDING','PROCESSED') OR sort_mode IS NULL OR sort_mode NOT IN('created_at','-created_at')
 OR length(coalesce(search_text,''))>200 OR fetch_limit IS NULL OR fetch_limit NOT BETWEEN 2 AND 201
 OR ((after_at IS NULL)<>(after_request IS NULL)) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF requested_organization IS NOT NULL AND (NOT farm.business_user_is_company_permission_owner(farm.actor(),requested_organization)
  OR (allowed_organizations IS NOT NULL AND NOT requested_organization=ANY(allowed_organizations))) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 direction:=CASE WHEN sort_mode='-created_at' THEN 'DESC' ELSE 'ASC' END;comparison:=CASE WHEN direction='DESC' THEN '<' ELSE '>' END;
 FOR org IN SELECT o.organization_id,o.name FROM iot.organizations o
  WHERE (allowed_organizations IS NULL OR o.organization_id=ANY(allowed_organizations))
  AND (requested_organization IS NULL OR o.organization_id=requested_organization)
  AND farm.business_user_is_company_permission_owner(farm.actor(),o.organization_id) ORDER BY o.organization_id LOOP
  PERFORM set_config('farm.organization_id',org.organization_id::text,true);
  RETURN QUERY EXECUTE $q$SELECT q.request_id,q.organization_id,$2::text,q.user_id,q.applicant_name,q.contact_phone,
   coalesce(q.applicant_name,nullif(b.display_name,'新用户')),q.note,q.status,q.version,q.created_at,q.decided_at,q.decision_note,q.decided_by,
   CASE WHEN b.linked_admin_user_id IS NULL THEN 'APP_SEPARATE' ELSE 'IAM_SEPARATE' END,b.linked_admin_user_id
   FROM farm.company_join_requests q JOIN farm.business_users b USING(user_id)
   WHERE q.organization_id=$1 AND (($3='PENDING' AND q.status='PENDING') OR ($3='PROCESSED' AND q.status IN('APPROVED','REJECTED','WITHDRAWN')))
   AND ($4 IS NULL OR strpos(lower(concat_ws(' ',q.applicant_name,q.contact_phone,b.display_name,q.note,q.decision_note,q.user_id::text,q.request_id::text,$2)),lower($4))>0)
   AND ($5 IS NULL OR (q.created_at,q.request_id)$q$||comparison||$q$($5,$6)) ORDER BY q.created_at $q$||direction||',q.request_id '||direction||' LIMIT $7'
   USING org.organization_id,org.name,status_group,search_text,after_at,after_request,fetch_limit;
 END LOOP;
 PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);
 RETURN;
EXCEPTION WHEN OTHERS THEN PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);RAISE;
END $$;
ALTER FUNCTION farm.query_managed_join_requests(uuid[],uuid,text,text,text,timestamptz,uuid,integer) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.query_managed_join_requests(uuid[],uuid,text,text,text,timestamptz,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.query_managed_join_requests(uuid[],uuid,text,text,text,timestamptz,uuid,integer) TO huahai_farm_runtime;

CREATE FUNCTION farm.query_managed_members(allowed_organizations uuid[],requested_organization uuid,search_text text,status_filter text,role_filter text,identity_filter text,sort_mode text,after_value text,after_member uuid,fetch_limit integer)
RETURNS SETOF jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE org record; previous_company text:=current_setting('farm.organization_id',true);expression text;value_cast text;direction text;comparison text;
BEGIN
 IF NOT farm.managed_join_request_authorized() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF length(coalesce(search_text,''))>200 OR (status_filter IS NOT NULL AND status_filter NOT IN('ACTIVE','SUSPENDED','LEFT'))
 OR (role_filter IS NOT NULL AND role_filter NOT IN('FARMER','MANAGER','PHOTO_MANAGER','COMPANY_ADMIN'))
 OR (identity_filter IS NOT NULL AND identity_filter NOT IN('APP_SEPARATE','IAM_SEPARATE'))
 OR sort_mode IS NULL OR sort_mode NOT IN('name','-name','joined_at','-joined_at') OR fetch_limit IS NULL OR fetch_limit NOT BETWEEN 2 AND 201
 OR ((after_value IS NULL)<>(after_member IS NULL)) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF requested_organization IS NOT NULL AND (NOT farm.business_user_is_company_permission_owner(farm.actor(),requested_organization)
  OR (allowed_organizations IS NOT NULL AND NOT requested_organization=ANY(allowed_organizations))) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 expression:=CASE WHEN sort_mode IN('name','-name') THEN $name$lower(coalesce(nullif(nullif(btrim(u.display_name),''),'新用户'),j.applicant_name,u.display_name,''))$name$ ELSE 'm.joined_at' END;
 value_cast:=CASE WHEN sort_mode IN('name','-name') THEN 'text' ELSE 'timestamptz' END;
 direction:=CASE WHEN left(sort_mode,1)='-' THEN 'DESC' ELSE 'ASC' END;comparison:=CASE WHEN direction='DESC' THEN '<' ELSE '>' END;
 FOR org IN SELECT o.organization_id,o.name FROM iot.organizations o
  WHERE (allowed_organizations IS NULL OR o.organization_id=ANY(allowed_organizations))
  AND (requested_organization IS NULL OR o.organization_id=requested_organization)
  AND farm.business_user_is_company_permission_owner(farm.actor(),o.organization_id) ORDER BY o.organization_id LOOP
  PERFORM set_config('farm.organization_id',org.organization_id::text,true);
  RETURN QUERY EXECUTE $q$WITH latest_approved AS MATERIALIZED(
   SELECT DISTINCT ON(q.user_id) q.user_id,q.applicant_name,q.contact_phone,q.note
   FROM farm.company_join_requests q WHERE q.organization_id=$1 AND q.status='APPROVED'
   ORDER BY q.user_id,q.decided_at DESC,q.created_at DESC,q.request_id DESC
  ) SELECT to_jsonb(r) FROM(SELECT m.*,$2::text AS organization_name,u.version AS profile_version,u.status AS business_user_status,
   farm.current_company_member_is_permission_owner(m.membership_id) AS is_company_permission_owner,
   coalesce(nullif(nullif(btrim(u.display_name),''),'新用户'),j.applicant_name,u.display_name) AS display_name,
   j.applicant_name,j.contact_phone,j.note,u.linked_admin_user_id AS admin_user_id,
   CASE WHEN u.linked_admin_user_id IS NULL THEN 'APP_SEPARATE' ELSE 'IAM_SEPARATE' END AS identity_kind,
   coalesce((SELECT jsonb_agg(jsonb_build_object('permission_code',p.permission_code,'allowed',p.allowed)) FROM farm.member_permission_overrides p
    WHERE p.organization_id=m.organization_id AND p.membership_id=m.membership_id),'[]'::jsonb) AS permission_grants,
   (SELECT count(*) FROM farm.member_scopes s WHERE s.organization_id=m.organization_id AND s.membership_id=m.membership_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) AS active_scope_count,
   $q$||expression||$q$::text AS directory_sort_value
   FROM farm.company_memberships m JOIN farm.business_users u USING(user_id)
   LEFT JOIN latest_approved j ON j.user_id=m.user_id
   WHERE m.organization_id=$1 AND NOT farm.runtime_task_member(m.membership_id)
   AND ($3 IS NULL OR strpos(lower(concat_ws(' ',u.display_name,j.applicant_name,j.contact_phone,m.user_id::text,u.linked_admin_user_id::text,$2)),lower($3))>0)
   AND ($4 IS NULL OR m.status=$4) AND ($5 IS NULL OR m.role_code=$5)
   AND ($6 IS NULL OR ($6='APP_SEPARATE' AND u.linked_admin_user_id IS NULL) OR ($6='IAM_SEPARATE' AND u.linked_admin_user_id IS NOT NULL))
   AND ($7 IS NULL OR ($q$||expression||',m.membership_id)'||comparison||'($7::'||value_cast||$q$,$8))
   ORDER BY $q$||expression||' '||direction||',m.membership_id '||direction||' LIMIT $9)r'
   USING org.organization_id,org.name,search_text,status_filter,role_filter,identity_filter,after_value,after_member,fetch_limit;
 END LOOP;
 PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);
 RETURN;
EXCEPTION WHEN OTHERS THEN PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);RAISE;
END $$;
ALTER FUNCTION farm.query_managed_members(uuid[],uuid,text,text,text,text,text,text,uuid,integer) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION farm.query_managed_members(uuid[],uuid,text,text,text,text,text,text,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.query_managed_members(uuid[],uuid,text,text,text,text,text,text,uuid,integer) TO huahai_farm_runtime;
COMMIT;
