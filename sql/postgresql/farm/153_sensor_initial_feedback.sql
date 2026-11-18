-- 153: task-scoped initial feedback and frozen first-sample evidence. Local candidate; not deployed.
-- No device/configuration/identity writes; private helpers expose only this task's proof.
BEGIN;
SET LOCAL lock_timeout='1s';
SET LOCAL statement_timeout='30s';

CREATE OR REPLACE FUNCTION farm.sensor_initial_control_feedback(target uuid,revision_value bigint,hash_value text,own_channels jsonb)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT jsonb_build_object('checked_at',statement_timestamp(),
  'ack_status',a.status,'ack_error_code',a.error_code,
  'channels',coalesce((SELECT jsonb_agg(jsonb_build_object(
    'channel_key',c->>'channel_key','status',r.status,'error_code',r.error_code,'reported_at',r.reported_at)
    ORDER BY c->>'channel_key')
    FROM jsonb_array_elements(own_channels) c
    JOIN iot.sensor_runtime_report_latest r ON r.gateway_id=target AND r.channel_id=c->>'channel_id'
    WHERE c->'enabled'='true'::jsonb AND r.config_revision=revision_value
      AND r.control_epoch=s.control_epoch AND r.nonce=s.current_boot_nonce AND r.boot_id=s.boot_id),'[]'::jsonb))
 FROM iot.sensor_control_state s
 LEFT JOIN LATERAL (
  SELECT ack.status,ack.error_code FROM iot.sensor_control_acks ack
  WHERE ack.gateway_id=target AND ack.revision=revision_value AND ack.payload_hash=hash_value
    AND ack.accepted AND ack.control_epoch=s.control_epoch
    AND ack.nonce=s.current_boot_nonce AND ack.boot_id=s.boot_id
  ORDER BY ack.ack_seq DESC,ack.received_at DESC,ack.ack_id DESC LIMIT 1
 ) a ON true WHERE s.gateway_id=target
$$;
ALTER FUNCTION farm.sensor_initial_control_feedback(uuid,bigint,text,jsonb) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION farm.sensor_initial_control_feedback(uuid,bigint,text,jsonb)
 FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.sensor_initial_control_feedback(uuid,bigint,text,jsonb) TO huahai_admin_data_rpc_owner;

CREATE OR REPLACE FUNCTION farm.sensor_initial_first_sample(task uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT jsonb_build_object('channel_key',ch->>'channel_key','metric_code',(o->>'metric_code')::int,
  'value',e.frozen->'value','unit',o->>'unit','observed_at',c.sample_observed_at,
  'quality',e.frozen->>'quality','calibration_state',e.frozen->>'calibration_state',
  'source_type',c.source_type,'test_only',c.test_only)
 FROM farm.sensor_initial_completions c
 JOIN farm.sensor_initializations j ON j.initialization_id=c.initialization_id AND j.phase='COMPLETE'
 JOIN iot.channel_ingest e ON e.event_id=c.ingest_id AND e.gateway_id=j.gateway_id
 CROSS JOIN LATERAL jsonb_array_elements(j.new_device->'channels') ch
 CROSS JOIN LATERAL jsonb_array_elements(j.template->'outputs') o
 WHERE c.initialization_id=task AND e.state='STORED' AND e.stored_at IS NOT NULL
  AND e.frozen->>'asset_id'=j.asset_id AND e.frozen->>'point_id'=j.point_id::text
  AND e.frozen->>'config_revision'=c.applied_revision::text
  AND ch->>'channel_id'=e.frozen->>'channel_id' AND ch->'enabled'='true'::jsonb
  AND ch->>'binding_revision'=e.frozen->>'binding_revision' AND o->>'channel_key'=ch->>'channel_key'
  AND o->>'metric_code'=e.frozen->>'metric_code' AND o->>'unit'=e.frozen->>'unit'
  AND jsonb_typeof(e.frozen->'value')='number' AND e.frozen->>'quality' IN('GOOD','SUSPECT')
  AND e.frozen->>'source_type'=c.source_type
  AND e.observed_at_ms=floor(extract(epoch FROM c.sample_observed_at)*1000)::bigint
  AND e.frozen#>>'{collection_provenance,physical_asset_id}'=c.physical_asset_id::text
  AND e.frozen#>>'{collection_provenance,resolution_state}'='RESOLVED'
  AND e.frozen#>>'{collection_provenance,channel_instance_id}'=c.channel_instance_id::text
  AND e.frozen#>>'{collection_provenance,unit_id}'=j.unit_id::text
$$;
ALTER FUNCTION farm.sensor_initial_first_sample(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.sensor_initial_first_sample(uuid) FROM PUBLIC,huahai_admin_login,huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION farm.sensor_initial_first_sample(uuid) TO huahai_admin_data_rpc_owner;

DO $$
DECLARE definition text;old_text text;new_text text;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
  WHERE p.oid=to_regprocedure('admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)')
    AND p.prosecdef AND r.rolname='huahai_admin_data_rpc_owner')
 OR NOT EXISTS(SELECT 1 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
  WHERE p.oid=to_regprocedure('admin_rpc.sensor_initial_job(uuid)')
    AND p.prosecdef AND r.rolname='huahai_admin_data_rpc_owner') THEN
  RAISE EXCEPTION 'initial feedback baseline owner/signature mismatch';
 END IF;
 definition:=pg_get_functiondef('admin_rpc.sensor_initial_bundle(uuid,uuid,uuid)'::regprocedure);
 old_text:=$old$(SELECT coalesce(jsonb_agg((d->>'modbus_address')::int ORDER BY (d->>'modbus_address')::int),'[]') FROM jsonb_array_elements(coalesce(snapshot->>'payload','{"devices":[]}')::jsonb->'devices') d
   WHERE d->>'bus_id'=b->>'bus_id')$old$;
 new_text:=$new$(SELECT coalesce(jsonb_agg(DISTINCT (d->>'modbus_address')::int ORDER BY (d->>'modbus_address')::int),'[]') FROM jsonb_array_elements(coalesce(snapshot->>'payload','{"devices":[]}')::jsonb->'devices') d
   WHERE d->>'bus_id'=b->>'bus_id' AND d->'enabled'='true'::jsonb)$new$;
 IF position(new_text IN definition)=0 THEN
  IF (length(definition)-length(replace(definition,old_text,'')))/length(old_text)<>1 THEN
   RAISE EXCEPTION 'initial occupied-address exact baseline mismatch'; END IF;
  EXECUTE replace(definition,old_text,new_text);
 END IF;
 definition:=pg_get_functiondef('admin_rpc.sensor_initial_job(uuid)'::regprocedure);
 old_text:=$old$WHEN NOT identity_current THEN 'CONTEXT_CHANGED' ELSE 'PENDING' END)$old$;
 new_text:=$new$WHEN NOT identity_current THEN 'CONTEXT_CHANGED'
   ELSE coalesce(state.sync_status,'NOT_CONFIGURED') END)$new$;
 IF position(new_text IN definition)=0 THEN
  IF (length(definition)-length(replace(definition,old_text,'')))/length(old_text)<>1 THEN
   RAISE EXCEPTION 'initial sync-state exact baseline mismatch'; END IF;
  definition:=replace(definition,old_text,new_text);
 END IF;
 old_text:=$old$'completed_at',c.completed_at,'source_type',c.source_type,'test_only',c.test_only));$old$;
 new_text:=$new$'completed_at',c.completed_at,'source_type',c.source_type,'test_only',c.test_only),
  'first_sample',CASE WHEN c.initialization_id IS NOT NULL THEN farm.sensor_initial_first_sample(task) ELSE NULL END,
  'diagnostics',CASE WHEN c.initialization_id IS NULL AND current_device=j.new_device THEN
    farm.sensor_initial_control_feedback(j.gateway_id,state.desired_revision,
      (SELECT v.payload_hash::text FROM iot.sensor_configuration_versions v
        WHERE v.gateway_id=j.gateway_id AND v.revision=state.desired_revision),current_device->'channels') ELSE NULL END);$new$;
 IF position(new_text IN definition)=0 THEN
  IF (length(definition)-length(replace(definition,old_text,'')))/length(old_text)<>1 THEN
   RAISE EXCEPTION 'initial evidence projection exact baseline mismatch'; END IF;
  EXECUTE replace(definition,old_text,new_text);
 END IF;
END $$;
COMMIT;

