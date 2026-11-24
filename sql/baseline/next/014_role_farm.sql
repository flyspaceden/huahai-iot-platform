-- 农事侧 SQL 读者改按职责默认判定（2026-11-24，用户系统简化第三期 Task 2，计划见
-- docs/plans/USER_SYSTEM_PHASE3_PLAN_20261124.md Task 2）：
--   farm.collection_pending_readings_page  原先写死“看设备只有 COMPANY_ADMIN、看读数除 PERMISSION_OWNER 外都有”，
--                                          改为：个人调整有就按个人调整，没有就按 farm.role_allows_farm（职责默认）。
--                                          其余逐字不变（最高负责人照旧放行）。
--   farm.alert_company_managers            原先只认个人调整里明确给了 iot.alerts.configure 的人，
--                                          改为同上口径（个人调整优先，否则看职责默认），最高负责人照旧。
--   两处职责默认：没有有效超管任命的 COMPANY_ADMIN 按场长（MANAGER）算（有任命的人走最高负责人分支），
--   与 src/huahai_iot_farm/effective_permissions.acting_role 同一口径。
--   farm.permission_items（013 镜像）    “看设备状态”（view_devices）的农事码由 collection.read（全公司设备清单）改为
--                                          iot.telemetry.read（只看自己管的塘里的设备）；collection.read 只随类别 10 / 11
--                                          的“做”项作为隐含读码带上。与 src/huahai_iot_farm/permission_items.py 同步；
--                                          role_allows_farm 动态读镜像，职责默认（按项存）不用改。须在 013 之后执行。
--                                          013 的镜像行已直接写成 iot.telemetry.read（重跑 013 不会倒回），此处 UPDATE
--                                          对按现行 013 建的库是空操作，只为兼容旧版 013 建过的库而保留。
-- 函数属主、search_path、授权都不变（CREATE OR REPLACE 保留）。collection_pending_readings_page 的定义者是
-- huahai_farm_iot_read_owner，补授它 farm.role_allows_farm 的 EXECUTE（013 只授了运行角色与后台定义者）。
-- 依赖 013（farm.role_allows_farm）。不授 BYPASSRLS。可重复执行。
-- 回退：sql/baseline/next/rollback/014_role_farm_down.sql（原样恢复两个函数体、收回补授；须先于 013 回退）
BEGIN;

UPDATE farm.permission_items SET farm_codes = ARRAY['iot.telemetry.read'], farm_implied = '{}'
WHERE item_key = 'view_devices';

GRANT EXECUTE ON FUNCTION farm.role_allows_farm(text, text) TO huahai_farm_iot_read_owner;

CREATE OR REPLACE FUNCTION farm.collection_pending_readings_page(sensor uuid, since_at timestamp with time zone, until_at timestamp with time zone, after_at timestamp with time zone, after_id text, page_size integer)
 RETURNS TABLE(history_at timestamp with time zone, history_id text, item jsonb)
 LANGUAGE plpgsql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'farm', 'iot'
 SET plan_cache_mode TO 'force_generic_plan'
 SET jit TO 'off'
AS $function$
DECLARE member farm.company_memberships%ROWTYPE;permission text;allowed boolean;
BEGIN
 IF NOT farm.pond_map_member() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 SELECT * INTO member FROM farm.company_memberships WHERE user_id=farm.actor() AND organization_id=farm.company() AND status='ACTIVE';
 FOREACH permission IN ARRAY ARRAY['collection.read','iot.telemetry.read'] LOOP
  SELECT coalesce((SELECT permission_row.allowed FROM farm.member_permission_overrides permission_row
   WHERE permission_row.organization_id=member.organization_id AND permission_row.membership_id=member.membership_id
    AND permission_row.permission_code=permission),
   farm.role_allows_farm(CASE WHEN member.role_code='COMPANY_ADMIN' THEN 'MANAGER' ELSE member.role_code END,permission)) INTO allowed;
  IF NOT coalesce(allowed,false) AND NOT farm.current_actor_is_company_permission_owner() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 END LOOP;
 IF sensor IS NULL OR NOT EXISTS(SELECT 1 FROM farm.physical_sensor_assets a WHERE a.physical_asset_id=sensor AND a.organization_id=farm.company()) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT farm.collection_can_read_sensor_current(sensor) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF since_at IS NULL OR until_at IS NULL OR since_at>=until_at OR until_at-since_at>interval '31 days'
  OR since_at<to_timestamp(0) OR until_at>timestamptz '2100-01-01 00:00:00+00'
  OR page_size IS NULL OR page_size NOT BETWEEN 1 AND 200 OR (after_at IS NULL)<>(after_id IS NULL)
  OR (after_id IS NOT NULL AND after_id !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 RETURN QUERY WITH candidates AS (
  SELECT e.*,technical.data_truth,
   farm.resolve_collection_source(e.gateway_id,
    CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
    v.revision,v.payload_hash::text,d->>'asset_id',c->>'channel_id',(c->>'binding_revision')::bigint,
    to_timestamp(e.observed_at_ms/1000.0),(o->>'metric_code')::integer) attribution
  FROM iot.channel_ingest e JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  JOIN iot.stations technical ON technical.station_id=e.station_id AND technical.organization_id=farm.company()
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL
   AND EXISTS(SELECT 1 FROM farm.sensor_channel_instances instance WHERE instance.physical_asset_id=sensor
    AND instance.organization_id=farm.company() AND instance.gateway_id=e.gateway_id
    AND instance.technical_asset_id=d->>'asset_id' AND instance.channel_id=c->>'channel_id'
    AND instance.binding_revision::text=c->>'binding_revision' AND instance.config_revision<=v.revision)
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'node_id'=v.node_id AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code' AND o->>'unit'=e.frozen->>'unit'
   AND e.observed_at_ms>=ceil(extract(epoch FROM since_at)*1000)::bigint
   AND e.observed_at_ms<ceil(extract(epoch FROM until_at)*1000)::bigint
   AND (after_at IS NULL OR (to_timestamp(e.observed_at_ms/1000.0),e.event_id)<(after_at,after_id::uuid))
 ), scoped AS (
  SELECT e.* FROM candidates e WHERE e.attribution->>'physical_asset_id'=sensor::text
   AND e.attribution->>'resolution_state' IN ('UNPROVEN','CONFLICT')
   AND e.attribution->>'reason_code'='COLLECTION_SOURCE_TIMELINE_CONFLICT'
   AND jsonb_typeof(e.attribution->'related_change_ids')='array' AND jsonb_array_length(e.attribution->'related_change_ids')>0
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    WHERE NOT EXISTS(SELECT 1 FROM farm.collection_changes change_row WHERE change_row.change_id::text=related.id AND change_row.organization_id=farm.company()))
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    JOIN farm.collection_changes change_row ON change_row.change_id::text=related.id AND change_row.organization_id=farm.company()
    CROSS JOIN LATERAL jsonb_array_elements(change_row.resources) resource(value)
    WHERE CASE resource.value->>'kind'
     WHEN 'GATEWAY' THEN NOT farm.collection_can_read_gateway_at((resource.value->>'id')::uuid,now())
     WHEN 'SENSOR' THEN NOT farm.collection_can_read_sensor_current((resource.value->>'id')::uuid)
     ELSE true END)
   AND NOT EXISTS(
    SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    JOIN farm.collection_changes change_row ON change_row.change_id::text=related.id AND change_row.organization_id=farm.company()
    CROSS JOIN LATERAL(
     SELECT value AS unit_ref FROM jsonb_array_elements_text(coalesce(change_row.payload->'scope_unit_ids','[]'::jsonb))
     UNION SELECT change_row.payload->>'unit_id'
     UNION SELECT change_row.payload->>'target_unit_id'
     UNION SELECT value->>'unit_id' FROM jsonb_array_elements(coalesce(change_row.before_value->'deployments','[]'::jsonb))
     UNION SELECT value->>'unit_id' FROM jsonb_array_elements(coalesce(change_row.after_value->'deployments','[]'::jsonb))
    ) units WHERE units.unit_ref IS NOT NULL AND NOT farm.can_read_unit(units.unit_ref::uuid)
   )
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(e.attribution->'related_change_ids') related(id)
    JOIN farm.collection_changes change_row ON change_row.change_id::text=related.id AND change_row.organization_id=farm.company()
    CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(change_row.payload->'scope_station_ids','[]'::jsonb)) stations(id)
    WHERE NOT farm.collection_can_read_station(stations.id::uuid))
 ) SELECT to_timestamp(e.observed_at_ms/1000.0),e.event_id::text,
  jsonb_build_object('event_id',e.event_id,'observed_at',to_timestamp(e.observed_at_ms/1000.0),'received_at',e.received_at,
   'gateway_id',e.gateway_id,'physical_asset_id',sensor,'channel_id',e.frozen->>'channel_id',
   'metric_code',(e.frozen->>'metric_code')::integer,'metric_name',metric.name,'unit',e.frozen->>'unit',
   'value_text',CASE WHEN jsonb_typeof(e.frozen->'value')='number' THEN e.frozen->>'value' END,
   'source_type',e.frozen->>'source_type','data_truth',e.data_truth,
   'quality_flags',jsonb_build_object('quality',e.frozen->>'quality','calibration_state',e.frozen->>'calibration_state','control_eligible',false),
   'resolution_state',e.attribution->>'resolution_state','collection_reason',e.attribution->>'reason_code',
   'related_change_ids',e.attribution->'related_change_ids','read_only',true)
 FROM scoped e LEFT JOIN iot.metric_definitions metric ON metric.code::text=e.frozen->>'metric_code'
 ORDER BY e.observed_at_ms DESC,e.event_id DESC LIMIT page_size+1;
END $function$;

CREATE OR REPLACE FUNCTION farm.alert_company_managers()
 RETURNS SETOF uuid
 LANGUAGE sql
 STABLE SECURITY DEFINER
 SET search_path TO 'pg_catalog'
AS $function$
  SELECT m.user_id FROM farm.company_memberships m JOIN farm.business_users b ON b.user_id = m.user_id
  WHERE farm.company() IS NOT NULL AND m.organization_id = farm.company()
    AND m.status = 'ACTIVE' AND b.status = 'ACTIVE'
    AND EXISTS (SELECT 1 FROM iot.organizations o WHERE o.organization_id = m.organization_id AND o.status = 'ACTIVE')
    AND NOT EXISTS (SELECT 1 FROM farm.runtime_task_actors t WHERE t.organization_id = m.organization_id
                    AND (t.membership_id = m.membership_id OR t.actor_id = m.user_id))
    AND coalesce((SELECT p.allowed FROM farm.member_permission_overrides p
                  WHERE p.organization_id = m.organization_id AND p.membership_id = m.membership_id
                    AND p.permission_code = 'iot.alerts.configure'),
                 farm.role_allows_farm(CASE WHEN m.role_code = 'COMPANY_ADMIN' THEN 'MANAGER' ELSE m.role_code END,
                                       'iot.alerts.configure'))
  UNION
  SELECT b.user_id FROM farm.business_users b
  WHERE farm.company() IS NOT NULL AND b.status = 'ACTIVE'
    AND farm.business_user_is_company_permission_owner(b.user_id, farm.company())
$function$;

COMMIT;
