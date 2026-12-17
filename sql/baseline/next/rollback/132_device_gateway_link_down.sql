-- 回退 132：删掉盒子接入阶段 / 最近联系时间的只读函数，收回为它加的两条策略和列授权（不动任何数据）。
-- 先把 API 切回不依赖 132 的 release（新代码启动核对要求 farm.device_gateway_link）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 后面的迁移还要用盒子接入记录的读取权限：它们还在就先退它们，不然它们的功能会跟着坏
DO $later$
DECLARE still text;
BEGIN
  SELECT string_agg(number, '、' ORDER BY number DESC) INTO still FROM (VALUES
    ('147', to_regprocedure('farm.gateway_shown_serial(uuid,text)') IS NOT NULL),
    ('141', to_regprocedure('admin_rpc.platform_gateway_versions()') IS NOT NULL),
    ('138', to_regprocedure('farm.gateway_retirement(uuid)') IS NOT NULL),
    ('134', to_regprocedure('farm.device_box_facts(uuid[])') IS NOT NULL)) AS later(number, there) WHERE there;
  IF still IS NOT NULL THEN
    RAISE EXCEPTION '132 回退被拒绝：% 还在，按编号从大到小先退', still USING ERRCODE = '55000'; END IF;
END $later$;

DROP FUNCTION IF EXISTS farm.device_gateway_link(uuid[]);
DROP POLICY IF EXISTS farm_device_link_read ON iot.gateway_onboardings;
DROP POLICY IF EXISTS farm_device_link_read ON iot.sensor_control_state;
REVOKE SELECT (gateway_id, phase, created_at) ON iot.gateway_onboardings FROM huahai_farm_iot_read_owner;
REVOKE SELECT (gateway_id, last_hello_at) ON iot.sensor_control_state FROM huahai_farm_iot_read_owner;

COMMIT;
