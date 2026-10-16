CREATE TABLE farm.structure_change_previews (
 preview_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 created_by uuid NOT NULL REFERENCES farm.business_users,version bigint NOT NULL DEFAULT 1,
 state text NOT NULL DEFAULT 'PREVIEW' CHECK(state IN ('PREVIEW','APPLIED')),
 plan_json jsonb NOT NULL,plan_hash text NOT NULL,expires_at timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),applied_at timestamptz
);
COMMENT ON COLUMN farm.structure_change_previews.plan_json IS 'Typed proposed additions only; actual business structure remains in normalized groups and units';
ALTER TABLE farm.structure_change_previews ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.structure_change_previews FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.structure_change_previews USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
GRANT SELECT,INSERT,UPDATE ON farm.structure_change_previews TO huahai_farm_runtime;
