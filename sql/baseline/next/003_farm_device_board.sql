-- 设备系统重做：
-- 1) farm.device_last_data：只读本公司盒子的最后上线/最后数据时间（与现有 farm.iot_* 读函数同一属主与模式）。
-- 2) farm.device_work_orders：报修工单（待处理 → 维修中 → 已完成），带版本号防并发覆盖。
-- 回退：sql/baseline/next/rollback/003_farm_device_board_down.sql
BEGIN;

CREATE OR REPLACE FUNCTION farm.device_last_data(selected uuid[])
RETURNS TABLE(gateway_id uuid, last_seen_at timestamptz, last_observed_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT g.gateway_id, g.last_seen_at,
         (SELECT to_timestamp(max(l.observed_at_ms) / 1000.0) FROM iot.channel_public_latest l
           WHERE l.gateway_id = g.gateway_id)
  FROM iot.gateways g
  JOIN iot.stations s ON s.station_id = g.station_id
  WHERE g.gateway_id = ANY(selected)
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
$$;
ALTER FUNCTION farm.device_last_data(uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_last_data(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_last_data(uuid[]) TO huahai_farm_runtime;

CREATE TABLE IF NOT EXISTS farm.device_work_orders (
    order_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    device_kind text NOT NULL CHECK (device_kind IN ('GATEWAY', 'SENSOR')),
    device_id uuid NOT NULL,
    unit_id uuid,
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 100),
    detail text CHECK (detail IS NULL OR length(detail) <= 2000),
    status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'IN_PROGRESS', 'DONE')),
    assignee_id uuid,
    resolution text CHECK (resolution IS NULL OR resolution IN ('FIXED', 'REPLACED', 'RETIRED', 'NO_FAULT')),
    resolution_note text CHECK (resolution_note IS NULL OR length(resolution_note) <= 2000),
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    closed_at timestamptz,
    version bigint NOT NULL DEFAULT 1,
    CHECK ((status = 'DONE') = (resolution IS NOT NULL AND closed_at IS NOT NULL))
);
COMMENT ON TABLE farm.device_work_orders IS '设备报修工单：一张单从报修到完成，不再与安装状态互卡';
ALTER TABLE farm.device_work_orders OWNER TO huahai_owner;
ALTER TABLE farm.device_work_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.device_work_orders FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.device_work_orders;
CREATE POLICY company_boundary ON farm.device_work_orders
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
CREATE INDEX IF NOT EXISTS device_work_orders_open_idx ON farm.device_work_orders(organization_id, device_id) WHERE status <> 'DONE';
REVOKE ALL ON farm.device_work_orders FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.device_work_orders TO huahai_farm_runtime;

COMMIT;
