-- Preserve the v1 60/min policy; v2 quota derives only from an applied target.
BEGIN;
CREATE TABLE iot.channel_rate_buckets (
 gateway_id UUID PRIMARY KEY REFERENCES iot.mqtt_identities(gateway_id),
 accepted_at TIMESTAMPTZ[] NOT NULL DEFAULT '{}',
 CHECK(cardinality(accepted_at)<=600)
);
REVOKE ALL ON iot.channel_rate_buckets FROM PUBLIC,huahai_admin_login,huahai_mqtt;
GRANT SELECT,INSERT,UPDATE ON iot.channel_rate_buckets TO huahai_config_dispatch_owner;
GRANT EXECUTE ON FUNCTION iot.mqtt_check_rate_limit(TEXT) TO huahai_config_dispatch_owner;
CREATE FUNCTION iot.mqtt_check_channel_rate_limit(p_topic TEXT)
RETURNS TABLE(allowed BOOLEAN,retry_after DOUBLE PRECISION,reason_code TEXT)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,service_rpc AS $$
DECLARE gateway UUID; snapshot JSONB; stamps TIMESTAMPTZ[]; current_time_utc TIMESTAMPTZ;
DECLARE quota INTEGER;
BEGIN
 IF p_topic IS NULL OR p_topic !~ '^huahai/v1/devices/[A-Za-z0-9_-]{1,128}/telemetry$' THEN
  RETURN QUERY SELECT false,0::double precision,'INVALID_TOPIC'::text; RETURN; END IF;
 SELECT v.canonical_payload::jsonb INTO snapshot FROM iot.mqtt_identities i
 JOIN iot.sensor_configuration_state s USING(gateway_id)
 JOIN iot.sensor_configuration_versions v ON v.gateway_id=s.gateway_id AND v.revision=s.reported_revision
 WHERE i.node_id=split_part(p_topic,'/',4) AND s.reported_revision>0;
 IF snapshot IS NULL THEN
  RETURN QUERY SELECT * FROM iot.mqtt_check_rate_limit(p_topic); RETURN;
 END IF;
 BEGIN gateway:=service_rpc.sensor_control_require_identity(split_part(p_topic,'/',4));
 EXCEPTION WHEN SQLSTATE 'P0001' THEN
  RETURN QUERY SELECT false,0::double precision,'IDENTITY_INVALID'::text; RETURN;
 END;
 SELECT least(600,greatest(60,ceil(coalesce(sum(
   (SELECT count(*) FROM jsonb_array_elements(d.value->'channels') ch WHERE (ch.value->>'enabled')::boolean)
    /greatest((d.value->>'interval_seconds')::numeric,1)),0)*60*1.25)+20))::integer
 INTO quota FROM jsonb_array_elements(snapshot->'devices') d WHERE (d.value->>'enabled')::boolean;
 INSERT INTO iot.channel_rate_buckets(gateway_id) VALUES(gateway) ON CONFLICT DO NOTHING;
 SELECT accepted_at INTO stamps FROM iot.channel_rate_buckets WHERE gateway_id=gateway FOR UPDATE;
 current_time_utc:=clock_timestamp();
 SELECT coalesce(array_agg(t ORDER BY t),'{}'::timestamptz[]) INTO stamps
 FROM unnest(stamps) t WHERE t>current_time_utc-interval '60 seconds';
 IF cardinality(stamps)>=quota THEN
  RETURN QUERY SELECT false,greatest(0.001,extract(epoch FROM stamps[1]+interval '60 seconds'-current_time_utc))::double precision,
   'RATE_LIMIT'::text; RETURN;
 END IF;
 UPDATE iot.channel_rate_buckets SET accepted_at=array_append(stamps,current_time_utc) WHERE gateway_id=gateway;
 RETURN QUERY SELECT true,0::double precision,'ALLOWED'::text;
END $$;
ALTER FUNCTION iot.mqtt_check_channel_rate_limit(TEXT) OWNER TO huahai_config_dispatch_owner;
REVOKE ALL ON FUNCTION iot.mqtt_check_channel_rate_limit(TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_check_channel_rate_limit(TEXT) TO huahai_mqtt;
COMMIT;
