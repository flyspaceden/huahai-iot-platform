-- 回退 146：新审批恢复 30 天，三个触发器恢复原样，删掉 4 个新函数。可重复执行。
-- 先把到期服务、后台、农事服务切回不用它们的版本，再执行本文件；要在回退 141 之前执行。
-- 已经续过的盒子不断线：三处到期时间保持续好的值，收数程序照样认，直到那个时间为止。
-- 两种情况特别处理：
--   1. 还有盒子刚恢复、等着到期服务重新启用 MQTT 账号的，拒绝回退：旧版到期服务不会去启用，盒子会一直连不上。
--      先让新版到期服务跑一轮（每 30 秒一次）。
--   2. 有在用的盒子，审批人账号已经停用的，保留“已生效的不看审批人账号”，不然这些盒子当场断线。
-- 续期记录表留着：以后换密码核对密码文件、再次执行 146 都要用。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $pre$
DECLARE waiting integer := 0;
BEGIN
  IF to_regclass('iot.mqtt_credential_renewals') IS NOT NULL THEN
    SELECT count(*) INTO waiting FROM iot.mqtt_credential_renewals r JOIN iot.mqtt_identities i
      ON i.approval_id = r.approval_id AND i.expires_at = r.new_expires_at AND i.status = 'ACTIVE'
      WHERE r.broker_enable_needed AND r.broker_enabled_at IS NULL AND i.expires_at > clock_timestamp();
  END IF;
  IF waiting > 0 THEN RAISE EXCEPTION '146 回退被拒绝：还有 % 台盒子等着重新启用 MQTT 账号，先跑一轮到期服务', waiting; END IF;
END $pre$;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['admin_rpc.gateway_initial_mqtt_submit(jsonb,text,uuid)',
   $old$approved_expires_at=now()+interval '1 year',version=version+1$old$,
   $new$approved_expires_at=now()+interval '30 days',version=version+1$new$],
  ['admin_rpc.mqtt_submit(jsonb,text,uuid)',
   $old$approved_expires_at=now()+interval '1 year',version=version+1$old$,
   $new$approved_expires_at=now()+interval '30 days',version=version+1$new$],
  ['admin_rpc.mqtt_decide(uuid,text,integer,text,text,uuid)',
   $old$ELSE now()+interval '1 year' END ELSE approved_expires_at END$old$,
   $new$ELSE now()+interval '30 days' END ELSE approved_expires_at END$new$],
  ['iot.mqtt_request_review_valid(uuid)',
   $old$AND (u.status='ACTIVE' OR q.status='APPLIED') AND q.reviewed_at$old$,
   $new$AND u.status='ACTIVE' AND q.reviewed_at$new$],
  ['iot.mqtt_request_transition_guard()',
$old$BEGIN
 IF NEW.approved_expires_at IS DISTINCT FROM OLD.approved_expires_at AND OLD.status='APPLIED'
  AND (to_jsonb(NEW)-'approved_expires_at')=(to_jsonb(OLD)-'approved_expires_at')
  AND iot.mqtt_renewal_allows(OLD.id,OLD.approved_expires_at,NEW.approved_expires_at) THEN RETURN NEW; END IF;
 worker:=$old$,
$new$BEGIN
 worker:=$new$],
  ['iot.mqtt_admission_evidence_guard()',
$old$ IF TG_OP='UPDATE' THEN
  IF NEW.expires_at IS DISTINCT FROM OLD.expires_at AND OLD.revoked_at IS NULL
   AND (to_jsonb(NEW)-'expires_at')=(to_jsonb(OLD)-'expires_at')
   AND iot.mqtt_renewal_allows(OLD.request_id,OLD.expires_at,NEW.expires_at) THEN RETURN NEW; END IF;
  IF pg_has_role($old$,
$new$ IF TG_OP='UPDATE' THEN
  IF pg_has_role($new$],
  ['iot.mqtt_identity_source_immutable()',
$old$ END IF;
 IF OLD.source_policy='DEVICE' AND NEW.expires_at IS DISTINCT FROM OLD.expires_at
  AND NEW.approval_id IS NOT DISTINCT FROM OLD.approval_id
  AND NOT iot.mqtt_renewal_allows(OLD.approval_id,OLD.expires_at,NEW.expires_at) THEN
  RAISE EXCEPTION 'MQTT identity expiry changes only through renewal';
 END IF;
 RETURN NEW;$old$,
$new$ END IF; RETURN NEW;$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int; blocked integer;
BEGIN
 SELECT count(*) INTO blocked FROM iot.mqtt_identities i JOIN iot.mqtt_admin_requests q ON q.id = i.approval_id
  JOIN iam.admin_users u ON u.user_id = q.reviewer_id
  WHERE i.status = 'ACTIVE' AND i.source_policy = 'DEVICE' AND i.expires_at > clock_timestamp()
   AND q.status = 'APPLIED' AND u.status <> 'ACTIVE';
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  IF blocked > 0 AND edit[1] = 'iot.mqtt_request_review_valid(uuid)' THEN
   RAISE WARNING '146 回退：% 台在用的盒子审批人账号已停用，保留 iot.mqtt_request_review_valid 的新写法，免得断线', blocked;
   CONTINUE; END IF;
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '146 回退被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '146 回退被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

DROP FUNCTION IF EXISTS farm.gateway_credential_expiry();
DROP FUNCTION IF EXISTS iot.mqtt_extend_identity_auto(uuid);
DROP FUNCTION IF EXISTS iot.mqtt_extend_identity(uuid,uuid,text,uuid);
DROP FUNCTION IF EXISTS iot.mqtt_renewal_allows(uuid,timestamptz,timestamptz);
COMMIT;
