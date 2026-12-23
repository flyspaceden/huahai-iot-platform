-- 156：系统审计按页读。
--
--   原来每翻一页、每换一个筛选，都用 admin_rpc.list_audit_events() 把整张审计表（线上两万六千多行）读出来，
--   再由后台程序筛选、切页，一次 2 秒左右，搜索 4 秒多，记录越多越慢。
--   新加两个只读函数，筛选、排序、切页都在库里做，只返回要看的那一页和总数：
--     admin_rpc.audit_event_organizations()   审计里出现过哪些公司（后台程序据此判断这个人能看哪些）
--     admin_rpc.page_audit_events(jsonb, integer, integer)   按条件取一页
--   权限和原来的函数一样：先判 audit.read，只授给后台登录账号；能看哪些公司、基地仍由后台程序判断后传进来，
--   没传范围就什么都不返回。原来的 list_audit_events() 不动，没执行本迁移时后台照旧用它。
--   不建表、不建索引、不改数据，和代码谁先谁后都行，不用重启服务。可重复执行。
-- 回退：sql/baseline/next/rollback/156_audit_event_page_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

CREATE OR REPLACE FUNCTION admin_rpc.audit_event_organizations() RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  PERFORM iam.require_capability('audit.read');
  RETURN coalesce((SELECT jsonb_agg(DISTINCT e.organization_id) FROM iam.security_audit_events e
                   WHERE e.organization_id IS NOT NULL), '[]'::jsonb);
END
$$;

-- p_filter 的键：
--   platform        能不能看不属于任何公司的记录（true / false）
--   organizations   能看的公司（数组，没给就是一家都不能看）
--   stations        只能看的基地（数组；null 表示不受基地限制，只管属于公司的记录）
--   organization_id、station_id、action、result、actor、q、date_from、date_to、oldest_first   页面上的筛选，null 表示不筛
-- 日期按北京时间算整天。action 只认“动作|接口地址”里竖线前面的动作名。
CREATE OR REPLACE FUNCTION admin_rpc.page_audit_events(p_filter jsonb, p_limit integer, p_offset integer) RETURNS jsonb
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  see_platform constant boolean := coalesce((p_filter->>'platform')::boolean, false);
  see_organizations constant text[] := CASE WHEN jsonb_typeof(p_filter->'organizations') = 'array'
    THEN ARRAY(SELECT jsonb_array_elements_text(p_filter->'organizations')) ELSE '{}' END;
  all_stations constant boolean := coalesce(jsonb_typeof(p_filter->'stations') = 'null', false);
  see_stations constant text[] := CASE WHEN jsonb_typeof(p_filter->'stations') = 'array'
    THEN ARRAY(SELECT jsonb_array_elements_text(p_filter->'stations')) ELSE '{}' END;
  f_organization constant text := p_filter->>'organization_id';
  f_station constant text := p_filter->>'station_id';
  f_action constant text := p_filter->>'action';
  f_result constant text := p_filter->>'result';
  f_actor constant text := p_filter->>'actor';
  f_text constant text := lower(nullif(p_filter->>'q', ''));
  f_from constant timestamptz := (p_filter->>'date_from')::date::timestamp AT TIME ZONE 'Asia/Shanghai';
  f_to constant timestamptz := ((p_filter->>'date_to')::date + 1)::timestamp AT TIME ZONE 'Asia/Shanghai';
  oldest constant boolean := coalesce((p_filter->>'oldest_first')::boolean, false);
  total bigint;
  ids bigint[];
BEGIN
  PERFORM iam.require_capability('audit.read');
  IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 200 OR p_offset IS NULL OR p_offset < 0 THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  -- 只挑出编号再回表取内容：排序时不带着整行走
  WITH hit AS MATERIALIZED (
    SELECT e.event_id, e.occurred_at FROM iam.security_audit_events e
    WHERE ((e.organization_id IS NULL AND see_platform)
           OR (e.organization_id::text = ANY(see_organizations)
               AND (all_stations OR e.station_id::text = ANY(see_stations))))
      AND (f_organization IS NULL OR e.organization_id::text = f_organization)
      AND (f_station IS NULL OR e.station_id::text = f_station)
      AND (f_action IS NULL OR split_part(e.action, '|', 1) = f_action)
      AND (f_result IS NULL OR coalesce(nullif(e.original_result, ''), 'RECORDED') = f_result)
      AND (f_actor IS NULL OR e.actor_hint = f_actor)
      AND (f_from IS NULL OR e.occurred_at >= f_from)
      AND (f_to IS NULL OR e.occurred_at < f_to)
      AND (f_text IS NULL OR strpos(lower(e.actor_hint), f_text) > 0 OR strpos(lower(e.action), f_text) > 0
           OR strpos(lower(e.target_hint), f_text) > 0 OR strpos(lower(e.reason_code), f_text) > 0
           OR strpos(e.trace_id::text, f_text) > 0)
  ), page AS (
    SELECT h.event_id, h.occurred_at FROM hit h
    ORDER BY CASE WHEN oldest THEN h.occurred_at END, CASE WHEN oldest THEN h.event_id END,
             h.occurred_at DESC, h.event_id DESC
    LIMIT p_limit OFFSET p_offset
  )
  SELECT (SELECT count(*) FROM hit), ARRAY(SELECT p.event_id FROM page p) INTO total, ids;
  RETURN jsonb_build_object('total', total, 'items', coalesce((
    SELECT jsonb_agg(jsonb_build_object(
      'event_id', e.event_id::text, 'trace_id', e.trace_id::text,
      'actor_hint', e.actor_hint, 'action', e.action,
      'target_hint', e.target_hint, 'result', e.original_result,
      'reason_code', e.reason_code, 'occurred_at', e.occurred_at,
      'organization_id', e.organization_id, 'station_id', e.station_id,
      'remote_address', e.remote_address::text, 'user_agent_hash', e.user_agent_hash
    ) ORDER BY array_position(ids, e.event_id))
    FROM iam.security_audit_events e WHERE e.event_id = ANY(ids)), '[]'::jsonb));
END
$$;

DO $$
DECLARE
  f regprocedure;
BEGIN
  FOREACH f IN ARRAY ARRAY['admin_rpc.audit_event_organizations()',
                           'admin_rpc.page_audit_events(jsonb,integer,integer)']::regprocedure[] LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_admin_data_rpc_owner', f);
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO huahai_admin_login', f);
    IF (SELECT p.proowner::regrole::text || ' ' || p.proacl::text FROM pg_catalog.pg_proc p WHERE p.oid = f) IS DISTINCT FROM
       'huahai_admin_data_rpc_owner {huahai_admin_data_rpc_owner=X/huahai_admin_data_rpc_owner,huahai_admin_login=X/huahai_admin_data_rpc_owner}' THEN
      RAISE EXCEPTION '156 被拒绝：% 的属主或授权不对', f USING ERRCODE = '55000';
    END IF;
  END LOOP;
END $$;
COMMIT;
