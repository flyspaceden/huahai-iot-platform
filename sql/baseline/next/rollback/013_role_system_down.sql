-- 回退 013_role_system：删职责判定函数与 4 张职责表、恢复成员职责约束为原 4 码、原样恢复
-- farm.ensure_runtime_task_actor、删 013 给系统任务账号补的三条新码拒绝、把审计与后台任务恢复为非平台专属。
-- 已有成员用了新职责（TECHNICIAN / WAREHOUSE / EQUIPMENT / OBSERVER）时拒绝回退
-- （HUAI_REASON:ROLE_SYSTEM_ROLLBACK_BLOCKED）：先由人决定这些人改回哪个旧职责，不在回退里悄悄改人。
-- 不还原 013 的职责数据迁移（PHOTO_MANAGER → FARMER、无任命的 COMPANY_ADMIN → MANAGER）：这些人在旧职责下照常可用。
-- 职责默认变更记录（farm.role_default_events）随表删除。可重复执行。
BEGIN;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM farm.company_memberships m
             WHERE m.role_code = ANY (ARRAY['TECHNICIAN', 'WAREHOUSE', 'EQUIPMENT', 'OBSERVER'])) THEN
    RAISE EXCEPTION 'HUAI_REASON:ROLE_SYSTEM_ROLLBACK_BLOCKED';
  END IF;
END
$$;

DROP FUNCTION IF EXISTS farm.role_allows_farm(text, text);
DROP FUNCTION IF EXISTS farm.role_allows_backend(text, text);
DROP TABLE IF EXISTS farm.role_default_events;
DROP FUNCTION IF EXISTS farm.role_default_events_append_only();
DROP TABLE IF EXISTS farm.role_default_items;
DROP TABLE IF EXISTS farm.permission_items;
DROP TABLE IF EXISTS farm.role_definitions;

ALTER TABLE farm.company_memberships DROP CONSTRAINT IF EXISTS company_memberships_role_code_check;
ALTER TABLE farm.company_memberships ADD CONSTRAINT company_memberships_role_code_check
  CHECK (role_code = ANY (ARRAY['FARMER'::text, 'MANAGER'::text, 'COMPANY_ADMIN'::text, 'PHOTO_MANAGER'::text]));

-- 原样恢复 013 之前的 farm.ensure_runtime_task_actor（函数体与 search_path 与原库逐字一致；属主与授权未改动）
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
  FOREACH code IN ARRAY ARRAY['allocations.create','collection.control_pause','collection.control_reconfirm','collection.correct','collection.deploy','collection.read','collection.register','collection.review','collection.transfer','collection.void','company.directory.read','counting.create','counting.read','documents.create','documents.read','formulas.configure','inventory.issue','inventory.purchase','inventory.read','inventory.return','inventory.transfer','iot.advice.read','iot.alert_baselines.confirm','iot.alert_baselines.edit','iot.alert_baselines.read','iot.alert_imports.edit','iot.alert_imports.read','iot.alert_points.configure','iot.alert_points.read','iot.alert_rules.activate','iot.alert_rules.edit','iot.alert_rules.read','iot.alert_simulations.read','iot.alert_simulations.run','iot.alerts.configure','iot.alerts.read','iot.alerts.species_configure','iot.alerts.standard_configure','iot.knowledge.read','iot.telemetry.read','iot.weather.configure','iot.weather.read','lab.edit','lab.external_configure','members.read','overview.configure','photos.correct','photos.manage_unarchived','photos.read','photos.rearchive','photos.submit','photos.void','pond_maps.analyze','pond_maps.correct_code','pond_maps.resolve','pond_maps.upload','production.close_cycle','production.feed','production.harvest','production.mortality','production.observation','production.read','production.stock','production.supplement','production.transfer','records.correct','records.review','records.void','report_standards.configure','report_standards.read','reports.download','reports.generate','species.create','species.read','species.update','structure.group.create','structure.group.read','structure.group.update','structure.station.configure','structure.station.read','structure.unit.create','structure.unit.geometry','structure.unit.move_group','structure.unit.point_binding','structure.unit.read','structure.unit.update','templates.create','templates.publish','templates.read'] LOOP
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

DO $$
DECLARE
  org uuid;
  previous_company text := current_setting('farm.organization_id', true);
BEGIN
  FOR org IN SELECT o.organization_id FROM iot.organizations o ORDER BY o.organization_id LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', org::text, true);
    DELETE FROM farm.member_permission_overrides p
    USING farm.runtime_task_actors t
    WHERE t.organization_id = org AND p.organization_id = org AND p.membership_id = t.membership_id
      AND p.allowed = false
      AND p.permission_code = ANY (ARRAY['inventory.reconcile', 'iot.alerts.handle', 'repairs.report']);
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
END
$$;

UPDATE iam.function_permission_catalog SET platform_only = false
WHERE permission_code = ANY (ARRAY['audit:read', 'audit:export', 'admin_job:read', 'admin_job:create']);

COMMIT;
