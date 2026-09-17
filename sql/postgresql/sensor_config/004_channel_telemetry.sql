-- Additive v2 inbox: leaves legacy observations, tables and identities intact.
BEGIN;
CREATE TABLE iot.channel_ingest (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 gateway_id uuid NOT NULL REFERENCES iot.gateways(gateway_id),
 station_id uuid NOT NULL REFERENCES iot.stations(station_id),
 message_id varchar(128) NOT NULL,
 payload_hash char(64) NOT NULL,
 canonical_payload text NOT NULL CHECK(octet_length(canonical_payload)<=4096),
 frozen jsonb NOT NULL,
 stream_key char(64) NOT NULL,
 storage_ts_ms bigint NOT NULL,
 observed_at_ms bigint NOT NULL,
 state text NOT NULL DEFAULT 'QUEUED' CHECK(state IN ('QUEUED','PROCESSING','STORED','RETRY','DEAD')),
 attempts integer NOT NULL DEFAULT 0,
 lease_until timestamptz,
 received_at timestamptz NOT NULL DEFAULT now(),
 stored_at timestamptz,
 UNIQUE(gateway_id,message_id), UNIQUE(stream_key,storage_ts_ms)
);
CREATE TABLE iot.channel_stream_clock (
 stream_key char(64) PRIMARY KEY,
 last_storage_ts_ms bigint NOT NULL
);
CREATE TABLE iot.channel_receipts (
 outbox_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 event_id uuid NOT NULL UNIQUE REFERENCES iot.channel_ingest(event_id),
 topic text NOT NULL, payload jsonb NOT NULL,
 generation bigint NOT NULL DEFAULT 1,
 sent_at timestamptz
);
CREATE INDEX channel_ingest_pending ON iot.channel_ingest(received_at) WHERE state IN ('QUEUED','RETRY','PROCESSING');
CREATE INDEX channel_latest ON iot.channel_ingest(station_id,observed_at_ms DESC) WHERE state='STORED';
REVOKE ALL ON iot.channel_ingest,iot.channel_stream_clock,iot.channel_receipts FROM PUBLIC,huahai_admin_login;
GRANT SELECT,INSERT ON iot.channel_ingest TO huahai_mqtt;
GRANT UPDATE(event_id) ON iot.channel_ingest TO huahai_mqtt;
GRANT SELECT,INSERT,UPDATE ON iot.channel_stream_clock,iot.channel_receipts TO huahai_mqtt;
GRANT SELECT ON iot.channel_ingest TO huahai_worker;
GRANT UPDATE(state,attempts,lease_until,stored_at) ON iot.channel_ingest TO huahai_worker;
GRANT SELECT,INSERT,UPDATE ON iot.channel_receipts TO huahai_worker;
GRANT SELECT ON iot.sensor_configuration_versions TO huahai_mqtt;
CREATE POLICY mqtt_snapshot_read ON iot.sensor_configuration_versions FOR SELECT TO huahai_mqtt USING(true);
ALTER TABLE iot.channel_ingest ENABLE ROW LEVEL SECURITY;
ALTER TABLE iot.channel_ingest FORCE ROW LEVEL SECURITY;
CREATE POLICY service_channels ON iot.channel_ingest TO huahai_mqtt,huahai_worker USING(true) WITH CHECK(true);
GRANT SELECT ON iot.channel_ingest TO huahai_admin_data_rpc_owner;
CREATE POLICY scoped_channel_read ON iot.channel_ingest FOR SELECT TO huahai_admin_data_rpc_owner
 USING(iam.capability_allows_station(station_id));
CREATE FUNCTION iot.channel_ingest_identity_immutable() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF (to_jsonb(NEW)-ARRAY['state','attempts','lease_until','stored_at'])
    IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','attempts','lease_until','stored_at']) THEN
  RAISE EXCEPTION 'channel observation identity and frozen evidence are immutable';
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION iot.channel_ingest_identity_immutable() FROM PUBLIC;
CREATE TRIGGER channel_ingest_identity_guard BEFORE UPDATE ON iot.channel_ingest
 FOR EACH ROW EXECUTE FUNCTION iot.channel_ingest_identity_immutable();
CREATE FUNCTION admin_rpc.channel_telemetry(target uuid,selected_channel text DEFAULT NULL,
 since_ms bigint DEFAULT NULL,maximum integer DEFAULT 200,until_ms bigint DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,iot,iam AS $$
DECLARE result jsonb; gateway_station uuid;
BEGIN
 PERFORM iam.require_capability('gateway.read');
 IF NOT iam.capability_allows_gateway(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF maximum<1 OR maximum>1000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF (since_ms IS NOT NULL AND (since_ms<0 OR since_ms>4102444800000))
   OR (until_ms IS NOT NULL AND (until_ms<0 OR until_ms>4102444800000))
   OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>until_ms)
 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 -- 009 supplies a bounded latest projection. Keep the historical query below
 -- for minimal installations and for explicit since/until history requests.
 IF since_ms IS NULL AND until_ms IS NULL
    AND to_regclass('iot.channel_public_latest') IS NOT NULL THEN
  SELECT station_id INTO gateway_station FROM iot.gateways WHERE gateway_id=target;
  EXECUTE $projection$
    SELECT coalesce(jsonb_agg(item ORDER BY observed_at_ms DESC,event_id),'[]'::jsonb)
    FROM (
      SELECT event_id,observed_at_ms,
        frozen||jsonb_build_object('event_id',event_id,'message_id',message_id,
          'received_at',received_at,'stored_at',stored_at,'storage_ts_ms',storage_ts_ms) AS item
      FROM (
        SELECT DISTINCT ON (p.channel_id)
          p.event_id,p.observed_at_ms,p.storage_ts_ms,p.frozen,
          i.message_id,i.received_at,i.stored_at
        FROM iot.channel_public_latest p
        JOIN iot.channel_ingest i ON i.event_id=p.event_id AND i.state='STORED'
        WHERE p.gateway_id=$1 AND p.station_id=$2
          AND ($3 IS NULL OR p.channel_id=$3)
        ORDER BY p.channel_id,p.observed_at_ms DESC,p.storage_ts_ms DESC,p.event_id DESC
      ) latest
      ORDER BY observed_at_ms DESC,event_id
      LIMIT $4
    ) rows
  $projection$
  INTO result
  USING target,gateway_station,selected_channel,maximum;
  RETURN result;
 END IF;
 SELECT coalesce(jsonb_agg(item ORDER BY observed_at_ms DESC,event_id),'[]'::jsonb) INTO result FROM (
  SELECT event_id,observed_at_ms,frozen||jsonb_build_object('event_id',event_id,'message_id',message_id,
   'received_at',received_at,'stored_at',stored_at,'storage_ts_ms',storage_ts_ms) AS item
  FROM (SELECT *,row_number() OVER(PARTITION BY frozen->>'channel_id'
        ORDER BY observed_at_ms DESC,event_id DESC) AS channel_rank
        FROM iot.channel_ingest WHERE gateway_id=target AND state='STORED'
    AND (selected_channel IS NULL OR frozen->>'channel_id'=selected_channel)
    AND (since_ms IS NULL OR observed_at_ms>=since_ms)
    AND (until_ms IS NULL OR observed_at_ms<=until_ms)) ranked
  WHERE since_ms IS NOT NULL OR until_ms IS NOT NULL OR channel_rank=1
  ORDER BY observed_at_ms DESC,event_id LIMIT maximum
 ) rows;
 RETURN result;
END $$;
ALTER FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.channel_telemetry(uuid,text,bigint,integer,bigint) TO huahai_admin_login;
COMMIT;
