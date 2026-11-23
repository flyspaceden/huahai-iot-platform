-- 设备中心探头状态按探头自己的数据算（2026-11-23）：
-- farm.device_probe_last_data：只读本公司盒子上、按“盒子 + 配置里的设备编号（technical asset_id）”分组的最后数据时间，
-- 附带读数里冻结的、已解析的实物探头编号（collection_provenance.physical_asset_id；不取 config_target 里的计划目标：
-- 计划目标通过校验时与顶层编号相同，没通过校验的行（UNPROVEN / CONFLICT）里它可能已过期，不作为排除依据），
-- 供设备中心把数据对到“探头当前所在盒子 + 当前技术编号 + 实物编号”。与 003 的 farm.device_last_data 同属主、同模式。
-- 只新建 / 替换一个只读函数，不改表、不动数据，可重复执行。
-- 回退：sql/baseline/next/rollback/009_farm_device_probe_last_data_down.sql
BEGIN;

CREATE OR REPLACE FUNCTION farm.device_probe_last_data(selected uuid[])
RETURNS TABLE(gateway_id uuid, technical_asset_id text, physical_asset_id text, last_observed_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path TO 'pg_catalog'
AS $$
  SELECT l.gateway_id,
         l.frozen->>'asset_id',
         l.frozen#>>'{collection_provenance,physical_asset_id}',
         to_timestamp(max(l.observed_at_ms) / 1000.0)
  FROM iot.channel_public_latest l
  JOIN iot.gateways g ON g.gateway_id = l.gateway_id
  JOIN iot.stations s ON s.station_id = g.station_id
  WHERE l.gateway_id = ANY(selected)
    AND l.station_id = g.station_id  -- 只要盒子当前站点的读数：转站 / 转公司前的旧读数不返回
    AND l.frozen->>'asset_id' IS NOT NULL
    AND farm.company() IS NOT NULL
    AND s.organization_id = farm.company()
  GROUP BY 1, 2, 3
$$;
ALTER FUNCTION farm.device_probe_last_data(uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_probe_last_data(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_probe_last_data(uuid[]) TO huahai_farm_runtime;

COMMIT;
