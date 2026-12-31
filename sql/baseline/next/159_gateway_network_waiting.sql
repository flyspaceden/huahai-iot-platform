-- 159：盒子报到时，下发服务问一句“有没有等它来取的联网设置”，有就通知盒子马上来取，不用等 10 分钟。
--
--   service_rpc.gateway_network_waiting(p_node text) RETURNS boolean，只给 huahai_config_dispatch。
--     只答有没有，不给设置内容。条件：后台远程存的、盒子还没取走（PENDING）、盒子还在存设置时的那家公司，
--     并且是 10 分钟内存的（盒子平时每 10 分钟自己会来取，过了还没取走，说明多催也没用）。
--
-- 只加这一个函数，不动表、已有函数和数据，不动 farm.history_projection_contract 登记的对象。依赖 157。可重复执行。
-- 先执行本迁移，再上新的下发服务；次序反了也只是不通知，盒子照旧每 10 分钟来取。
-- 回退：sql/baseline/next/rollback/159_gateway_network_waiting_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $$
BEGIN
  IF to_regclass('farm.gateway_network_settings') IS NULL THEN
    RAISE EXCEPTION '159 被拒绝：157 尚未执行（联网设置表不存在）' USING ERRCODE = '55000';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION service_rpc.gateway_network_waiting(p_node text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
  SELECT EXISTS (
    SELECT 1 FROM iot.gateways g
    JOIN iot.stations t ON t.station_id = g.station_id
    JOIN farm.gateway_network_settings n ON n.gateway_id = g.gateway_id AND n.organization_id = t.organization_id
    WHERE g.node_id = p_node AND n.via = 'REMOTE' AND n.status = 'PENDING'
      AND n.updated_at > clock_timestamp() - interval '10 minutes')
$$;
-- 新表强制行级安全、没有策略，只有属主看得到，所以属主不用 huahai_config_dispatch_owner
ALTER FUNCTION service_rpc.gateway_network_waiting(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION service_rpc.gateway_network_waiting(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION service_rpc.gateway_network_waiting(text) TO huahai_config_dispatch;
COMMIT;
