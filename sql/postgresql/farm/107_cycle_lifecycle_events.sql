-- 轮次首次转入来源更正的不可变状态历史；不回填已有轮次或业务事实。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE TABLE farm.cycle_lifecycle_events (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 organization_id uuid NOT NULL,station_id uuid NOT NULL,cycle_id uuid NOT NULL,trigger_revision_id uuid NOT NULL,
 action text NOT NULL CHECK(action IN ('AUTO_VOID','AUTO_RESTORE','RESTORE_CONFLICT')),
 from_state text NOT NULL CHECK(from_state IN ('OPEN','CLOSED','CONFLICT','VOIDED')),
 to_state text NOT NULL CHECK(to_state IN ('OPEN','CONFLICT','VOIDED')),
 version_before bigint NOT NULL CHECK(version_before>0),
 version_after bigint NOT NULL CHECK(version_after>version_before),
 reason_code text NOT NULL CHECK(reason_code IN (
  'INITIAL_TRANSFER_SOURCE_REMOVED','INITIAL_TRANSFER_SOURCE_RESTORED','INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT'
 )),
 before_context jsonb NOT NULL CHECK(jsonb_typeof(before_context)='object'),
 after_context jsonb NOT NULL CHECK(jsonb_typeof(after_context)='object'),
 actor_id uuid NOT NULL REFERENCES farm.business_users,
 occurred_at timestamptz NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(organization_id,cycle_id,trigger_revision_id,action),
 FOREIGN KEY(organization_id,station_id,cycle_id)
  REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id),
 FOREIGN KEY(organization_id,trigger_revision_id)
  REFERENCES farm.record_revisions(organization_id,revision_id),
 CHECK(
  (action='AUTO_VOID' AND from_state<>'VOIDED' AND to_state='VOIDED'
   AND reason_code='INITIAL_TRANSFER_SOURCE_REMOVED')
  OR (action='AUTO_RESTORE' AND from_state='VOIDED' AND to_state='OPEN'
   AND reason_code='INITIAL_TRANSFER_SOURCE_RESTORED')
  OR (action='RESTORE_CONFLICT' AND from_state='VOIDED' AND to_state='CONFLICT'
   AND reason_code='INITIAL_TRANSFER_RESTORE_NEW_CYCLE_CONFLICT')
 )
);
CREATE INDEX cycle_lifecycle_timeline_idx ON farm.cycle_lifecycle_events
 (organization_id,cycle_id,created_at,event_id);
CREATE INDEX cycle_lifecycle_trigger_idx ON farm.cycle_lifecycle_events
 (organization_id,trigger_revision_id,cycle_id);

ALTER TABLE farm.cycle_lifecycle_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.cycle_lifecycle_events FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.cycle_lifecycle_events
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.cycle_lifecycle_events FROM PUBLIC,huahai_farm_runtime;
GRANT SELECT,INSERT ON farm.cycle_lifecycle_events TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.cycle_lifecycle_events
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
COMMIT;
