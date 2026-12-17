-- 147：取消后重装的盒子收不到设置、当场读一次和改探头地址被盒子当成重复命令、机身编号显示平台内部编号。
--   1. service_rpc.sensor_control_register_hello  控制轮次认平台登记的最新一次有效安装，只往上升；命令序号不回退
--   2. 一台盒子自己的问题（轮次或内容不对、凭据已失效、结果迟到）只丢那一条消息。线上的下发服务只把
--      DEVICE_NOT_ADMITTED 当“丢掉”，别的原因一律当数据库坏了整个退出，所以在数据库这边换原因或返回空
--   3. service_rpc.sensor_diagnostic_claim、sensor_address_change_claim  命令序号空一个再用
--      每丢一条、每拒绝一次，数据库日志里记一句原因和 gateway_id（service_rpc.log_control_drop）
--   4. farm.gateway_shown_serial  给人看的机身编号：人工登记过的优先，否则是盒子装好时自己报的
-- 下发、装机、下载三个服务不用跟着发新版；函数签名、属主、授权、search_path 都不变。
-- 改已有函数一律取库里当前定义，只换恰好出现一处的片段。都不在 farm.history_projection_contract 的登记清单里。
-- 依赖 132、134、141。可重复执行；134 或 141 重做过的话要接着重做本迁移。
-- 回退：sql/baseline/next/rollback/147_box_reinstall_control_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m147_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

-- 装机会话表是强制行级权限，要列授权加策略；别的列（密钥摘要、交付摘要等）不给
GRANT SELECT (gateway_id, control_epoch, phase, expires_at, ready_at, created_at)
  ON iot.gateway_onboardings TO huahai_config_dispatch_owner;
DROP POLICY IF EXISTS config_dispatch_epoch_read ON iot.gateway_onboardings;
CREATE POLICY config_dispatch_epoch_read ON iot.gateway_onboardings
  FOR SELECT TO huahai_config_dispatch_owner USING (true);
GRANT UPDATE (control_epoch) ON iot.sensor_control_state TO huahai_config_dispatch_owner;

GRANT SELECT (probe) ON iot.gateway_onboardings TO huahai_farm_iot_read_owner;
CREATE OR REPLACE FUNCTION farm.gateway_shown_serial(p_gateway uuid, p_stored text) RETURNS text
    LANGUAGE sql STABLE SET search_path TO 'pg_catalog' AS $$
  -- 登记新盒子时没填机身编号，平台会存一个 platform: 开头的内部编号占位
  SELECT CASE WHEN btrim(p_stored) <> '' AND p_stored NOT LIKE 'platform:%' THEN p_stored
    ELSE (SELECT o.probe ->> 'uid' FROM iot.gateway_onboardings o
      WHERE o.gateway_id = p_gateway AND o.ready_at IS NOT NULL ORDER BY o.ready_at DESC LIMIT 1) END
$$;
ALTER FUNCTION farm.gateway_shown_serial(uuid,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.gateway_shown_serial(uuid,text) FROM PUBLIC;

-- 报错会让整个调用回滚，日志不受影响，所以调用处都是先记日志再报错。
-- 只写平台内部的 gateway_id，不写节点名、机身编号和消息内容
CREATE OR REPLACE FUNCTION service_rpc.log_control_drop(p_node text, p_reason text) RETURNS void
    LANGUAGE plpgsql SET search_path TO 'pg_catalog' AS $$
BEGIN
  RAISE LOG 'HUAI_CONTROL_DROP reason=% gateway_id=%', p_reason,
    coalesce((SELECT g.gateway_id::text FROM iot.gateways g WHERE g.node_id = p_node), 'unknown');
END $$;
ALTER FUNCTION service_rpc.log_control_drop(text,text) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION service_rpc.log_control_drop(text,text) FROM PUBLIC;

DO $patch$
DECLARE
 edits constant text[][] := ARRAY[
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$state_row iot.sensor_control_state%ROWTYPE; reset_ack BOOLEAN;
$old$,
$new$state_row iot.sensor_control_state%ROWTYPE; reset_ack BOOLEAN;
  newest BIGINT; live BOOLEAN;
$new$],
  ['service_rpc.sensor_control_register_hello(text,bigint,text,text,bigint,text,jsonb)',
$old$    RAISE EXCEPTION 'HUAI_REASON:HELLO_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,'HELLO_INVALID');
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='HELLO_INVALID';$new$],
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
$old$UPDATE iot.sensor_control_state SET current_boot_nonce=p_nonce,$old$,
$new$UPDATE iot.sensor_control_state SET control_epoch=p_epoch,current_boot_nonce=p_nonce,$new$],
  ['service_rpc.sensor_control_record_ack(text,bigint,bigint,bigint,text,text,bigint,text,text,text)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ACK_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,'ACK_INVALID');
    RAISE EXCEPTION 'HUAI_REASON:DEVICE_NOT_ADMITTED' USING DETAIL='ACK_INVALID';$new$],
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
  ['service_rpc.sensor_diagnostic_claim()',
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
  ['service_rpc.sensor_address_change_claim()',
$old$SET next_seq=next_seq+1,updated_at=now()$old$,
$new$SET next_seq=state_row.next_seq+1,updated_at=now()$new$],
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
  ['service_rpc.sensor_diagnostic_for_result(uuid,text)',
$old$  IF NOT FOUND THEN RETURN NULL; END IF;
$old$,
$new$  IF NOT FOUND THEN
    PERFORM service_rpc.log_control_drop(p_node,'RESULT_NOT_WAITING'); RETURN NULL; END IF;  -- 没有这一条，或者已经到点、已经收过
$new$],
  ['service_rpc.sensor_address_change_for_result(uuid,text)',
$old$  IF NOT FOUND THEN RETURN NULL; END IF;
$old$,
$new$  IF NOT FOUND THEN
    PERFORM service_rpc.log_control_drop(p_node,'RESULT_NOT_WAITING'); RETURN NULL; END IF;  -- 没有这一条，或者已经到点、已经收过
$new$],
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
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_INVALID';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,CASE
      WHEN job.request_id IS NULL OR job.status<>'SENT' OR job.expires_at+interval '10 seconds'<=clock_timestamp() THEN 'RESULT_LATE'
      WHEN observed_ms<floor(extract(epoch FROM job.created_at)*1000)::bigint-10000
        OR observed_ms>floor(extract(epoch FROM job.expires_at)*1000)::bigint+10000 THEN 'BOX_CLOCK_WRONG'
      ELSE 'RESULT_INVALID' END);
    RETURN false;$new$],
  ['service_rpc.sensor_address_change_record(uuid,text,bigint,text,text,bigint,text,text,text,text,text,text,boolean,text,bigint)',
$old$    RAISE EXCEPTION 'HUAI_REASON:ADDRESS_RESULT_STALE';$old$,
$new$    PERFORM service_rpc.log_control_drop(p_node,'BOX_RESTARTED');
    RETURN false;  -- 到点按“不确定”处理$new$],
  ['farm.device_box_facts(uuid[])',
$old$SELECT g.gateway_id, g.version, g.serial_no, c.last_hello_at,$old$,
$new$SELECT g.gateway_id, g.version, farm.gateway_shown_serial(g.gateway_id, g.serial_no), c.last_hello_at,$new$],
  ['farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid)',
$old$      g.serial_no, CASE WHEN i.status$old$,
$new$      farm.gateway_shown_serial(g.gateway_id, g.serial_no) AS serial_no, CASE WHEN i.status$new$],
  ['farm.platform_gateway_facts(text,text,boolean,interval,uuid,integer,uuid)',
$old$lower(coalesce(g.serial_no, ''))$old$,
$new$lower(coalesce(farm.gateway_shown_serial(g.gateway_id, g.serial_no), ''))$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '147 被拒绝：找不到函数 %', edit[1]; END IF;
  IF EXISTS (SELECT 1 FROM farm.history_projection_contract c WHERE to_regprocedure(
      CASE WHEN c.signature LIKE '%:%' THEN NULL ELSE c.signature END) = target) THEN
   RAISE EXCEPTION '147 被拒绝：% 登记在历史合同里，不能改', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  -- 有的新文里含着原文，数原文时先把新文去掉
  old_count := (length(replace(definition, edit[3], '')) - length(replace(replace(definition, edit[3], ''), edit[2], ''))) / length(edit[2]);
  IF old_count = 0 AND new_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换过
  IF old_count <> 1 OR new_count <> 0 THEN
   RAISE EXCEPTION '147 被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[2], edit[3]);
 END LOOP;
END $patch$;

DO $post$
BEGIN
  IF (SELECT ok_before FROM _m147_contract) AND NOT farm._history_contract_ok() THEN
    RAISE EXCEPTION '147 被拒绝：历史合同被改坏'; END IF;
END $post$;
COMMIT;
