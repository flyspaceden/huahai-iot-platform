-- 回退 045_koi_fast_series：删掉 farm.koi_unit_telemetry。
-- 先回退应用代码（锦鲤看板 / 指标详情 / 每日摘要改回调 farm.iot_unit_telemetry，且 runtime.py 启动清单去掉本函数），
-- 再执行本脚本；否则新代码启动自检报 FARM_IOT_READ_CONTRACT_REQUIRED、锦鲤曲线读出错（按没有数据显示）。
-- 不动 farm.iot_unit_telemetry 及其调用链，不动任何数据。
-- 不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP FUNCTION IF EXISTS farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer);

COMMIT;
