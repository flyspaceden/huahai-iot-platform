-- 回退 147：函数换回原文，收回多给的读权限和改轮次的权限，删 farm.gateway_shown_serial。
-- 已经升到新轮次的盒子照常收设置（轮次相等，旧函数也认）；之后再取消重装的又会收不到设置，
-- 而且这种盒子一联系，旧的下发服务就会退出、连累所有盒子，所以回退前先确认没有装到一半的重装。
-- 跳过的命令序号不用管。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m147_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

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
$new$    RETURN false;  -- 盒子重启过：丢掉这一条，到点按“不确定”处理$new$],
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_INVALID';$old$,
$new$    RETURN false;  -- 迟到、重复、不合格的结果：丢掉这一条$new$],
  ['service_rpc.sensor_diagnostic_record(uuid,text,bigint,text,text,bigint,text,text,text,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:DIAGNOSTIC_RESULT_INVALID';$old$,
$new$    RETURN false;  -- 迟到、重复、重启前的结果：丢掉这一条$new$],
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN RETURN false; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_diagnostic_record(uuid,text,bigint,text,text,bigint,text,text,text,text,bigint)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN RETURN false; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_address_change_for_result(uuid,text)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN RETURN NULL; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_diagnostic_for_result(uuid,text)',
$old$  PERFORM service_rpc.sensor_control_require_identity(p_node);
$old$,
$new$  BEGIN
    PERFORM service_rpc.sensor_control_require_identity(p_node);
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM='HUAI_REASON:DEVICE_NOT_ADMITTED' THEN RETURN NULL; END IF;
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
      RAISE EXCEPTION 'HUAI_REASON:CONTROL_SESSION_MISMATCH' USING DETAIL='DEVICE_NOT_ADMITTED'; END IF;
    RAISE;
  END;
$new$],
  ['service_rpc.sensor_control_record_ack(text,bigint,bigint,bigint,text,text,bigint,text,text,text)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ACK_INVALID';$old$,
$new$    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='ACK_INVALID';$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$UPDATE iot.sensor_control_state SET current_boot_nonce=p_nonce,$old$,
$new$UPDATE iot.sensor_control_state SET control_epoch=p_epoch,current_boot_nonce=p_nonce,$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$  IF state_row.node_id<>p_node THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_NODE_MISMATCH'; END IF;
  IF state_row.control_epoch<>p_epoch THEN RAISE EXCEPTION 'HUAI_REASON:CONTROL_EPOCH_MISMATCH'; END IF;
  reset_ack := state_row.current_boot_nonce IS DISTINCT FROM p_nonce
$old$,
$new$  IF state_row.node_id<>p_node THEN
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
   RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='CONTROL_EPOCH_MISMATCH'; END IF;
  INSERT INTO$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$    RAISE EXCEPTION 'HUAI_REASON:HELLO_INVALID';$old$,
$new$    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='HELLO_INVALID';$new$],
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
