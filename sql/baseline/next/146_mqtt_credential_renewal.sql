-- 146：盒子的接入凭据一年有效，在线的盒子到期前平台自动续（设计稿 docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md 第 8.9 节）。
--   不换密码、不改版本号，盒子不用动。到期时间存在三处，收数程序要求三处相等，所以只能由这里的函数一起改：
--     iot.mqtt_identities.expires_at、iot.mqtt_device_admissions.expires_at、iot.mqtt_admin_requests.approved_expires_at
--   1. iot.mqtt_credential_renewals        每续一次记一行，也是三个触发器放行的凭据
--   2. 新审批给一年（首次安装、单人直接批、双人批）。试点审批（PILOT_ADMIN）的上限照旧
--   3. 已生效的申请不再看审批人账号启没启用；没生效的照旧要看
--   4. iot.mqtt_extend_identity            续一年，平台动作用；iot.mqtt_extend_identity_auto 给到期服务用，条件更严
--   5. farm.gateway_credential_expiry()    农事侧读本公司每台盒子的到期时间和状态
--   6. 以前用一次性脚本续过的盒子，从审计里补一行续期记录（核对密码文件要用最初的到期时间）
-- “24 小时内联系过”看两张表，都按盒子编号走唯一索引：iot.sensor_control_state.last_hello_at（平台记的打招呼时间）、
--   iot.channel_public_latest.observed_at_ms（最近读数，不认比现在还晚的，免得盒子时钟跑快了被当成一直在线）。
-- 改已有函数一律取库里当前定义，只换恰好出现一处的片段。都不在 farm.history_projection_contract 的登记清单里。
-- 依赖 138、141。可重复执行。先执行本迁移再发代码；没执行时新的到期服务只处理到期、不续。
-- 回退：sql/baseline/next/rollback/146_mqtt_credential_renewal_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m146_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

-- ── 1. 续期记录 ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS iot.mqtt_credential_renewals (
  renewal_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
  approval_id uuid NOT NULL REFERENCES iot.mqtt_admin_requests(id),
  old_expires_at timestamptz NOT NULL,
  new_expires_at timestamptz NOT NULL CHECK (new_expires_at > old_expires_at),
  actor_id uuid,  -- 空的是自动续
  reason text NOT NULL,
  transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
  -- 续的时候 MQTT 账号已经被停了，要由到期服务重新启用；启用好了记时间
  broker_enable_needed boolean NOT NULL DEFAULT false,
  broker_enabled_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS mqtt_credential_renewals_approval
  ON iot.mqtt_credential_renewals (approval_id, created_at);
ALTER TABLE iot.mqtt_credential_renewals OWNER TO huahai_owner;
REVOKE ALL ON TABLE iot.mqtt_credential_renewals FROM PUBLIC;
GRANT SELECT, UPDATE (broker_enabled_at) ON TABLE iot.mqtt_credential_renewals TO huahai_mqtt_provisioner;

INSERT INTO iot.mqtt_credential_renewals (gateway_id, approval_id, old_expires_at, new_expires_at, reason)
SELECT i.gateway_id, i.approval_id, first.was, i.expires_at, '一次性脚本续过，从审计补记'
FROM iot.mqtt_identities i
CROSS JOIN LATERAL (SELECT (l.context #>> '{before,identity_expires_at}')::timestamptz AS was
  FROM iot.audit_logs l WHERE l.object_type = 'mqtt_identity' AND l.object_id = i.gateway_id::text
    AND l.action = 'mqtt.credential.extend' AND l.context ->> 'approval_id' = i.approval_id::text
  ORDER BY l.audit_id LIMIT 1) first
WHERE i.expires_at > first.was
  AND NOT EXISTS (SELECT 1 FROM iot.mqtt_credential_renewals r WHERE r.approval_id = i.approval_id);

CREATE OR REPLACE FUNCTION iot.mqtt_renewal_allows(approval uuid, was timestamptz, becomes timestamptz) RETURNS boolean
    LANGUAGE sql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS (SELECT 1 FROM iot.mqtt_credential_renewals r WHERE r.approval_id = approval
    AND r.old_expires_at = was AND r.new_expires_at = becomes AND r.transaction_id = pg_current_xact_id())
$$;
ALTER FUNCTION iot.mqtt_renewal_allows(uuid,timestamptz,timestamptz) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.mqtt_renewal_allows(uuid,timestamptz,timestamptz) FROM PUBLIC;
-- 触发器以改表的人身份运行，能改这三张表的角色都要能问
GRANT EXECUTE ON FUNCTION iot.mqtt_renewal_allows(uuid,timestamptz,timestamptz)
  TO huahai_mqtt_provisioner, huahai_admin_data_rpc_owner, huahai_gateway_onboarding_worker;

-- ── 2. 改已有函数 ───────────────────────────────────────────────────────
DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.gateway_initial_mqtt_submit(jsonb,text,uuid)',
   $old$approved_expires_at=now()+interval '30 days',version=version+1$old$,
   $new$approved_expires_at=now()+interval '1 year',version=version+1$new$],
  ['admin_rpc.mqtt_submit(jsonb,text,uuid)',
   $old$approved_expires_at=now()+interval '30 days',version=version+1$old$,
   $new$approved_expires_at=now()+interval '1 year',version=version+1$new$],
  ['admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid)',
   $old$ELSE now()+interval '30 days' END ELSE approved_expires_at END$old$,
   $new$ELSE now()+interval '1 year' END ELSE approved_expires_at END$new$],
  ['iot.mqtt_request_review_valid(uuid)',
   $old$AND u.status='ACTIVE' AND q.reviewed_at$old$,
   $new$AND (u.status='ACTIVE' OR q.status='APPLIED') AND q.reviewed_at$new$],
  -- 属主在线上是超级用户，会被后面的角色判断当成收数角色或开通服务，所以放行要写在最前面
  ['iot.mqtt_request_transition_guard()',
$old$BEGIN
 worker:=$old$,
$new$BEGIN
 IF NEW.approved_expires_at IS DISTINCT FROM OLD.approved_expires_at AND OLD.status='APPLIED'
  AND (to_jsonb(NEW)-'approved_expires_at')=(to_jsonb(OLD)-'approved_expires_at')
  AND iot.mqtt_renewal_allows(OLD.id,OLD.approved_expires_at,NEW.approved_expires_at) THEN RETURN NEW; END IF;
 worker:=$new$],
  ['iot.mqtt_admission_evidence_guard()',
$old$ IF TG_OP='UPDATE' THEN
  IF pg_has_role($old$,
$new$ IF TG_OP='UPDATE' THEN
  IF NEW.expires_at IS DISTINCT FROM OLD.expires_at AND OLD.revoked_at IS NULL
   AND (to_jsonb(NEW)-'expires_at')=(to_jsonb(OLD)-'expires_at')
   AND iot.mqtt_renewal_allows(OLD.request_id,OLD.expires_at,NEW.expires_at) THEN RETURN NEW; END IF;
  IF pg_has_role($new$],
  -- 换一张申请（换密码、撤销）时到期时间跟着新申请走，不归这里管
  ['iot.mqtt_identity_source_immutable()',
$old$ END IF; RETURN NEW;$old$,
$new$ END IF;
 IF OLD.source_policy='DEVICE' AND NEW.expires_at IS DISTINCT FROM OLD.expires_at
  AND NEW.approval_id IS NOT DISTINCT FROM OLD.approval_id
  AND NOT iot.mqtt_renewal_allows(OLD.approval_id,OLD.expires_at,NEW.expires_at) THEN
  RAISE EXCEPTION 'MQTT identity expiry changes only through renewal';
 END IF;
 RETURN NEW;$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '146 被拒绝：找不到函数 %', edit[1]; END IF;
  IF EXISTS (SELECT 1 FROM farm.history_projection_contract c WHERE to_regprocedure(
      CASE WHEN c.signature LIKE '%:%' THEN NULL ELSE c.signature END) = target) THEN
   RAISE EXCEPTION '146 被拒绝：% 登记在历史合同里，不能改', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '146 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

-- ── 3. 续一年 ───────────────────────────────────────────────────────────
-- p_actor 空 = 自动续：只管还没到期的，而且 24 小时内联系过。返回：
--   EXTENDED 续好了；ALREADY 别人刚续过；NOT_DUE 还剩 30 天以上；NOT_CONTACTED 太久没联系；
--   BUSY 有别的程序正在处理这台盒子；NOT_ELIGIBLE 停用、隔离、撤销、测试来源等，不能续。
CREATE OR REPLACE FUNCTION iot.mqtt_extend_identity(target uuid, p_actor uuid, p_reason text, p_trace uuid) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE
  g iot.gateways%ROWTYPE; i iot.mqtt_identities%ROWTYPE; a iot.mqtt_device_admissions%ROWTYPE;
  q iot.mqtt_admin_requests%ROWTYPE; s iot.stations%ROWTYPE;
  tries integer := 0; changed integer; new_at timestamptz; stopped boolean; before_value jsonb; after_value jsonb;
BEGIN
  -- 先不加锁地挡掉大多数：到期服务每 30 秒问一遍，离线的盒子会问上一个月
  SELECT * INTO i FROM iot.mqtt_identities WHERE gateway_id = target;
  IF NOT FOUND OR i.source_policy <> 'DEVICE' THEN RETURN 'NOT_ELIGIBLE'; END IF;
  IF p_actor IS NULL THEN
    -- 30 天和 farm.gateway_credential_states() 的 EXPIRING 是同一个数，改一处要改另一处
    IF i.expires_at >= clock_timestamp() + interval '30 days' THEN RETURN 'NOT_DUE'; END IF;
    IF NOT EXISTS (SELECT 1 FROM iot.sensor_control_state c
        WHERE c.gateway_id = target AND c.last_hello_at > clock_timestamp() - interval '24 hours')
      AND NOT EXISTS (SELECT 1 FROM iot.channel_public_latest l WHERE l.gateway_id = target
        AND to_timestamp(l.observed_at_ms / 1000.0) > clock_timestamp() - interval '24 hours'
        AND to_timestamp(l.observed_at_ms / 1000.0) <= clock_timestamp()) THEN RETURN 'NOT_CONTACTED'; END IF;
  END IF;

  -- 先拿这台盒子的凭据锁（换密码、到期处理都用它），再拿四行的行锁。都不排队等：
  -- 拿不到就放手重试，不会一边占着一边等，和正在收数的程序不会互相卡死。
  WHILE NOT pg_try_advisory_xact_lock(hashtextextended(target::text, 73211)) LOOP
    tries := tries + 1;
    IF tries >= 40 THEN RETURN 'BUSY'; END IF;
    PERFORM pg_sleep(0.05);
  END LOOP;
  LOOP
    BEGIN
      SELECT * INTO g FROM iot.gateways WHERE gateway_id = target FOR SHARE NOWAIT;
      SELECT * INTO i FROM iot.mqtt_identities WHERE gateway_id = target FOR UPDATE NOWAIT;
      SELECT * INTO a FROM iot.mqtt_device_admissions
        WHERE gateway_id = target AND request_id = i.approval_id FOR UPDATE NOWAIT;
      SELECT * INTO q FROM iot.mqtt_admin_requests
        WHERE gateway_id = target AND id = i.approval_id FOR UPDATE NOWAIT;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      tries := tries + 1;
      IF tries >= 40 THEN RETURN 'BUSY'; END IF;
      PERFORM pg_sleep(0.05);
    END;
  END LOOP;

  -- 拿到锁以后从头核对
  IF i.expires_at >= clock_timestamp() + interval '30 days' THEN
    RETURN CASE WHEN EXISTS (SELECT 1 FROM iot.mqtt_credential_renewals r WHERE r.approval_id = i.approval_id
      AND r.new_expires_at = i.expires_at AND r.created_at > clock_timestamp() - interval '10 minutes')
      THEN 'ALREADY' ELSE 'NOT_DUE' END;
  END IF;
  SELECT * INTO s FROM iot.stations st WHERE st.station_id = g.station_id;
  stopped := i.status = 'REVOKED';
  -- 用 IS NOT FALSE：任何一项查不出来都当成不能续
  IF (q.id IS NULL OR a.admission_id IS NULL OR i.sync_status <> 'SYNCED'
    -- 到期以后由到期服务停掉的也写成 REVOKED；人撤销的当前申请是 REVOKE，下面会挡住
    OR NOT (i.status = 'ACTIVE' OR stopped AND i.expires_at <= clock_timestamp())
    OR p_actor IS NULL AND i.expires_at <= clock_timestamp()
    OR q.status <> 'APPLIED' OR q.action NOT IN ('ENROLL', 'ROTATE') OR q.source_policy <> 'DEVICE'
    OR q.review_policy NOT IN ('DIRECT_LOGIN', 'DUAL')  -- 试点审批有自己的上限，续了反而失效
    OR q.expected_version + 1 <> i.credential_version OR a.credential_version <> i.credential_version
    OR a.revoked_at IS NOT NULL OR a.expires_at <> i.expires_at OR q.approved_expires_at <> i.expires_at
    OR g.auth_status <> 'ACTIVE' OR s.status <> 'ACTIVE' OR s.source_type <> 'DEVICE'
    OR NOT EXISTS (SELECT 1 FROM iot.organizations o WHERE o.organization_id = s.organization_id AND o.status = 'ACTIVE')
    OR farm.gateway_retirement(target) IS NOT DISTINCT FROM 'SCRAPPED'
    -- 没装成的由收尾停掉凭据，不能在这里又放回来
    OR EXISTS (SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id = target)
      AND NOT EXISTS (SELECT 1 FROM iot.gateway_onboardings o WHERE o.gateway_id = target AND o.ready_at IS NOT NULL)
    OR iot.mqtt_revoke_requested(target)
    OR EXISTS (SELECT 1 FROM iot.mqtt_admin_requests r
      WHERE r.gateway_id = target AND r.status IN ('PENDING_REVIEW', 'APPROVED', 'APPLYING'))
    OR EXISTS (SELECT 1 FROM iot.mqtt_credential_migrations m
      WHERE m.gateway_id = target AND m.phase NOT IN ('COMPLETE', 'EXPIRED'))
  ) IS NOT FALSE THEN RETURN 'NOT_ELIGIBLE'; END IF;

  new_at := clock_timestamp() + interval '1 year';
  INSERT INTO iot.mqtt_credential_renewals (gateway_id, approval_id, old_expires_at, new_expires_at, actor_id, reason,
    broker_enable_needed) VALUES (target, i.approval_id, i.expires_at, new_at, p_actor, p_reason, stopped);
  UPDATE iot.mqtt_admin_requests SET approved_expires_at = new_at WHERE id = q.id;
  GET DIAGNOSTICS changed = ROW_COUNT;
  IF changed <> 1 THEN RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;
  UPDATE iot.mqtt_device_admissions SET expires_at = new_at WHERE admission_id = a.admission_id;
  GET DIAGNOSTICS changed = ROW_COUNT;
  IF changed <> 1 THEN RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;
  UPDATE iot.mqtt_identities SET expires_at = new_at, status = 'ACTIVE' WHERE gateway_id = target;
  GET DIAGNOSTICS changed = ROW_COUNT;
  IF changed <> 1 OR iot.mqtt_node_source(i.node_id) IS DISTINCT FROM 'DEVICE' THEN
    RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID'; END IF;

  before_value := jsonb_build_object('request_approved_expires_at', i.expires_at,
    'admission_expires_at', i.expires_at, 'identity_expires_at', i.expires_at, 'identity_status', i.status);
  after_value := jsonb_build_object('request_approved_expires_at', new_at,
    'admission_expires_at', new_at, 'identity_expires_at', new_at, 'identity_status', 'ACTIVE');
  INSERT INTO iot.audit_logs (trace_id, actor_type, actor_id, action, object_type, object_id, before_hash, after_hash, context)
  VALUES (p_trace, CASE WHEN p_actor IS NULL THEN 'SYSTEM' ELSE 'ADMIN' END, coalesce(p_actor::text, 'mqtt-expiry'),
    'mqtt.credential.extend', 'mqtt_identity', target::text,
    encode(sha256(convert_to(before_value::text, 'UTF8')), 'hex'), encode(sha256(convert_to(after_value::text, 'UTF8')), 'hex'),
    jsonb_build_object('organization_id', s.organization_id, 'station_id', s.station_id,
      'reason_code', 'MQTT_CREDENTIAL_EXTENDED', 'reason', p_reason, 'approval_id', i.approval_id,
      'credential_version', i.credential_version, 'before', before_value, 'after', after_value));
  RETURN 'EXTENDED';
END $$;
ALTER FUNCTION iot.mqtt_extend_identity(uuid,uuid,text,uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.mqtt_extend_identity(uuid,uuid,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_extend_identity(uuid,uuid,text,uuid) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION iot.mqtt_extend_identity_auto(target uuid) RETURNS text
    LANGUAGE sql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT iot.mqtt_extend_identity(target, NULL, '到期前自动续一年', gen_random_uuid())
$$;
ALTER FUNCTION iot.mqtt_extend_identity_auto(uuid) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION iot.mqtt_extend_identity_auto(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_extend_identity_auto(uuid) TO huahai_mqtt_provisioner;

-- ── 4. 农事侧读到期时间 ─────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION farm.gateway_credential_expiry()
RETURNS TABLE(gateway_id uuid, credential_expires_at timestamptz, credential_state text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT c.gateway_id, c.credential_expires_at, c.credential_state
  FROM farm.gateway_credential_states() c
  JOIN iot.gateways g ON g.gateway_id = c.gateway_id
  JOIN iot.stations s ON s.station_id = g.station_id
  WHERE farm.company() IS NOT NULL AND s.organization_id = farm.company()
$$;
ALTER FUNCTION farm.gateway_credential_expiry() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.gateway_credential_expiry() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.gateway_credential_expiry() TO huahai_farm_runtime;

DO $post$
BEGIN
  IF to_regprocedure('iot.mqtt_revoke_requested(uuid)') IS NULL THEN
    RAISE EXCEPTION '146 被拒绝：先执行 141'; END IF;
  -- 续期函数要看盒子报没报废；huahai_owner 是超级用户，不另授权（138 重做时会把授权冲掉）
  IF NOT has_function_privilege('huahai_owner', 'farm.gateway_retirement(uuid)', 'EXECUTE') THEN
    RAISE EXCEPTION '146 被拒绝：huahai_owner 用不了 farm.gateway_retirement'; END IF;
  IF (SELECT ok_before FROM _m146_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '146 被拒绝：历史合同被改坏'; END IF;
END $post$;
COMMIT;
