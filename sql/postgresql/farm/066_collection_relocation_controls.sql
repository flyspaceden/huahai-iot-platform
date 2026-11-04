-- 业务归属只读投影和服务器控制栅栏；不改原始样本、凭据、技术目录或设备队列。
BEGIN;
SET LOCAL lock_timeout='10s';
GRANT SELECT ON iot.metric_definitions TO huahai_farm_iot_read_owner;
CREATE INDEX collection_channel_time_scan ON iot.channel_ingest(gateway_id,observed_at_ms DESC,event_id)
 WHERE state='STORED' AND stored_at IS NOT NULL;
CREATE INDEX collection_deployment_station_scan ON farm.gateway_deployment_periods(station_id,gateway_id,version,valid_from);
CREATE INDEX collection_physical_channel_scan ON farm.sensor_channel_instances(physical_asset_id,gateway_id,channel_id,binding_revision,config_revision DESC);

-- 私有桥没有登录角色 EXECUTE；外层 RPC 仍执行各自的 IAM/farm 范围检查。
CREATE FUNCTION farm.collection_managed(gateway uuid,asset text DEFAULT NULL,point text DEFAULT NULL)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT EXISTS(SELECT 1 FROM farm.gateway_deployment_periods r WHERE r.gateway_id=gateway)
 OR EXISTS(SELECT 1 FROM farm.physical_sensor_assets a WHERE a.origin_gateway_id=gateway
  AND (asset IS NULL OR a.origin_technical_asset_id=asset))
 OR EXISTS(SELECT 1 FROM farm.sensor_channel_instances c WHERE
  (gateway IS NOT NULL AND c.gateway_id=gateway AND (asset IS NULL OR c.technical_asset_id=asset))
  OR (point IS NOT NULL AND c.point_id=point))
$$;
ALTER FUNCTION farm.collection_managed(uuid,text,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_managed(uuid,text,text) FROM PUBLIC;

-- 每行重新解析最新的不可变时段快照；frozen 中已保存的归属不是查询权限依据。
CREATE FUNCTION farm.collection_channel_rows(target uuid,selected_unit uuid,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,selected_metric integer DEFAULT NULL)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH candidates AS (
  SELECT e.*,g.node_id AS current_node,g.station_id AS current_technical_station,g.auth_status,g.gateway_code,
   to_jsonb(g)->>'display_name' AS gateway_name,v.node_id AS archived_node,v.station_id AS archived_station,
   v.payload_hash AS archived_payload_hash,v.revision,cs.reported_revision,cs.reported_hash,d,c,o,
   farm.resolve_collection_source(e.gateway_id,
    CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$' THEN (e.frozen->>'config_epoch')::bigint END,
    v.revision,v.payload_hash::text,d->>'asset_id',c->>'channel_id',(c->>'binding_revision')::bigint,
    to_timestamp(e.observed_at_ms/1000.0),(o->>'metric_code')::integer) AS attribution
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations technical ON technical.station_id=e.station_id
  JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
  JOIN iot.organizations org ON org.organization_id=business.organization_id AND org.status='ACTIVE'
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.state='STORED' AND e.stored_at IS NOT NULL AND business.status='ACTIVE'
   AND farm.collection_managed(e.gateway_id,d->>'asset_id')
   AND EXISTS(SELECT 1 FROM farm.gateway_deployment_periods period WHERE period.gateway_id=e.gateway_id
    AND period.station_id=target AND period.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='GATEWAY' AND r.id=e.gateway_id)
    AND period.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (period.valid_until IS NULL OR period.valid_until>to_timestamp(e.observed_at_ms/1000.0))
    AND (NOT latest_only OR period.valid_from<=now() AND (period.valid_until IS NULL OR period.valid_until>now())))
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR o->>'metric_code'=selected_metric::text)
 ), resolved AS (
  SELECT * FROM candidates WHERE attribution->>'managed'='true'
   AND attribution->>'resolution_state'='RESOLVED' AND attribution->>'business_station_id'=target::text
   AND (selected_unit IS NULL OR attribution->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR attribution->>'is_current'='true' AND auth_status='ACTIVE'
    AND current_node=archived_node AND current_technical_station=archived_station
    AND reported_revision=revision AND reported_hash=archived_payload_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true')
 ), chosen AS (
  SELECT * FROM resolved r WHERE NOT latest_only OR NOT EXISTS(SELECT 1 FROM resolved n
   WHERE n.gateway_id=r.gateway_id AND n.c->>'channel_id'=r.c->>'channel_id'
    AND (n.observed_at_ms,n.event_id)>(r.observed_at_ms,r.event_id))
 )
 SELECT r.event_id,r.observed_at_ms,r.received_at,
  jsonb_build_object('gateway_id',r.gateway_id,'node_id',r.archived_node,
   'station_id',target,'technical_station_id',r.archived_station,
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','channel_id',r.c->>'channel_id',
   'channel_key',r.c->>'channel_key','metric_code',(r.o->>'metric_code')::integer,'unit',r.o->>'unit',
   'config_epoch',r.frozen->'config_epoch','config_revision',r.revision,
   'binding_revision',(r.c->>'binding_revision')::bigint,'value',r.frozen->'value',
   'quality',r.frozen->'quality','source_type',r.frozen->'source_type',
   'calibration_state',r.frozen->'calibration_state','control_eligible',r.frozen->'control_eligible',
   'interval_seconds',r.frozen->'interval_seconds','observed_at_ms',r.observed_at_ms),r.attribution,
  jsonb_build_object('gateway_id',r.gateway_id,'gateway_code',r.gateway_code,
   'gateway_name',coalesce(r.gateway_name,r.gateway_code),'channel_id',r.c->>'channel_id',
   'asset_id',r.d->>'asset_id','point_id',r.d->>'point_id','bus_id',r.d->>'bus_id',
   'modbus_address',(r.d->>'modbus_address')::integer,'metric_code',(r.o->>'metric_code')::integer,
   'unit',r.o->>'unit','config_revision',r.revision,'binding_revision',(r.c->>'binding_revision')::bigint,
   'collection_provenance',r.attribution)
 FROM chosen r
$$;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer) SET jit=off;

CREATE FUNCTION farm.collection_current_channels(target uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT coalesce(jsonb_agg(jsonb_build_object('gateway_id',g.gateway_id,'gateway_code',g.gateway_code,
  'channel_id',c->>'channel_id','asset_id',d->>'asset_id','point_id',d->>'point_id',
  'metric_code',(o->>'metric_code')::integer,'unit',o->>'unit',
  'name',coalesce(m.name,o->>'channel_key'),'config_revision',v.revision,
  'binding_revision',(c->>'binding_revision')::bigint,'bus_id',d->>'bus_id',
  'modbus_address',(d->>'modbus_address')::integer,'collection_provenance',a.value)
  ORDER BY g.gateway_id,c->>'channel_id'),'[]'::jsonb)
 FROM iot.gateways g JOIN iot.sensor_configuration_state cs USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision
 JOIN iot.stations technical ON technical.station_id=v.station_id
 JOIN iot.stations business ON business.station_id=target AND business.organization_id=technical.organization_id
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
 CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
 -- 这里只列当前配置通道；epoch=1 不充当任何采样或设备 STORED 证明。
 CROSS JOIN LATERAL (SELECT farm.resolve_collection_source(g.gateway_id,1,v.revision,v.payload_hash::text,
  d->>'asset_id',c->>'channel_id',(c->>'binding_revision')::bigint,now(),(o->>'metric_code')::integer) AS value) a
 LEFT JOIN iot.metric_definitions m ON m.code=(o->>'metric_code')::integer
 WHERE g.auth_status='ACTIVE' AND v.station_id=g.station_id AND v.node_id=g.node_id
  AND cs.reported_hash=v.payload_hash AND d->>'enabled'='true' AND c->>'enabled'='true'
  AND o->>'channel_key'=c->>'channel_key' AND a.value->>'managed'='true'
  AND a.value->>'resolution_state'='RESOLVED' AND a.value->>'is_current'='true'
  AND a.value->>'business_station_id'=target::text AND business.status='ACTIVE'
$$;
ALTER FUNCTION farm.collection_current_channels(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_current_channels(uuid) FROM PUBLIC;

CREATE FUNCTION farm.collection_telemetry_item(target uuid,row_value jsonb) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT (row_value->'channel')||jsonb_build_object('telemetry_id','channel-'||(row_value->>'event_id'),
  'observation_event_id',NULL,'correction_eligible',false,'station_id',target,'sensor_id',NULL,
  'observed_at',to_timestamp((row_value->>'observed_at_ms')::bigint/1000.0),'received_at',row_value->'received_at',
  'original',jsonb_build_object('value_text',row_value#>>'{frozen,value}','source_type',row_value#>>'{frozen,source_type}',
   'quality',row_value#>>'{frozen,quality}','calibration_state',row_value#>>'{frozen,calibration_state}',
   'control_eligible',coalesce((row_value#>>'{frozen,control_eligible}')::boolean,false)),
  'effective_overlay',NULL,'view_kind','RAW_OBSERVATION','corrections_applied',false,
  'effective_corrections','{}'::jsonb,'storage_source','CHANNEL_DURABLE_PROJECTION','tdengine_queried',false)
$$;
ALTER FUNCTION farm.collection_telemetry_item(uuid,jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_telemetry_item(uuid,jsonb) FROM PUBLIC;

CREATE FUNCTION farm.collection_attribution_revision() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT CASE WHEN farm.pond_map_member() THEN farm.collection_revision_for(farm.company()) ELSE 0 END
$$;
ALTER FUNCTION farm.collection_attribution_revision() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_attribution_revision() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_attribution_revision() TO huahai_farm_runtime;

GRANT SELECT ON farm.member_permission_overrides TO huahai_farm_iot_read_owner;
CREATE FUNCTION farm.collection_can_read_station(target uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT EXISTS(SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
 JOIN farm.company_memberships m ON m.organization_id=s.organization_id AND m.user_id=farm.actor()
 WHERE s.station_id=target AND s.organization_id=farm.company() AND s.status='ACTIVE' AND o.status='ACTIVE'
  AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes grant_row
   WHERE grant_row.membership_id=m.membership_id AND grant_row.organization_id=m.organization_id
    AND grant_row.station_id=target AND grant_row.valid_from<=now()
    AND (grant_row.valid_until IS NULL OR grant_row.valid_until>now()))))
$$;
ALTER FUNCTION farm.collection_can_read_station(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_can_read_station(uuid) FROM PUBLIC;

CREATE FUNCTION farm.collection_can_read_gateway_at(target uuid,at_time timestamptz) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE deployed farm.gateway_deployment_periods%ROWTYPE;technical uuid;
BEGIN
 SELECT g.station_id INTO technical FROM iot.gateways g JOIN iot.stations s USING(station_id)
 WHERE g.gateway_id=target AND s.organization_id=farm.company();
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT p.* INTO deployed FROM farm.gateway_deployment_periods p JOIN farm.collection_resources r
  ON r.organization_id=p.organization_id AND r.kind='GATEWAY' AND r.id=p.gateway_id AND r.timeline_version=p.version
 WHERE p.organization_id=farm.company() AND p.gateway_id=target AND p.valid_from<=at_time
  AND (p.valid_until IS NULL OR p.valid_until>at_time);
 RETURN CASE WHEN FOUND THEN farm.can_read_unit(deployed.unit_id) ELSE farm.collection_can_read_station(technical) END;
END $$;
ALTER FUNCTION farm.collection_can_read_gateway_at(uuid,timestamptz) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_can_read_gateway_at(uuid,timestamptz) FROM PUBLIC;

CREATE FUNCTION farm.collection_can_read_sensor_current(target uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE installed farm.sensor_installation_periods%ROWTYPE;origin uuid;related record;
BEGIN
 SELECT a.origin_gateway_id INTO origin FROM farm.physical_sensor_assets a
 WHERE a.organization_id=farm.company() AND a.physical_asset_id=target;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT p.* INTO installed FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
  ON r.organization_id=p.organization_id AND r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version
 WHERE p.organization_id=farm.company() AND p.physical_asset_id=target AND p.valid_from<=now()
  AND (p.valid_until IS NULL OR p.valid_until>now());
 IF NOT farm.collection_can_read_gateway_at(coalesce(installed.gateway_id,origin),now()) THEN RETURN false; END IF;
 IF installed.resolution_state='UNPROVEN' THEN
  FOR related IN SELECT c.occurred_at,resource.value->>'id' AS gateway_id FROM farm.collection_changes c
   CROSS JOIN LATERAL jsonb_array_elements(c.resources) resource(value)
   WHERE c.organization_id=farm.company() AND installed.related_change_ids ? c.change_id::text
    AND resource.value->>'kind'='GATEWAY' LOOP
   IF NOT farm.collection_can_read_gateway_at(related.gateway_id::uuid,related.occurred_at) THEN RETURN false; END IF;
  END LOOP;
 END IF;
 RETURN true;
END $$;
ALTER FUNCTION farm.collection_can_read_sensor_current(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_can_read_sensor_current(uuid) FROM PUBLIC;

-- 待核对值不出现在任何一口塘的读数里；此读口另需设备与遥测两动作及相关历史范围。
CREATE FUNCTION farm.collection_pending_readings_page(sensor uuid,since_at timestamptz,until_at timestamptz,
 after_at timestamptz,after_id text,page_size integer)
RETURNS TABLE(history_at timestamptz,history_id text,item jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE member farm.company_memberships%ROWTYPE;permission text;allowed boolean;
BEGIN
 IF NOT farm.pond_map_member() THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 SELECT * INTO member FROM farm.company_memberships WHERE user_id=farm.actor() AND organization_id=farm.company() AND status='ACTIVE';
 FOREACH permission IN ARRAY ARRAY['collection.read','iot.telemetry.read'] LOOP
  SELECT coalesce((SELECT permission_row.allowed FROM farm.member_permission_overrides permission_row
   WHERE permission_row.organization_id=member.organization_id AND permission_row.membership_id=member.membership_id
    AND permission_row.permission_code=permission),
   CASE WHEN permission='collection.read' THEN member.role_code='COMPANY_ADMIN' ELSE member.role_code<>'PERMISSION_OWNER' END) INTO allowed;
  IF NOT allowed THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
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
END $$;
ALTER FUNCTION farm.collection_pending_readings_page(uuid,timestamptz,timestamptz,timestamptz,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_pending_readings_page(uuid,timestamptz,timestamptz,timestamptz,text,integer) FROM PUBLIC,huahai_admin_login,huahai_runtime;
GRANT EXECUTE ON FUNCTION farm.collection_pending_readings_page(uuid,timestamptz,timestamptz,timestamptz,text,integer) TO huahai_farm_runtime;
ALTER FUNCTION farm.collection_pending_readings_page(uuid,timestamptz,timestamptz,timestamptz,text,integer) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION farm.collection_pending_readings_page(uuid,timestamptz,timestamptz,timestamptz,text,integer) SET jit=off;

-- 不参与登记的设备复用已部署旧读实现；参与后不再回落到 point 绑定。
ALTER FUNCTION farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer) RENAME TO iot_unit_telemetry_pre_collection_066;
REVOKE ALL ON FUNCTION farm.iot_unit_telemetry_pre_collection_066(uuid,integer,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC,huahai_farm_runtime;
CREATE FUNCTION farm.iot_unit_telemetry(selected_unit uuid,selected_metric integer,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL,selected_buckets integer DEFAULT 200)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;old_rows jsonb:='[]';new_rows jsonb;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit;
 IF latest_only IS NULL OR selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_gateway IS NULL OR EXISTS(SELECT 1 FROM iot.gateways WHERE gateway_id=selected_gateway AND station_id=target) THEN
  SELECT coalesce(jsonb_agg(x),'[]') INTO old_rows FROM jsonb_array_elements(
   farm.iot_unit_telemetry_pre_collection_066(selected_unit,selected_metric,since_ms,until_ms,latest_only,selected_gateway,selected_channel,selected_buckets)) x
   WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id');
 END IF;
 WITH rows AS (SELECT * FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,latest_only,selected_gateway,selected_channel,selected_metric)),
 chosen AS (SELECT * FROM rows WHERE latest_only UNION ALL SELECT sampled.* FROM (
  SELECT DISTINCT ON(floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms))) r.* FROM rows r WHERE NOT latest_only
  ORDER BY floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms)),r.observed_at_ms DESC,r.event_id DESC) sampled)
 SELECT coalesce(jsonb_agg(farm.collection_telemetry_item(target,to_jsonb(r)) ORDER BY r.observed_at_ms,r.event_id),'[]') INTO new_rows FROM chosen r;
 RETURN old_rows||new_rows;
END $$;
ALTER FUNCTION farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_unit_telemetry(uuid,integer,bigint,bigint,boolean,uuid,text,integer) TO huahai_farm_runtime;

-- 下列只有安全外层的 definer owner 能调用私有投影。
GRANT EXECUTE ON FUNCTION farm.collection_managed(uuid,text,text),
 farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer),
 farm.collection_current_channels(uuid),farm.collection_telemetry_item(uuid,jsonb)
 TO huahai_admin_data_rpc_owner,huahai_channel_read_rpc_owner,huahai_farm_water_read_owner;

ALTER FUNCTION admin_rpc.screen_channel_catalog(uuid) RENAME TO screen_channel_catalog_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_catalog_pre_collection_066(uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.screen_channel_catalog(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE result jsonb;
BEGIN
 SELECT coalesce(jsonb_agg(x),'[]') INTO result FROM jsonb_array_elements(admin_rpc.screen_channel_catalog_pre_collection_066(target)) x
 WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id');
 RETURN result||farm.collection_current_channels(target);
END $$;
ALTER FUNCTION admin_rpc.screen_channel_catalog(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_catalog(uuid) FROM PUBLIC,huahai_admin_login;
CREATE OR REPLACE FUNCTION admin_rpc.screen_channels(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.screen_assert('station',target,false);
 RETURN admin_rpc.screen_channel_catalog(target);
END $$;
-- 重编译既有配置校验调用点，避免安装前已缓存的旧 catalog OID 继续被调用。
DO $$ BEGIN EXECUTE pg_get_functiondef('admin_rpc.screen_validate_config(jsonb,uuid)'::regprocedure); END $$;

-- 基地上下文读取不要求把技术 gateway.station_id 改成目标基地，也不授予设备配置权。
CREATE FUNCTION admin_rpc.collection_channel_observations(target uuid,gateway uuid,selected_channel text,
 since_ms bigint,until_ms bigint,maximum integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE result jsonb;
BEGIN
 PERFORM admin_rpc.screen_assert('station',target,false);
 IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 1000
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND (since_ms>=until_ms OR until_ms-since_ms>2678400000))
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT coalesce(jsonb_agg(r.frozen||jsonb_build_object('event_id',r.event_id,
  'observed_at_ms',r.observed_at_ms,'received_at',r.received_at,'collection_provenance',r.provenance)
  ORDER BY r.observed_at_ms DESC,r.event_id DESC),'[]') INTO result FROM (
  SELECT * FROM farm.collection_channel_rows(target,NULL,since_ms,until_ms,since_ms IS NULL AND until_ms IS NULL,
   CASE WHEN selected_channel IS NULL THEN NULL ELSE gateway END,selected_channel)
  WHERE frozen->>'gateway_id'=gateway::text ORDER BY observed_at_ms DESC,event_id DESC LIMIT maximum
 ) r;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.collection_channel_observations(uuid,uuid,text,bigint,bigint,integer) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_channel_observations(uuid,uuid,text,bigint,bigint,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_channel_observations(uuid,uuid,text,bigint,bigint,integer) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text) RENAME TO telemetry_channel_query_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.telemetry_channel_query_pre_collection_066(uuid,integer,bigint,bigint,boolean,uuid,text) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.telemetry_channel_query(target uuid,selected_metric integer,since_ms bigint,until_ms bigint,
 latest_only boolean,selected_gateway uuid DEFAULT NULL,selected_channel text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,farm AS $$
DECLARE old_rows jsonb:='[]';new_rows jsonb;
BEGIN
 PERFORM iam.require_capability('telemetry.read');
 IF target IS NULL OR NOT iam.capability_allows_station(target) OR NOT EXISTS(
  SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
  WHERE s.station_id=target AND s.status='ACTIVE' AND o.status='ACTIVE') THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF latest_only IS NULL OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_gateway IS NULL OR EXISTS(SELECT 1 FROM iot.gateways WHERE gateway_id=selected_gateway AND station_id=target) THEN
  SELECT coalesce(jsonb_agg(x),'[]') INTO old_rows FROM jsonb_array_elements(
   admin_rpc.telemetry_channel_query_pre_collection_066(target,selected_metric,since_ms,until_ms,latest_only,selected_gateway,selected_channel)) x
   WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id');
 END IF;
 SELECT coalesce(jsonb_agg(farm.collection_telemetry_item(target,to_jsonb(r)) ORDER BY r.observed_at_ms,r.event_id),'[]') INTO new_rows
 FROM (SELECT * FROM farm.collection_channel_rows(target,NULL,since_ms,until_ms,latest_only,selected_gateway,selected_channel,selected_metric)
  ORDER BY observed_at_ms DESC,event_id DESC LIMIT CASE WHEN latest_only THEN 10001 ELSE 1001 END) r;
 RETURN old_rows||new_rows;
END $$;
ALTER FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text) TO huahai_admin_login;
ALTER FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text) SET plan_cache_mode=force_generic_plan;
ALTER FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text) SET jit=off;

CREATE FUNCTION farm.collection_gateway_admin_rows(gateway uuid,selected_channel text,since_ms bigint,until_ms bigint,maximum integer) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT coalesce(jsonb_agg(r.frozen||jsonb_build_object('event_id',r.event_id,'received_at',r.received_at,
  'observed_at_ms',r.observed_at_ms,'collection_provenance',r.provenance) ORDER BY r.observed_at_ms DESC,r.event_id DESC),'[]')
 FROM (
  SELECT sample.* FROM (SELECT DISTINCT d.station_id FROM farm.gateway_deployment_periods d WHERE d.gateway_id=gateway
   AND d.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='GATEWAY' AND r.id=gateway)
   AND iam.capability_allows_station(d.station_id)) st
  CROSS JOIN LATERAL farm.collection_channel_rows(st.station_id,NULL,since_ms,until_ms,since_ms IS NULL AND until_ms IS NULL,
   CASE WHEN selected_channel IS NULL THEN NULL ELSE gateway END,selected_channel) sample
  WHERE sample.frozen->>'gateway_id'=gateway::text
  ORDER BY sample.observed_at_ms DESC,sample.event_id DESC LIMIT maximum
 ) r
$$;
ALTER FUNCTION farm.collection_gateway_admin_rows(uuid,text,bigint,bigint,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_gateway_admin_rows(uuid,text,bigint,bigint,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_gateway_admin_rows(uuid,text,bigint,bigint,integer) TO huahai_admin_data_rpc_owner;

ALTER FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) RENAME TO channel_telemetry_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.channel_telemetry_pre_collection_066(uuid,text,bigint,integer,bigint) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.channel_telemetry(target uuid,selected_channel text DEFAULT NULL,since_ms bigint DEFAULT NULL,
 maximum integer DEFAULT 200,until_ms bigint DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot,farm AS $$
DECLARE result jsonb;
BEGIN
 -- 设备工作台维持技术设备权限；业务基地独立读口不授予技术配置权。
 SELECT coalesce(jsonb_agg(x),'[]') INTO result FROM jsonb_array_elements(
  admin_rpc.channel_telemetry_pre_collection_066(target,selected_channel,since_ms,maximum,until_ms)) x
 WHERE NOT farm.collection_managed(target,x->>'asset_id');
 RETURN result||farm.collection_gateway_admin_rows(target,selected_channel,since_ms,until_ms,maximum);
END $$;
ALTER FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer) RENAME TO screen_channel_summary_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_summary_pre_collection_066(uuid,uuid,text,bigint,bigint,integer) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.screen_channel_summary(target uuid,gateway uuid,selected_channel text,
 window_start_ms bigint,window_end_ms bigint,bucket_count integer) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE applied jsonb;result jsonb;span_ms bigint;
BEGIN
 PERFORM admin_rpc.screen_assert('station',target,false);
 IF gateway IS NULL OR selected_channel IS NULL OR selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$'
  OR window_start_ms IS NULL OR window_end_ms IS NULL OR window_start_ms NOT BETWEEN 0 AND 4102444800000
  OR window_end_ms NOT BETWEEN 0 AND 4102444800000 OR bucket_count IS NULL OR bucket_count NOT BETWEEN 12 AND 96
  OR window_end_ms-window_start_ms NOT BETWEEN 60000 AND 86400000 THEN RAISE EXCEPTION 'HUAI_REASON:REQUEST_INVALID'; END IF;
 SELECT x INTO applied FROM jsonb_array_elements(admin_rpc.screen_channel_catalog(target)) x
 WHERE x->>'gateway_id'=gateway::text AND x->>'channel_id'=selected_channel LIMIT 1;
 IF applied IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF NOT farm.collection_managed(gateway,applied->>'asset_id') THEN
  RETURN admin_rpc.screen_channel_summary_pre_collection_066(target,gateway,selected_channel,window_start_ms,window_end_ms,bucket_count); END IF;
 span_ms:=window_end_ms-window_start_ms;
 WITH scoped AS (
  SELECT ((r.observed_at_ms-window_start_ms)*bucket_count/span_ms)::integer bucket_index,
   CASE WHEN jsonb_typeof(r.frozen->'value')='number' AND r.frozen->>'quality' IN ('GOOD','SUSPECT')
    THEN (r.frozen->>'value')::numeric END numeric_value,r.frozen->>'quality' quality,
   coalesce(r.frozen->>'source_type','UNKNOWN') source_type
  FROM farm.collection_channel_rows(target,NULL,window_start_ms,window_end_ms,false,gateway,selected_channel) r
  WHERE r.provenance->>'deployment_period_id'=applied#>>'{collection_provenance,deployment_period_id}'
   AND r.provenance->>'installation_period_id'=applied#>>'{collection_provenance,installation_period_id}'
 ), aggregate_rows AS (
  SELECT bucket_index,count(*) total_count,count(numeric_value) sample_count,round(avg(numeric_value),4) mean_value,
   min(numeric_value) minimum_value,max(numeric_value) maximum_value,
   count(*) FILTER(WHERE numeric_value IS NOT NULL AND quality='SUSPECT') suspect_count,
   coalesce(jsonb_agg(DISTINCT source_type) FILTER(WHERE numeric_value IS NOT NULL),'[]') source_types
  FROM scoped GROUP BY bucket_index
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('bucket_index',b.index,
  'time_from_ms',window_start_ms+span_ms*b.index/bucket_count,'time_to_ms',window_start_ms+span_ms*(b.index+1)/bucket_count,
  'value',a.mean_value,'minimum',a.minimum_value,'maximum',a.maximum_value,
  'sample_count',coalesce(a.sample_count,0),'excluded_count',coalesce(a.total_count,0)-coalesce(a.sample_count,0),
  'quality',CASE WHEN coalesce(a.sample_count,0)=0 THEN 'MISSING' WHEN a.suspect_count>0 THEN 'SUSPECT' ELSE 'GOOD' END,
  'source_types',coalesce(a.source_types,'[]')) ORDER BY b.index),'[]') INTO result
 FROM generate_series(0,bucket_count-1) b(index) LEFT JOIN aggregate_rows a ON a.bucket_index=b.index;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.screen_channel_summary(uuid,uuid,text,bigint,bigint,integer) TO huahai_admin_login;

ALTER FUNCTION service_rpc.sensor_channel_public_read(text,integer) RENAME TO sensor_channel_public_read_pre_collection_066;
REVOKE ALL ON FUNCTION service_rpc.sensor_channel_public_read_pre_collection_066(text,integer) FROM PUBLIC,huahai_runtime;
CREATE FUNCTION service_rpc.sensor_channel_public_read(target_station text,maximum_per_channel integer DEFAULT 120) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,farm,service_rpc AS $$
DECLARE target uuid;old_result jsonb;latest_rows jsonb;trend_rows jsonb;node_rows jsonb;result jsonb;now_ms bigint;
BEGIN
 -- 原公开读口按现有 ACTIVE 基地语义；不引入任何写权限或额外公开的凭据字段。
 old_result:=service_rpc.sensor_channel_public_read_pre_collection_066(target_station,maximum_per_channel);
 SELECT s.station_id INTO target FROM iot.stations s JOIN iot.organizations o USING(organization_id)
 WHERE (s.station_code=target_station OR s.station_id::text=target_station) AND s.status='ACTIVE' AND o.status='ACTIVE'
 ORDER BY (s.station_code=target_station) DESC LIMIT 1;
 IF target IS NULL THEN RETURN old_result; END IF;
 now_ms:=floor(extract(epoch FROM clock_timestamp())*1000)::bigint;
 SELECT coalesce(jsonb_agg(x),'[]') INTO latest_rows FROM jsonb_array_elements(old_result->'latest') x
 WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id');
 SELECT coalesce(jsonb_agg(x),'[]') INTO trend_rows FROM jsonb_array_elements(old_result->'trends') x
 WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id');
 SELECT latest_rows||coalesce(jsonb_agg(r.frozen||jsonb_build_object('collection_provenance',r.provenance)
  ORDER BY r.observed_at_ms DESC,r.event_id),'[]') INTO latest_rows
 FROM farm.collection_channel_rows(target,NULL,NULL,NULL,true) r WHERE jsonb_typeof(r.frozen->'value')='number';
 WITH rows AS (
  SELECT r.*,row_number() OVER(PARTITION BY r.frozen->>'gateway_id',r.frozen->>'channel_id' ORDER BY r.observed_at_ms,r.event_id) n,
   count(*) OVER(PARTITION BY r.frozen->>'gateway_id',r.frozen->>'channel_id') total
  FROM farm.collection_channel_rows(target,NULL,greatest(946684800000,now_ms-21600000),now_ms,false) r
  WHERE r.provenance->>'is_current'='true' AND jsonb_typeof(r.frozen->'value')='number'
 ) SELECT trend_rows||coalesce(jsonb_agg(r.frozen||jsonb_build_object('collection_provenance',r.provenance)
  ORDER BY r.frozen->>'gateway_id',r.frozen->>'channel_id',r.observed_at_ms,r.event_id),'[]') INTO trend_rows
 FROM rows r WHERE total<=maximum_per_channel OR maximum_per_channel=1 AND n=total
  OR maximum_per_channel>1 AND (n=1 OR n=total OR mod((n-1)*(maximum_per_channel-1),nullif(total-1,0))=0);
 -- 旧 active_v2_nodes 也可能已移动；只从最终有资格的最新样本重新列举。
 SELECT coalesce(jsonb_agg(node ORDER BY node),'[]') INTO node_rows FROM (
  SELECT DISTINCT x->>'node_id' node FROM jsonb_array_elements(latest_rows) x WHERE x->>'node_id' IS NOT NULL
  UNION SELECT DISTINCT v.node_id FROM jsonb_array_elements(latest_rows) x
   JOIN iot.sensor_configuration_versions v ON v.gateway_id::text=x->>'gateway_id'
    AND v.revision::text=x->>'config_revision'
 ) nodes;
 result:=old_result||jsonb_build_object('latest',latest_rows,'trends',trend_rows,'active_v2_nodes',node_rows);
 IF jsonb_array_length(latest_rows)>64 OR octet_length(result::text)>4194304 THEN RAISE EXCEPTION 'HUAI_REASON:CHANNEL_READ_RESPONSE_TOO_LARGE'; END IF;
 RETURN result;
END $$;
ALTER FUNCTION service_rpc.sensor_channel_public_read(text,integer) OWNER TO huahai_channel_read_rpc_owner;
REVOKE ALL ON FUNCTION service_rpc.sensor_channel_public_read(text,integer) FROM PUBLIC,huahai_admin_login;
GRANT EXECUTE ON FUNCTION service_rpc.sensor_channel_public_read(text,integer) TO huahai_runtime;
CREATE OR REPLACE FUNCTION service_rpc.sensor_channel_public_read(target_station uuid,maximum_per_channel integer DEFAULT 120)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,service_rpc AS $$
 SELECT service_rpc.sensor_channel_public_read(target_station::text,maximum_per_channel)
$$;

-- 预警必须有冻结的精确通道来源；不能把旧 point 或当前塘号猜成历史归属。
CREATE FUNCTION farm.collection_evidence_target(evidence jsonb) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE source jsonb;gateway uuid;version_row iot.sensor_configuration_versions%ROWTYPE;result jsonb;managed_value boolean;
BEGIN
 source:=coalesce(evidence#>'{collection_provenance,source}',evidence->'collection_source',evidence);
 BEGIN gateway:=coalesce(source->>'gateway_id',evidence->>'gateway_id')::uuid;
 EXCEPTION WHEN invalid_text_representation THEN gateway:=NULL; END;
 managed_value:=farm.collection_managed(gateway,source->>'asset_id',coalesce(source->>'point_id',evidence->>'point_id'))
  OR evidence ? 'collection_provenance';
 IF NOT managed_value THEN RETURN jsonb_build_object('managed',false); END IF;
 result:=jsonb_build_object('managed',true,'resolution_state','UNPROVEN');
 IF gateway IS NULL OR source->>'config_epoch' !~ '^[1-9][0-9]{0,17}$'
  OR source->>'config_revision' !~ '^[1-9][0-9]{0,17}$' OR source->>'binding_revision' !~ '^[1-9][0-9]{0,17}$'
  OR source->>'metric_code' !~ '^[0-9]{5}$' OR NOT source ?& ARRAY['config_epoch','config_revision','binding_revision','metric_code','observed_at','asset_id','channel_id'] THEN RETURN result; END IF;
 IF source->>'observed_at' !~ '(Z|[+-][0-9]{2}:[0-9]{2})$' THEN RETURN result; END IF;
 SELECT * INTO version_row FROM iot.sensor_configuration_versions WHERE gateway_id=gateway AND revision=(source->>'config_revision')::bigint;
 IF NOT FOUND THEN RETURN result; END IF;
 BEGIN
  RETURN farm.resolve_collection_source(gateway,(source->>'config_epoch')::bigint,version_row.revision,version_row.payload_hash::text,
   source->>'asset_id',source->>'channel_id',(source->>'binding_revision')::bigint,
   (source->>'observed_at')::timestamptz,(source->>'metric_code')::integer);
 EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow OR invalid_text_representation THEN RETURN result; END;
END $$;
ALTER FUNCTION farm.collection_evidence_target(jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_evidence_target(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_evidence_target(jsonb) TO huahai_admin_data_rpc_owner,huahai_farm_water_read_owner;

ALTER FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) RENAME TO iot_history_page_pre_collection_066;
REVOKE ALL ON FUNCTION farm.iot_history_page_pre_collection_066(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) FROM PUBLIC,huahai_farm_runtime;
CREATE FUNCTION farm.iot_history_page(selected_kind text,selected_unit uuid,selected_station uuid,selected_status text,
 since_at timestamptz,until_at timestamptz,after_at timestamptz,after_id text,page_size integer)
RETURNS TABLE(item jsonb,history_at timestamptz,history_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
BEGIN
 IF selected_kind IS NULL OR selected_station IS NULL OR selected_kind NOT IN ('alerts','station_alerts','advice')
  OR page_size IS NULL OR page_size NOT BETWEEN 1 AND 200 OR (after_at IS NULL)<>(after_id IS NULL)
  OR length(after_id)>96 OR (since_at IS NOT NULL AND until_at IS NOT NULL AND since_at>until_at)
  OR (selected_status IS NOT NULL AND selected_status NOT IN ('OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED'))
  OR (selected_kind='advice' AND selected_status IS NOT NULL) THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_kind='advice' THEN RETURN QUERY SELECT * FROM farm.iot_history_page_pre_collection_066(
  selected_kind,selected_unit,selected_station,selected_status,since_at,until_at,after_at,after_id,page_size); RETURN; END IF;
 IF selected_kind='station_alerts' THEN
  IF selected_unit IS NOT NULL OR NOT EXISTS(SELECT 1 FROM iot.stations st JOIN iot.organizations org USING(organization_id)
   JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND m.user_id=farm.actor()
   WHERE st.station_id=selected_station AND st.organization_id=farm.company() AND st.status='ACTIVE' AND org.status='ACTIVE'
   AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
    WHERE s.membership_id=m.membership_id AND s.station_id=st.station_id AND s.valid_from<=now()
     AND (s.valid_until IS NULL OR s.valid_until>now())))) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 ELSIF NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(SELECT 1 FROM farm.production_units u
  WHERE u.unit_id=selected_unit AND u.station_id=selected_station AND u.organization_id=farm.company()) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN QUERY WITH alerts AS (
  SELECT a.*,farm.collection_evidence_target(a.evidence) attribution FROM iot.alerts a
  JOIN iot.stations st ON st.station_id=a.station_id AND st.organization_id=farm.company()
  WHERE (selected_status IS NULL OR a.status=selected_status) AND (since_at IS NULL OR a.triggered_at>=since_at)
   AND (until_at IS NULL OR a.triggered_at<=until_at) AND (after_at IS NULL OR (a.triggered_at,a.alert_id)<(after_at,after_id::uuid))
 ), matched AS (
  SELECT a.alert_id,selected_station AS station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   CASE WHEN a.attribution->>'managed'='true' THEN 'COLLECTION_PERIOD'
    WHEN selected_kind='alerts' AND a.evidence->>'unit_id'=selected_unit::text THEN 'UNIT_EVIDENCE'
    WHEN selected_kind='alerts' THEN 'POINT_BINDING' END association_basis,
   CASE WHEN selected_kind='alerts' THEN 'UNIT' ELSE 'STATION' END actual_scope
  FROM alerts a WHERE (a.attribution->>'managed'='true' AND a.attribution->>'resolution_state'='RESOLVED'
   AND a.attribution->>'business_station_id'=selected_station::text
   AND (selected_kind='station_alerts' OR a.attribution->>'unit_id'=selected_unit::text))
  OR (a.attribution->>'managed'='false' AND a.station_id=selected_station AND (selected_kind='station_alerts'
   OR a.evidence->>'unit_id'=selected_unit::text OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b
    WHERE b.unit_id=selected_unit AND b.point_id::text=a.evidence->>'point_id' AND b.valid_from<=a.triggered_at
     AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at))))
 ) SELECT to_jsonb(x),x.triggered_at,x.alert_id::text FROM matched x ORDER BY x.triggered_at DESC,x.alert_id DESC LIMIT page_size+1;
END $$;
ALTER FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) TO huahai_farm_runtime;
CREATE OR REPLACE FUNCTION farm.iot_unit_alerts(selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE target uuid;result jsonb;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit;
 SELECT coalesce(jsonb_agg(r.item ORDER BY r.history_at DESC,r.history_id DESC),'[]') INTO result
 FROM farm.iot_history_page('alerts',selected_unit,target,NULL,NULL,NULL,NULL,NULL,200) r;
 RETURN result;
END $$;
CREATE OR REPLACE FUNCTION farm.iot_station_alerts(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE result jsonb;
BEGIN
 SELECT coalesce(jsonb_agg(r.item ORDER BY r.history_at DESC,r.history_id DESC),'[]') INTO result
 FROM farm.iot_history_page('station_alerts',NULL,target,NULL,NULL,NULL,NULL,NULL,200) r;
 RETURN result;
END $$;

ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) RENAME TO overview_iot_pre_collection_066;
REVOKE ALL ON FUNCTION farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[]) FROM PUBLIC,huahai_farm_runtime;
CREATE FUNCTION farm.overview_iot(selected_units uuid[],selected_stations uuid[],selected_metrics integer[]) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE previous jsonb;readings jsonb;warnings jsonb;
BEGIN
 -- 先执行原完整公司/基地/塘范围验证。
 previous:=farm.overview_iot_pre_collection_066(selected_units,selected_stations,selected_metrics);
 SELECT coalesce(jsonb_agg(x),'[]') INTO readings FROM jsonb_array_elements(previous->'readings') x
 WHERE NOT farm.collection_managed((x->>'gateway_id')::uuid,x->>'asset_id',x->>'point_id');
 WITH channels AS (
  SELECT u.unit_id,u.station_id,c FROM farm.production_units u
  CROSS JOIN LATERAL jsonb_array_elements(farm.collection_current_channels(u.station_id)) c
  WHERE u.unit_id=ANY(selected_units) AND c#>>'{collection_provenance,unit_id}'=u.unit_id::text
   AND (c->>'metric_code')::integer=ANY(selected_metrics)
 ), expected AS (
  SELECT x.*,r.frozen,r.observed_at_ms,r.received_at FROM channels x LEFT JOIN LATERAL(
   SELECT * FROM farm.collection_channel_rows(x.station_id,x.unit_id,NULL,NULL,true,(x.c->>'gateway_id')::uuid,x.c->>'channel_id') LIMIT 1
  ) r ON true
 ) SELECT readings||coalesce(jsonb_agg(c||jsonb_build_object('unit_id',unit_id,'station_id',station_id,
  'observed_at',to_timestamp(observed_at_ms/1000.0),'received_at',received_at,'value_text',frozen->>'value',
  'quality',frozen->>'quality','calibration_state',frozen->>'calibration_state','source_type',frozen->>'source_type')),'[]') INTO readings FROM expected;
 WITH candidates AS (
  SELECT a.*,farm.collection_evidence_target(a.evidence) attribution FROM iot.alerts a
  JOIN iot.stations st ON st.station_id=a.station_id AND st.organization_id=farm.company()
  WHERE a.status IN ('OPEN','ACKNOWLEDGED')
 ), matched AS (
  SELECT a.alert_id,CASE WHEN a.attribution->>'managed'='true' THEN (a.attribution->>'business_station_id')::uuid ELSE a.station_id END station_id,
   a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   ARRAY(SELECT u.unit_id FROM farm.production_units u WHERE u.unit_id=ANY(selected_units) AND (
    a.attribution->>'managed'='true' AND a.attribution->>'resolution_state'='RESOLVED' AND a.attribution->>'unit_id'=u.unit_id::text
    OR a.attribution->>'managed'='false' AND u.station_id=a.station_id AND (a.evidence->>'unit_id'=u.unit_id::text
     OR EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=u.unit_id AND b.point_id::text=a.evidence->>'point_id'
      AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at))))) unit_ids
  FROM candidates a WHERE a.attribution->>'managed'='false' OR a.attribution->>'resolution_state'='RESOLVED'
 ) SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.triggered_at DESC,x.alert_id),'[]') INTO warnings
 FROM (SELECT * FROM matched WHERE cardinality(unit_ids)>0 OR station_id=ANY(selected_stations) ORDER BY triggered_at DESC,alert_id LIMIT 100001) x;
 IF jsonb_array_length(readings)>100000 OR jsonb_array_length(warnings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 RETURN jsonb_build_object('readings',readings,'alerts',warnings);
END $$;
ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) TO huahai_farm_runtime;

DO $$ BEGIN
 IF to_regclass('iot.water_monitor_commissioning') IS NOT NULL THEN
  GRANT SELECT ON iot.water_monitor_commissioning TO huahai_farm_iot_read_owner;
  CREATE POLICY collection_monitor_internal_read ON iot.water_monitor_commissioning
   FOR SELECT TO huahai_farm_iot_read_owner USING(true);
 END IF;
END $$;
CREATE FUNCTION farm.collection_monitor_event_time(value text) RETURNS timestamptz
LANGUAGE plpgsql STABLE SET search_path=pg_catalog AS $$
BEGIN RETURN value::timestamptz;
EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN RETURN NULL;
END $$;
ALTER FUNCTION farm.collection_monitor_event_time(text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_monitor_event_time(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_monitor_event_time(text) TO huahai_farm_water_read_owner;
CREATE FUNCTION farm.collection_saved_monitor_events(target uuid,selected_unit uuid DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;
BEGIN
 IF to_regclass('iot.water_monitor_commissioning') IS NULL THEN RETURN jsonb_build_object('items','[]'::jsonb,'has_more',false); END IF;
 EXECUTE $events$
 WITH candidates AS (
  SELECT event.value AS e,farm.collection_evidence_target(event.value) attribution
  FROM iot.water_monitor_commissioning saved JOIN iot.stations source ON source.station_id=saved.station_id
  JOIN iot.stations business ON business.station_id=$1 AND business.organization_id=source.organization_id
  CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(saved.state->'events')='array'
   THEN saved.state->'events' ELSE '[]'::jsonb END) event(value)
  WHERE saved.purpose='COMMISSIONING'
 ), selected AS (
  SELECT * FROM candidates WHERE attribution->>'managed'='true' AND attribution->>'resolution_state'='RESOLVED'
   AND attribution->>'business_station_id'=$1::text AND ($2 IS NULL OR attribution->>'unit_id'=$2::text)
  ORDER BY farm.collection_monitor_event_time(e->>'first_seen_at') DESC NULLS LAST,e->>'id' DESC LIMIT 101
 ), limited AS (
  SELECT * FROM selected ORDER BY farm.collection_monitor_event_time(e->>'first_seen_at') DESC NULLS LAST,e->>'id' DESC LIMIT 100
 ) SELECT jsonb_build_object('items',coalesce((SELECT jsonb_agg(jsonb_build_object(
  'id',e->'id','key',e->'key','kind',e->'kind','label',e->'label','detail',e->'detail','status',e->'status',
  'first_seen_at',e->'first_seen_at','resolved_at',e->'resolved_at',
  'gateway_id',e->'gateway_id','channel_id',e->'channel_id','asset_id',e->'asset_id',
  'collection_provenance',attribution) ORDER BY farm.collection_monitor_event_time(e->>'first_seen_at') DESC NULLS LAST,e->>'id' DESC)
  FROM limited),'[]'::jsonb),'has_more',(SELECT count(*)>100 FROM selected))
 $events$ INTO result USING target,selected_unit;
 RETURN result;
END $$;
ALTER FUNCTION farm.collection_saved_monitor_events(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_saved_monitor_events(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_saved_monitor_events(uuid,uuid) TO huahai_admin_data_rpc_owner,huahai_farm_water_read_owner;
CREATE FUNCTION admin_rpc.collection_monitor_history(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iot AS $$
DECLARE local_events jsonb;resolved jsonb;
BEGIN
 PERFORM admin_rpc.disease_demo_assert(target,false);
 SELECT coalesce(jsonb_agg(e.value ORDER BY e.n),'[]') INTO local_events
 FROM iot.water_monitor_commissioning saved CROSS JOIN LATERAL jsonb_array_elements(
  CASE WHEN jsonb_typeof(saved.state->'events')='array' THEN saved.state->'events' ELSE '[]'::jsonb END)
  WITH ORDINALITY e(value,n) WHERE saved.station_id=target AND saved.purpose='COMMISSIONING'
   AND farm.collection_evidence_target(e.value)->>'managed'='false';
 resolved:=farm.collection_saved_monitor_events(target,NULL);
 RETURN jsonb_build_object('items',local_events||(resolved->'items'),'has_more',resolved->'has_more');
END $$;
ALTER FUNCTION admin_rpc.collection_monitor_history(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_monitor_history(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_monitor_history(uuid) TO huahai_admin_login;

ALTER FUNCTION farm.water_monitor_saved(uuid,uuid) RENAME TO water_monitor_saved_pre_collection_066;
REVOKE ALL ON FUNCTION farm.water_monitor_saved_pre_collection_066(uuid,uuid) FROM PUBLIC,huahai_farm_runtime;
CREATE FUNCTION farm.water_monitor_saved(selected_unit uuid,selected_station uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;events jsonb;resolved jsonb;event jsonb;truncated boolean;
BEGIN
 -- 原函数先执行完整用户/公司/基地/塘权限；仍只读已保存状态，不调用评估器。
 result:=farm.water_monitor_saved_pre_collection_066(selected_unit,selected_station);
 SELECT coalesce(jsonb_agg(x),'[]') INTO events FROM jsonb_array_elements(result->'items') x
 WHERE farm.collection_evidence_target(x->'evidence')->>'managed'='false';
 resolved:=farm.collection_saved_monitor_events(selected_station,selected_unit);
 FOR event IN SELECT value FROM jsonb_array_elements(resolved->'items') LOOP
  events:=events||jsonb_build_array(jsonb_build_object('event_id',event->'id','kind',event->'kind','label',event->'label',
   'message',event->'detail','status',event->'status','triggered_at',event->'first_seen_at','resolved_at',event->'resolved_at',
   'evidence',jsonb_build_object('gateway_id',event->'gateway_id','channel_id',event->'channel_id',
    'association_basis','COLLECTION_PERIOD','collection_provenance',event->'collection_provenance')));
 END LOOP;
 truncated:=jsonb_array_length(events)>100 OR (resolved->>'has_more')::boolean;
 SELECT coalesce(jsonb_agg(x.value ORDER BY farm.collection_monitor_event_time(x.value->>'triggered_at') DESC NULLS LAST,x.value->>'event_id' DESC),'[]') INTO events
 FROM (SELECT value FROM jsonb_array_elements(events)
  ORDER BY farm.collection_monitor_event_time(value->>'triggered_at') DESC NULLS LAST,value->>'event_id' DESC LIMIT 100) x;
 -- 保留原无分页的最多100条合同；历史不完整，另记跨来源截断，不制造下一页。
 RETURN result||jsonb_build_object('items',events,'has_more',false,'collection_history_truncated',truncated,
  'configuration_state',result->'state','state',CASE WHEN jsonb_array_length(events)>0 THEN 'AVAILABLE' ELSE result->>'state' END,
  'history_source','COLLECTION_PERIOD_WITH_LEGACY_LOCAL');
END $$;
ALTER FUNCTION farm.water_monitor_saved(uuid,uuid) OWNER TO huahai_farm_water_read_owner;
REVOKE ALL ON FUNCTION farm.water_monitor_saved(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.water_monitor_saved(uuid,uuid) TO huahai_farm_runtime;
-- 026 已用 current catalog 逐字段验规则；去掉重复且错误的 technical station 条件。
DO $$ DECLARE definition text;marker text; BEGIN
 definition:=pg_get_functiondef('admin_rpc.water_monitor_configure(uuid,bigint,jsonb,jsonb)'::regprocedure);
 marker:='   OR NOT EXISTS(SELECT 1 FROM iot.gateways WHERE station_id=target AND gateway_id=(rule#>>''{binding,gateway_id}'')::uuid)';
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '066 water configure baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,'');
 definition:=pg_get_functiondef('admin_rpc.water_monitor_initialize(uuid)'::regprocedure);
 marker:=' AND EXISTS(SELECT 1 FROM iot.gateways g WHERE g.station_id=target AND g.gateway_id=(c.binding->>''gateway_id'')::uuid)';
 IF (length(definition)-length(replace(definition,marker,'')))/length(marker)<>1 THEN RAISE EXCEPTION '066 water initialize baseline mismatch'; END IF;
 definition:=replace(definition,marker,'');
 marker:='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
 IF position(marker IN definition)=0 THEN RAISE EXCEPTION '066 water channel baseline mismatch'; END IF;
 EXECUTE replace(definition,marker,'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$');
END $$;

CREATE FUNCTION farm.collection_admin_alerts(identifier uuid DEFAULT NULL) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT coalesce(jsonb_agg(jsonb_build_object('alert_id',a.alert_id,
  'station_id',attribution->'business_station_id','alert_code',a.alert_type,'severity',a.severity,
  'message',a.message,'source_type',a.source_type,'status',a.status,
  'acknowledged_by',coalesce(a.acknowledged_by::text,CASE WHEN a.status='ACKNOWLEDGED' THEN a.handled_by END),
  'acknowledged_at',coalesce(a.acknowledged_at,CASE WHEN a.status='ACKNOWLEDGED' THEN a.handled_at END),
  'resolved_by',a.resolved_by,'resolved_at',a.resolved_at,'suppressed_by',a.suppressed_by,'suppressed_at',a.suppressed_at,
  'disposition_conclusion',a.disposition_conclusion,'disposition_evidence_ref',a.disposition_evidence_ref,
  'version',a.version,'collection_provenance',attribution) ORDER BY a.alert_id),'[]')
 FROM iot.alerts a CROSS JOIN LATERAL(SELECT farm.collection_evidence_target(a.evidence) attribution) proof
 WHERE (identifier IS NULL OR a.alert_id=identifier) AND attribution->>'managed'='true'
  AND attribution->>'resolution_state'='RESOLVED'
  AND iam.capability_allows_station((attribution->>'business_station_id')::uuid)
$$;
ALTER FUNCTION farm.collection_admin_alerts(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_admin_alerts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_admin_alerts(uuid) TO huahai_admin_data_rpc_owner;
CREATE OR REPLACE FUNCTION admin_rpc.list_alerts() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot,farm AS $$
DECLARE result jsonb;
BEGIN
 PERFORM iam.require_capability('alert.read');
 SELECT coalesce(jsonb_agg(admin_rpc.alert_json(a) ORDER BY a.alert_id),'[]') INTO result FROM iot.alerts a
 WHERE farm.collection_evidence_target(a.evidence)->>'managed'='false';
 RETURN result||farm.collection_admin_alerts();
END $$;
CREATE OR REPLACE FUNCTION admin_rpc.get_alert(identifier uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot,farm AS $$
DECLARE row_value iot.alerts%ROWTYPE;managed_rows jsonb;
BEGIN
 PERFORM iam.require_capability('alert.read');
 managed_rows:=farm.collection_admin_alerts(identifier);
 IF jsonb_array_length(managed_rows)>0 THEN RETURN managed_rows->0; END IF;
 SELECT * INTO row_value FROM iot.alerts WHERE alert_id=identifier;
 IF row_value.alert_id IS NULL OR farm.collection_evidence_target(row_value.evidence)->>'managed' IS DISTINCT FROM 'false' THEN RETURN NULL; END IF;
 RETURN admin_rpc.alert_json(row_value);
END $$;

-- 服务器侧栅栏不代表设备断电或已撤回设备队列。保留原 007 draft-only 禁派发门。
CREATE TABLE farm.collection_control_targets (
 plan_id text PRIMARY KEY REFERENCES iot.feeding_plans(plan_id),gateway_id uuid NOT NULL REFERENCES iot.gateways,
 organization_id uuid NOT NULL REFERENCES iot.organizations,target_context jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),CHECK(jsonb_typeof(target_context)='object')
);
ALTER TABLE farm.collection_control_targets ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.collection_control_targets FORCE ROW LEVEL SECURITY;
CREATE POLICY collection_control_internal ON farm.collection_control_targets TO huahai_farm_iot_read_owner USING(true) WITH CHECK(true);
GRANT SELECT,INSERT ON farm.collection_control_targets TO huahai_farm_iot_read_owner;
REVOKE ALL ON farm.collection_control_targets FROM PUBLIC,huahai_farm_runtime,huahai_admin_login;
CREATE TRIGGER collection_control_target_immutable BEFORE UPDATE OR DELETE ON farm.collection_control_targets
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
GRANT SELECT ON iot.feeding_plans,iot.production_batches,farm.cycle_batch_links,farm.unit_cycles TO huahai_farm_iot_read_owner;
CREATE POLICY collection_control_unit_read ON farm.production_units FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY collection_control_cycle_read ON farm.unit_cycles FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY collection_control_link_read ON farm.cycle_batch_links FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY collection_control_plan_read ON iot.feeding_plans FOR SELECT TO huahai_farm_iot_read_owner USING(true);
CREATE POLICY collection_control_batch_read ON iot.production_batches FOR SELECT TO huahai_farm_iot_read_owner USING(true);
-- 行共享锁需要 UPDATE 权限，但此角色没有普通登录或任意 SQL 写入入口。
GRANT UPDATE(control_paused) ON farm.collection_resources TO huahai_farm_iot_read_owner;
CREATE POLICY collection_control_resource_lock ON farm.collection_resources FOR UPDATE TO huahai_farm_iot_read_owner USING(true) WITH CHECK(false);

CREATE FUNCTION farm.collection_locked_control_context(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE org uuid;resource farm.collection_resources%ROWTYPE;context jsonb;
BEGIN
 SELECT s.organization_id INTO org FROM iot.gateways g JOIN iot.stations s USING(station_id) WHERE g.gateway_id=target;
 -- 与首次登记和后续移动共用公司锁，消除“尚无 resource 行”的竞态。
 PERFORM pg_advisory_xact_lock_shared(hashtextextended('farm-collection:'||org::text,0));
 SELECT * INTO resource FROM farm.collection_resources WHERE kind='GATEWAY' AND id=target FOR SHARE;
 context:=farm.collection_control_context(target);
 IF resource.id IS NOT NULL AND (context->>'control_generation' IS DISTINCT FROM resource.control_generation::text
  OR context->>'managed' IS DISTINCT FROM 'true') THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONTROL_STALE'; END IF;
 RETURN context;
END $$;
ALTER FUNCTION farm.collection_locked_control_context(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_locked_control_context(uuid) FROM PUBLIC;

CREATE FUNCTION farm.collection_freeze_control_target() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE org uuid;context jsonb;
BEGIN
 IF NEW.gateway_id IS NULL THEN RETURN NEW; END IF;
 SELECT s.organization_id INTO org FROM iot.production_batches b JOIN iot.stations s USING(station_id)
 WHERE b.batch_id=NEW.batch_id;
 context:=farm.collection_locked_control_context(NEW.gateway_id);
 INSERT INTO farm.collection_control_targets(plan_id,gateway_id,organization_id,target_context)
 VALUES(NEW.plan_id,NEW.gateway_id,org,context);
 RETURN NEW;
END $$;
ALTER FUNCTION farm.collection_freeze_control_target() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_freeze_control_target() FROM PUBLIC;
CREATE TRIGGER collection_freeze_plan_target AFTER INSERT ON iot.feeding_plans
 FOR EACH ROW EXECUTE FUNCTION farm.collection_freeze_control_target();

CREATE FUNCTION farm.collection_assert_control_plan(identifier text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE plan iot.feeding_plans%ROWTYPE;current_context jsonb;frozen_context jsonb;
BEGIN
 SELECT * INTO plan FROM iot.feeding_plans WHERE plan_id=identifier;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 current_context:=farm.collection_locked_control_context(plan.gateway_id);
 IF current_context->>'managed'='false' THEN RETURN; END IF;
 IF current_context->>'managed' IS DISTINCT FROM 'true' OR current_context->>'control_paused' IS DISTINCT FROM 'false'
  OR current_context->>'reconfirmed' IS DISTINCT FROM 'true' OR current_context->>'confirmation_id' IS NULL THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONTROL_PAUSED'; END IF;
 SELECT target_context INTO frozen_context FROM farm.collection_control_targets WHERE plan_id=identifier AND gateway_id=plan.gateway_id;
 IF frozen_context IS NULL OR frozen_context->>'managed' IS DISTINCT FROM 'true'
  OR EXISTS(SELECT 1 FROM unnest(ARRAY['organization_id','gateway_id','control_generation','deployment_period_id',
   'deployment_version','unit_id','equipment_set_hash']) key WHERE frozen_context->key IS DISTINCT FROM current_context->key) THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONTROL_STALE'; END IF;
 IF NOT EXISTS(SELECT 1 FROM farm.production_units u JOIN farm.unit_cycles cycle USING(unit_id)
  JOIN farm.cycle_batch_links link USING(cycle_id) WHERE u.unit_id::text=current_context->>'unit_id'
   AND u.station_id=(SELECT station_id FROM iot.production_batches WHERE batch_id=plan.batch_id)
   AND u.organization_id::text=current_context->>'organization_id'
   AND cycle.state='OPEN' AND cycle.closed_at IS NULL AND link.valid_from<=now()
   AND link.batch_id=plan.batch_id AND link.valid_until IS NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONTROL_TARGET_MISMATCH'; END IF;
END $$;
ALTER FUNCTION farm.collection_assert_control_plan(text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_assert_control_plan(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_assert_control_plan(text) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION farm.collection_command_fence() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 IF TG_OP='INSERT' THEN PERFORM farm.collection_assert_control_plan(NEW.plan_id);
 ELSIF NEW.status='DISPATCHED' AND OLD.status IS DISTINCT FROM 'DISPATCHED' THEN
  PERFORM farm.collection_assert_control_plan(NEW.plan_id); END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION farm.collection_command_fence() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_command_fence() FROM PUBLIC;
CREATE TRIGGER collection_command_current_generation BEFORE INSERT OR UPDATE OF status ON iot.feeding_commands
 FOR EACH ROW EXECUTE FUNCTION farm.collection_command_fence();

GRANT EXECUTE ON FUNCTION farm.collection_locked_control_context(uuid) TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.create_feeding_plan(text,text,text,text,text,text,integer,double precision,text[],timestamptz,uuid,jsonb)
 RENAME TO create_feeding_plan_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.create_feeding_plan_pre_collection_066(text,text,text,text,text,text,integer,double precision,text[],timestamptz,uuid,jsonb)
 FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.create_feeding_plan(station_identifier text,batch_identifier text,gateway_identifier text,
 species_value text,growth_stage_value text,policy_version_value text,remaining_windows_value integer,
 machine_limit_value double precision,evidence_identifiers text[],valid_until_value timestamptz,actor_value uuid,command_value jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot,farm AS $$
DECLARE actor uuid;gateway uuid;
BEGIN
 actor:=iam.require_capability('feeding.plan.create');
 IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 SELECT g.gateway_id INTO gateway FROM iot.gateways g WHERE g.gateway_code=gateway_identifier OR g.gateway_id::text=gateway_identifier
 ORDER BY (g.gateway_code=gateway_identifier) DESC LIMIT 1;
 IF gateway IS NULL OR NOT iam.capability_allows_gateway(gateway) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 -- 公司→资源→旧网关锁；不因 paused 阻止草稿规划，不提升原规划证据资格。
 PERFORM farm.collection_locked_control_context(gateway);
 RETURN admin_rpc.create_feeding_plan_pre_collection_066(station_identifier,batch_identifier,gateway_identifier,
  species_value,growth_stage_value,policy_version_value,remaining_windows_value,machine_limit_value,
  evidence_identifiers,valid_until_value,actor_value,command_value);
END $$;
ALTER FUNCTION admin_rpc.create_feeding_plan(text,text,text,text,text,text,integer,double precision,text[],timestamptz,uuid,jsonb)
 OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.create_feeding_plan(text,text,text,text,text,text,integer,double precision,text[],timestamptz,uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.create_feeding_plan(text,text,text,text,text,text,integer,double precision,text[],timestamptz,uuid,jsonb) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.prepare_feeding_command(text,bigint,uuid,char,timestamptz,jsonb) RENAME TO prepare_feeding_command_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.prepare_feeding_command_pre_collection_066(text,bigint,uuid,char,timestamptz,jsonb) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.prepare_feeding_command(identifier text,expected_version bigint,actor_value uuid,
 supplied_evidence_hash char(64),occurred_at timestamptz,command_value jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot,farm AS $$
DECLARE actor uuid;
BEGIN
 actor:=iam.require_capability('feeding.command.prepare');
 IF actor<>actor_value THEN RAISE EXCEPTION 'HUAI_REASON:AUTH_SESSION_INVALID'; END IF;
 IF NOT EXISTS(SELECT 1 FROM iot.feeding_plans p JOIN iot.production_batches b USING(batch_id)
  WHERE p.plan_id=identifier AND iam.capability_allows_station(b.station_id)) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 -- 必须先复验再触及旧幂等回执；返回旧成功也不能跨代次。
 PERFORM farm.collection_assert_control_plan(identifier);
 RETURN admin_rpc.prepare_feeding_command_pre_collection_066(identifier,expected_version,actor_value,supplied_evidence_hash,occurred_at,command_value);
END $$;
ALTER FUNCTION admin_rpc.prepare_feeding_command(text,bigint,uuid,char,timestamptz,jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.prepare_feeding_command(text,bigint,uuid,char,timestamptz,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.prepare_feeding_command(text,bigint,uuid,char,timestamptz,jsonb) TO huahai_admin_login;

-- 配置计划沿用原配置资格、已发布模板、能力预览与 desired journal；只加当前计划栅栏。
CREATE FUNCTION farm.collection_configuration_plan_context(identifier uuid,side text,target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE change farm.collection_changes%ROWTYPE;installation farm.sensor_installation_periods%ROWTYPE;
DECLARE technical_sites jsonb;business_sites jsonb;
BEGIN
 IF side IS NULL OR side NOT IN ('SOURCE','TARGET') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT * INTO change FROM farm.collection_changes WHERE change_id=identifier;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||change.organization_id::text,0));
 -- 与移动/更正同一公司锁和稳定设备顺序；不跨连接持有写锁。
 PERFORM 1 FROM farm.collection_resources r WHERE r.organization_id=change.organization_id
  AND (r.kind='GATEWAY' AND r.id::text IN (change.payload->>'source_gateway_id',change.payload->>'target_gateway_id')
   OR r.kind='SENSOR' AND r.id::text=change.payload->>'physical_asset_id') ORDER BY r.kind,r.id FOR SHARE;
 SELECT * INTO change FROM farm.collection_changes WHERE change_id=identifier;
 IF change.change_kind<>'TRANSFER' OR change.operation='VOID'
  OR EXISTS(SELECT 1 FROM farm.collection_changes newer WHERE newer.record_id=change.record_id AND newer.revision>change.revision)
  OR target::text IS DISTINCT FROM change.payload->>(CASE WHEN side='SOURCE' THEN 'source_gateway_id' ELSE 'target_gateway_id' END) THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_STALE'; END IF;
 SELECT * INTO installation FROM farm.sensor_installation_periods p
 WHERE p.physical_asset_id::text=change.payload->>'physical_asset_id'
  AND p.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='SENSOR' AND r.id=p.physical_asset_id)
  AND p.valid_from<=now() AND (p.valid_until IS NULL OR p.valid_until>now());
 IF installation.period_id IS NULL OR installation.basis_change_id<>identifier
  OR installation.gateway_id::text IS DISTINCT FROM change.payload->>'target_gateway_id'
  OR installation.technical_asset_id IS DISTINCT FROM change.payload#>>'{configuration_plan,target_device,asset_id}'
  OR installation.point_id IS DISTINCT FROM change.payload#>>'{configuration_plan,target_device,point_id}' THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_STALE'; END IF;
 SELECT jsonb_agg(DISTINCT g.station_id) INTO technical_sites FROM iot.gateways g JOIN iot.stations s USING(station_id)
 WHERE g.gateway_id::text IN(change.payload->>'source_gateway_id',change.payload->>'target_gateway_id')
  AND s.organization_id=change.organization_id AND s.status='ACTIVE' AND g.auth_status<>'REVOKED';
 IF (SELECT count(*) FROM iot.gateways g JOIN iot.stations s USING(station_id)
  WHERE g.gateway_id::text IN(change.payload->>'source_gateway_id',change.payload->>'target_gateway_id')
   AND s.organization_id=change.organization_id AND s.status='ACTIVE' AND g.auth_status<>'REVOKED')<>2 THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_STALE'; END IF;
 SELECT coalesce(jsonb_agg(DISTINCT d.station_id),'[]') INTO business_sites FROM farm.gateway_deployment_periods d
 JOIN iot.stations s USING(station_id) WHERE d.gateway_id::text IN(change.payload->>'source_gateway_id',change.payload->>'target_gateway_id')
  AND d.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='GATEWAY' AND r.id=d.gateway_id)
  AND d.valid_from<=now() AND (d.valid_until IS NULL OR d.valid_until>now()) AND s.status='ACTIVE';
 IF EXISTS(SELECT 1 FROM farm.gateway_deployment_periods d JOIN iot.stations s USING(station_id)
  WHERE d.gateway_id::text IN(change.payload->>'source_gateway_id',change.payload->>'target_gateway_id')
   AND d.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='GATEWAY' AND r.id=d.gateway_id)
   AND d.valid_from<=now() AND (d.valid_until IS NULL OR d.valid_until>now()) AND s.status<>'ACTIVE') THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN jsonb_build_object('organization_id',change.organization_id,'source_gateway_id',change.payload->'source_gateway_id',
  'target_gateway_id',change.payload->'target_gateway_id','source_asset_id',change.payload#>'{source_installation,technical_asset_id}',
  'target_device',change.payload#>'{configuration_plan,target_device}',
  'technical_station_ids',technical_sites,'business_station_ids',business_sites);
END $$;
ALTER FUNCTION farm.collection_configuration_plan_context(uuid,text,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_configuration_plan_context(uuid,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_configuration_plan_context(uuid,text,uuid) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.collection_plan_scope(context jsonb,action text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam AS $$
DECLARE actor uuid;org uuid;site jsonb;global_scope boolean;
BEGIN
 IF action IS NULL OR action NOT IN ('gateway.update','gateway.read','sensor.create') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 actor:=iam.require_capability(action);org:=(context->>'organization_id')::uuid;
 IF NOT iam.function_row_allows(actor,org,CASE WHEN action='sensor.create' THEN 'gateway.update' ELSE action END)
  OR action='sensor.create' AND NOT iam.function_row_allows(actor,org,'sensor.create') THEN
  RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
 SELECT EXISTS(SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING(role_id) WHERE ur.user_id=actor
  AND r.status='ACTIVE' AND (r.role_code='PLATFORM_SUPER_ADMIN' OR action='gateway.read' AND r.role_code='AUDITOR')
  AND ur.valid_from<=now() AND (ur.valid_until IS NULL OR ur.valid_until>now())) INTO global_scope;
 IF NOT global_scope AND NOT EXISTS(SELECT 1 FROM iam.user_organization_scopes s WHERE s.user_id=actor
  AND s.organization_id=org AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) THEN
  RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 IF NOT global_scope AND iam.station_scope_is_restricted(actor) THEN
  FOR site IN SELECT value FROM jsonb_array_elements((context->'technical_station_ids')||(context->'business_station_ids')) LOOP
   IF NOT EXISTS(SELECT 1 FROM iam.user_station_scopes s WHERE s.user_id=actor AND s.station_id=(site#>>'{}')::uuid
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
  END LOOP;
 END IF;
END $$;
ALTER FUNCTION admin_rpc.collection_plan_scope(jsonb,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_plan_scope(jsonb,text) FROM PUBLIC,huahai_admin_login;

CREATE FUNCTION farm.collection_configuration_scope_context(target uuid,writing boolean) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE context jsonb;org uuid;technical uuid;deployment farm.gateway_deployment_periods%ROWTYPE;
BEGIN
 -- CONFIG 修复不检查 paused；只借用同一锁序，不能绕过当前业务基地权限。
 IF writing THEN
  SELECT s.organization_id INTO org FROM iot.gateways g JOIN iot.stations s USING(station_id) WHERE g.gateway_id=target;
  PERFORM pg_advisory_xact_lock(hashtextextended('farm-collection:'||org::text,0));
 END IF;
 context:=farm.collection_locked_control_context(target);
 IF NOT EXISTS(SELECT 1 FROM farm.gateway_deployment_periods WHERE gateway_id=target) THEN
  RETURN jsonb_build_object('managed',false); END IF;
 SELECT s.organization_id,g.station_id INTO org,technical FROM iot.gateways g JOIN iot.stations s USING(station_id)
 WHERE g.gateway_id=target;
 SELECT * INTO deployment FROM farm.gateway_deployment_periods d WHERE d.gateway_id=target
  AND d.version=(SELECT r.timeline_version FROM farm.collection_resources r WHERE r.kind='GATEWAY' AND r.id=target)
  AND d.valid_from<=now() AND (d.valid_until IS NULL OR d.valid_until>now());
 IF deployment.period_id IS NULL OR deployment.organization_id IS DISTINCT FROM org OR NOT EXISTS(
  SELECT 1 FROM iot.stations s JOIN iot.organizations o USING(organization_id)
  WHERE s.station_id=deployment.station_id AND s.status='ACTIVE' AND o.status='ACTIVE') THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_DEPLOYMENT_UNPROVEN'; END IF;
 RETURN jsonb_build_object('managed',true,'organization_id',org,
  'technical_station_ids',jsonb_build_array(technical),'business_station_ids',jsonb_build_array(deployment.station_id));
END $$;
ALTER FUNCTION farm.collection_configuration_scope_context(uuid,boolean) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.collection_configuration_scope_context(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.collection_configuration_scope_context(uuid,boolean) TO huahai_admin_data_rpc_owner;
CREATE FUNCTION admin_rpc.collection_configuration_guard(target uuid,action text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,admin_rpc,farm AS $$
DECLARE context jsonb;
BEGIN
 IF action NOT IN ('gateway.update','gateway.read') THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 PERFORM iam.require_capability(action);
 context:=farm.collection_configuration_scope_context(target,action='gateway.update');
 IF context->>'managed'='true' THEN PERFORM admin_rpc.collection_plan_scope(context,action); END IF;
END $$;
ALTER FUNCTION admin_rpc.collection_configuration_guard(uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_configuration_guard(uuid,text) FROM PUBLIC,huahai_admin_login;

ALTER FUNCTION admin_rpc.sensor_configuration_get(uuid) RENAME TO sensor_configuration_get_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_get_pre_collection_066(uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.sensor_configuration_get(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.collection_configuration_guard(target,'gateway.read');
 RETURN admin_rpc.sensor_configuration_get_pre_collection_066(target);
END $$;
ALTER FUNCTION admin_rpc.sensor_configuration_get(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_get(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_configuration_get(uuid) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.sensor_configuration_replay(uuid,text,text) RENAME TO sensor_configuration_replay_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_replay_pre_collection_066(uuid,text,text) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.sensor_configuration_replay(target uuid,key text,digest_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.collection_configuration_guard(target,'gateway.update');
 RETURN admin_rpc.sensor_configuration_replay_pre_collection_066(target,key,digest_value);
END $$;
ALTER FUNCTION admin_rpc.sensor_configuration_replay(uuid,text,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_replay(uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_configuration_replay(uuid,text,text) TO huahai_admin_login;
ALTER FUNCTION admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) RENAME TO sensor_configuration_save_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_save_pre_collection_066(uuid,bigint,text,text,text,text,uuid) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.sensor_configuration_save(target uuid,expected bigint,raw text,payload_digest text,
 key text,request_digest text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.collection_configuration_guard(target,'gateway.update');
 RETURN admin_rpc.sensor_configuration_save_pre_collection_066(target,expected,raw,payload_digest,key,request_digest,trace);
END $$;
ALTER FUNCTION admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_configuration_save(uuid,bigint,text,text,text,text,uuid) TO huahai_admin_login;
ALTER FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb) RENAME TO sensor_configuration_metric_preview_pre_collection_066;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_metric_preview_pre_collection_066(uuid,jsonb) FROM PUBLIC,huahai_admin_login;
CREATE FUNCTION admin_rpc.sensor_configuration_metric_preview(target uuid,body jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc AS $$
BEGIN
 PERFORM admin_rpc.collection_configuration_guard(target,'gateway.read');
 RETURN admin_rpc.sensor_configuration_metric_preview_pre_collection_066(target,body);
END $$;
ALTER FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_configuration_metric_preview(uuid,jsonb) TO huahai_admin_login;

-- 原 save 已先验证并锁定全局技术身份；新归属实例只从该可信归档产生，绝不从raw猜。
CREATE FUNCTION farm.collection_saved_configuration_lineage() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
BEGIN
 PERFORM farm.collection_reconcile_saved_configuration(NEW.gateway_id,NEW.revision);
 RETURN NEW;
END $$;
ALTER FUNCTION farm.collection_saved_configuration_lineage() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION farm.collection_saved_configuration_lineage() FROM PUBLIC,huahai_admin_login;
CREATE TRIGGER collection_saved_configuration_lineage AFTER INSERT ON iot.sensor_configuration_versions
 FOR EACH ROW EXECUTE FUNCTION farm.collection_saved_configuration_lineage();

CREATE FUNCTION admin_rpc.collection_configuration_authorize(target uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
BEGIN
 PERFORM iam.require_capability('gateway.update');
 IF NOT iam.capability_allows_gateway(target) OR NOT EXISTS(SELECT 1 FROM iot.gateways g
  JOIN iot.stations s USING(station_id) JOIN iot.organizations o USING(organization_id)
  WHERE g.gateway_id=target AND g.auth_status<>'REVOKED' AND s.status='ACTIVE' AND o.status='ACTIVE') THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN true;
END $$;
ALTER FUNCTION admin_rpc.collection_configuration_authorize(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_configuration_authorize(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_configuration_authorize(uuid) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.collection_configuration_target_authorize(target uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,iot AS $$
DECLARE actor uuid;org uuid;
BEGIN
 actor:=iam.require_capability('sensor.create');
 SELECT s.organization_id INTO org FROM iot.gateways g
  JOIN iot.stations s USING(station_id) JOIN iot.organizations o USING(organization_id)
  WHERE g.gateway_id=target AND g.auth_status<>'REVOKED' AND s.status='ACTIVE' AND o.status='ACTIVE';
 IF org IS NULL OR NOT iam.capability_allows_gateway(target)
  OR NOT iam.function_row_allows(actor,org,'gateway.update') THEN
  RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
 RETURN true;
END $$;
ALTER FUNCTION admin_rpc.collection_configuration_target_authorize(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_configuration_target_authorize(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_configuration_target_authorize(uuid) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.collection_plan_point_create(identifier uuid,target uuid,point uuid,command_id uuid,reason text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot,farm AS $$
DECLARE actor uuid;context jsonb;station uuid;org uuid;result jsonb;inserted integer;
BEGIN
 actor:=iam.require_capability('sensor.create');
 IF command_id IS NULL OR reason IS NULL OR length(btrim(reason)) NOT BETWEEN 1 AND 2000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 PERFORM admin_rpc.collection_configuration_target_authorize(target);
 context:=farm.collection_configuration_plan_context(identifier,'TARGET',target);
 PERFORM admin_rpc.collection_plan_scope(context,'sensor.create');
 IF point IS NULL OR point::text IS DISTINCT FROM context#>>'{target_device,point_id}' THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_STALE'; END IF;
 SELECT g.station_id,s.organization_id INTO station,org FROM iot.gateways g JOIN iot.stations s USING(station_id)
 JOIN iot.organizations o USING(organization_id) WHERE g.gateway_id=target AND g.auth_status<>'REVOKED'
  AND s.status='ACTIVE' AND o.status='ACTIVE';
 IF station IS NULL OR org::text IS DISTINCT FROM context->>'organization_id' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 INSERT INTO iot.measurement_points(point_id,station_id,name,created_by)
 VALUES(point,station,'移接采集点 '||left(point::text,8),actor) ON CONFLICT(point_id) DO NOTHING;
 GET DIAGNOSTICS inserted=ROW_COUNT;
 SELECT jsonb_build_object('point_id',point_id,'name',name) INTO result FROM iot.measurement_points WHERE point_id=point AND station_id=station;
 IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_POINT_CONFLICT'; END IF;
 IF inserted=1 THEN PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','collection.configuration.point',
  'idempotency_key_hash',encode(public.digest(identifier::text||':'||command_id::text,'sha256'),'hex'),
  'audit_event',jsonb_build_object('trace_id',command_id,'occurred_at',now(),'organization_id',org,'station_id',station,
   'reason_code','COLLECTION_PLAN_POINT_CREATED','reason',reason)),'measurement_point',point::text,NULL,result); END IF;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.collection_plan_point_create(uuid,uuid,uuid,uuid,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_plan_point_create(uuid,uuid,uuid,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_plan_point_create(uuid,uuid,uuid,uuid,text) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.collection_plan_configuration_replay(identifier uuid,side text,target uuid,key text,digest_value text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE context jsonb;
BEGIN
 PERFORM admin_rpc.collection_configuration_authorize(target);
 context:=farm.collection_configuration_plan_context(identifier,side,target);
 PERFORM admin_rpc.collection_plan_scope(context,'gateway.update');
 IF side='TARGET' AND NOT iam.function_row_allows(iam.require_capability('gateway.update'),
  (context->>'organization_id')::uuid,'sensor.create') THEN RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
 RETURN admin_rpc.sensor_configuration_replay(target,key,digest_value);
END $$;
ALTER FUNCTION admin_rpc.collection_plan_configuration_replay(uuid,text,uuid,text,text) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_plan_configuration_replay(uuid,text,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_plan_configuration_replay(uuid,text,uuid,text,text) TO huahai_admin_login;

CREATE FUNCTION admin_rpc.collection_plan_configuration_save(identifier uuid,side text,target uuid,expected bigint,raw text,
 payload_digest text,key text,request_digest text,trace uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iot,farm AS $$
DECLARE context jsonb;cached jsonb;previous jsonb;proposed jsonb;expected_devices jsonb;actual_devices jsonb;
BEGIN
 PERFORM admin_rpc.collection_configuration_authorize(target);
 context:=farm.collection_configuration_plan_context(identifier,side,target);
 PERFORM admin_rpc.collection_plan_scope(context,'gateway.update');
 IF side='TARGET' AND NOT iam.function_row_allows(iam.require_capability('gateway.update'),
  (context->>'organization_id')::uuid,'sensor.create') THEN RAISE EXCEPTION 'HUAI_REASON:FUNCTION_FORBIDDEN'; END IF;
 cached:=admin_rpc.sensor_configuration_replay(target,key,request_digest);
 IF cached IS NOT NULL THEN RETURN cached; END IF;
 SELECT v.canonical_payload::jsonb INTO previous FROM iot.sensor_configuration_state cs
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=cs.gateway_id AND v.revision=cs.desired_revision
 WHERE cs.gateway_id=target AND cs.desired_revision=expected;
 IF previous IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CONFIG_VERSION_CONFLICT'; END IF;
 IF raw IS NULL OR octet_length(raw)>32768 THEN RAISE EXCEPTION 'HUAI_REASON:CONFIGURATION_INVALID'; END IF;
 proposed:=raw::jsonb;
 IF proposed-ARRAY['schema','revision','devices'] IS DISTINCT FROM previous-ARRAY['schema','revision','devices'] THEN
  RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_MISMATCH'; END IF;
 IF side='SOURCE' THEN
  SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'),'[]') INTO expected_devices
  FROM jsonb_array_elements(previous->'devices') d WHERE d->>'asset_id' IS DISTINCT FROM context->>'source_asset_id';
 ELSE
  SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'),'[]') INTO expected_devices
  FROM jsonb_array_elements((previous->'devices')||jsonb_build_array(context->'target_device')) d;
 END IF;
 SELECT coalesce(jsonb_agg(d ORDER BY d->>'asset_id'),'[]') INTO actual_devices FROM jsonb_array_elements(proposed->'devices') d;
 IF actual_devices IS DISTINCT FROM expected_devices THEN RAISE EXCEPTION 'HUAI_REASON:COLLECTION_CONFIGURATION_PLAN_MISMATCH'; END IF;
 RETURN admin_rpc.sensor_configuration_save(target,expected,raw,payload_digest,key,request_digest,trace);
END $$;
ALTER FUNCTION admin_rpc.collection_plan_configuration_save(uuid,text,uuid,bigint,text,text,text,text,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.collection_plan_configuration_save(uuid,text,uuid,bigint,text,text,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.collection_plan_configuration_save(uuid,text,uuid,bigint,text,text,text,text,uuid) TO huahai_admin_login;

COMMIT;
