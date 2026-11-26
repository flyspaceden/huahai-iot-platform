-- 044：锦鲤通道第 2 步（我的鱼）Task 1——鱼档案四张表与“管理鱼档案（锦鲤）”权限
--   （设计见 docs/plans/KOI_CHANNEL_DESIGN_20261125.md，计划见 .superpowers/sdd/KOI_CHANNEL_PHASE2_PLAN_20261126/）。
--   farm.koi_fish：一条鱼的档案（编号、品种、出生年份、性别、来源、繁殖场、备注、当前鱼池、在养/离场状态）。
--     编号去首尾空格后 1–32 字，同公司内不分大小写唯一；软删除（deleted_at / deleted_by），已删除的鱼不占编号
--     （部分唯一索引 WHERE deleted_at IS NULL）；数据不物理删除。
--   farm.koi_fish_events：换池与状态变化的流水，只增不改。
--   farm.koi_fish_shows：参赛记录，只作废不删除。
--   farm.koi_fish_photos：鱼的照片（原图 + 可选小图，拍照时所在鱼池快照、体长），只作废不删除；照片文件不删。
--     四张表都开行级安全并强制（FORCE）、按公司隔离（同 041 的 company_boundary）；收回 PUBLIC；
--     运行账号只给 SELECT / INSERT 和按列的 UPDATE（同 043 的做法，不给整表 UPDATE、不给 DELETE）。
--   权限清单新项 koi_fish“管理鱼档案（锦鲤）”（农事码 koi.fish.manage，第 2 类日常、d 层）：
--     farm.permission_items 镜像与 src/huahai_iot_farm/permission_items.py 一致（每次执行都对齐，只增改不删，同 041）；
--     职责默认只在这一项第一次建立时写入：公司超级管理员、场长、技术员、养殖员，并把这四个职责的版本 +1
--     （平台“职责设置”里打开着的旧表单再保存会提示版本冲突，不会悄悄把这一项去掉）；之后由平台维护，重复执行不覆盖。
--   farm.ensure_runtime_task_actor：取 041 的定义原样复制，只在显式拒绝清单末尾加 koi.fish.manage
--     （系统任务账号是 FARMER 职责，新默认项不能落到它身上）；已有的系统任务账号同样补这一条拒绝（不动其它授权）。
--     该函数属主、search_path、授权沿用原函数。
-- 不涉及历史投影函数指纹契约（以上对象都不在 sql/postgresql/farm/150*、159*、160* 的契约清单内）。
-- 只加不删已有数据，可重复执行。回退：sql/baseline/next/rollback/044_koi_fish_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- ── 鱼档案 ───────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_fish (
    fish_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    code text NOT NULL
      CONSTRAINT koi_fish_code_check CHECK (code = btrim(code) AND char_length(code) BETWEEN 1 AND 32),
    variety text NOT NULL,
    birth_year smallint
      CONSTRAINT koi_fish_birth_year_check CHECK (birth_year BETWEEN 1980 AND 2100),
    sex text
      CONSTRAINT koi_fish_sex_check CHECK (sex = ANY (ARRAY['MALE', 'FEMALE'])),
    origin text
      CONSTRAINT koi_fish_origin_check CHECK (origin = ANY (ARRAY['SELF_BRED', 'PURCHASED'])),
    breeder text
      CONSTRAINT koi_fish_breeder_check CHECK (char_length(breeder) <= 60),
    note text
      CONSTRAINT koi_fish_note_check CHECK (char_length(note) <= 200),
    unit_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'KEEPING'
      CONSTRAINT koi_fish_status_check CHECK (status = ANY (ARRAY['KEEPING', 'SOLD', 'CULLED', 'DEAD'])),
    status_date date,
    version integer NOT NULL DEFAULT 1,
    deleted_at timestamptz,
    deleted_by uuid REFERENCES farm.business_users(user_id),
    created_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (organization_id, fish_id),
    FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT koi_fish_status_date_check CHECK ((status = 'KEEPING') = (status_date IS NULL)),
    CONSTRAINT koi_fish_deleted_check CHECK ((deleted_at IS NULL) = (deleted_by IS NULL))
);
COMMENT ON TABLE farm.koi_fish IS '锦鲤鱼档案（软删除：数据保留，已删除的鱼不占编号）';
CREATE UNIQUE INDEX IF NOT EXISTS koi_fish_code_key
    ON farm.koi_fish (organization_id, lower(code)) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS koi_fish_unit_idx ON farm.koi_fish (organization_id, unit_id);
CREATE INDEX IF NOT EXISTS koi_fish_status_idx ON farm.koi_fish (organization_id, status);

-- ── 换池与状态流水（只增不改） ───────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_fish_events (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    fish_id uuid NOT NULL,
    kind text NOT NULL
      CONSTRAINT koi_fish_events_kind_check CHECK (kind = ANY (ARRAY['MOVE', 'STATUS'])),
    from_value text,
    to_value text NOT NULL,
    effective_date date NOT NULL,
    recorded_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (organization_id, fish_id) REFERENCES farm.koi_fish(organization_id, fish_id)
);
COMMENT ON TABLE farm.koi_fish_events IS '锦鲤换池与状态变化流水（MOVE 存鱼池 unit_id 文本，STATUS 存状态代码；只增不改）';
CREATE INDEX IF NOT EXISTS koi_fish_events_fish_idx
    ON farm.koi_fish_events (organization_id, fish_id, recorded_at);

-- ── 参赛记录（只作废不删除） ─────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_fish_shows (
    show_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    fish_id uuid NOT NULL,
    show_name text NOT NULL
      CONSTRAINT koi_fish_shows_name_check CHECK (char_length(show_name) BETWEEN 1 AND 60),
    show_year smallint NOT NULL
      CONSTRAINT koi_fish_shows_year_check CHECK (show_year BETWEEN 1980 AND 2100),
    class_name text
      CONSTRAINT koi_fish_shows_class_check CHECK (char_length(class_name) <= 40),
    -- placing 是 SQL 保留字（overlay(... PLACING ...)），列名必须加双引号；业务 SQL 里同样写 "placing"
    "placing" text NOT NULL
      CONSTRAINT koi_fish_shows_placing_check CHECK (char_length("placing") BETWEEN 1 AND 40),
    recorded_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    voided_at timestamptz,
    voided_by uuid REFERENCES farm.business_users(user_id),
    FOREIGN KEY (organization_id, fish_id) REFERENCES farm.koi_fish(organization_id, fish_id),
    CONSTRAINT koi_fish_shows_void_check CHECK ((voided_at IS NULL) = (voided_by IS NULL))
);
COMMENT ON TABLE farm.koi_fish_shows IS '锦鲤参赛记录（只作废不删除）';
CREATE INDEX IF NOT EXISTS koi_fish_shows_fish_idx ON farm.koi_fish_shows (organization_id, fish_id);

-- ── 鱼的照片（只作废不删除；照片文件不删） ───────────────────────────────────────
CREATE TABLE IF NOT EXISTS farm.koi_fish_photos (
    photo_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
    fish_id uuid NOT NULL,
    asset_id uuid NOT NULL,
    thumb_asset_id uuid,
    unit_id uuid NOT NULL,
    taken_at timestamptz NOT NULL,
    time_source text NOT NULL
      CONSTRAINT koi_fish_photos_time_source_check CHECK (time_source = ANY (ARRAY['DEVICE', 'USER_REPORTED'])),
    length_cm numeric(4,1)
      CONSTRAINT koi_fish_photos_length_check CHECK (length_cm BETWEEN 1.0 AND 150.0),
    recorded_by uuid NOT NULL REFERENCES farm.business_users(user_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    voided_at timestamptz,
    voided_by uuid REFERENCES farm.business_users(user_id),
    UNIQUE (organization_id, asset_id),
    FOREIGN KEY (organization_id, fish_id) REFERENCES farm.koi_fish(organization_id, fish_id),
    FOREIGN KEY (organization_id, asset_id) REFERENCES farm.media_assets(organization_id, asset_id),
    FOREIGN KEY (organization_id, thumb_asset_id) REFERENCES farm.media_assets(organization_id, asset_id),
    FOREIGN KEY (organization_id, unit_id) REFERENCES farm.production_units(organization_id, unit_id),
    CONSTRAINT koi_fish_photos_void_check CHECK ((voided_at IS NULL) = (voided_by IS NULL))
);
COMMENT ON TABLE farm.koi_fish_photos IS '锦鲤照片（原图与小图；拍照时所在鱼池快照；只作废不删除）';
CREATE INDEX IF NOT EXISTS koi_fish_photos_fish_idx
    ON farm.koi_fish_photos (organization_id, fish_id, taken_at);
-- 下载授权按小图编号反查照片（media._asset_access 的鱼照片分支）
CREATE INDEX IF NOT EXISTS koi_fish_photos_thumb_idx
    ON farm.koi_fish_photos (organization_id, thumb_asset_id);

-- ── 属主、行级安全、授权（四张表同一口径） ───────────────────────────────────────
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['koi_fish', 'koi_fish_events', 'koi_fish_shows', 'koi_fish_photos'] LOOP
    EXECUTE format('ALTER TABLE farm.%I OWNER TO huahai_owner', t);
    EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS company_boundary ON farm.%I', t);
    EXECUTE format('CREATE POLICY company_boundary ON farm.%I '
                   'USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company())', t);
    EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC', t);
    -- 先收回整表 UPDATE / DELETE 等（重复执行时保证只剩下面列出的授权）
    EXECUTE format('REVOKE ALL ON farm.%I FROM huahai_farm_runtime', t);
    EXECUTE format('GRANT SELECT, INSERT ON farm.%I TO huahai_farm_runtime', t);
  END LOOP;
END
$$;
GRANT UPDATE (code, variety, birth_year, sex, origin, breeder, note, unit_id, status, status_date, version,
              deleted_at, deleted_by)
    ON farm.koi_fish TO huahai_farm_runtime;
GRANT UPDATE (voided_at, voided_by) ON farm.koi_fish_shows TO huahai_farm_runtime;
GRANT UPDATE (length_cm, voided_at, voided_by) ON farm.koi_fish_photos TO huahai_farm_runtime;

-- ── 权限清单：管理鱼档案 ──────────────────────────────────────────────────────────
DO $$
DECLARE fresh boolean;
BEGIN
  fresh := NOT EXISTS (SELECT 1 FROM farm.permission_items WHERE item_key = 'koi_fish');
  -- 清单镜像：由 permission_items.py 生成（每次执行都与代码对齐）
  INSERT INTO farm.permission_items(item_key, category, label, tier, farm_codes, backend_codes, farm_implied, backend_implied)
  VALUES ('koi_fish', 2, '管理鱼档案（锦鲤）', 'd', ARRAY['koi.fish.manage']::text[], '{}'::text[], '{}'::text[], '{}'::text[])
  ON CONFLICT (item_key) DO UPDATE SET category = EXCLUDED.category, label = EXCLUDED.label, tier = EXCLUDED.tier,
    farm_codes = EXCLUDED.farm_codes, backend_codes = EXCLUDED.backend_codes,
    farm_implied = EXCLUDED.farm_implied, backend_implied = EXCLUDED.backend_implied;
  -- 职责默认：只在这一项第一次建立时写，之后由平台“职责设置”维护
  IF fresh THEN
    INSERT INTO farm.role_default_items(role_code, item_key)
    SELECT d.role_code, 'koi_fish' FROM farm.role_definitions d
    WHERE d.role_code = ANY (ARRAY['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER'])
    ON CONFLICT DO NOTHING;
    UPDATE farm.role_definitions SET version = version + 1
    WHERE role_code = ANY (ARRAY['COMPANY_ADMIN', 'MANAGER', 'TECHNICIAN', 'FARMER']);
  END IF;
END
$$;

-- ── 已有的系统任务账号：新码补显式拒绝（不动其它授权；成员调整表 FORCE RLS，逐公司写，同 041） ──────────
DO $$
DECLARE
  org uuid;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  FOR org IN SELECT o.organization_id FROM iot.organizations o ORDER BY o.organization_id LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', org::text, true);
    INSERT INTO farm.member_permission_overrides(organization_id, membership_id, permission_code, allowed, updated_by)
    SELECT t.organization_id, t.membership_id, 'koi.fish.manage', false, t.actor_id
    FROM farm.runtime_task_actors t
    WHERE t.organization_id = org
    ON CONFLICT (membership_id, permission_code) DO NOTHING;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
END
$$;

-- ── 系统任务账号：新码补进显式拒绝清单（041 定义原样复制，只多 koi.fish.manage；属主与授权沿用原函数） ──────────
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
  FOREACH code IN ARRAY ARRAY['allocations.create','collection.control_pause','collection.control_reconfirm','collection.correct','collection.deploy','collection.read','collection.register','collection.review','collection.transfer','collection.void','company.directory.read','counting.create','counting.read','documents.create','documents.read','formulas.configure','inventory.issue','inventory.purchase','inventory.read','inventory.reconcile','inventory.return','inventory.transfer','iot.advice.read','iot.alert_baselines.confirm','iot.alert_baselines.edit','iot.alert_baselines.read','iot.alert_imports.edit','iot.alert_imports.read','iot.alert_points.configure','iot.alert_points.read','iot.alert_rules.activate','iot.alert_rules.edit','iot.alert_rules.read','iot.alert_simulations.read','iot.alert_simulations.run','iot.alerts.configure','iot.alerts.handle','iot.alerts.read','iot.alerts.species_configure','iot.alerts.standard_configure','iot.knowledge.read','iot.telemetry.read','iot.weather.configure','iot.weather.read','lab.edit','lab.external_configure','members.read','overview.configure','photos.correct','photos.manage_unarchived','photos.read','photos.rearchive','photos.submit','photos.void','pond_maps.analyze','pond_maps.correct_code','pond_maps.resolve','pond_maps.upload','repairs.report','production.close_cycle','production.feed','production.harvest','production.mortality','production.observation','production.read','production.stock','production.supplement','production.transfer','records.correct','records.review','records.void','report_standards.configure','report_standards.read','reports.download','reports.generate','species.create','species.read','species.update','structure.group.create','structure.group.read','structure.group.update','structure.station.configure','structure.station.read','structure.unit.create','structure.unit.geometry','structure.unit.move_group','structure.unit.point_binding','structure.unit.read','structure.unit.update','templates.create','templates.publish','templates.read','koi.water.submit','koi.fish.manage'] LOOP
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
