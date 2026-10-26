\set ON_ERROR_STOP on
-- Compute the same authorized station set once per statement, not once per observation.
BEGIN;
SET LOCAL lock_timeout='1s';
ALTER POLICY scoped_channel_read ON iot.channel_ingest
 USING (station_id = ANY (ARRAY(
  SELECT station.station_id FROM iot.stations AS station
  WHERE iam.capability_allows_station(station.station_id)
 )));
COMMIT;
