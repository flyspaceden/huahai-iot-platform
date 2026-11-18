BEGIN;

CREATE TABLE iot.sensor_calibration_evidence (
 request_id uuid PRIMARY KEY REFERENCES iam.change_requests,
 unit_id uuid NOT NULL REFERENCES farm.production_units,
 binding jsonb NOT NULL CHECK (jsonb_typeof(binding)='object'),
 filename text NOT NULL CHECK (octet_length(filename) BETWEEN 1 AND 255),
 media_type text NOT NULL CHECK (media_type IN ('image/png','image/jpeg')),
 sha256 char(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
 content bytea NOT NULL CHECK (octet_length(content) BETWEEN 1 AND 8388608),
 CHECK (sha256=encode(public.digest(content,'sha256'),'hex')),
 CHECK (CASE media_type WHEN 'image/png' THEN substring(content FOR 8)=decode('89504e470d0a1a0a','hex')
   WHEN 'image/jpeg' THEN substring(content FOR 3)=decode('ffd8ff','hex') END)
);
ALTER TABLE iot.sensor_calibration_evidence OWNER TO huahai_schema_owner;
ALTER TABLE iot.sensor_calibration_evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.sensor_calibration_evidence FORCE ROW LEVEL SECURITY;
CREATE POLICY calibration_archive_admin ON iot.sensor_calibration_evidence
 TO huahai_admin_data_rpc_owner USING (true) WITH CHECK (true);
CREATE POLICY calibration_archive_ingest ON iot.sensor_calibration_evidence
 FOR SELECT TO huahai_mqtt USING (true);
REVOKE ALL ON iot.sensor_calibration_evidence FROM PUBLIC;
GRANT SELECT,INSERT ON iot.sensor_calibration_evidence TO huahai_admin_data_rpc_owner;
GRANT SELECT(request_id,binding,sha256) ON iot.sensor_calibration_evidence TO huahai_mqtt;

CREATE FUNCTION admin_rpc.sensor_calibration_targets(target_sensor uuid, selected_unit uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm,iot AS $$
DECLARE scope jsonb; result jsonb;
BEGIN
 scope:=admin_rpc.pond_request_guard(selected_unit,'SENSOR',target_sensor::text,'sensor.calibrate',true);
 SELECT coalesce(jsonb_agg(jsonb_build_object(
   'channel_instance_id',proof->'channel_instance_id',
   'channel_id',channel->>'channel_id',
   'point_id',device->>'point_id',
   'point_name',point.name,
   'binding',jsonb_build_object('channel_instance_id',proof->'channel_instance_id',
     'deployment_period_id',proof->'deployment_period_id','installation_period_id',proof->'installation_period_id')
 ) ORDER BY channel->>'channel_id'),'[]'::jsonb)
 INTO result
 FROM iot.sensors s
 JOIN iot.gateways g ON g.gateway_id=s.gateway_id
 JOIN iot.sensor_configuration_state state ON state.gateway_id=g.gateway_id
 JOIN iot.sensor_configuration_versions v
   ON v.gateway_id=g.gateway_id AND v.revision=state.reported_revision AND v.payload_hash=state.reported_hash
   AND v.node_id=g.node_id AND v.station_id=g.station_id
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
 LEFT JOIN iot.measurement_points point ON point.point_id=(device->>'point_id')::uuid
 CROSS JOIN LATERAL jsonb_array_elements(device->'channels') channel
 CROSS JOIN LATERAL jsonb_array_elements(device#>'{template,outputs}') output
 CROSS JOIN LATERAL (
   SELECT farm.resolve_collection_source(g.gateway_id,1,v.revision,v.payload_hash::text,
     device->>'asset_id',channel->>'channel_id',(channel->>'binding_revision')::bigint,
     transaction_timestamp(),s.metric_code) AS proof OFFSET 0
 ) evidence
 WHERE s.sensor_id=target_sensor AND g.gateway_id=(scope->>'gateway_id')::uuid AND g.auth_status='ACTIVE'
   AND output->>'channel_key'=channel->>'channel_key' AND output->>'metric_code'=s.metric_code::text
   AND device->>'enabled'='true' AND channel->>'enabled'='true'
   AND proof->>'resolution_state'='RESOLVED' AND proof->>'unit_id'=selected_unit::text
   AND proof->>'organization_id'=scope->>'organization_id'
   AND proof->>'basis' IS DISTINCT FROM 'REGISTERED_PLAN' AND proof->>'is_current'='true'
   AND proof->>'channel_instance_id' IS NOT NULL AND proof->>'deployment_period_id' IS NOT NULL
   AND proof->>'installation_period_id' IS NOT NULL;
 RETURN result;
END $$;

CREATE OR REPLACE FUNCTION admin_rpc.calibration_actor_is_current(
  actor_value UUID,organization_value UUID,station_value UUID,role_values TEXT[]
) RETURNS BOOLEAN LANGUAGE SQL STABLE SET search_path=pg_catalog,iam,farm AS $$
  SELECT (nullif(current_setting('farm.bound_calibration_unit',true),'') IS NULL OR (
    farm.pond_admin_unit(nullif(current_setting('farm.bound_calibration_unit',true),'')::uuid,actor_value) IS NOT NULL
    AND iam.function_row_allows(actor_value,organization_value,'sensor.calibrate')
    AND iam.function_row_allows(actor_value,organization_value,'change_request.read')
  )) AND EXISTS(SELECT 1 FROM iam.admin_users users
    JOIN iam.user_roles binding ON binding.user_id=users.user_id
    JOIN iam.roles role ON role.role_id=binding.role_id
    JOIN iam.role_permissions mapping ON mapping.role_id=role.role_id
    JOIN iam.permissions permission ON permission.permission_id=mapping.permission_id
    WHERE users.user_id=actor_value AND users.status='ACTIVE' AND users.mfa_status='ENROLLED'
      AND EXISTS(SELECT 1 FROM iam.admin_mfa_credentials credential
        WHERE credential.user_id=users.user_id AND credential.confirmed_at IS NOT NULL
          AND credential.revoked_at IS NULL)
      AND role.role_code=ANY(role_values) AND role.status='ACTIVE'
      AND permission.permission_code='sensor:calibrate'
      AND binding.valid_from<=transaction_timestamp()
      AND (binding.valid_until IS NULL OR binding.valid_until>transaction_timestamp())
      AND (role.role_code='PLATFORM_SUPER_ADMIN' OR (
        EXISTS(SELECT 1 FROM iam.user_organization_scopes scope
          WHERE scope.user_id=users.user_id AND scope.organization_id=organization_value
            AND scope.valid_from<=transaction_timestamp()
            AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))
        AND (NOT EXISTS(SELECT 1 FROM iam.user_station_scopes any_scope
          WHERE any_scope.user_id=users.user_id AND any_scope.valid_from<=transaction_timestamp()
            AND (any_scope.valid_until IS NULL OR any_scope.valid_until>transaction_timestamp()))
          OR EXISTS(SELECT 1 FROM iam.user_station_scopes scope
            WHERE scope.user_id=users.user_id AND scope.station_id=station_value
              AND scope.valid_from<=transaction_timestamp()
              AND (scope.valid_until IS NULL OR scope.valid_until>transaction_timestamp()))))))
$$;

CREATE FUNCTION admin_rpc.create_bound_calibration_request(target_sensor uuid, selected_unit uuid,
 channel_instance uuid, base_version bigint, payload jsonb, expires_at timestamptz, command_value jsonb,
 filename text, media_type text, content bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE binding jsonb; result jsonb; request uuid; evidence_hash text;
BEGIN
 IF octet_length(content) NOT BETWEEN 1 AND 8388608 OR content IS NULL THEN
   RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_INVALID';
 END IF;
 SELECT item->'binding' INTO binding
 FROM jsonb_array_elements(admin_rpc.sensor_calibration_targets(target_sensor,selected_unit)) item
 WHERE item->>'channel_instance_id'=channel_instance::text;
 IF binding IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_BINDING_CHANGED'; END IF;
 evidence_hash:=encode(public.digest(content,'sha256'),'hex');
 payload:=payload||jsonb_build_object('evidence_hash',evidence_hash,'parameters',
   (payload->'parameters')||jsonb_build_object('v2_binding',binding,'calibration_archive',true));
 PERFORM set_config('farm.bound_calibration_unit',selected_unit::text,true);
 result:=admin_rpc.create_calibration_change_request(target_sensor::text,base_version,payload,expires_at,command_value);
 IF result#>>'{value,payload,sensor_id}' IS DISTINCT FROM target_sensor::text
   OR result#>'{value,payload,parameters,v2_binding}' IS DISTINCT FROM binding
   OR result#>>'{value,payload,evidence_hash}' IS DISTINCT FROM evidence_hash THEN
   RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_BINDING_CHANGED';
 END IF;
 request:=(result#>>'{value,request_id}')::uuid;
 INSERT INTO iot.sensor_calibration_evidence(request_id,unit_id,binding,filename,media_type,sha256,content)
 VALUES(request,selected_unit,binding,filename,media_type,evidence_hash,content)
 ON CONFLICT(request_id) DO NOTHING;
 RETURN result;
END $$;

CREATE FUNCTION admin_rpc.calibration_evidence_get(request uuid,include_content boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iam,farm,iot AS $$
DECLARE actor uuid; entry iot.sensor_calibration_evidence%ROWTYPE; scope jsonb;
BEGIN
 actor:=iam.require_capability('change_request.read');
 SELECT * INTO entry FROM iot.sensor_calibration_evidence WHERE request_id=request;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 scope:=farm.pond_admin_unit(entry.unit_id,actor);
 IF scope IS NULL OR NOT iam.capability_allows_station((scope->>'station_id')::uuid)
   OR NOT iam.function_row_allows(actor,(scope->>'organization_id')::uuid,'change_request.read') THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 RETURN CASE WHEN include_content THEN jsonb_build_object('media_type',entry.media_type,'content_base64',encode(entry.content,'base64'))
   ELSE '{}'::jsonb END;
END $$;

CREATE FUNCTION admin_rpc.guard_bound_calibration_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm,iot AS $$
DECLARE original_unit uuid; scope jsonb;
BEGIN
 SELECT unit_id INTO original_unit FROM iot.sensor_calibration_evidence WHERE request_id=NEW.request_id;
 IF original_unit IS NULL THEN RETURN NEW; END IF;
 scope:=farm.pond_admin_unit(original_unit,iam.require_capability('sensor.calibrate'));
 IF scope IS NULL OR NOT iam.capability_allows_station((scope->>'station_id')::uuid) THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 RETURN NEW;
END $$;
ALTER FUNCTION admin_rpc.guard_bound_calibration_change() OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.guard_bound_calibration_change() FROM PUBLIC;
CREATE TRIGGER guard_bound_calibration_change BEFORE UPDATE OF status ON iam.change_requests
 FOR EACH ROW WHEN (NEW.action='sensor.calibrate' AND NEW.status IN ('PENDING_REVIEW','APPROVED','REJECTED','APPLIED'))
 EXECUTE FUNCTION admin_rpc.guard_bound_calibration_change();

ALTER FUNCTION admin_rpc.sensor_calibration_targets(uuid,uuid) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.create_bound_calibration_request(uuid,uuid,uuid,bigint,jsonb,timestamptz,jsonb,text,text,bytea)
 OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.calibration_evidence_get(uuid,boolean) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_calibration_targets(uuid,uuid),
 admin_rpc.create_bound_calibration_request(uuid,uuid,uuid,bigint,jsonb,timestamptz,jsonb,text,text,bytea),
 admin_rpc.calibration_evidence_get(uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_calibration_targets(uuid,uuid),
 admin_rpc.create_bound_calibration_request(uuid,uuid,uuid,bigint,jsonb,timestamptz,jsonb,text,text,bytea),
 admin_rpc.calibration_evidence_get(uuid,boolean) TO huahai_admin_login;

COMMIT;
