-- D02：首放日期更正保留原事实；日期矛盾独立于养殖结束状态。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.unit_cycles ADD COLUMN date_issue_codes text[] NOT NULL DEFAULT '{}';
ALTER TABLE farm.unit_cycles ADD COLUMN date_issue_revision_id uuid REFERENCES farm.record_revisions;
ALTER TABLE farm.unit_cycles ADD CHECK(date_issue_codes <@ ARRAY[
 'EVENT_BEFORE_CYCLE_START','EVENT_AFTER_CYCLE_END','CYCLE_START_AFTER_END','CYCLE_DATE_OVERLAP']::text[]);
CREATE TABLE farm.cycle_start_revisions (
 start_revision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 cycle_id uuid NOT NULL,trigger_revision_id uuid NOT NULL UNIQUE,previous_opened_at timestamptz NOT NULL,
 opened_at timestamptz NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,station_id,cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id),
 FOREIGN KEY(organization_id,trigger_revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
ALTER TABLE farm.cycle_start_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.cycle_start_revisions FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.cycle_start_revisions
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
GRANT SELECT,INSERT ON farm.cycle_start_revisions TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.cycle_start_revisions
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
ALTER TABLE iot.production_batches DROP CONSTRAINT production_batches_check;
ALTER TABLE iot.production_batches ADD CONSTRAINT production_batches_dates_check
 CHECK(farm_managed OR end_date IS NULL OR end_date>=start_date);
COMMIT;
