-- 公司鱼种/阶段标准与塘内保护来源。仅新本地候选安装，不回填旧生产事实。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.business_records DROP CONSTRAINT business_records_record_kind_check;
ALTER TABLE farm.business_records ADD CHECK(record_kind IN
 ('STOCK','SUPPLEMENT','TRANSFER','HARVEST','MORTALITY','FEED','CLOSE_CYCLE','OBSERVATION',
 'PURCHASE','WAREHOUSE_TRANSFER','ISSUE','RETURN','ALLOCATION','PHOTO','SPECIES_ALERT_STANDARDS','POND_SPECIES_ALERTS'));
ALTER TABLE farm.production_events ADD COLUMN alert_standard_id uuid;
ALTER TABLE farm.pond_alert_settings ADD COLUMN base_rules jsonb;
CREATE TABLE farm.species_alert_standards (
 organization_id uuid PRIMARY KEY REFERENCES iot.organizations,version bigint NOT NULL CHECK(version>0),
 standards jsonb NOT NULL CHECK(jsonb_typeof(standards)='array'),
 record_id uuid NOT NULL,updated_by uuid NOT NULL REFERENCES farm.business_users,updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.species_alert_standard_versions (
 organization_id uuid NOT NULL,version bigint NOT NULL,standards jsonb NOT NULL,
 revision_id uuid NOT NULL,changed_by uuid NOT NULL REFERENCES farm.business_users,
 changed_at timestamptz NOT NULL DEFAULT now(),reason text NOT NULL,
 PRIMARY KEY(organization_id,version),
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
CREATE TABLE farm.pond_species_alerts (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
 cycle_id uuid,entries jsonb NOT NULL CHECK(jsonb_typeof(entries)='array'),record_id uuid,
 updated_by uuid NOT NULL REFERENCES farm.business_users,updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,unit_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,cycle_id) REFERENCES farm.unit_cycles(organization_id,cycle_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.pond_species_alert_versions (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,version bigint NOT NULL,cycle_id uuid,
 entries jsonb NOT NULL,revision_id uuid NOT NULL,
 changed_by uuid NOT NULL REFERENCES farm.business_users,changed_at timestamptz NOT NULL DEFAULT now(),reason text NOT NULL,
 PRIMARY KEY(organization_id,unit_id,version),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['species_alert_standards','species_alert_standard_versions','pond_species_alerts','pond_species_alert_versions'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT,UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['species_alert_standard_versions','pond_species_alert_versions'] LOOP
  EXECUTE format('REVOKE UPDATE ON farm.%I FROM huahai_farm_runtime',t);
  EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
 END LOOP;
END $$;
COMMIT;
