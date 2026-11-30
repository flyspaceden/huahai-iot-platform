-- 回退 076_insurer_alert_push：farm.runtime_task_scopes 还原为 042 的原文（去掉保险发送记录那一支），
-- admin_rpc.insurer_member_list 还原为 070 的原文（去掉 alert_push、oa_bound），属主与授权不变；
-- admin_rpc.insurer_member_unbind_wechat 还原为 074 的原文（去掉删服务号绑定、作废电脑会话两步），属主与授权不变；
-- 删 076 的 9 个对外函数和 4 个内部函数，删三张表 farm.insurer_alert_deliveries / insurer_alert_subscriptions /
-- insurer_channel_bindings（huahai_admin_rpc_owner 的列权限随表一起删掉）。
-- 注意：删表会丢掉保险人员的服务号绑定、小程序订阅额度和全部保险预警发送记录；farm.insurer_members.alert_push
-- 是 070 的列，不动。须先回代码（通知进程和农事接口会调用这些函数），再执行本脚本。
-- 若 076 之外还有函数引用这些表或函数，本脚本拒绝执行。不涉及历史投影函数指纹契约。
-- 可重复执行（076 未执行时只把三个函数重写为同一原文）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── runtime_task_scopes：042 原文 ─────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(p_task text,p_after_company uuid DEFAULT NULL,
 p_after_station uuid DEFAULT NULL,p_limit integer DEFAULT 32)
RETURNS TABLE(organization_id uuid,station_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM farm.runtime_task_session();
 IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications','weather','koi-routine')
  OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 32
  OR (p_after_company IS NULL AND p_after_station IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 RETURN QUERY
 SELECT o.organization_id,w.station_id FROM iot.organizations o
 LEFT JOIN farm.alert_weather_sources w ON p_task='weather' AND w.organization_id=o.organization_id
  AND w.provider='TENCENT_LOCATION'
 WHERE o.status='ACTIVE'
 AND (EXISTS(SELECT 1 FROM farm.site_settings s WHERE s.organization_id=o.organization_id
             AND s.farm_enabled_at IS NOT NULL)
      OR EXISTS(SELECT 1 FROM farm.quality_report_jobs j WHERE j.organization_id=o.organization_id)
      OR EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id))
 AND (p_after_company IS NULL OR (o.organization_id,coalesce(w.station_id,'00000000-0000-0000-0000-000000000000'::uuid))
       >(p_after_company,coalesce(p_after_station,'00000000-0000-0000-0000-000000000000'::uuid)))
 AND CASE p_task
  WHEN 'weather' THEN w.station_id IS NOT NULL AND EXISTS(
   SELECT 1 FROM iot.stations s WHERE s.station_id=w.station_id AND s.organization_id=o.organization_id
     AND s.status='ACTIVE')
  WHEN 'quality-reports' THEN EXISTS(SELECT 1 FROM farm.quality_report_jobs j
    JOIN farm.quality_reports r USING(organization_id,report_id) WHERE j.organization_id=o.organization_id
    AND j.target_generation=r.expected_generation AND
     (j.status='PENDING' OR j.status IN('RUNNING','FAILED') AND j.lease_until<=clock_timestamp())
    AND NOT(r.report_type='BATCH' AND r.latest_version IS NULL AND EXISTS(
      SELECT 1 FROM iot.production_batches b WHERE b.batch_id=r.batch_id AND b.status='ACTIVE')))
  WHEN 'lab-documents' THEN EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id
    AND (j.status='PENDING' OR j.status='RUNNING' AND j.lease_until<=clock_timestamp())
    AND (j.preflight_retry_at IS NULL OR j.preflight_retry_at<=clock_timestamp()))
  WHEN 'notifications' THEN
    EXISTS(SELECT 1 FROM farm.alert_logs l WHERE l.organization_id=o.organization_id AND l.planned_at IS NULL)
    OR EXISTS(SELECT 1 FROM farm.alert_deliveries d WHERE d.organization_id=o.organization_id
      AND (d.status='SENDING' OR (d.status='PENDING'
           AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=clock_timestamp()))))
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id
      AND a.condition='ACTIVE' AND a.severity='CRITICAL' AND a.handling='NONE'
      AND ((a.remind_count<3 AND coalesce(a.last_remind_at,a.opened_at)<=clock_timestamp()-interval '30 minutes')
        OR (a.notified_manager_at IS NULL
            AND coalesce(a.critical_since,a.opened_at)<=clock_timestamp()-interval '30 minutes')))
  WHEN 'evaluate' THEN EXISTS(SELECT 1 FROM farm.production_units u WHERE u.organization_id=o.organization_id
    AND u.status='ACTIVE' AND u.unit_type='POND')
    OR EXISTS(SELECT 1 FROM farm.alert_items i WHERE i.organization_id=o.organization_id AND i.enabled)
    OR EXISTS(SELECT 1 FROM farm.alerts a WHERE a.organization_id=o.organization_id AND a.condition='ACTIVE')
  -- 锦鲤鱼池例行任务：只挑锦鲤公司，且有在用的塘
  WHEN 'koi-routine' THEN o.business_type='KOI' AND EXISTS(SELECT 1 FROM farm.production_units u
    WHERE u.organization_id=o.organization_id AND u.status='ACTIVE' AND u.unit_type='POND')
  ELSE false END
 ORDER BY o.organization_id,w.station_id LIMIT p_limit;
END $$;
ALTER FUNCTION farm.runtime_task_scopes(text,uuid,uuid,integer) OWNER TO huahai_owner;

-- ── 后台人员列表：070 原文 ──────────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_list(p_insurer_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  PERFORM admin_rpc.role_settings_actor();
  IF NOT EXISTS (SELECT 1 FROM farm.insurers i WHERE i.insurer_id = p_insurer_id) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
  RETURN jsonb_build_object('items', coalesce((
    SELECT jsonb_agg(admin_rpc.insurer_member_json(m.insurer_member_id)
                     ORDER BY m.status = 'ACTIVE' DESC, b.display_name, m.insurer_member_id)
    FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
    WHERE m.insurer_id = p_insurer_id), '[]'::jsonb));
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_list(uuid) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_list(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_list(uuid) TO huahai_admin_login;

-- ── 后台解除微信绑定：074 原文 ─────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION admin_rpc.insurer_member_unbind_wechat(p_member_id uuid, command_value jsonb)
RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  actor uuid;
  key_hash character(64);
  cached jsonb;
  member farm.insurer_members%ROWTYPE;
  v_phone text;
  before_value jsonb;
  result jsonb;
BEGIN
  actor := admin_rpc.role_settings_actor();
  IF p_member_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
  key_hash := admin_rpc.insurer_command_key('insurer.member.unbind_wechat', command_value);
  cached := admin_rpc.begin_idempotent_write(actor, 'insurer.member.unbind_wechat', key_hash,
    encode(public.digest(jsonb_build_object('member_id', p_member_id)::text, 'sha256'), 'hex'));
  IF cached IS NOT NULL THEN RETURN cached; END IF;

  -- 先取手机号锁再锁行（与 insurer_member_add / update 同一顺序）
  SELECT b.phone INTO v_phone FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE m.insurer_member_id = p_member_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  IF v_phone IS NOT NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:' || v_phone, 0));
  END IF;
  SELECT * INTO member FROM farm.insurer_members m WHERE m.insurer_member_id = p_member_id FOR UPDATE;
  before_value := admin_rpc.insurer_member_json(p_member_id);
  PERFORM farm.insurer_person_unbind_wechat(member.user_id);

  result := admin_rpc.insurer_member_json(p_member_id);
  PERFORM admin_rpc.insurer_write_audit(actor, 'insurer.member.unbind_wechat', key_hash, command_value,
    'insurer_member', p_member_id, NULL, before_value, result);
  PERFORM admin_rpc.finish_idempotent_write(actor, 'insurer.member.unbind_wechat', key_hash, result);
  RETURN result;
END
$$;
ALTER FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) OWNER TO huahai_admin_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.insurer_member_unbind_wechat(uuid, jsonb) TO huahai_admin_login;
-- 回退顺序守卫：076 之外的函数若还引用这些表或函数，先删会让它们调用时报错
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND NOT (n.nspname = 'farm' AND p.proname IN (
      'insurer_me', 'insurer_channels_json', 'insurer_alert_block_reason',
      'insurer_my_channels', 'insurer_set_alert_push', 'insurer_oa_bind', 'insurer_oa_unbind',
      'insurer_save_subscription', 'insurer_alert_enqueue', 'insurer_alert_due', 'insurer_alert_reserve',
      'insurer_alert_finish'))
    AND (p.prosrc LIKE '%insurer_channel_bindings%' OR p.prosrc LIKE '%insurer_alert_subscriptions%'
         OR p.prosrc LIKE '%insurer_alert_deliveries%' OR p.prosrc LIKE '%farm.insurer_me()%'
         OR p.prosrc LIKE '%insurer_channels_json%' OR p.prosrc LIKE '%insurer_alert_block_reason%'
         OR p.prosrc LIKE '%insurer_my_channels%' OR p.prosrc LIKE '%insurer_set_alert_push%'
         OR p.prosrc LIKE '%insurer_oa_bind%' OR p.prosrc LIKE '%insurer_oa_unbind%'
         OR p.prosrc LIKE '%insurer_save_subscription%' OR p.prosrc LIKE '%insurer_alert_enqueue%'
         OR p.prosrc LIKE '%insurer_alert_due%' OR p.prosrc LIKE '%insurer_alert_reserve%'
         OR p.prosrc LIKE '%insurer_alert_finish%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '076 回退被拒绝：这些函数仍依赖 076 的表或函数（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.insurer_alert_finish(uuid, text, text, text);
DROP FUNCTION IF EXISTS farm.insurer_alert_reserve(uuid, text, text, text);
DROP FUNCTION IF EXISTS farm.insurer_alert_due(integer);
DROP FUNCTION IF EXISTS farm.insurer_alert_enqueue(uuid, text);
DROP FUNCTION IF EXISTS farm.insurer_alert_block_reason(uuid, uuid, uuid);
DROP FUNCTION IF EXISTS farm.insurer_save_subscription(uuid, text, jsonb);
DROP FUNCTION IF EXISTS farm.insurer_oa_unbind();
DROP FUNCTION IF EXISTS farm.insurer_oa_bind(text, text, boolean);
DROP FUNCTION IF EXISTS farm.insurer_set_alert_push(boolean);
DROP FUNCTION IF EXISTS farm.insurer_my_channels(text, text[]);
DROP FUNCTION IF EXISTS farm.insurer_channels_json(uuid, text, text[]);
DROP FUNCTION IF EXISTS farm.insurer_me();

-- 删表会一并删掉其上的索引、约束与授权
DROP TABLE IF EXISTS farm.insurer_alert_deliveries;
DROP TABLE IF EXISTS farm.insurer_alert_subscriptions;
DROP TABLE IF EXISTS farm.insurer_channel_bindings;

COMMIT;
