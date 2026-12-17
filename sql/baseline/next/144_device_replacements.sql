-- 144：换一台新盒子（计划 docs/plans/DEVICE_MANAGEMENT_STEPS234_PLAN_20261216.md Task 13）。
--   farm.device_replacements  一张换新单：哪台换成哪台、装到哪口塘、新盒子上原有的哪几只探头要先取下、
--     每一路的通信参数、换完以后两台各叫什么。只记要做什么和上次有没有卡住；做到哪一步由探头、盒子、设置的实际状态算，不另存。
--   farm.device_replacement_allowed()   当前电脑后台账号有没有“加盒子”（gateway:create）。另两样权限在农事侧核。
--   farm.device_replacement_rename(uuid) 按换新单把两台盒子改名，内部用 136 的 iot.set_gateway_display_name。
--   farm.screen_followed_channels(uuid,jsonb) 大屏只发布了几条通道时，探头换了盒子接着显示：
--     按同一只探头、同一路输出、同一指标和单位，找它现在的通道；换盒前后都在这口塘才算。发布的配置不改。
-- 不改已有数据和别的函数，不动 farm.history_projection_contract 登记的对象。可重复执行。
-- 回退：sql/baseline/next/rollback/144_device_replacements_down.sql（还有没换完的单时拒绝）
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m144_contract ON COMMIT DROP AS SELECT farm._history_contract_ok() AS ok_before;

CREATE TABLE IF NOT EXISTS farm.device_replacements (
    replacement_id uuid PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    old_gateway_id uuid NOT NULL,
    new_gateway_id uuid NOT NULL,
    old_disposition text NOT NULL CHECK (old_disposition IN ('DETACHED', 'SCRAPPED')),
    order_id uuid,
    cleared_sensor_ids uuid[] NOT NULL DEFAULT '{}',
    buses jsonb NOT NULL CHECK (jsonb_typeof(buses) = 'array'),
    ports jsonb NOT NULL CHECK (jsonb_typeof(ports) = 'object'),
    new_name text NOT NULL CHECK (length(new_name) BETWEEN 1 AND 120),
    old_name text NOT NULL CHECK (length(old_name) BETWEEN 1 AND 120),
    new_was text NOT NULL,
    old_was text NOT NULL,
    CHECK (new_name <> old_name),
    since_revision bigint NOT NULL,
    state text NOT NULL DEFAULT 'OPEN' CHECK (state IN ('OPEN', 'DONE', 'CANCELLED')),
    blocked boolean NOT NULL DEFAULT false,
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    closed_at timestamptz,
    CHECK (old_gateway_id <> new_gateway_id),
    CHECK ((state = 'OPEN') = (closed_at IS NULL))
);
COMMENT ON TABLE farm.device_replacements IS '换一台新盒子：只记要做什么，做到哪由实际状态算';
COMMENT ON COLUMN farm.device_replacements.blocked IS '上次接着做没做下去：这时搬了一半也能取消';
COMMENT ON COLUMN farm.device_replacements.old_was IS '建单时旧盒子的名字：中途有人改过就不再改它；new_was 同理';
COMMENT ON COLUMN farm.device_replacements.cleared_sensor_ids IS '建单时还记在新盒子名下、要先取下的探头';
COMMENT ON COLUMN farm.device_replacements.ports IS '旧盒子的每一路接到新盒子的哪一路';
COMMENT ON COLUMN farm.device_replacements.since_revision IS '建单时最后一条采集变更的序号：之后的换盒才算这次搬的';
ALTER TABLE farm.device_replacements OWNER TO huahai_owner;
ALTER TABLE farm.device_replacements ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.device_replacements FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.device_replacements;
CREATE POLICY company_boundary ON farm.device_replacements
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
-- 一台盒子同时只有一张没换完的；一台既当旧又当新的，由建单时在公司锁里查
CREATE UNIQUE INDEX IF NOT EXISTS device_replacements_open_old_idx ON farm.device_replacements(old_gateway_id) WHERE state = 'OPEN';
CREATE UNIQUE INDEX IF NOT EXISTS device_replacements_open_new_idx ON farm.device_replacements(new_gateway_id) WHERE state = 'OPEN';
REVOKE ALL ON farm.device_replacements FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE (state, blocked, updated_by, updated_at, closed_at) ON farm.device_replacements TO huahai_farm_runtime;
GRANT SELECT ON farm.device_replacements TO huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION farm.device_replacement_allowed() RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT coalesce(iam.function_row_allows(nullif(current_setting('farm.admin_id', true), '')::uuid,
    nullif(current_setting('farm.organization_id', true), '')::uuid, 'gateway.create'), false)
$$;
ALTER FUNCTION farm.device_replacement_allowed() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION farm.device_replacement_allowed() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_replacement_allowed() TO huahai_farm_runtime;

GRANT EXECUTE ON FUNCTION iot.set_gateway_display_name(uuid, text) TO huahai_farm_iot_read_owner;
CREATE OR REPLACE FUNCTION farm.device_replacement_rename(target uuid) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
DECLARE job farm.device_replacements%ROWTYPE; old_now text; new_now text;
BEGIN
  SELECT * INTO job FROM farm.device_replacements r
  WHERE r.replacement_id = target AND r.organization_id = farm.company() AND r.state = 'OPEN';
  IF job.replacement_id IS NULL OR (SELECT count(*) FROM iot.gateways g JOIN iot.stations s USING (station_id)
      WHERE g.gateway_id IN (job.old_gateway_id, job.new_gateway_id) AND s.organization_id = job.organization_id) <> 2 THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
  SELECT coalesce(display_name, gateway_code) INTO old_now FROM iot.gateways WHERE gateway_id = job.old_gateway_id;
  SELECT coalesce(display_name, gateway_code) INTO new_now FROM iot.gateways WHERE gateway_id = job.new_gateway_id;
  -- 中途有人改过名字的不动；两台也不能叫一样的
  IF old_now = job.old_was AND old_now <> job.old_name THEN
   PERFORM iot.set_gateway_display_name(job.old_gateway_id, job.old_name); old_now := job.old_name; END IF;
  IF new_now = job.new_was AND new_now <> job.new_name AND old_now <> job.new_name THEN
   PERFORM iot.set_gateway_display_name(job.new_gateway_id, job.new_name); END IF;
END $$;
ALTER FUNCTION farm.device_replacement_rename(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.device_replacement_rename(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.device_replacement_rename(uuid) TO huahai_farm_runtime;

CREATE OR REPLACE FUNCTION farm.screen_followed_channels(target uuid, refs jsonb)
RETURNS TABLE(gateway_id uuid, channel_id text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT DISTINCT new.gateway_id, new.channel_id
  FROM jsonb_to_recordset(refs) r(gateway_id uuid, channel_id text)
  JOIN farm.sensor_channel_instances old ON old.organization_id = farm.company()
    AND old.gateway_id = r.gateway_id AND old.channel_id = r.channel_id
  JOIN farm.collection_resources h ON h.kind = 'SENSOR' AND h.id = old.physical_asset_id
  JOIN farm.sensor_installation_periods p ON p.physical_asset_id = h.id AND p.version = h.timeline_version
    AND p.valid_from <= now() AND (p.valid_until IS NULL OR p.valid_until > now())
  JOIN farm.sensor_channel_instances new ON new.organization_id = old.organization_id
    AND new.physical_asset_id = old.physical_asset_id AND new.gateway_id = p.gateway_id
    AND new.technical_asset_id = p.technical_asset_id AND new.channel_key = old.channel_key
    AND new.metric_code = old.metric_code AND new.unit IS NOT DISTINCT FROM old.unit
  -- 离开原来那台盒子的时刻；登记时的那一段没有时段，到第一个时段开始为止
  CROSS JOIN LATERAL (SELECT coalesce(max(q.valid_until) FILTER (WHERE q.gateway_id = old.gateway_id
      AND q.technical_asset_id = old.technical_asset_id), min(q.valid_from)) AS at
    FROM farm.sensor_installation_periods q WHERE q.physical_asset_id = h.id AND q.version = h.timeline_version) gone
  WHERE farm.can_read_unit(target) AND (new.gateway_id, new.channel_id) <> (old.gateway_id, old.channel_id)
    AND farm.collection_pond_assignment(new.gateway_id, now()) ->> 'unit_id' = target::text
    AND farm.collection_pond_assignment(old.gateway_id, gone.at - interval '1 millisecond') ->> 'unit_id' = target::text
$$;
ALTER FUNCTION farm.screen_followed_channels(uuid, jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.screen_followed_channels(uuid, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.screen_followed_channels(uuid, jsonb) TO huahai_farm_runtime;

DO $post$ BEGIN
  IF (SELECT ok_before FROM _m144_contract) IS DISTINCT FROM farm._history_contract_ok() THEN
    RAISE EXCEPTION '144 被拒绝：历史合同在迁移前后不一致'; END IF;
END $post$;
COMMIT;
