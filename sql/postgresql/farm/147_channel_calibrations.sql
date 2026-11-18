BEGIN;

CREATE OR REPLACE FUNCTION iam.permission_for_admin_action(target_action text)
RETURNS text LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,iam AS $$
 SELECT CASE target_action WHEN 'gateway.create' THEN 'gateway:create' WHEN 'sensor.create' THEN 'sensor:create'
 WHEN 'sensor.channel.calibrate' THEN 'sensor:calibrate'
 ELSE iam.permission_for_admin_action_pre_device_create_092(target_action) END
$$;

-- 新入口逐塘授权，旧高风险标定入口保留原范围规则。
DO $$
DECLARE signature text;definition text;marker text:=$m$'sensor.read','sensor.create','telemetry.read'$m$;
BEGIN
 FOREACH signature IN ARRAY ARRAY['iam.authorize_request(character,text,uuid,uuid)','iam.capability_allows(uuid,uuid)'] LOOP
  definition:=pg_get_functiondef(signature::regprocedure);
  IF position(marker IN definition)=0 THEN RAISE EXCEPTION '校准塘权限升级缺少预期的设备范围定义'; END IF;
  EXECUTE replace(definition,marker,marker||$m$,'sensor.channel.calibrate'$m$);
 END LOOP;
END $$;


CREATE TABLE iot.channel_calibrations (
 calibration_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 organization_id uuid NOT NULL REFERENCES iot.organizations,
 unit_id uuid NOT NULL REFERENCES farm.production_units,
 gateway_id uuid NOT NULL REFERENCES iot.gateways,
 channel_id text NOT NULL,
 metric_code integer NOT NULL,
 binding jsonb NOT NULL,
 version bigint NOT NULL CHECK(version>0),
 source_type text NOT NULL CHECK(source_type IN('FACTORY','FIELD','LAB')),
 outcome text NOT NULL CHECK(outcome IN('PASS','FAIL')),
 performed_by text NOT NULL CHECK(length(btrim(performed_by)) BETWEEN 1 AND 256),
 performed_at timestamptz NOT NULL,
 due_at timestamptz,
 notes text NOT NULL CHECK(length(btrim(notes)) BETWEEN 1 AND 2000),
 created_by uuid NOT NULL REFERENCES iam.admin_users,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 key_hash text NOT NULL,
 request_hash text NOT NULL,
 filename text,
 media_type text CHECK(media_type IN('image/png','image/jpeg','application/pdf')),
 content bytea,
 sha256 text,
 UNIQUE(gateway_id,channel_id,version),
 UNIQUE(created_by,key_hash),
 CHECK(due_at IS NULL OR due_at>performed_at),
 CHECK((content IS NULL AND filename IS NULL AND media_type IS NULL AND sha256 IS NULL) OR
   (content IS NOT NULL AND filename IS NOT NULL AND media_type IS NOT NULL AND sha256 IS NOT NULL
    AND octet_length(content) BETWEEN 1 AND 8388608 AND octet_length(filename) BETWEEN 1 AND 255
    AND sha256=encode(public.digest(content,'sha256'),'hex')))
);
ALTER TABLE iot.channel_calibrations OWNER TO huahai_schema_owner;
ALTER TABLE iot.channel_calibrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.channel_calibrations FORCE ROW LEVEL SECURITY;
REVOKE ALL ON iot.channel_calibrations FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT SELECT,INSERT ON iot.channel_calibrations TO huahai_admin_data_rpc_owner;
CREATE POLICY channel_calibration_admin ON iot.channel_calibrations TO huahai_admin_data_rpc_owner USING(true) WITH CHECK(true);
GRANT SELECT(calibration_id,gateway_id,channel_id,metric_code,binding,version,outcome,performed_at,due_at,created_at)
 ON iot.channel_calibrations TO huahai_mqtt;
CREATE POLICY channel_calibration_ingest ON iot.channel_calibrations FOR SELECT TO huahai_mqtt USING(true);

CREATE FUNCTION iot.channel_calibration_binding(proof jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT CASE WHEN proof->>'resolution_state'='RESOLVED' THEN
 CASE WHEN proof->>'basis'='REGISTERED_PLAN' AND proof->>'target_id' IS NOT NULL
 THEN jsonb_build_object('target_id',proof->'target_id','unit_id',proof->'unit_id')
 WHEN proof->>'channel_instance_id' IS NOT NULL AND proof->>'deployment_period_id' IS NOT NULL
 AND proof->>'installation_period_id' IS NOT NULL THEN jsonb_build_object(
 'channel_instance_id',proof->'channel_instance_id','deployment_period_id',proof->'deployment_period_id',
 'installation_period_id',proof->'installation_period_id') END END
$$;
REVOKE ALL ON FUNCTION iot.channel_calibration_binding(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.channel_calibration_binding(jsonb) TO huahai_admin_data_rpc_owner,huahai_farm_iot_read_owner,huahai_mqtt;

CREATE FUNCTION farm.channel_calibration_target(target uuid,selected_unit uuid,channel text,company uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE result jsonb;
BEGIN
 SELECT jsonb_build_object('gateway_id',target,'channel_id',channel,'unit_id',selected_unit,
  'organization_id',company,'station_id',(SELECT station_id FROM farm.production_units WHERE unit_id=selected_unit),
  'metric_code',(output->>'metric_code')::integer,'water_quality',(output->>'metric_code')::integer=ANY(iot.runtime_metric_source_codes('WATER')),'unit',output->>'unit','asset_id',device->>'asset_id',
  'point_name',point.name,'binding_revision',(ch->>'binding_revision')::bigint,
  'binding',iot.channel_calibration_binding(proof)||jsonb_build_object('binding_revision',(ch->>'binding_revision')::bigint)) INTO result
 FROM iot.gateways g JOIN iot.sensor_configuration_state state USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=g.gateway_id
  AND v.revision=state.reported_revision AND v.payload_hash=state.reported_hash
  AND v.node_id=g.node_id AND v.station_id=g.station_id
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
 CROSS JOIN LATERAL jsonb_array_elements(device->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(device#>'{template,outputs}') output
 LEFT JOIN iot.measurement_points point ON point.point_id=(device->>'point_id')::uuid
 CROSS JOIN LATERAL(SELECT farm.resolve_collection_source(target,1,v.revision,v.payload_hash::text,
  device->>'asset_id',ch->>'channel_id',(ch->>'binding_revision')::bigint,clock_timestamp(),
  (output->>'metric_code')::integer) AS proof OFFSET 0) resolution
 WHERE g.gateway_id=target AND ch->>'channel_id'=channel
  AND output->>'channel_key'=ch->>'channel_key'
  AND device->>'enabled'='true' AND ch->>'enabled'='true' AND g.auth_status='ACTIVE'
  AND proof->>'unit_id'=selected_unit::text AND proof->>'organization_id'=company::text
  AND proof->>'is_current'='true' AND iot.channel_calibration_binding(proof) IS NOT NULL;
 RETURN result;
END $$;
ALTER FUNCTION farm.channel_calibration_target(uuid,uuid,text,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.channel_calibration_target(uuid,uuid,text,uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.channel_calibration_target(uuid,uuid,text,uuid) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.channel_calibration_context(target uuid,selected_unit uuid,channel text,action text,writing boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE scope jsonb;result jsonb;
BEGIN
 IF action NOT IN('sensor.read','sensor.channel.calibrate') THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 scope:=admin_rpc.pond_request_guard(selected_unit,'UNIT',selected_unit::text,action,writing);
 IF NOT EXISTS(SELECT 1 FROM farm.pond_gateway_records(selected_unit,clock_timestamp()) WHERE gateway_id=target)
 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 PERFORM set_config('farm.organization_id',scope->>'organization_id',true);
 result:=farm.channel_calibration_target(target,selected_unit,channel,(scope->>'organization_id')::uuid);
 IF result IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_BINDING_CHANGED'; END IF;
 RETURN result;
END $$;

CREATE FUNCTION admin_rpc.channel_calibration_json(row_value iot.channel_calibrations) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('calibration_id',row_value.calibration_id,'version',row_value.version,
 'gateway_id',row_value.gateway_id,'unit_id',row_value.unit_id,'channel_id',row_value.channel_id,
 'metric_code',row_value.metric_code,'source_type',row_value.source_type,'outcome',row_value.outcome,
 'performed_by',row_value.performed_by,'performed_at',row_value.performed_at,'due_at',row_value.due_at,
 'notes',row_value.notes,'created_by',row_value.created_by,'created_at',row_value.created_at,
 'filename',row_value.filename,'sha256',row_value.sha256,'has_evidence',row_value.content IS NOT NULL)
$$;

CREATE FUNCTION admin_rpc.channel_calibration_get(target uuid,selected_unit uuid,channel text,editing boolean DEFAULT false)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm,iam,iot AS $$
DECLARE context jsonb;latest iot.channel_calibrations%ROWTYPE;items jsonb;state text;
BEGIN
 context:=admin_rpc.channel_calibration_context(target,selected_unit,channel,
  CASE WHEN editing THEN 'sensor.channel.calibrate' ELSE 'sensor.read' END,false);
 SELECT * INTO latest FROM iot.channel_calibrations WHERE gateway_id=target AND channel_id=channel ORDER BY version DESC LIMIT 1;
 state:=CASE WHEN latest.calibration_id IS NULL THEN 'UNVERIFIED'
  WHEN latest.binding IS DISTINCT FROM context->'binding' OR latest.metric_code<>(context->>'metric_code')::integer
  THEN 'POSITION_CHANGED'
  WHEN latest.outcome='FAIL' THEN 'REJECTED'
  WHEN latest.due_at IS NOT NULL AND latest.due_at<=clock_timestamp() THEN 'EXPIRED' ELSE 'VERIFIED' END;
 SELECT coalesce(jsonb_agg(item ORDER BY version DESC),'[]'::jsonb) INTO items FROM (
  SELECT version,admin_rpc.channel_calibration_json(c) AS item FROM iot.channel_calibrations c
  WHERE gateway_id=target AND channel_id=channel AND unit_id=selected_unit ORDER BY version DESC LIMIT 50) history;
 RETURN context||jsonb_build_object('version',coalesce(latest.version,0),'state',state,'items',items,'has_more',
  (SELECT count(*)>50 FROM iot.channel_calibrations WHERE gateway_id=target AND channel_id=channel AND unit_id=selected_unit));
END $$;

CREATE FUNCTION admin_rpc.channel_calibration_save(target uuid,selected_unit uuid,channel text,payload jsonb,
 key_value text,request_digest text,trace uuid,filename text DEFAULT NULL,media_type text DEFAULT NULL,content bytea DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,farm,iot AS $$
DECLARE actor uuid;context jsonb;previous iot.channel_calibrations%ROWTYPE;record iot.channel_calibrations%ROWTYPE;head bigint;result jsonb;
BEGIN
 actor:=iam.require_capability('sensor.channel.calibrate');
 context:=admin_rpc.channel_calibration_context(target,selected_unit,channel,'sensor.channel.calibrate',true);
 PERFORM pg_advisory_xact_lock(hashtextextended('channel-calibration:'||target::text||':'||channel,0));
 IF key_value IS NULL OR key_value !~ '^[a-f0-9]{64}$' OR request_digest IS NULL OR request_digest !~ '^[a-f0-9]{64}$'
 THEN RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_INVALID'; END IF;
 SELECT * INTO previous FROM iot.channel_calibrations WHERE created_by=actor AND key_hash=key_value;
 IF FOUND THEN
  IF previous.request_hash<>request_digest OR previous.gateway_id<>target OR previous.channel_id<>channel OR previous.unit_id<>selected_unit
  THEN RAISE EXCEPTION 'HUAI_REASON:IDEMPOTENCY_KEY_REUSED'; END IF;
  RETURN jsonb_build_object('record',admin_rpc.channel_calibration_json(previous),'replayed',true);
 END IF;
 SELECT coalesce(max(version),0) INTO head FROM iot.channel_calibrations WHERE gateway_id=target AND channel_id=channel;
 IF payload->>'expected_version' IS NULL OR (payload->>'expected_version')::bigint<>head
 THEN RAISE EXCEPTION 'HUAI_REASON:VERSION_CONFLICT'; END IF;
 IF payload->'binding' IS DISTINCT FROM context->'binding'
  OR (payload->>'binding_revision')::bigint IS DISTINCT FROM (context->>'binding_revision')::bigint
 THEN RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_BINDING_CHANGED'; END IF;
 IF payload->>'source_type' NOT IN('FACTORY','FIELD','LAB') OR payload->>'outcome' NOT IN('PASS','FAIL')
  OR (payload->>'performed_at')::timestamptz>clock_timestamp()
  OR (payload->>'performed_at')::timestamptz IS NULL
 THEN RAISE EXCEPTION 'HUAI_REASON:CALIBRATION_REQUEST_INVALID'; END IF;
 INSERT INTO iot.channel_calibrations(organization_id,unit_id,gateway_id,channel_id,metric_code,binding,version,
 source_type,outcome,performed_by,performed_at,due_at,notes,created_by,key_hash,request_hash,filename,media_type,content,sha256)
 VALUES((context->>'organization_id')::uuid,selected_unit,target,channel,(context->>'metric_code')::integer,context->'binding',head+1,
 payload->>'source_type',payload->>'outcome',payload->>'performed_by',(payload->>'performed_at')::timestamptz,
 (payload->>'due_at')::timestamptz,payload->>'notes',actor,key_value,request_digest,filename,media_type,content,
 CASE WHEN content IS NOT NULL THEN encode(public.digest(content,'sha256'),'hex') END) RETURNING * INTO record;
 result:=admin_rpc.channel_calibration_json(record);
 PERFORM admin_rpc.write_success_audit(actor,jsonb_build_object('route_key','sensor.channel.calibrate',
 'audit_event',jsonb_build_object('trace_id',trace,'occurred_at',clock_timestamp(),'action','sensor.calibrate',
 'organization_id',context->'organization_id','station_id',context->'station_id',
 'target_hint',channel,'reason_code','CHANNEL_CALIBRATION_RECORDED')),'channel_calibration',record.calibration_id::text,NULL,result);
 RETURN jsonb_build_object('record',result,'replayed',false);
END $$;

CREATE FUNCTION admin_rpc.channel_calibration_evidence(target uuid,selected_unit uuid,channel text,record_id uuid,editing boolean DEFAULT false)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,iam,iot AS $$
DECLARE original iot.channel_calibrations%ROWTYPE;
BEGIN
 PERFORM admin_rpc.channel_calibration_context(target,selected_unit,channel,CASE WHEN editing THEN 'sensor.channel.calibrate' ELSE 'sensor.read' END,false);
 SELECT * INTO original FROM iot.channel_calibrations WHERE calibration_id=record_id
  AND gateway_id=target AND channel_id=channel AND unit_id=selected_unit;
 IF NOT FOUND OR original.content IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 RETURN jsonb_build_object('media_type',original.media_type,'filename',original.filename,'content_base64',encode(original.content,'base64'));
END $$;

CREATE FUNCTION farm.channel_calibration_channels(target uuid) RETURNS SETOF text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT ch->>'channel_id' FROM iot.sensor_configuration_state state
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=state.gateway_id
 AND v.revision=state.reported_revision AND v.payload_hash=state.reported_hash
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') device
 CROSS JOIN LATERAL jsonb_array_elements(device->'channels') ch
 WHERE state.gateway_id=target AND device->>'enabled'='true' AND ch->>'enabled'='true'
$$;
ALTER FUNCTION farm.channel_calibration_channels(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.channel_calibration_channels(uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.channel_calibration_channels(uuid) TO huahai_admin_data_rpc_owner;

CREATE FUNCTION admin_rpc.channel_calibration_list(target uuid,selected_unit uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,admin_rpc,farm AS $$
DECLARE channel text;value jsonb;result jsonb:='[]'::jsonb;
BEGIN
 PERFORM admin_rpc.pond_request_guard(selected_unit,'UNIT',selected_unit::text,'sensor.read',false);
 IF NOT EXISTS(SELECT 1 FROM farm.pond_gateway_records(selected_unit,clock_timestamp()) WHERE gateway_id=target)
 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 FOR channel IN SELECT * FROM farm.channel_calibration_channels(target) LOOP
  BEGIN
   value:=admin_rpc.channel_calibration_get(target,selected_unit,channel,false);
   result:=result||jsonb_build_array(jsonb_build_object('channel_id',channel,'state',value->'state',
     'due_at',CASE WHEN value->>'state' IN('VERIFIED','EXPIRED') THEN value#>'{items,0,due_at}' END));
  EXCEPTION WHEN raise_exception THEN
   IF SQLERRM<>'HUAI_REASON:CALIBRATION_BINDING_CHANGED' THEN RAISE; END IF;
   result:=result||jsonb_build_array(jsonb_build_object('channel_id',channel,'state','NOT_READY','due_at',NULL));
  END;
 END LOOP;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.channel_calibration_list(uuid,uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.channel_calibration_list(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.channel_calibration_list(uuid,uuid) TO huahai_admin_login;

ALTER FUNCTION admin_rpc.channel_calibration_context(uuid,uuid,text,text,boolean) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.channel_calibration_json(iot.channel_calibrations) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.channel_calibration_get(uuid,uuid,text,boolean) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.channel_calibration_save(uuid,uuid,text,jsonb,text,text,uuid,text,text,bytea) OWNER TO huahai_admin_data_rpc_owner;
ALTER FUNCTION admin_rpc.channel_calibration_evidence(uuid,uuid,text,uuid,boolean) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.channel_calibration_context(uuid,uuid,text,text,boolean),
 admin_rpc.channel_calibration_json(iot.channel_calibrations),admin_rpc.channel_calibration_get(uuid,uuid,text,boolean),
 admin_rpc.channel_calibration_save(uuid,uuid,text,jsonb,text,text,uuid,text,text,bytea),
 admin_rpc.channel_calibration_evidence(uuid,uuid,text,uuid,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.channel_calibration_get(uuid,uuid,text,boolean),
 admin_rpc.channel_calibration_save(uuid,uuid,text,jsonb,text,text,uuid,text,text,bytea),
 admin_rpc.channel_calibration_evidence(uuid,uuid,text,uuid,boolean) TO huahai_admin_login;

COMMIT;
