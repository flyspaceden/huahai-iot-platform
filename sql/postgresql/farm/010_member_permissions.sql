CREATE TABLE farm.member_permission_overrides (
 organization_id uuid NOT NULL,membership_id uuid NOT NULL,permission_code text NOT NULL,allowed boolean NOT NULL,
 updated_by uuid NOT NULL REFERENCES farm.business_users,updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(membership_id,permission_code),
 FOREIGN KEY(organization_id,membership_id) REFERENCES farm.company_memberships(organization_id,membership_id)
);
CREATE TABLE farm.member_permission_audits (
 audit_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,membership_id uuid NOT NULL,
 actor_id uuid NOT NULL REFERENCES farm.business_users,member_version bigint NOT NULL,previous_grants jsonb NOT NULL,
 new_grants jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,membership_id) REFERENCES farm.company_memberships(organization_id,membership_id)
);
ALTER TABLE farm.member_permission_overrides ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.member_permission_overrides FORCE ROW LEVEL SECURITY;
ALTER TABLE farm.member_permission_audits ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.member_permission_audits FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.member_permission_overrides USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
CREATE POLICY company_boundary ON farm.member_permission_audits USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
GRANT SELECT,INSERT,UPDATE,DELETE ON farm.member_permission_overrides TO huahai_farm_runtime;
GRANT SELECT,INSERT ON farm.member_permission_audits TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.member_permission_audits FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
