-- 来源阶段实际时间线草案：不回填旧日期，不启用as-was，不改变POND/生产复核策略。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE TABLE farm.pond_source_stage_changes (
 organization_id uuid NOT NULL REFERENCES iot.organizations,
 change_id uuid NOT NULL,unit_id uuid NOT NULL,entry_id uuid NOT NULL,
 origin text NOT NULL CHECK(origin IN('MANUAL','PRODUCTION','TRANSFER')),
 source_record_id uuid,current_version bigint NOT NULL CHECK(current_version>0),
 created_by uuid NOT NULL REFERENCES farm.business_users,created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,change_id),
 UNIQUE(organization_id,change_id,unit_id,entry_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,source_record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE INDEX source_stage_entry ON farm.pond_source_stage_changes(organization_id,unit_id,entry_id,change_id);

CREATE TABLE farm.pond_source_stage_versions (
 organization_id uuid NOT NULL,change_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
 unit_id uuid NOT NULL,entry_id uuid NOT NULL,
 operation text NOT NULL CHECK(operation IN('CREATE','CORRECT','VOID')),
 standard_id uuid,active boolean NOT NULL,
 precision text NOT NULL CHECK(precision IN('INSTANT','DATE_ONLY')),
 effective_at timestamptz,actual_date date,business_timezone_snapshot text,timezone_version bigint,
 lower_bound timestamptz NOT NULL,upper_bound timestamptz NOT NULL,
 record_id uuid NOT NULL,record_revision_id uuid NOT NULL,protection_version bigint NOT NULL CHECK(protection_version>0),
 changed_by uuid NOT NULL REFERENCES farm.business_users,recorded_at timestamptz NOT NULL DEFAULT now(),
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 provenance jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(provenance)='object'),
 CHECK(lower_bound<=recorded_at),
 PRIMARY KEY(organization_id,change_id,version),
 FOREIGN KEY(organization_id,change_id,unit_id,entry_id)
  REFERENCES farm.pond_source_stage_changes(organization_id,change_id,unit_id,entry_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id),
 FOREIGN KEY(organization_id,record_revision_id) REFERENCES farm.record_revisions(organization_id,revision_id),
 FOREIGN KEY(record_id,record_revision_id) REFERENCES farm.record_revisions(record_id,revision_id),
 FOREIGN KEY(organization_id,unit_id,protection_version)
  REFERENCES farm.pond_species_alert_versions(organization_id,unit_id,version) DEFERRABLE INITIALLY DEFERRED,
 CHECK(
  (precision='INSTANT' AND effective_at IS NOT NULL AND actual_date IS NULL
   AND business_timezone_snapshot IS NULL AND timezone_version IS NULL
   AND lower_bound=effective_at AND upper_bound=effective_at)
  OR
  (precision='DATE_ONLY' AND effective_at IS NULL AND actual_date IS NOT NULL
   AND business_timezone_snapshot IS NOT NULL AND length(business_timezone_snapshot)>0
   AND timezone_version IS NOT NULL AND timezone_version>0 AND lower_bound<upper_bound
   AND lower_bound=(actual_date::timestamp AT TIME ZONE business_timezone_snapshot)
   AND upper_bound=((actual_date+1)::timestamp AT TIME ZONE business_timezone_snapshot))
 )
);
ALTER TABLE farm.pond_source_stage_changes ADD CONSTRAINT source_stage_current_version
 FOREIGN KEY(organization_id,change_id,current_version)
 REFERENCES farm.pond_source_stage_versions(organization_id,change_id,version) DEFERRABLE INITIALLY DEFERRED;
CREATE INDEX source_stage_actual_time ON farm.pond_source_stage_versions
 (organization_id,unit_id,entry_id,lower_bound,upper_bound);

ALTER TABLE farm.pond_source_stage_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.pond_source_stage_changes FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.pond_source_stage_changes
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
ALTER TABLE farm.pond_source_stage_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.pond_source_stage_versions FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.pond_source_stage_versions
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.pond_source_stage_changes,farm.pond_source_stage_versions FROM PUBLIC;
GRANT SELECT,INSERT ON farm.pond_source_stage_changes,farm.pond_source_stage_versions TO huahai_farm_runtime;
GRANT UPDATE(current_version) ON farm.pond_source_stage_changes TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.pond_source_stage_versions
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();

COMMIT;
