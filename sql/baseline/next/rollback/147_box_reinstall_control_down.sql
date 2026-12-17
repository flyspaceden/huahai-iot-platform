-- 回退 147：函数换回原文，收回多给的读权限和改轮次的权限，删 farm.gateway_shown_serial、service_rpc.log_control_drop。
-- 已经升到新轮次的盒子照常收设置（轮次相等，旧函数也认）；之后再取消重装的又会收不到设置，
-- 而且这种盒子一联系，旧的下发服务就会退出、连累所有盒子。所以有这样的盒子就拒绝回退；
-- 退了以后也先不要用“重新开始”装盒子。
-- 跳过的命令序号不用管。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m147_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

-- 挡住新的“重新开始”，查完到提交之间不会再多出一台
LOCK TABLE iot.gateway_onboardings IN ACCESS EXCLUSIVE MODE;
DO $guard$
DECLARE waiting text;
BEGIN
  IF NOT (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user) THEN
    RAISE EXCEPTION '147 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（装机会话表强制行级安全，看不全会误判）'; END IF;
  -- CANCEL_PENDING 也算：收尾做完以前凭据还能用，盒子还连得上。预检第 18 项是同一条查询，要一起改
  SELECT string_agg(format('%s（登记第 %s 轮，%s，%s）', g.gateway_code, o.control_epoch,
      coalesce('平台现在认第 ' || s.control_epoch || ' 轮', '平台还没认过它'), o.phase), '、' ORDER BY g.gateway_code) INTO waiting
  FROM iot.gateway_onboardings o JOIN iot.gateways g USING (gateway_id)
  LEFT JOIN iot.sensor_control_state s USING (gateway_id)
  WHERE o.phase NOT IN ('CANCELLED', 'EXPIRED') AND o.control_epoch > coalesce(s.control_epoch, 1);
  IF waiting IS NOT NULL THEN
    RAISE EXCEPTION '147 回退被拒绝：有取消后重装、还没联系上平台的盒子：%', waiting
      USING ERRCODE = '55000', DETAIL = '退了以后它一联系，下发服务就会退出，所有盒子都收不到设置。',
      HINT = '让它通电联网、装完再退；或者在“加盒子”里点“取消安装”，等状态变成 CANCELLED 或 EXPIRED 再退。'; END IF;
END $guard$;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid)',
$old$lower(coalesce(g.serial_no, ''))$old$,
$new$lower(coalesce(farm.gateway_shown_serial(g.gateway_id, g.serial_no), ''))$new$],
  ['farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid)',
$old$      g.serial_no, CASE WHEN i.status$old$,
$new$      farm.gateway_shown_serial(g.gateway_id, g.serial_no) AS serial_no, CASE WHEN i.status$new$],
  ['farm.device_box_facts(uuid[])',
$old$SELECT g.gateway_id, g.version, g.serial_no, c.last_hello_at,$old$,
$new$SELECT g.gateway_id, g.version, farm.gateway_shown_serial(g.gateway_id, g.serial_no), c.last_hello_at,$new$],
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_STALE';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,'BOX_RESTARTED');
    RETURN false;  -- 到点按“不确定”处理$new$],
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,CASE
      WHEN job.request_id IS NULL OR job.status<>'SENT' OR job.expires_at+interval '10 seconds'<=clock_timestamp() THEN 'RESULT_LATE'
      WHEN observed_ms<floor(extract(epoch FROM job.created_at)*1000)::bigint-10000
        OR observed_ms>floor(extract(epoch FROM job.expires_at)*1000)::bigint+10000 THEN 'BOX_CLOCK_WRONG'
      ELSE 'RESULT_INVALID' END);
    RETURN false;$new$],
  ['service_rpc.sensor_diagnostic_record(uuid,text,bigint,text,text,bigint,text,text,text,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_RESULT_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,CASE
      WHEN job.request_id IS NULL OR job.status<>'SENT' OR job.expires_at+interval '10 seconds'<=clock_timestamp() THEN 'RESULT_LATE'
      WHEN state_row.control_epoch IS DISTINCT FROM p_epoch OR state_row.boot_id IS DISTINCT FROM p_boot
        OR state_row.current_boot_nonce IS DISTINCT FROM p_nonce THEN 'BOX_RESTARTED'
      WHEN observed_ms<floor(extract(epoch FROM job.created_at)*1000)::bigint-10000
        OR observed_ms>floor(extract(epoch FROM job.expires_at)*1000)::bigint+10000 THEN 'BOX_CLOCK_WRONG'
      ELSE 'RESULT_INVALID' END);
    RETURN false;$new$],
  ['service_rpc.sensor_address_change_for_result(uuid,text)',
$old$  IF NOT FOUND THEN RETURN NULL; END IF;
$old$,
$new$  IF NOT FOUND THEN
    PERFORM service_rpc.log_control_drop(p_node,'RESULT_NOT_WAITING'); RETURN NULL; END IF;  -- 没有这一条，或者已经到点、已经收过
$new$],
  ['service_rpc.sensor_diagnostic_for_result(uuid,text)',
$old$  IF NOT FOUND THEN RETURN NULL; END IF;
$old$,
$new$  IF NOT FOUND THEN
    PERFORM service_rpc.log_control_drop(p_node,'RESULT_NOT_WAITING'); RETURN NULL; END IF;  -- 没有这一条，或者已经到点、已经收过
$new$],
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE'); RETURN false; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_diagnostic_record(uuid,text,bigint,text,text,bigint,text,text,text,text,bigint)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE'); RETURN false; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_address_change_for_result(uuid,text)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE'); RETURN NULL; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_diagnostic_for_result(uuid,text)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE'); RETURN NULL; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_address_change_claim()',
$old$SET next_seq=next_seq+1,updated_at=now()$old$,
$new$SET next_seq=state_row.next_seq+1,updated_at=now()$new$],
  ['service_rpc.sensor_address_change_claim()',
$old$  IF state_row.next_seq>=9223372036854775807 THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_SEQUENCE_EXHAUSTED';
  END IF;
$old$,
$new$  IF state_row.next_seq>=9223372036854775806 THEN
    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_SEQUENCE_EXHAUSTED';
  END IF;
  -- 已装的盒子程序要求比“上一条加一”还大，空一个号新旧程序都认
  state_row.next_seq:=state_row.next_seq+1;
$new$],
  ['service_rpc.sensor_diagnostic_claim()',
$old$SET next_seq=next_seq+1,updated_at=now()$old$,
$new$SET next_seq=state_row.next_seq+1,updated_at=now()$new$],
  ['service_rpc.sensor_diagnostic_claim()',
$old$  IF state_row.next_seq>=9223372036854775807 THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_SEQUENCE_EXHAUSTED';
  END IF;
$old$,
$new$  IF state_row.next_seq>=9223372036854775806 THEN
    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_SEQUENCE_EXHAUSTED';
  END IF;
  -- 已装的盒子程序要求比“上一条加一”还大，空一个号新旧程序都认
  state_row.next_seq:=state_row.next_seq+1;
$new$],
  ['service_rpc.sensor_app_record_ack(text,bigint,bigint,bigint,text,text,text,text,character,text,text,boolean,text)',
$old$  identity_gateway:=service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    identity_gateway:=service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    -- 下发服务在这条路上不认 DEVICE_NOT_ADMITTED，会当成数据库坏了退出；换成它认的
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN
      PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE');
      RAISE EXCEPTION 'HUAI_REASON:CONTROL_SESSION_MISMATCH' USING DETAIL='DEVICE_NOT_ADMITTED'; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_control_record_ack(text,bigint,bigint,bigint,text,text,bigint,text,text,text)',
$old$  gateway:=service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    gateway:=service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE'); END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_control_record_ack(text,bigint,bigint,bigint,text,text,bigint,text,text,text)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ACK_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,'ACK_INVALID');
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='ACK_INVALID';$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$UPDATE iot.sensor_control_state SET current_boot_nonce=p_nonce,$old$,
$new$UPDATE iot.sensor_control_state SET control_epoch=p_epoch,current_boot_nonce=p_nonce,$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$  IF state_row.node_id<>p_node THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_NODE_MISMATCH'; END IF;
  IF state_row.control_epoch<>p_epoch THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_EPOCH_MISMATCH'; END IF;
  reset_ack := state_row.current_boot_nonce IS DISTINCT FROM p_nonce
$old$,
$new$  IF state_row.node_id<>p_node THEN
   PERFORM service_rpc.log_control_drop(p_node,'CONTROL_NODE_MISMATCH');
   RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='CONTROL_NODE_MISMATCH'; END IF;
  reset_ack := state_row.control_epoch<>p_epoch OR state_row.current_boot_nonce IS DISTINCT FROM p_nonce
$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$  IF NOT EXISTS(SELECT 1 FROM iot.sensor_control_state WHERE gateway_id=gateway) AND p_epoch<>1 THEN
   RAISE EXCEPTION 'HUAI_REASON:CONTROL_EPOCH_MISMATCH'; END IF;
  INSERT INTO$old$,
$new$  -- 取消后重装的盒子轮次会加一。新轮次只认平台登记的最新一次安装，而且它没取消、没过期；
  -- 没有安装记录的老盒子照旧从 1 开始
  SELECT o.control_epoch,o.phase NOT IN ('CANCEL_PENDING','CANCELLED','EXPIRED')
      AND (o.ready_at IS NOT NULL OR o.expires_at>clock_timestamp())
    INTO newest,live FROM iot.gateway_onboardings o WHERE o.gateway_id=gateway
    ORDER BY o.control_epoch DESC,o.created_at DESC LIMIT 1;
  SELECT * INTO state_row FROM iot.sensor_control_state WHERE gateway_id=gateway FOR UPDATE;
  IF (CASE WHEN state_row.gateway_id IS NULL THEN p_epoch=CASE WHEN newest IS NULL THEN 1 WHEN live THEN newest END
      WHEN live AND newest>state_row.control_epoch THEN p_epoch=newest
      ELSE p_epoch=state_row.control_epoch END) IS NOT TRUE THEN
   PERFORM service_rpc.log_control_drop(p_node,'CONTROL_EPOCH_MISMATCH');
   RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='CONTROL_EPOCH_MISMATCH'; END IF;
  INSERT INTO$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$  gateway:=service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    gateway:=service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN PERFORM service_rpc.log_control_drop(p_node,'IDENTITY_NOT_ACTIVE'); END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$    RAISE EXCEPTION 'HUAI_REASON:HELLO_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,'HELLO_INVALID');
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='HELLO_INVALID';$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$state_row iot.sensor_control_state%ROWTYPE; reset_ack BOOLEAN;
$old$,
$new$state_row iot.sensor_control_state%ROWTYPE; reset_ack BOOLEAN;
  newest BIGINT; live BOOLEAN;
$new$]];
 edit text[]; definition text; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  IF to_regprocedure(edit[1]) IS NULL THEN CONTINUE; END IF;  -- 134、141 已经退掉，函数不在了
  definition := pg_get_functiondef(to_regprocedure(edit[1]));
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF new_count = 0 AND position(edit[2] IN definition) > 0 THEN CONTINUE; END IF;
  IF new_count <> 1 THEN
   RAISE EXCEPTION '147 回退中止：% 的内容和预期不一致', edit[1]; END IF;
  EXECUTE replace(definition, edit[3], edit[2]);
 END LOOP;
END $patch$;

DROP FUNCTION IF EXISTS farm.gateway_shown_serial(uuid,text);
DROP FUNCTION IF EXISTS service_rpc.log_control_drop(text,text);
REVOKE SELECT (probe) ON iot.gateway_onboardings FROM huahai_farm_iot_read_owner;
REVOKE UPDATE (control_epoch) ON iot.sensor_control_state FROM huahai_config_dispatch_owner;
DROP POLICY IF EXISTS config_dispatch_epoch_read ON iot.gateway_onboardings;
REVOKE SELECT (gateway_id, control_epoch, phase, expires_at, ready_at, created_at)
  ON iot.gateway_onboardings FROM huahai_config_dispatch_owner;

DO $post$
BEGIN
  IF (SELECT ok_before FROM _m147_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '147 回退中止：历史合同被改坏'; END IF;
END $post$;
COMMIT;
