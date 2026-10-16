-- Private, scoped bridge to existing durable IoT observations; no device writes.
BEGIN;
DO $$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_iot_read_owner') THEN
  CREATE ROLE huahai_farm_iot_read_owner NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
END $$;
ALTER ROLE huahai_farm_iot_read_owner NOLOGIN NOINHERIT NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
GRANT USAGE ON SCHEMA farm,iot,iam,public TO huahai_farm_iot_read_owner;
-- Existing PUBLIC RLS policies still evaluate these fail-closed IAM predicates.
GRANT EXECUTE ON FUNCTION iam.capability_allows(uuid,uuid),iam.capability_allows_station(uuid),
 iam.capability_allows_gateway(uuid) TO huahai_farm_iot_read_owner;
GRANT SELECT ON farm.production_units,farm.company_memberships,farm.member_scopes,
 farm.unit_point_bindings,farm.management_groups TO huahai_farm_iot_read_owner;
GRANT SELECT ON iot.stations,iot.organizations,iot.gateways,iot.measurement_points,
 iot.sensor_configuration_versions,iot.sensor_configuration_state,iot.channel_ingest,
 iot.channel_public_latest,iot.alerts,iot.decision_advice TO huahai_farm_iot_read_owner;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['stations','organizations','gateways','measurement_points',
  'sensor_configuration_versions','sensor_configuration_state','channel_ingest','channel_public_latest',
  'alerts','decision_advice'] LOOP
  EXECUTE format('CREATE POLICY farm_iot_reader ON iot.%I FOR SELECT TO huahai_farm_iot_read_owner USING(true)',t);
 END LOOP;
END $$;
CREATE FUNCTION farm.can_read_unit(target uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS(SELECT 1 FROM farm.production_units u
 JOIN iot.stations st ON st.station_id=u.station_id AND st.organization_id=u.organization_id
 JOIN iot.organizations o ON o.organization_id=u.organization_id
 JOIN farm.company_memberships m ON m.organization_id=u.organization_id AND m.user_id=farm.actor()
 WHERE u.unit_id=target AND u.organization_id=farm.company() AND m.status='ACTIVE'
  AND st.status='ACTIVE' AND o.status='ACTIVE'
  AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
   WHERE s.membership_id=m.membership_id AND s.organization_id=m.organization_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())
    AND (s.station_id=u.station_id OR s.group_id=u.group_id OR s.unit_id=u.unit_id))))
$$;
ALTER FUNCTION farm.can_read_unit(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.can_read_unit(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.can_read_unit(uuid) TO huahai_farm_runtime;
CREATE FUNCTION farm.iot_unit_telemetry(selected_unit UUID,selected_metric INTEGER,
 since_ms BIGINT,until_ms BIGINT,latest_only BOOLEAN,selected_gateway UUID DEFAULT NULL,
 selected_channel TEXT DEFAULT NULL, selected_buckets integer DEFAULT 200) RETURNS JSONB
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result JSONB; target uuid;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE unit_id=selected_unit;
 IF selected_buckets NOT BETWEEN 1 AND 500 OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND (since_ms<0 OR since_ms>4102444800000))
  OR (until_ms IS NOT NULL AND (until_ms<0 OR until_ms>4102444800000))
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND (length(selected_channel) NOT BETWEEN 1 AND 128 OR selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]*$')) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF selected_gateway IS NOT NULL AND NOT EXISTS(SELECT 1 FROM iot.gateways WHERE gateway_id=selected_gateway AND station_id=target) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 WITH events AS (
  SELECT e.* FROM iot.channel_ingest e WHERE NOT latest_only AND e.station_id=target AND e.state='STORED'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
  UNION ALL
  SELECT e.* FROM iot.channel_public_latest x JOIN iot.channel_ingest e USING(event_id)
   WHERE latest_only AND x.station_id=target AND e.state='STORED'
 ), rows AS (
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,g.gateway_id,
   to_jsonb(g)->>'display_name' AS display_name,g.gateway_code,
   d->>'asset_id' asset_id,d->>'point_id' point_id,c->>'channel_id' channel_id,
   d->>'bus_id' bus_id,(d->>'modbus_address')::integer modbus_address,p.name point_name
  FROM events e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=e.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  LEFT JOIN iot.measurement_points p ON p.point_id::text=d->>'point_id' AND p.station_id=target
  WHERE e.station_id=target AND g.station_id=target AND v.station_id=target AND v.node_id=g.node_id
   AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND EXISTS(SELECT 1 FROM farm.unit_point_bindings binding
     WHERE binding.unit_id=selected_unit AND binding.organization_id=farm.company()
       AND binding.station_id=target AND binding.point_id::text=d->>'point_id'
       AND binding.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
       AND (binding.valid_until IS NULL OR binding.valid_until>to_timestamp(e.observed_at_ms/1000.0))
       AND (NOT latest_only OR binding.valid_from<=now() AND (binding.valid_until IS NULL OR binding.valid_until>now())))
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND EXISTS(SELECT 1 FROM jsonb_array_elements(d->'template'->'outputs') o
    WHERE o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
     AND o->>'unit'=e.frozen->>'unit')
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms) AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR g.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (NOT latest_only OR (g.auth_status='ACTIVE' AND cs.reported_revision=v.revision
    AND cs.reported_hash=v.payload_hash AND d->>'enabled'='true' AND c->>'enabled'='true'))
 ), bucketed AS (
  SELECT * FROM rows r WHERE latest_only
  UNION ALL
  SELECT sampled.* FROM (
   SELECT DISTINCT ON (floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms))) r.*
   FROM rows r WHERE NOT latest_only
   ORDER BY floor((r.observed_at_ms-since_ms)::numeric*selected_buckets/(until_ms-since_ms)),r.observed_at_ms DESC,r.event_id DESC
  ) sampled
 ), chosen AS (
  SELECT * FROM bucketed r WHERE NOT latest_only OR NOT EXISTS(
   SELECT 1 FROM rows newer WHERE newer.gateway_id=r.gateway_id AND newer.channel_id=r.channel_id
    AND (newer.observed_at_ms,newer.event_id)>(r.observed_at_ms,r.event_id))
  ORDER BY observed_at_ms DESC,event_id LIMIT CASE WHEN latest_only THEN 10001 ELSE 1001 END
 )
 SELECT coalesce(jsonb_agg(jsonb_build_object(
  'telemetry_id','channel-'||r.event_id::text,'observation_event_id',NULL,'correction_eligible',false,
  'station_id',target,'gateway_id',r.gateway_id,'sensor_id',NULL,'channel_id',r.channel_id,
  'asset_id',r.asset_id,'point_id',r.point_id,'point_name',r.point_name,
  'gateway_name',coalesce(r.display_name,r.gateway_code),'bus_id',r.bus_id,'modbus_address',r.modbus_address,
  'metric_code',(r.frozen->>'metric_code')::integer,'unit',r.frozen->>'unit',
  'observed_at',to_timestamp(r.observed_at_ms/1000.0),'received_at',r.received_at,
  'config_revision',(r.frozen->>'config_revision')::bigint,'binding_revision',(r.frozen->>'binding_revision')::bigint,
  'original',jsonb_build_object('value_text',r.frozen->>'value','source_type',r.frozen->>'source_type',
   'quality',r.frozen->>'quality','calibration_state',r.frozen->>'calibration_state',
   'control_eligible',coalesce((r.frozen->>'control_eligible')::boolean,false)),
  'effective_overlay',NULL,'view_kind','RAW_OBSERVATION','corrections_applied',false,
  'effective_corrections','{}'::jsonb,'storage_source','CHANNEL_DURABLE_PROJECTION','tdengine_queried',false
 ) ORDER BY r.observed_at_ms,r.event_id),'[]'::jsonb) INTO result FROM chosen r;
 RETURN result;
END $$;
ALTER FUNCTION farm.iot_unit_telemetry(UUID,INTEGER,BIGINT,BIGINT,BOOLEAN,UUID,TEXT,INTEGER) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_unit_telemetry(UUID,INTEGER,BIGINT,BIGINT,BOOLEAN,UUID,TEXT,INTEGER) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_unit_telemetry(UUID,INTEGER,BIGINT,BIGINT,BOOLEAN,UUID,TEXT,INTEGER) TO huahai_farm_runtime;
CREATE FUNCTION farm.iot_unit_alerts(selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 IF NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(row_to_json(x)),'[]'::jsonb) INTO result FROM (
  SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   'POINT_BINDING'::text AS association_basis,'UNIT'::text AS actual_scope
  FROM iot.alerts a JOIN farm.production_units u ON u.station_id=a.station_id AND u.unit_id=selected_unit
  WHERE a.evidence->>'unit_id'=selected_unit::text OR EXISTS(
   SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit AND b.point_id::text=a.evidence->>'point_id'
    AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at))
  ORDER BY a.triggered_at DESC,a.alert_id LIMIT 201
 ) x;
 RETURN result;
END $$;
ALTER FUNCTION farm.iot_unit_alerts(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_unit_alerts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_unit_alerts(uuid) TO huahai_farm_runtime;
COMMIT;
