-- 首页清单只记录职责与偏好，不改变资源授权或生产事实。
BEGIN;
CREATE TABLE farm.member_responsibilities (
 organization_id uuid NOT NULL,membership_id uuid NOT NULL,version bigint NOT NULL DEFAULT 0,
 unit_ids uuid[] NOT NULL DEFAULT '{}',updated_by uuid NOT NULL REFERENCES farm.business_users,
 updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,membership_id),
 FOREIGN KEY(organization_id,membership_id) REFERENCES farm.company_memberships(organization_id,membership_id)
);
CREATE TABLE farm.member_follows (
 organization_id uuid NOT NULL,membership_id uuid NOT NULL,version bigint NOT NULL DEFAULT 0,
 unit_ids uuid[] NOT NULL DEFAULT '{}',updated_by uuid NOT NULL REFERENCES farm.business_users,
 updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,membership_id),
 FOREIGN KEY(organization_id,membership_id) REFERENCES farm.company_memberships(organization_id,membership_id)
);
CREATE TABLE farm.overview_settings (
 organization_id uuid PRIMARY KEY REFERENCES iot.organizations,version bigint NOT NULL DEFAULT 0,
 metric_codes integer[] NOT NULL,updated_by uuid NOT NULL REFERENCES farm.business_users,
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE farm.overview_configuration_audits (
 audit_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 actor_id uuid NOT NULL REFERENCES farm.business_users,kind text NOT NULL,target_id uuid NOT NULL,
 previous_value jsonb NOT NULL,new_value jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now()
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['member_responsibilities','member_follows','overview_settings','overview_configuration_audits'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
 END LOOP;
END $$;
CREATE POLICY own_follows ON farm.member_follows AS RESTRICTIVE
 USING(EXISTS(SELECT 1 FROM farm.company_memberships m WHERE m.membership_id=member_follows.membership_id AND m.user_id=farm.actor()))
 WITH CHECK(EXISTS(SELECT 1 FROM farm.company_memberships m WHERE m.membership_id=member_follows.membership_id AND m.user_id=farm.actor()));
GRANT SELECT,INSERT,UPDATE ON farm.member_responsibilities,farm.member_follows,farm.overview_settings TO huahai_farm_runtime;
GRANT SELECT,INSERT ON farm.overview_configuration_audits TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.overview_configuration_audits
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
-- 单次集合查询当前绑定与正式来源；不调用大屏初始化/评估，不逐塘读取历史。
CREATE FUNCTION farm.overview_iot(selected_units uuid[],selected_stations uuid[],selected_metrics integer[])
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE readings jsonb; warnings jsonb;
BEGIN
 IF selected_units IS NULL OR selected_stations IS NULL OR selected_metrics IS NULL
 OR cardinality(selected_units)>10000 OR cardinality(selected_stations)>10000 OR cardinality(selected_metrics)>12
 OR EXISTS(SELECT 1 FROM unnest(selected_units) x WHERE NOT farm.can_read_unit(x))
 OR EXISTS(SELECT 1 FROM unnest(selected_stations) x WHERE NOT EXISTS(
  SELECT 1 FROM iot.stations st JOIN farm.company_memberships m ON m.organization_id=st.organization_id
  WHERE st.station_id=x AND st.organization_id=farm.company() AND m.user_id=farm.actor() AND m.status='ACTIVE'
  AND (m.scope_mode='ALL_COMPANY' OR EXISTS(SELECT 1 FROM farm.member_scopes s
   WHERE s.membership_id=m.membership_id AND s.station_id=x AND s.valid_from<=now()
   AND (s.valid_until IS NULL OR s.valid_until>now()))))) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 WITH bound AS (
  SELECT DISTINCT b.unit_id,b.station_id,b.point_id,p.name point_name FROM farm.unit_point_bindings b
  JOIN iot.measurement_points p ON p.point_id=b.point_id AND p.station_id=b.station_id
  WHERE b.organization_id=farm.company() AND b.unit_id=ANY(selected_units)
  AND b.valid_from<=now() AND (b.valid_until IS NULL OR b.valid_until>now())
 ), expected AS (
  SELECT b.*,g.gateway_id,g.gateway_code,d->>'asset_id' asset_id,c->>'channel_id' channel_id,
   (o->>'metric_code')::integer metric_code,o->>'unit' unit,v.revision,v.payload_hash,
   c->>'binding_revision' binding_revision,g.auth_status,cs.reported_revision,cs.reported_hash
  FROM bound b JOIN iot.gateways g ON g.station_id=b.station_id
  JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id AND v.revision=cs.reported_revision AND v.station_id=b.station_id AND v.node_id=g.node_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d->'template'->'outputs') o
  WHERE d->>'point_id'=b.point_id::text AND d->>'enabled'='true' AND c->>'enabled'='true'
  AND o->>'channel_key'=c->>'channel_key' AND (o->>'metric_code')::integer=ANY(selected_metrics)
 ), chosen AS (
  SELECT x.*,e.event_id,e.observed_at_ms,e.received_at,e.frozen FROM expected x
  LEFT JOIN iot.channel_public_latest pl ON pl.gateway_id=x.gateway_id AND pl.channel_id=x.channel_id AND pl.config_revision=x.revision
  LEFT JOIN iot.channel_ingest e ON e.event_id=pl.event_id AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND e.frozen->>'config_revision'=x.revision::text AND e.frozen->>'asset_id'=x.asset_id
   AND e.frozen->>'point_id'=x.point_id::text AND e.frozen->>'channel_id'=x.channel_id
   AND e.frozen->>'binding_revision'=x.binding_revision AND e.frozen->>'metric_code'=x.metric_code::text
   AND e.frozen->>'unit'=x.unit AND x.auth_status='ACTIVE' AND x.reported_hash=x.payload_hash
   AND EXISTS(SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=x.unit_id AND b.point_id=x.point_id
    AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0)))
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('unit_id',unit_id,'station_id',station_id,'point_id',point_id,
  'point_name',point_name,'gateway_id',gateway_id,'gateway_name',gateway_code,'channel_id',channel_id,
  'metric_code',metric_code,'unit',unit,'observed_at',to_timestamp(observed_at_ms/1000.0),
  'received_at',received_at,'value_text',frozen->>'value','quality',frozen->>'quality',
  'calibration_state',frozen->>'calibration_state','source_type',frozen->>'source_type')),'[]'::jsonb)
 INTO readings FROM (SELECT DISTINCT ON(unit_id,gateway_id,channel_id) * FROM chosen
 ORDER BY unit_id,gateway_id,channel_id,observed_at_ms DESC NULLS LAST LIMIT 100001) x;
 IF jsonb_array_length(readings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 WITH selected AS (
  SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
   ARRAY(SELECT DISTINCT u.unit_id FROM farm.production_units u WHERE u.unit_id=ANY(selected_units)
    AND u.station_id=a.station_id AND (a.evidence->>'unit_id'=u.unit_id::text OR EXISTS(
     SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=u.unit_id AND b.point_id::text=a.evidence->>'point_id'
      AND b.valid_from<=a.triggered_at AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at)))) unit_ids
  FROM iot.alerts a JOIN iot.stations st ON st.station_id=a.station_id
  WHERE st.organization_id=farm.company() AND a.status IN ('OPEN','ACKNOWLEDGED')
 ) SELECT coalesce(jsonb_agg(to_jsonb(x) ORDER BY x.triggered_at DESC,x.alert_id),'[]'::jsonb)
 INTO warnings FROM (SELECT * FROM selected WHERE cardinality(unit_ids)>0 OR station_id=ANY(selected_stations)
 ORDER BY triggered_at DESC,alert_id LIMIT 100001) x;
 IF jsonb_array_length(warnings)>100000 THEN RAISE EXCEPTION 'HUAI_REASON:OVERVIEW_TOO_LARGE'; END IF;
 RETURN jsonb_build_object('readings',readings,'alerts',warnings);
END $$;
ALTER FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.overview_iot(uuid[],uuid[],integer[]) TO huahai_farm_runtime;
COMMIT;
