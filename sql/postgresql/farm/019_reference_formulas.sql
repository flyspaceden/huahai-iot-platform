-- 公司模板参考计算的不可变依据；不增加任何库存/数量/投喂账写入。
CREATE TABLE farm.reference_calculations (
 revision_id uuid PRIMARY KEY,
 organization_id uuid NOT NULL REFERENCES iot.organizations,
 source_intakes jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(source_intakes)='array'),
 source_context jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(source_context)='object'),
 calculation_snapshots jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(calculation_snapshots)='array'),
 engine_version text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
ALTER TABLE farm.reference_calculations ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.reference_calculations FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.reference_calculations
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
GRANT SELECT,INSERT ON farm.reference_calculations TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.reference_calculations
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
