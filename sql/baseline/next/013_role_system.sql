-- 职责体系入库（2026-11-24，用户系统简化第三期 Task 1，计划见 docs/plans/USER_SYSTEM_PHASE3_PLAN_20261124.md
-- 「权限清单」「职责默认」两节，设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md §5.3 §5.3.1 §5.4）：
--   farm.role_definitions     7 个职责（名称、现实里是谁、主要用、排序、平台可否改默认、版本）
--   farm.permission_items     13 类权限清单的镜像（由 src/huahai_iot_farm/permission_items.py 生成后粘贴；
--                             farm_implied / backend_implied 是“做”自动带上的读码；测试断言两边一致）
--   farm.role_default_items   职责默认项（初值按计划表；之后由平台“职责设置”维护，重复执行不覆盖）
--   farm.role_default_events  职责默认变更记录（只追加）
--   farm.role_allows_farm / farm.role_allows_backend(role, code)
--                             职责默认（含隐含读码与所有在用成员都有的基础读码）是否给这个码；
--                             公司超级管理员恒为全部项；不认识的职责一律 false。不含个人调整（后续任务叠加）。
--   farm.company_memberships_role_code_check 放宽为 7 个职责 + PHOTO_MANAGER（仅兼容旧行，下面把旧行改为 FARMER）。
--   数据：PHOTO_MANAGER → FARMER；没有有效公司超管任命的 COMPANY_ADMIN → MANAGER + ALL_COMPANY。
--     “有效任命”与 011 同一口径：关联了后台账号的人看 iam.company_permission_owners ACTIVE，
--     未关联的人看 farm.company_permission_owners ACTIVE。成员表 FORCE RLS：逐公司 set_config('farm.organization_id')
--     后写入，结束恢复原值（同 005）。职责变化会经过 011 的 guard_super_admin_membership 触发器，
--     被改的人都没有有效任命，守卫直接放行。
--   farm.ensure_runtime_task_actor：新码 iot.alerts.handle / repairs.report / inventory.reconcile 补进显式拒绝清单；
--     已有的系统任务账号同样补这三条拒绝（不动其它授权）。
--   iam.function_permission_catalog：audit:read / audit:export / admin_job:read / admin_job:create 改为平台专属
--     （与 src/huahai_iot_admin/function_permissions.py 同步）。
-- 新函数 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，EXECUTE 只给 huahai_farm_runtime 与
-- huahai_admin_rpc_owner（农事 / 后台两侧后续接入）；新表属主 huahai_owner，SELECT 只给 huahai_farm_runtime。
-- 新表是全平台共用定义（不属于任何公司），不开 RLS。不授 BYPASSRLS。可重复执行。
-- 回退：sql/baseline/next/rollback/013_role_system_down.sql（已有人用新职责时拒绝回退；不还原上面的职责数据迁移）
BEGIN;

-- ── 职责与清单 ───────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.role_definitions (
  role_code text PRIMARY KEY,
  name text NOT NULL,
  who text NOT NULL,
  device text NOT NULL,
  sort integer NOT NULL,
  editable boolean NOT NULL DEFAULT true,
  version bigint NOT NULL DEFAULT 1 CHECK (version >= 1),
  CONSTRAINT role_definitions_code_check CHECK (role_code = ANY (ARRAY[
    'COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER']))
);
ALTER TABLE farm.role_definitions OWNER TO huahai_owner;

CREATE TABLE IF NOT EXISTS farm.permission_items (
  item_key text PRIMARY KEY CHECK (item_key ~ '^[a-z][a-z0-9_]*$'),
  category integer NOT NULL CHECK (category BETWEEN 1 AND 13),
  label text NOT NULL,
  tier text NOT NULL CHECK (tier = ANY (ARRAY['d', 'a', 'o'])),
  farm_codes text[] NOT NULL DEFAULT '{}',
  backend_codes text[] NOT NULL DEFAULT '{}',
  farm_implied text[] NOT NULL DEFAULT '{}',
  backend_implied text[] NOT NULL DEFAULT '{}'
);
ALTER TABLE farm.permission_items OWNER TO huahai_owner;

CREATE TABLE IF NOT EXISTS farm.role_default_items (
  role_code text NOT NULL REFERENCES farm.role_definitions(role_code),
  item_key text NOT NULL REFERENCES farm.permission_items(item_key),
  PRIMARY KEY (role_code, item_key)
);
ALTER TABLE farm.role_default_items OWNER TO huahai_owner;

CREATE TABLE IF NOT EXISTS farm.role_default_events (
  event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  role_code text NOT NULL REFERENCES farm.role_definitions(role_code),
  version bigint NOT NULL CHECK (version >= 1),
  added text[] NOT NULL DEFAULT '{}',
  removed text[] NOT NULL DEFAULT '{}',
  actor uuid NOT NULL,
  at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE farm.role_default_events OWNER TO huahai_owner;

CREATE OR REPLACE FUNCTION farm.role_default_events_append_only() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  RAISE EXCEPTION 'HUAI_REASON:APPEND_ONLY';
END
$$;
ALTER FUNCTION farm.role_default_events_append_only() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.role_default_events_append_only() FROM PUBLIC;
CREATE OR REPLACE TRIGGER role_default_events_append_only
  BEFORE UPDATE OR DELETE ON farm.role_default_events
  FOR EACH ROW EXECUTE FUNCTION farm.role_default_events_append_only();

REVOKE ALL ON TABLE farm.role_definitions, farm.permission_items, farm.role_default_items, farm.role_default_events
  FROM PUBLIC;
GRANT SELECT ON TABLE farm.role_definitions, farm.permission_items, farm.role_default_items TO huahai_farm_runtime;

-- 清单镜像：由 permission_items.py 生成（每次执行都与代码对齐，只增改不删）
INSERT INTO farm.permission_items(item_key, category, label, tier, farm_codes, backend_codes, farm_implied, backend_implied) VALUES
  ('view_readings', 1, '看读数和曲线', 'd', ARRAY['iot.telemetry.read']::text[], ARRAY['telemetry:read','metric:read']::text[], '{}'::text[], '{}'::text[]),
  ('view_alerts', 1, '看预警', 'd', ARRAY['iot.alerts.read','iot.alert_rules.read','iot.alert_simulations.read','iot.alert_baselines.read','iot.alert_imports.read','iot.alert_points.read']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('view_screen', 1, '看大屏', 'd', '{}'::text[], ARRAY['screen:read','surface.screen.access']::text[], '{}'::text[], '{}'::text[]),
  ('view_records', 1, '看养殖记录', 'd', ARRAY['production.read','photos.read']::text[], ARRAY['batch:read']::text[], '{}'::text[], '{}'::text[]),
  ('view_reports', 1, '看报告和检测资料', 'd', ARRAY['report_standards.read']::text[], ARRAY['inspection:read']::text[], '{}'::text[], '{}'::text[]),
  ('view_advice', 1, '看建议、知识库和天气', 'd', ARRAY['iot.advice.read','iot.knowledge.read','iot.weather.read']::text[], ARRAY['advice:read']::text[], '{}'::text[], '{}'::text[]),
  ('view_devices', 1, '看设备状态', 'd', ARRAY['iot.telemetry.read']::text[], ARRAY['gateway:read','sensor:read','station:read']::text[], '{}'::text[], '{}'::text[]),
  ('view_stock', 1, '看仓库库存', 'd', ARRAY['inventory.read']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('feed', 2, '喂料', 'd', ARRAY['production.feed']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('mortality', 2, '记死鱼', 'd', ARRAY['production.mortality']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('observation', 2, '记观察', 'd', ARRAY['production.observation']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('photo_upload', 2, '拍照上传', 'd', ARRAY['photos.submit']::text[], '{}'::text[], ARRAY['photos.read']::text[], '{}'::text[]),
  ('ai_counting', 2, 'AI 点数', 'd', ARRAY['counting.create','counting.read']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('pdf_documents', 2, '整理 PDF 资料', 'd', ARRAY['documents.create','documents.read']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('stock', 3, '放苗（含期初建账）', 'd', ARRAY['production.stock']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('supplement', 3, '补苗', 'd', ARRAY['production.supplement']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('transfer_pond', 3, '转塘', 'd', ARRAY['production.transfer']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('harvest', 3, '捕捞', 'd', ARRAY['production.harvest']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('close_cycle', 3, '结束本轮', 'd', ARRAY['production.close_cycle']::text[], '{}'::text[], ARRAY['production.read']::text[], '{}'::text[]),
  ('daily_review', 4, '每日确认', 'd', ARRAY['records.review']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('correct_record', 4, '更正记录', 'd', ARRAY['records.correct']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('void_record', 4, '撤销记录', 'd', ARRAY['records.void']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('correct_photo', 4, '更正照片归属', 'd', ARRAY['photos.rearchive','photos.correct']::text[], '{}'::text[], ARRAY['photos.read']::text[], '{}'::text[]),
  ('void_photo', 4, '撤销照片', 'd', ARRAY['photos.void']::text[], '{}'::text[], ARRAY['photos.read']::text[], '{}'::text[]),
  ('handle_alert', 5, '处理预警（认领、处理、备注）', 'd', ARRAY['iot.alerts.handle']::text[], '{}'::text[], ARRAY['iot.alerts.read']::text[], '{}'::text[]),
  ('alert_settings', 5, '改提醒设置', 'd', ARRAY['iot.alerts.configure','iot.alerts.species_configure']::text[], '{}'::text[], ARRAY['iot.alerts.read']::text[], '{}'::text[]),
  ('alert_rules', 5, '公司预警规则', 'a', ARRAY['iot.alert_rules.edit','iot.alert_rules.activate']::text[], '{}'::text[], ARRAY['iot.alert_rules.read']::text[], '{}'::text[]),
  ('alert_baselines', 5, '塘口固定基线', 'a', ARRAY['iot.alert_baselines.edit','iot.alert_baselines.confirm','iot.alert_imports.edit']::text[], '{}'::text[], ARRAY['iot.alert_baselines.read','iot.alert_imports.read']::text[], '{}'::text[]),
  ('alert_points', 5, '测点水层与深度', 'a', ARRAY['iot.alert_points.configure']::text[], '{}'::text[], ARRAY['iot.alert_points.read']::text[], '{}'::text[]),
  ('alert_simulation', 5, '预警方案试算', 'a', ARRAY['iot.alert_simulations.run']::text[], '{}'::text[], ARRAY['iot.alert_simulations.read']::text[], '{}'::text[]),
  ('weather_settings', 5, '基地天气设置', 'a', ARRAY['iot.weather.configure']::text[], '{}'::text[], ARRAY['iot.weather.read']::text[], '{}'::text[]),
  ('species_standards', 5, '鱼种阶段标准', 'a', ARRAY['iot.alerts.standard_configure']::text[], '{}'::text[], ARRAY['iot.alerts.read']::text[], '{}'::text[]),
  ('lab_upload', 6, '上传检测资料', 'd', ARRAY['lab.edit']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('report_generate', 6, '生成报告', 'd', ARRAY['reports.generate']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('report_download', 6, '下载报告', 'd', ARRAY['reports.download']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('report_standards', 6, '报告标准依据', 'a', ARRAY['report_standards.configure']::text[], '{}'::text[], ARRAY['report_standards.read']::text[], '{}'::text[]),
  ('lab_recognition', 6, '配置图片识别', 'a', ARRAY['lab.external_configure']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('inspection', 6, '检验（新建、完成）', 'a', '{}'::text[], ARRAY['inspection:create','inspection:finalize']::text[], '{}'::text[], ARRAY['change_request:read','inspection:read']::text[]),
  ('purchase', 7, '采购入库', 'd', ARRAY['inventory.purchase']::text[], '{}'::text[], ARRAY['inventory.read']::text[], '{}'::text[]),
  ('warehouse_transfer', 7, '调拨', 'd', ARRAY['inventory.transfer']::text[], '{}'::text[], ARRAY['inventory.read']::text[], '{}'::text[]),
  ('issue', 7, '领料', 'd', ARRAY['inventory.issue']::text[], '{}'::text[], ARRAY['inventory.read']::text[], '{}'::text[]),
  ('return_material', 7, '退料', 'd', ARRAY['inventory.return']::text[], '{}'::text[], ARRAY['inventory.read']::text[], '{}'::text[]),
  ('allocate_to_pond', 7, '分料到塘', 'd', ARRAY['allocations.create']::text[], '{}'::text[], ARRAY['inventory.read']::text[], '{}'::text[]),
  ('feed_reconcile', 7, '饲料核销', 'd', ARRAY['inventory.reconcile']::text[], '{}'::text[], ARRAY['inventory.read']::text[], '{}'::text[]),
  ('pond_edit', 8, '建和改塘', 'd', ARRAY['structure.unit.create','structure.unit.update']::text[], '{}'::text[], ARRAY['structure.unit.read']::text[], '{}'::text[]),
  ('group_edit', 8, '建和改管理组', 'd', ARRAY['structure.group.create','structure.group.update']::text[], '{}'::text[], ARRAY['structure.group.read']::text[], '{}'::text[]),
  ('pond_move_group', 8, '调整塘所属的组', 'd', ARRAY['structure.unit.move_group']::text[], '{}'::text[], ARRAY['structure.unit.read']::text[], '{}'::text[]),
  ('station_settings', 8, '基地设置', 'd', ARRAY['structure.station.configure']::text[], ARRAY['station:update']::text[], ARRAY['structure.station.read']::text[], ARRAY['station:read']::text[]),
  ('pond_maps', 8, '上传和核对塘图', 'd', ARRAY['pond_maps.upload','pond_maps.analyze','pond_maps.resolve']::text[], '{}'::text[], ARRAY['structure.station.read','structure.unit.read']::text[], '{}'::text[]),
  ('pond_code_correct', 8, '更正塘号', 'd', ARRAY['pond_maps.correct_code']::text[], '{}'::text[], ARRAY['structure.station.read','structure.unit.read']::text[], '{}'::text[]),
  ('pond_geometry', 8, '维护塘的地理范围', 'a', ARRAY['structure.unit.geometry']::text[], '{}'::text[], ARRAY['structure.unit.read']::text[], '{}'::text[]),
  ('point_binding', 8, '绑定测点', 'a', ARRAY['structure.unit.point_binding']::text[], '{}'::text[], ARRAY['structure.unit.read']::text[], '{}'::text[]),
  ('species', 9, '物种', 'd', ARRAY['species.create','species.update']::text[], '{}'::text[], ARRAY['species.read']::text[], '{}'::text[]),
  ('templates', 9, '模板', 'd', ARRAY['templates.create','templates.publish']::text[], '{}'::text[], ARRAY['templates.read']::text[], '{}'::text[]),
  ('formulas', 9, '参考公式', 'a', ARRAY['formulas.configure']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('overview_metrics', 9, '首页重点指标', 'a', ARRAY['overview.configure']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('repair', 10, '报修', 'd', ARRAY['repairs.report']::text[], '{}'::text[], '{}'::text[], '{}'::text[]),
  ('add_box', 10, '加盒子', 'd', '{}'::text[], ARRAY['gateway:create']::text[], '{}'::text[], ARRAY['gateway:read']::text[]),
  ('add_probe', 10, '加探头与接入新传感器', 'd', '{}'::text[], ARRAY['sensor:create','sensor:update']::text[], '{}'::text[], ARRAY['gateway:read','sensor:read']::text[]),
  ('box_move', 10, '盒子换塘与处理报修单', 'd', ARRAY['collection.deploy']::text[], '{}'::text[], ARRAY['collection.read']::text[], '{}'::text[]),
  ('probe_move', 10, '探头换盒', 'd', ARRAY['collection.transfer']::text[], ARRAY['sensor:move']::text[], ARRAY['collection.read']::text[], ARRAY['gateway:read','sensor:read']::text[]),
  ('probe_confirm', 10, '确认实物探头', 'd', ARRAY['collection.register']::text[], '{}'::text[], ARRAY['collection.read']::text[], '{}'::text[]),
  ('device_correct', 10, '更正或撤销设备登记', 'd', ARRAY['collection.correct','collection.void','collection.review']::text[], '{}'::text[], ARRAY['collection.read']::text[], '{}'::text[]),
  ('gateway_config', 11, '网关与采集配置', 'o', '{}'::text[], ARRAY['gateway:update']::text[], '{}'::text[], ARRAY['gateway:read']::text[]),
  ('gateway_activate', 11, '网关启用和撤销', 'o', '{}'::text[], ARRAY['gateway:activate','gateway:revoke']::text[], '{}'::text[], ARRAY['change_request:read','gateway:read']::text[]),
  ('gateway_credentials', 11, '轮换网关凭据', 'o', '{}'::text[], ARRAY['gateway:credential:rotate']::text[], '{}'::text[], ARRAY['change_request:read','gateway:read']::text[]),
  ('sensor_calibrate', 11, '传感器标定', 'o', '{}'::text[], ARRAY['sensor:calibrate']::text[], '{}'::text[], ARRAY['change_request:read','sensor:read']::text[]),
  ('control_relation', 11, '暂停或重新确认控制关系', 'a', ARRAY['collection.control_pause','collection.control_reconfirm']::text[], '{}'::text[], ARRAY['collection.read']::text[], '{}'::text[]),
  ('smart_feeding', 11, '智能饲喂', 'a', '{}'::text[], ARRAY['feeding:prepare','feeding:review','feeding:safety_lock','feeding:safety_release']::text[], '{}'::text[], ARRAY['change_request:read','feeding:read']::text[]),
  ('telemetry_correct', 12, '遥测更正', 'o', '{}'::text[], ARRAY['telemetry:correct']::text[], '{}'::text[], ARRAY['change_request:read','telemetry:read']::text[]),
  ('ingest_messages', 12, '查看接入消息与拒绝', 'o', '{}'::text[], ARRAY['telemetry:read']::text[], '{}'::text[], '{}'::text[]),
  ('screen_configure', 12, '大屏配置', 'o', '{}'::text[], ARRAY['screen:configure']::text[], '{}'::text[], ARRAY['screen:read']::text[]),
  ('screen_publish', 12, '大屏发布', 'o', '{}'::text[], ARRAY['screen:publish']::text[], '{}'::text[], ARRAY['screen:read']::text[]),
  ('screen_templates', 12, '大屏模板', 'o', '{}'::text[], ARRAY['screen:template-manage']::text[], '{}'::text[], ARRAY['screen:read']::text[]),
  ('system_health', 13, '系统健康', 'o', '{}'::text[], ARRAY['system:read']::text[], '{}'::text[], '{}'::text[]),
  ('security_events', 13, '系统安全事件', 'o', '{}'::text[], ARRAY['alert:read','alert:ack','alert:dispose']::text[], '{}'::text[], '{}'::text[]),
  ('ai_advice', 13, 'AI 建议', 'o', '{}'::text[], ARRAY['advice:create','advice:review']::text[], '{}'::text[], ARRAY['advice:read','change_request:read']::text[])
ON CONFLICT (item_key) DO UPDATE SET category = EXCLUDED.category, label = EXCLUDED.label, tier = EXCLUDED.tier,
  farm_codes = EXCLUDED.farm_codes, backend_codes = EXCLUDED.backend_codes,
  farm_implied = EXCLUDED.farm_implied, backend_implied = EXCLUDED.backend_implied;

-- 职责与默认项初值：只在职责第一次建立时写默认项，之后由平台“职责设置”维护，重复执行不覆盖
DO $$
DECLARE new_roles text[];
BEGIN
  WITH ins AS (
    INSERT INTO farm.role_definitions(role_code, name, who, device, sort, editable) VALUES
      ('COMPANY_ADMIN', '公司超级管理员', '老板、总经理（可多位，至少一位）', '电脑 + 手机', 1, false),
      ('MANAGER', '场长', '基地负责人、生产主管', '电脑 + 手机', 2, true),
      ('TECHNICIAN', '技术员', '水质员、病害技术员', '手机为主', 3, true),
      ('FARMER', '养殖员', '塘头工、投喂工', '手机', 4, true),
      ('WAREHOUSE', '仓管员', '饲料和物资管理', '手机 + 电脑', 5, true),
      ('EQUIPMENT', '设备员', '电工、设备运维', '手机 + 电脑', 6, true),
      ('OBSERVER', '只看', '财务、来访领导、合作方', '大屏或手机', 7, true)
    ON CONFLICT (role_code) DO NOTHING
    RETURNING role_code)
  SELECT coalesce(array_agg(ins.role_code), '{}') INTO new_roles FROM ins;

  WITH seed(role_code, item_key) AS (VALUES
    ('COMPANY_ADMIN', 'add_box'),
    ('COMPANY_ADMIN', 'add_probe'),
    ('COMPANY_ADMIN', 'ai_advice'),
    ('COMPANY_ADMIN', 'ai_counting'),
    ('COMPANY_ADMIN', 'alert_baselines'),
    ('COMPANY_ADMIN', 'alert_points'),
    ('COMPANY_ADMIN', 'alert_rules'),
    ('COMPANY_ADMIN', 'alert_settings'),
    ('COMPANY_ADMIN', 'alert_simulation'),
    ('COMPANY_ADMIN', 'allocate_to_pond'),
    ('COMPANY_ADMIN', 'box_move'),
    ('COMPANY_ADMIN', 'close_cycle'),
    ('COMPANY_ADMIN', 'control_relation'),
    ('COMPANY_ADMIN', 'correct_photo'),
    ('COMPANY_ADMIN', 'correct_record'),
    ('COMPANY_ADMIN', 'daily_review'),
    ('COMPANY_ADMIN', 'device_correct'),
    ('COMPANY_ADMIN', 'feed'),
    ('COMPANY_ADMIN', 'feed_reconcile'),
    ('COMPANY_ADMIN', 'formulas'),
    ('COMPANY_ADMIN', 'gateway_activate'),
    ('COMPANY_ADMIN', 'gateway_config'),
    ('COMPANY_ADMIN', 'gateway_credentials'),
    ('COMPANY_ADMIN', 'group_edit'),
    ('COMPANY_ADMIN', 'handle_alert'),
    ('COMPANY_ADMIN', 'harvest'),
    ('COMPANY_ADMIN', 'ingest_messages'),
    ('COMPANY_ADMIN', 'inspection'),
    ('COMPANY_ADMIN', 'issue'),
    ('COMPANY_ADMIN', 'lab_recognition'),
    ('COMPANY_ADMIN', 'lab_upload'),
    ('COMPANY_ADMIN', 'mortality'),
    ('COMPANY_ADMIN', 'observation'),
    ('COMPANY_ADMIN', 'overview_metrics'),
    ('COMPANY_ADMIN', 'pdf_documents'),
    ('COMPANY_ADMIN', 'photo_upload'),
    ('COMPANY_ADMIN', 'point_binding'),
    ('COMPANY_ADMIN', 'pond_code_correct'),
    ('COMPANY_ADMIN', 'pond_edit'),
    ('COMPANY_ADMIN', 'pond_geometry'),
    ('COMPANY_ADMIN', 'pond_maps'),
    ('COMPANY_ADMIN', 'pond_move_group'),
    ('COMPANY_ADMIN', 'probe_confirm'),
    ('COMPANY_ADMIN', 'probe_move'),
    ('COMPANY_ADMIN', 'purchase'),
    ('COMPANY_ADMIN', 'repair'),
    ('COMPANY_ADMIN', 'report_download'),
    ('COMPANY_ADMIN', 'report_generate'),
    ('COMPANY_ADMIN', 'report_standards'),
    ('COMPANY_ADMIN', 'return_material'),
    ('COMPANY_ADMIN', 'screen_configure'),
    ('COMPANY_ADMIN', 'screen_publish'),
    ('COMPANY_ADMIN', 'screen_templates'),
    ('COMPANY_ADMIN', 'security_events'),
    ('COMPANY_ADMIN', 'sensor_calibrate'),
    ('COMPANY_ADMIN', 'smart_feeding'),
    ('COMPANY_ADMIN', 'species'),
    ('COMPANY_ADMIN', 'species_standards'),
    ('COMPANY_ADMIN', 'station_settings'),
    ('COMPANY_ADMIN', 'stock'),
    ('COMPANY_ADMIN', 'supplement'),
    ('COMPANY_ADMIN', 'system_health'),
    ('COMPANY_ADMIN', 'telemetry_correct'),
    ('COMPANY_ADMIN', 'templates'),
    ('COMPANY_ADMIN', 'transfer_pond'),
    ('COMPANY_ADMIN', 'view_advice'),
    ('COMPANY_ADMIN', 'view_alerts'),
    ('COMPANY_ADMIN', 'view_devices'),
    ('COMPANY_ADMIN', 'view_readings'),
    ('COMPANY_ADMIN', 'view_records'),
    ('COMPANY_ADMIN', 'view_reports'),
    ('COMPANY_ADMIN', 'view_screen'),
    ('COMPANY_ADMIN', 'view_stock'),
    ('COMPANY_ADMIN', 'void_photo'),
    ('COMPANY_ADMIN', 'void_record'),
    ('COMPANY_ADMIN', 'warehouse_transfer'),
    ('COMPANY_ADMIN', 'weather_settings'),
    ('MANAGER', 'ai_counting'),
    ('MANAGER', 'alert_settings'),
    ('MANAGER', 'close_cycle'),
    ('MANAGER', 'correct_photo'),
    ('MANAGER', 'correct_record'),
    ('MANAGER', 'daily_review'),
    ('MANAGER', 'feed'),
    ('MANAGER', 'group_edit'),
    ('MANAGER', 'handle_alert'),
    ('MANAGER', 'harvest'),
    ('MANAGER', 'lab_upload'),
    ('MANAGER', 'mortality'),
    ('MANAGER', 'observation'),
    ('MANAGER', 'pdf_documents'),
    ('MANAGER', 'photo_upload'),
    ('MANAGER', 'pond_code_correct'),
    ('MANAGER', 'pond_edit'),
    ('MANAGER', 'pond_maps'),
    ('MANAGER', 'pond_move_group'),
    ('MANAGER', 'repair'),
    ('MANAGER', 'report_download'),
    ('MANAGER', 'report_generate'),
    ('MANAGER', 'station_settings'),
    ('MANAGER', 'stock'),
    ('MANAGER', 'supplement'),
    ('MANAGER', 'transfer_pond'),
    ('MANAGER', 'view_advice'),
    ('MANAGER', 'view_alerts'),
    ('MANAGER', 'view_devices'),
    ('MANAGER', 'view_readings'),
    ('MANAGER', 'view_records'),
    ('MANAGER', 'view_reports'),
    ('MANAGER', 'view_screen'),
    ('MANAGER', 'view_stock'),
    ('MANAGER', 'void_photo'),
    ('MANAGER', 'void_record'),
    ('TECHNICIAN', 'alert_settings'),
    ('TECHNICIAN', 'handle_alert'),
    ('TECHNICIAN', 'lab_upload'),
    ('TECHNICIAN', 'mortality'),
    ('TECHNICIAN', 'observation'),
    ('TECHNICIAN', 'photo_upload'),
    ('TECHNICIAN', 'repair'),
    ('TECHNICIAN', 'report_download'),
    ('TECHNICIAN', 'report_generate'),
    ('TECHNICIAN', 'view_advice'),
    ('TECHNICIAN', 'view_alerts'),
    ('TECHNICIAN', 'view_devices'),
    ('TECHNICIAN', 'view_readings'),
    ('TECHNICIAN', 'view_records'),
    ('TECHNICIAN', 'view_reports'),
    ('TECHNICIAN', 'view_screen'),
    ('TECHNICIAN', 'view_stock'),
    ('FARMER', 'feed'),
    ('FARMER', 'handle_alert'),
    ('FARMER', 'mortality'),
    ('FARMER', 'observation'),
    ('FARMER', 'photo_upload'),
    ('FARMER', 'repair'),
    ('FARMER', 'view_advice'),
    ('FARMER', 'view_alerts'),
    ('FARMER', 'view_devices'),
    ('FARMER', 'view_readings'),
    ('FARMER', 'view_records'),
    ('FARMER', 'view_reports'),
    ('FARMER', 'view_screen'),
    ('FARMER', 'view_stock'),
    ('WAREHOUSE', 'allocate_to_pond'),
    ('WAREHOUSE', 'feed_reconcile'),
    ('WAREHOUSE', 'issue'),
    ('WAREHOUSE', 'purchase'),
    ('WAREHOUSE', 'repair'),
    ('WAREHOUSE', 'return_material'),
    ('WAREHOUSE', 'view_advice'),
    ('WAREHOUSE', 'view_alerts'),
    ('WAREHOUSE', 'view_devices'),
    ('WAREHOUSE', 'view_readings'),
    ('WAREHOUSE', 'view_records'),
    ('WAREHOUSE', 'view_reports'),
    ('WAREHOUSE', 'view_screen'),
    ('WAREHOUSE', 'view_stock'),
    ('WAREHOUSE', 'warehouse_transfer'),
    ('EQUIPMENT', 'add_box'),
    ('EQUIPMENT', 'add_probe'),
    ('EQUIPMENT', 'box_move'),
    ('EQUIPMENT', 'device_correct'),
    ('EQUIPMENT', 'probe_confirm'),
    ('EQUIPMENT', 'probe_move'),
    ('EQUIPMENT', 'repair'),
    ('EQUIPMENT', 'view_advice'),
    ('EQUIPMENT', 'view_alerts'),
    ('EQUIPMENT', 'view_devices'),
    ('EQUIPMENT', 'view_readings'),
    ('EQUIPMENT', 'view_records'),
    ('EQUIPMENT', 'view_reports'),
    ('EQUIPMENT', 'view_screen'),
    ('EQUIPMENT', 'view_stock'),
    ('OBSERVER', 'view_advice'),
    ('OBSERVER', 'view_alerts'),
    ('OBSERVER', 'view_devices'),
    ('OBSERVER', 'view_readings'),
    ('OBSERVER', 'view_records'),
    ('OBSERVER', 'view_reports'),
    ('OBSERVER', 'view_screen'),
    ('OBSERVER', 'view_stock')
  )
  INSERT INTO farm.role_default_items(role_code, item_key)
  SELECT s.role_code, s.item_key FROM seed s WHERE s.role_code = ANY (new_roles);
END
$$;

-- ── 职责默认判定（含隐含读码与基础读码；公司超级管理员恒为全部项） ─────────────────────
CREATE OR REPLACE FUNCTION farm.role_allows_farm(p_role text, p_code text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (SELECT 1 FROM farm.role_definitions d WHERE d.role_code = p_role)
    AND (p_code = ANY (ARRAY['structure.station.read', 'structure.group.read', 'structure.unit.read',
                             'species.read', 'templates.read'])
      OR EXISTS (
        SELECT 1 FROM farm.permission_items i
        WHERE (p_code = ANY (i.farm_codes) OR p_code = ANY (i.farm_implied))
          AND (p_role = 'COMPANY_ADMIN' OR EXISTS (
            SELECT 1 FROM farm.role_default_items r WHERE r.role_code = p_role AND r.item_key = i.item_key))))
$$;
ALTER FUNCTION farm.role_allows_farm(text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.role_allows_farm(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.role_allows_farm(text, text) TO huahai_farm_runtime, huahai_admin_rpc_owner;

CREATE OR REPLACE FUNCTION farm.role_allows_backend(p_role text, p_code text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
  SELECT EXISTS (SELECT 1 FROM farm.role_definitions d WHERE d.role_code = p_role)
    AND (p_code = ANY (ARRAY['surface.backend.access', 'organization:read', 'station:read'])
      OR EXISTS (
        SELECT 1 FROM farm.permission_items i
        WHERE (p_code = ANY (i.backend_codes) OR p_code = ANY (i.backend_implied))
          AND (p_role = 'COMPANY_ADMIN' OR EXISTS (
            SELECT 1 FROM farm.role_default_items r WHERE r.role_code = p_role AND r.item_key = i.item_key))))
$$;
ALTER FUNCTION farm.role_allows_backend(text, text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.role_allows_backend(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.role_allows_backend(text, text) TO huahai_farm_runtime, huahai_admin_rpc_owner;

-- ── 成员职责：放宽约束 + 旧职责数据迁移 ───────────────────────────────────────────
ALTER TABLE farm.company_memberships DROP CONSTRAINT IF EXISTS company_memberships_role_code_check;
ALTER TABLE farm.company_memberships ADD CONSTRAINT company_memberships_role_code_check
  CHECK (role_code = ANY (ARRAY['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER', 'WAREHOUSE', 'EQUIPMENT',
                                'OBSERVER', 'PHOTO_MANAGER']));

DO $$
DECLARE
  org uuid;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  FOR org IN SELECT o.organization_id FROM iot.organizations o ORDER BY o.organization_id LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', org::text, true);
    UPDATE farm.company_memberships m SET role_code = 'FARMER', version = m.version + 1
    WHERE m.organization_id = org AND m.role_code = 'PHOTO_MANAGER';
    UPDATE farm.company_memberships m SET role_code = 'MANAGER', scope_mode = 'ALL_COMPANY', version = m.version + 1
    FROM farm.business_users b
    WHERE b.user_id = m.user_id AND m.organization_id = org AND m.role_code = 'COMPANY_ADMIN'
      AND NOT ((b.linked_admin_user_id IS NOT NULL AND EXISTS (
                  SELECT 1 FROM iam.company_permission_owners o
                  WHERE o.organization_id = org AND o.user_id = b.linked_admin_user_id AND o.state = 'ACTIVE'))
            OR (b.linked_admin_user_id IS NULL AND EXISTS (
                  SELECT 1 FROM farm.company_permission_owners p
                  WHERE p.organization_id = org AND p.user_id = b.user_id AND p.state = 'ACTIVE')));
    -- 已有的系统任务账号：新码补显式拒绝（不动其它授权）
    INSERT INTO farm.member_permission_overrides(organization_id, membership_id, permission_code, allowed, updated_by)
    SELECT t.organization_id, t.membership_id, c.code, false, t.actor_id
    FROM farm.runtime_task_actors t
    CROSS JOIN unnest(ARRAY['inventory.reconcile', 'iot.alerts.handle', 'repairs.report']) AS c(code)
    WHERE t.organization_id = org
    ON CONFLICT (membership_id, permission_code) DO NOTHING;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
END
$$;

-- ── 系统任务账号：新码补进显式拒绝清单（其余与原函数逐字一致；属主与授权沿用原函数） ──────────
CREATE OR REPLACE FUNCTION farm.ensure_runtime_task_actor(p_company uuid) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE a uuid; m uuid; is_new boolean:=false; grants jsonb; code text;
BEGIN
 PERFORM farm.runtime_task_session();
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-runtime-actor:'||p_company::text,0));
 IF NOT EXISTS(SELECT 1 FROM iot.organizations o WHERE o.organization_id=p_company AND o.status='ACTIVE'
  AND (EXISTS(SELECT 1 FROM farm.site_settings s WHERE s.organization_id=o.organization_id
              AND s.farm_enabled_at IS NOT NULL)
       OR EXISTS(SELECT 1 FROM farm.quality_report_jobs j WHERE j.organization_id=o.organization_id)
       OR EXISTS(SELECT 1 FROM farm.lab_extraction_jobs j WHERE j.organization_id=o.organization_id))) THEN
  RETURN NULL;
 END IF;
 SELECT t.actor_id INTO a FROM farm.runtime_task_actors t WHERE t.organization_id=p_company;
 IF a IS NOT NULL THEN
  RETURN CASE WHEN farm.runtime_task_validate(p_company,a) THEN a ELSE NULL END;
 END IF;
 IF p_company='00000000-0000-0000-0000-000000000001'::uuid THEN
  a:='91efd8a6-6c7f-5bf8-90e2-61b46ff68b5d'::uuid;
 ELSE a:=gen_random_uuid(); END IF;
 -- 仅允许明确部署的公司1 UUID；不按display_name收养用户，不接管任何关联身份。
 IF EXISTS(SELECT 1 FROM farm.business_users WHERE user_id=a) THEN
  IF p_company<>'00000000-0000-0000-0000-000000000001'::uuid
   OR EXISTS(SELECT 1 FROM farm.business_users WHERE user_id=a AND linked_admin_user_id IS NOT NULL)
   OR EXISTS(SELECT 1 FROM farm.wechat_identities WHERE user_id=a)
   OR EXISTS(SELECT 1 FROM farm.app_sessions WHERE user_id=a)
   OR EXISTS(SELECT 1 FROM farm.company_memberships WHERE user_id=a AND organization_id<>p_company) THEN
   RAISE EXCEPTION 'HUAI_REASON:RUNTIME_TASK_ACTOR_CONFLICT';
  END IF;
  SELECT membership_id INTO m FROM farm.company_memberships WHERE organization_id=p_company AND user_id=a;
  IF m IS NULL THEN RETURN NULL; END IF;
 ELSE
  INSERT INTO farm.business_users(user_id,display_name) VALUES(a,'系统任务');
  INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
   VALUES(p_company,a,'FARMER','ALL_COMPANY') RETURNING membership_id INTO m;
  is_new:=true;
 END IF;
 INSERT INTO farm.runtime_task_actors(organization_id,actor_id,membership_id) VALUES(p_company,a,m);
 IF is_new THEN
  -- 固定最少功能；显式拒绝当前FARMER其它功能，后续ensure不重写任何现有授权。
  FOREACH code IN ARRAY ARRAY['allocations.create','collection.control_pause','collection.control_reconfirm','collection.correct','collection.deploy','collection.read','collection.register','collection.review','collection.transfer','collection.void','company.directory.read','counting.create','counting.read','documents.create','documents.read','formulas.configure','inventory.issue','inventory.purchase','inventory.read','inventory.reconcile','inventory.return','inventory.transfer','iot.advice.read','iot.alert_baselines.confirm','iot.alert_baselines.edit','iot.alert_baselines.read','iot.alert_imports.edit','iot.alert_imports.read','iot.alert_points.configure','iot.alert_points.read','iot.alert_rules.activate','iot.alert_rules.edit','iot.alert_rules.read','iot.alert_simulations.read','iot.alert_simulations.run','iot.alerts.configure','iot.alerts.handle','iot.alerts.read','iot.alerts.species_configure','iot.alerts.standard_configure','iot.knowledge.read','iot.telemetry.read','iot.weather.configure','iot.weather.read','lab.edit','lab.external_configure','members.read','overview.configure','photos.correct','photos.manage_unarchived','photos.read','photos.rearchive','photos.submit','photos.void','pond_maps.analyze','pond_maps.correct_code','pond_maps.resolve','pond_maps.upload','repairs.report','production.close_cycle','production.feed','production.harvest','production.mortality','production.observation','production.read','production.stock','production.supplement','production.transfer','records.correct','records.review','records.void','report_standards.configure','report_standards.read','reports.download','reports.generate','species.create','species.read','species.update','structure.group.create','structure.group.read','structure.group.update','structure.station.configure','structure.station.read','structure.unit.create','structure.unit.geometry','structure.unit.move_group','structure.unit.point_binding','structure.unit.read','structure.unit.update','templates.create','templates.publish','templates.read'] LOOP
   INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
   VALUES(p_company,m,code,code=ANY(ARRAY['iot.alerts.read','iot.telemetry.read','iot.alerts.configure',
     'lab.edit','iot.weather.configure','iot.weather.read']),a);
  END LOOP;
  SELECT jsonb_object_agg(permission_code,allowed) INTO grants FROM farm.member_permission_overrides
   WHERE membership_id=m;
  INSERT INTO farm.member_permission_audits(organization_id,membership_id,actor_id,member_version,
    previous_grants,new_grants) VALUES(p_company,m,a,1,'{}'::jsonb,grants);
 END IF;
 RETURN CASE WHEN farm.runtime_task_validate(p_company,a) THEN a ELSE NULL END;
END $$;

-- ── 后台目录：审计与后台任务改为平台专属 ─────────────────────────────────────────
UPDATE iam.function_permission_catalog SET platform_only = true
WHERE permission_code = ANY (ARRAY['audit:read', 'audit:export', 'admin_job:read', 'admin_job:create']);

COMMIT;
