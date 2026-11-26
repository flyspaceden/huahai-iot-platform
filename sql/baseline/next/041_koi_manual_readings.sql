-- 041：锦鲤通道第 5 步——手工水质填数（设计见 docs/plans/KOI_CHANNEL_DESIGN_20261125.md，
--   计划见 docs/plans/KOI_CHANNEL_PHASE1_PLAN_20261126.md Task 5）。
--   farm.koi_manual_readings：鱼池的试剂读数（KH / GH / 余氯 / 氨氮 / 亚硝酸盐 / 硝酸盐），只追加、只作废不删除；
--     开行级安全、按公司隔离（同 005 farm.alert_items 的 company_boundary），运行账号只给 SELECT / INSERT / UPDATE（不给 DELETE）。
--   权限清单新项 koi_water“填手工水质（锦鲤）”（农事码 koi.water.submit，第 2 类日常、d 层）：
--     farm.permission_items 镜像与 src/huahai_iot_farm/permission_items.py 一致（每次执行都对齐，只增改不删，同 013）；
--     职责默认只在这一项第一次建立时写入：公司超级管理员、场长、技术员、养殖员，并把这四个职责的版本 +1
--     （平台“职责设置”里打开着的旧表单再保存会提示版本冲突，不会悄悄把这一项去掉）；之后由平台维护，重复执行不覆盖。
--   farm.ensure_runtime_task_actor：取 013 的定义原样复制，只在显式拒绝清单末尾加 koi.water.submit
--     （系统任务账号是 FARMER 职责，新默认项不能落到它身上）；已有的系统任务账号同样补这一条拒绝（不动其它授权）。
--     该函数属主、search_path、授权沿用原函数。
-- 不涉及历史投影函数指纹契约（以上对象都不在 sql/postgresql/farm/150*、159*、160* 的契约清单内）。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/041_koi_manual_readings_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 手工水质读数 ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_manual_readings (
    reading_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    unit_id uuid NOT NULL,
    indicator text NOT NULL
      CONSTRAINT koi_manual_readings_indicator_check
      CHECK (indicator = ANY (ARRAY['tan', 'nitrite', 'nitrate', 'kh', 'gh', 'chlorine'])),
    value numeric NOT NULL,
    measured_at timestamptz NOT NULL,
    recorded_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    voided_at timestamptz,
    voided_by uuid REFERENCES farm.business_users(user_id),
    FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT koi_manual_readings_void_check CHECK ((voided_at IS NULL) = (voided_by IS NULL))
);
COMMENT ON TABLE farm.koi_manual_readings IS '锦鲤鱼池手工水质读数（试剂测得；只作废不删除）';
CREATE INDEX IF NOT EXISTS koi_manual_readings_unit_indicator_idx
    ON farm.koi_manual_readings (organization_id, unit_id, indicator, measured_at DESC);

ALTER TABLE farm.koi_manual_readings OWNER TO huahai_owner;
ALTER TABLE farm.koi_manual_readings ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.koi_manual_readings FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.koi_manual_readings;
CREATE POLICY company_boundary ON farm.koi_manual_readings
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
REVOKE ALL ON farm.koi_manual_readings FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.koi_manual_readings TO huahai_farm_runtime;

-- ── 权限清单：填手工水质 ──────────────────────────────────────────────────────────
DO $$
DECLARE fresh boolean;
BEGIN
  fresh := NOT EXISTS (SELECT 1 FROM farm.permission_items WHERE item_key = 'koi_water');
  -- 清单镜像：由 permission_items.py 生成（每次执行都与代码对齐）
  INSERT INTO farm.permission_items(item_key, category, label, tier, farm_codes, backend_codes, farm_implied, backend_implied)
  VALUES ('koi_water', 2, '填手工水质（锦鲤）', 'd', ARRAY['koi.water.submit']::text[], '{}'::text[], '{}'::text[], '{}'::text[])
  ON CONFLICT (item_key) DO UPDATE SET category = EXCLUDED.category, label = EXCLUDED.label, tier = EXCLUDED.tier,
    farm_codes = EXCLUDED.farm_codes, backend_codes = EXCLUDED.backend_codes,
    farm_implied = EXCLUDED.farm_implied, backend_implied = EXCLUDED.backend_implied;
  -- 职责默认：只在这一项第一次建立时写，之后由平台“职责设置”维护
  IF fresh THEN
    INSERT INTO farm.role_default_items(role_code, item_key)
    SELECT d.role_code, 'koi_water' FROM farm.role_definitions d
    WHERE d.role_code = ANY (ARRAY['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER'])
    ON CONFLICT DO NOTHING;
    UPDATE farm.role_definitions SET version = version + 1
    WHERE role_code = ANY (ARRAY['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER']);
  END IF;
END
$$;

-- ── 已有的系统任务账号：新码补显式拒绝（不动其它授权；成员调整表 FORCE RLS，逐公司写，同 013） ──────────
DO $$
DECLARE
  org uuid;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  FOR org IN SELECT o.organization_id FROM iot.organizations o ORDER BY o.organization_id LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', org::text, true);
    INSERT INTO farm.member_permission_overrides(organization_id, membership_id, permission_code, allowed, updated_by)
    SELECT t.organization_id, t.membership_id, 'koi.water.submit', false, t.actor_id
    FROM farm.runtime_task_actors t
    WHERE t.organization_id = org
    ON CONFLICT (membership_id, permission_code) DO NOTHING;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
END
$$;

-- ── 系统任务账号：新码补进显式拒绝清单（013 定义原样复制，只多 koi.water.submit；属主与授权沿用原函数） ──────────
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
  FOREACH code IN ARRAY ARRAY['allocations.create','collection.control_pause','collection.control_reconfirm','collection.correct','collection.deploy','collection.read','collection.register','collection.review','collection.transfer','collection.void','company.directory.read','counting.create','counting.read','documents.create','documents.read','formulas.configure','inventory.issue','inventory.purchase','inventory.read','inventory.reconcile','inventory.return','inventory.transfer','iot.advice.read','iot.alert_baselines.confirm','iot.alert_baselines.edit','iot.alert_baselines.read','iot.alert_imports.edit','iot.alert_imports.read','iot.alert_points.configure','iot.alert_points.read','iot.alert_rules.activate','iot.alert_rules.edit','iot.alert_rules.read','iot.alert_simulations.read','iot.alert_simulations.run','iot.alerts.configure','iot.alerts.handle','iot.alerts.read','iot.alerts.species_configure','iot.alerts.standard_configure','iot.knowledge.read','iot.telemetry.read','iot.weather.configure','iot.weather.read','lab.edit','lab.external_configure','members.read','overview.configure','photos.correct','photos.manage_unarchived','photos.read','photos.rearchive','photos.submit','photos.void','pond_maps.analyze','pond_maps.correct_code','pond_maps.resolve','pond_maps.upload','repairs.report','production.close_cycle','production.feed','production.harvest','production.mortality','production.observation','production.read','production.stock','production.supplement','production.transfer','records.correct','records.review','records.void','report_standards.configure','report_standards.read','reports.download','reports.generate','species.create','species.read','species.update','structure.group.create','structure.group.read','structure.group.update','structure.station.configure','structure.station.read','structure.unit.create','structure.unit.geometry','structure.unit.move_group','structure.unit.point_binding','structure.unit.read','structure.unit.update','templates.create','templates.publish','templates.read','koi.water.submit'] LOOP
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

COMMIT;
