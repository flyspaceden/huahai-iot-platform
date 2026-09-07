-- Bounded sliding-window quota; no per-message record and no terminal rejection.
BEGIN;
CREATE TABLE iot.mqtt_rate_buckets (
 gateway_id uuid PRIMARY KEY REFERENCES iot.mqtt_identities(gateway_id) ON DELETE CASCADE,
 accepted_at timestamptz[] NOT NULL DEFAULT '{}',
 CHECK (cardinality(accepted_at) <= 60)
);
REVOKE ALL ON iot.mqtt_rate_buckets FROM PUBLIC;
CREATE FUNCTION iot.mqtt_check_rate_limit(p_topic text)
RETURNS TABLE(allowed boolean, retry_after double precision, reason_code text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
DECLARE gid uuid; stamps timestamptz[]; current_time_utc timestamptz;
BEGIN
 IF p_topic IS NULL OR p_topic !~ '^huahai/v1/devices/[A-Za-z0-9_-]{1,128}/telemetry$' THEN
  RETURN QUERY SELECT false,0::double precision,'INVALID_TOPIC'::text; RETURN;
 END IF;
 SELECT i.gateway_id INTO gid FROM iot.mqtt_identities i
 JOIN iot.gateways g ON g.gateway_id=i.gateway_id
 JOIN iot.stations s ON s.station_id=g.station_id
 JOIN iot.organizations o ON o.organization_id=s.organization_id
 WHERE i.node_id=split_part(p_topic,'/',4) AND g.node_id=i.node_id
 AND i.status='ACTIVE' AND i.sync_status='SYNCED' AND i.expires_at>clock_timestamp()
 AND i.source_policy='TEST_ONLY' AND i.format_version='HH-MQTT-v1'
 AND g.auth_status='ACTIVE' AND s.status='ACTIVE' AND o.status='ACTIVE'
 AND s.data_truth='TEST_ONLY' AND s.source_type='TEST_GENERATOR'
 AND NOT s.field_telemetry_verified
 FOR SHARE OF i,g,s,o;
 IF gid IS NULL THEN
  RETURN QUERY SELECT false,0::double precision,'IDENTITY_INVALID'::text; RETURN;
 END IF;
 INSERT INTO iot.mqtt_rate_buckets(gateway_id) VALUES(gid) ON CONFLICT DO NOTHING;
 SELECT accepted_at INTO stamps FROM iot.mqtt_rate_buckets WHERE gateway_id=gid FOR UPDATE;
 current_time_utc:=clock_timestamp();
 -- Recheck expiry after any lock wait, not against the transaction start time.
 IF NOT EXISTS(SELECT 1 FROM iot.mqtt_identities WHERE gateway_id=gid AND expires_at>current_time_utc) THEN
  RETURN QUERY SELECT false,0::double precision,'IDENTITY_INVALID'::text; RETURN;
 END IF;
 SELECT coalesce(array_agg(t ORDER BY t),'{}'::timestamptz[]) INTO stamps
 FROM unnest(stamps) t WHERE t>current_time_utc-interval '60 seconds';
 IF cardinality(stamps)>=60 THEN
  RETURN QUERY SELECT false,greatest(0.001,extract(epoch FROM stamps[1]+interval '60 seconds'-current_time_utc))::double precision,
   'RATE_LIMIT'::text; RETURN;
 END IF;
 UPDATE iot.mqtt_rate_buckets SET accepted_at=array_append(stamps,current_time_utc) WHERE gateway_id=gid;
 RETURN QUERY SELECT true,0::double precision,'ALLOWED'::text;
END $$;
REVOKE ALL ON FUNCTION iot.mqtt_check_rate_limit(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION iot.mqtt_check_rate_limit(text) TO huahai_mqtt;
COMMIT;
