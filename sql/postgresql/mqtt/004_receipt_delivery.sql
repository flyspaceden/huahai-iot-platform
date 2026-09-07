-- Candidate local migration. Do not apply to production automatically.
BEGIN;
ALTER TABLE iot.mqtt_receipts ADD COLUMN generation bigint NOT NULL DEFAULT 1 CHECK(generation>0);
ALTER TABLE iot.mqtt_receipts DROP CONSTRAINT mqtt_receipts_status_check;
ALTER TABLE iot.mqtt_receipts ADD CONSTRAINT mqtt_receipts_status_check
 CHECK(status IN ('QUEUED','STORED','REJECTED','RETRY'));
ALTER TABLE iot.mqtt_receipts DROP CONSTRAINT mqtt_receipts_check;
ALTER TABLE iot.mqtt_receipts ADD CONSTRAINT mqtt_receipts_check CHECK (
 (receive_id IS NOT NULL AND rejection_key IS NULL AND rejection_gateway_id IS NULL
  AND status IN ('QUEUED','STORED','REJECTED')) OR
 (receive_id IS NULL AND rejection_key IS NOT NULL AND rejection_gateway_id IS NOT NULL
  AND status IN ('REJECTED','RETRY'))
);
CREATE INDEX mqtt_receipts_transient_identity ON iot.mqtt_receipts
 (rejection_gateway_id,(payload->>'message_id')) WHERE status IN ('REJECTED','RETRY');
COMMIT;
