-- 仅记录未来静态档案更正；不回填旧档案，不改生产或塘图历史。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.unit_profile_revisions (
 revision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,unit_id uuid NOT NULL,
 actor_id uuid NOT NULL REFERENCES farm.business_users,client_command_id uuid NOT NULL,
 previous_unit_version bigint NOT NULL CHECK(previous_unit_version>=1),
 unit_version bigint NOT NULL CHECK(unit_version=previous_unit_version+1),
 reason text CHECK(reason IS NULL OR length(reason) BETWEEN 1 AND 2000),
 before_value jsonb NOT NULL CHECK(jsonb_typeof(before_value)='object'),
 after_value jsonb NOT NULL CHECK(jsonb_typeof(after_value)='object'),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(unit_id,unit_version),UNIQUE(organization_id,actor_id,client_command_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
ALTER TABLE farm.unit_profile_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.unit_profile_revisions FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.unit_profile_revisions
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.unit_profile_revisions FROM PUBLIC;
GRANT SELECT,INSERT ON farm.unit_profile_revisions TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.unit_profile_revisions
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
CREATE INDEX unit_profile_revisions_page_idx ON farm.unit_profile_revisions
 (organization_id,unit_id,created_at DESC,revision_id DESC);
COMMIT;
