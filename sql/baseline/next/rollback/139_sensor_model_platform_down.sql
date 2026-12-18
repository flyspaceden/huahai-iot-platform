-- 回退 139：已有函数换回原文，删平台名单、登记和它们的函数。各公司名下已复制的型号留着，在用的探头不受影响。
-- 先把后台和农事接口切回不依赖 139 的版本。回退后设备员又能发布型号；
--   公司查复制来的型号又会带出来源公司的证据和样例，回退前先想好。
-- 拒绝执行的情形：145、143、141、140 还在；执行角色看不全数据；名单或登记里还有记录（回退会一并删掉。确认不要时先导出备份，
--   再停掉名单表的触发器、清空两张表，然后执行本文件）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 后面的迁移还要用平台型号名单和这里的函数：它们还在就先退它们，不然它们的功能会跟着坏
DO $later$
DECLARE still text;
BEGIN
  SELECT string_agg(number, '、' ORDER BY number DESC) INTO still FROM (VALUES
    ('145', to_regprocedure('farm.base_box_refuses(uuid,jsonb)') IS NOT NULL),
    ('143', to_regprocedure('farm.collection_box_configuration_gap(uuid)') IS NOT NULL),
    ('141', to_regprocedure('admin_rpc.platform_gateway_versions()') IS NOT NULL),
    ('140', to_regclass('farm.alert_weather_auto_points') IS NOT NULL)) AS later(number, there) WHERE there;
  IF still IS NOT NULL THEN
    RAISE EXCEPTION '139 回退被拒绝：% 还在，按编号从大到小先退。145 退不了，139 就不能退', still USING ERRCODE = '55000'; END IF;
END $later$;

DO $$
DECLARE models bigint := 0; requests bigint := 0;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '139 回退被拒绝：执行角色必须是超级用户或带 BYPASSRLS（两张表强制行级安全，看不全会误判）'; END IF;
  IF to_regclass('iot.sensor_template_platform') IS NULL THEN RETURN; END IF;
  LOCK TABLE iot.sensor_template_platform, iot.sensor_model_requests IN ACCESS EXCLUSIVE MODE;
  SELECT count(*) INTO models FROM iot.sensor_template_platform;
  SELECT count(*) INTO requests FROM iot.sensor_model_requests;
  IF models + requests > 0 THEN
    RAISE EXCEPTION '139 回退被拒绝：还有平台型号 % 个、登记 % 条', models, requests; END IF;
END $$;

DO $patch$
DECLARE
 guard_old constant text := $old$actor := iam.require_capability('sensor.update');$old$;
 guard_new constant text := guard_old || $new$
  PERFORM admin_rpc.require_platform_admin(actor);$new$;
 edits constant text[][] := ARRAY[
  ['admin_rpc.sensor_template_draft_create(jsonb,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_template_draft_update(uuid,bigint,jsonb,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_template_draft_discard(uuid,bigint,boolean,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_template_draft_publish(uuid,bigint,boolean,jsonb,text,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_document_upload(jsonb,bytea,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_document_batch_create(jsonb,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_document_batch_extraction_enqueue(uuid,bigint,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_extraction_enqueue(uuid,bigint,text,text,uuid)', guard_old, guard_new],
  ['admin_rpc.sensor_extraction_enqueue_profiled(uuid,bigint,text,text,uuid,text,text,text)', guard_old, guard_new],
  ['admin_rpc.sensor_template_validate(uuid,text,bigint,jsonb,text)',
$old$  IF NOT FOUND THEN RETURN false; END IF;
  RETURN stored.template_hash = candidate_digest
     AND stored.canonical_template = candidate;$old$,
$new$  IF stored.template_hash = candidate_digest AND stored.canonical_template = candidate THEN RETURN true; END IF;
  IF NOT EXISTS (SELECT 1 FROM iot.sensor_template_platform p
      WHERE p.template_id = target_template AND p.version = target_version AND p.status = 'LISTED'
        AND p.template_hash = candidate_digest AND p.canonical_template = candidate) THEN RETURN false; END IF;
  IF stored.template_id IS NOT NULL THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_PLATFORM_CONFLICT'; END IF;
  RETURN true;$new$],
  ['admin_rpc.sensor_configuration_save_pond_core_097(uuid,bigint,text,text,text,text,uuid)',
$old$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
$old$,
$new$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
 PERFORM admin_rpc.sensor_template_adopt((farm.pond_configuration_identity(target,
  current_setting('huai.pond_config_unit',true)::uuid)->>'organization_id')::uuid,body->'devices');
$new$],
  -- 不带塘号的旧保存入口：核对函数放行了平台型号，这里也要复制
  ['admin_rpc.sensor_configuration_save_pre_collection_066(uuid,bigint,text,text,text,text,uuid)',
$old$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
$old$,
$new$ ) THEN RAISE EXCEPTION 'HUAI_REASON:TEMPLATE_VERSION_MUTATED'; END IF;
 PERFORM admin_rpc.sensor_template_adopt(
  (SELECT s.organization_id FROM iot.stations s WHERE s.station_id=gateway.station_id),body->'devices');
$new$],
  ['admin_rpc.sensor_initial_create(jsonb,text,text,uuid)',
$old$ SELECT * INTO template_value FROM iot.sensor_template_versions WHERE$old$,
$new$ IF NOT EXISTS(SELECT 1 FROM iot.sensor_template_versions v WHERE v.organization_id=(identity->>'organization_id')::uuid
  AND v.template_id=body->>'template_id' AND v.version=(body->>'template_version')::bigint) THEN
  PERFORM admin_rpc.sensor_template_adopt((identity->>'organization_id')::uuid,
   (SELECT jsonb_agg(jsonb_build_object('template',p.canonical_template)) FROM iot.sensor_template_platform p
    WHERE p.template_id=body->>'template_id' AND p.version=(body->>'template_version')::bigint AND p.status='LISTED'));
 END IF;
 SELECT * INTO template_value FROM iot.sensor_template_versions WHERE$new$],
  ['admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
$old$'manufacturer',v.manufacturer,$old$,
$new$'manufacturer',v.manufacturer,'display_name',v.display_name,
  'use_kind',v.use_kind,'factory_address',v.factory_address,'address_profile',v.address_profile,'platform',v.platform,$new$],
  ['admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)',
$old$FROM iot.sensor_template_versions WHERE organization_id=(identity->>'organization_id')::uuid ORDER BY$old$,
$new$FROM admin_rpc.sensor_template_choices((identity->>'organization_id')::uuid) ORDER BY$new$],
  -- 从别家复制来的型号：证据和样例里有对方的盒子编号、现场原始帧，只给平台人员看
  ['admin_rpc.sensor_template_version_json(uuid,text,bigint)',
$old$    'published_at', version_row.published_at
  )
$old$,
$new$    'published_at', version_row.published_at
  ) - CASE WHEN EXISTS (SELECT 1 FROM iot.sensor_template_platform p
      WHERE p.template_id = version_row.template_id AND p.version = version_row.version
        AND p.source_draft_id = version_row.source_draft_id
        AND p.source_organization_id <> version_row.organization_id)
    AND NOT admin_rpc.is_platform_admin(iam.require_capability('sensor.read'))
    THEN ARRAY['evidence', 'sample_frames', 'source_draft_id', 'published_by'] ELSE ARRAY[]::text[] END
$new$],
  ['admin_rpc.sensor_template_catalog_summary(uuid)',
$old$        'organization_id', organization_id,
        'manufacturer', manufacturer,
        'model_name', model_name,
        'template', canonical_template
      ) ORDER BY template_id, version DESC)
      FROM iot.sensor_template_versions
      WHERE organization_id = target_organization
$old$,
$new$        'organization_id', target_organization,
        'manufacturer', manufacturer,
        'model_name', model_name,
        'template', canonical_template,
        'display_name', display_name, 'use_kind', use_kind, 'factory_address', factory_address,
        'address_profile', address_profile, 'platform', platform
      ) ORDER BY template_id, version DESC)
      FROM admin_rpc.sensor_template_choices(target_organization)
$new$],
  ['admin_rpc.sensor_template_catalog_summary(uuid)',
$old$        'status', status
      ) ORDER BY created_at DESC, draft_id)
$old$,
$new$        'status', status, 'created_at', created_at
      ) ORDER BY created_at DESC, draft_id)
$new$]];
 edit text[]; target regprocedure; definition text; old_count int; new_count int;
BEGIN
 FOREACH edit SLICE 1 IN ARRAY edits LOOP
  target := to_regprocedure(edit[1]);
  IF target IS NULL THEN RAISE EXCEPTION '139 回退被拒绝：找不到函数 %', edit[1]; END IF;
  definition := pg_get_functiondef(target);
  old_count := (length(definition) - length(replace(definition, edit[2], ''))) / length(edit[2]);
  new_count := (length(definition) - length(replace(definition, edit[3], ''))) / length(edit[3]);
  IF new_count = 0 AND old_count = 1 THEN CONTINUE; END IF;  -- 这一处已经换回
  IF new_count <> 1 THEN
   RAISE EXCEPTION '139 回退被拒绝：% 的函数体和核对过的不一致（原文 % 处，新文 % 处）', edit[1], old_count, new_count; END IF;
  EXECUTE replace(definition, edit[3], edit[2]);
 END LOOP;
END $patch$;

DROP FUNCTION IF EXISTS admin_rpc.sensor_model_request_handle(uuid, text, text, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.sensor_model_request_list(text);
DROP FUNCTION IF EXISTS admin_rpc.sensor_model_request_list_company(uuid);
DROP FUNCTION IF EXISTS admin_rpc.sensor_model_request_create(uuid, text, text, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_platform_edit(text, bigint, jsonb, bigint, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_platform_put(uuid, text, bigint, text, jsonb, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_platform_put(uuid, text, bigint, jsonb, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_platform_list();
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_platform_items(text, bigint);
DROP FUNCTION IF EXISTS admin_rpc.require_platform_admin(uuid);
DROP FUNCTION IF EXISTS admin_rpc.is_platform_admin(uuid);
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_choices(uuid);
DROP FUNCTION IF EXISTS admin_rpc.sensor_template_adopt(uuid, jsonb);
DROP FUNCTION IF EXISTS farm.sensor_template_usage();
DROP FUNCTION IF EXISTS farm.sensor_template_source(uuid, text, bigint);
DROP FUNCTION IF EXISTS farm.sensor_platform_models();
DO $$ BEGIN  -- 参数是表的行类型，表没了就写不出函数名
  IF to_regclass('iot.sensor_model_requests') IS NOT NULL THEN
    DROP FUNCTION IF EXISTS admin_rpc.sensor_model_request_json(iot.sensor_model_requests); END IF;
END $$;
DROP TABLE IF EXISTS iot.sensor_model_requests;
DROP TABLE IF EXISTS iot.sensor_template_platform;
DROP FUNCTION IF EXISTS iot.sensor_template_platform_guard();
COMMIT;
