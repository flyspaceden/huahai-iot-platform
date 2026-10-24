-- 历史映射只接受显式冻结清单；不回填原始事实，不提供按基地的永久兜底。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.legacy_pond_imports (
 manifest_id uuid PRIMARY KEY,organization_id uuid NOT NULL,station_id uuid NOT NULL,unit_id uuid NOT NULL,
 cutoff_at timestamptz NOT NULL,manifest_hash text NOT NULL CHECK(manifest_hash ~ '^[0-9a-f]{64}$'),
 manifest jsonb NOT NULL CHECK(jsonb_typeof(manifest)='array'),
 imported_by_admin_id uuid NOT NULL REFERENCES iam.admin_users,
 reason text NOT NULL CHECK(length(reason) BETWEEN 1 AND 2000),
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id),
 UNIQUE(manifest_id,organization_id,station_id,unit_id),UNIQUE(station_id,manifest_hash)
);
CREATE TABLE farm.legacy_pond_import_items (
 manifest_id uuid NOT NULL,organization_id uuid NOT NULL,station_id uuid NOT NULL,unit_id uuid NOT NULL,
 kind text NOT NULL CHECK(kind IN('CHANNEL_EVENT','INSPECTION','ADVICE','GATEWAY','POINT','LEGACY_OBSERVATION')),
 resource_id text NOT NULL CHECK(length(resource_id) BETWEEN 1 AND 200),
 original_identity_hash text NOT NULL CHECK(original_identity_hash ~ '^[0-9a-f]{64}$'),
 original_identity jsonb NOT NULL CHECK(jsonb_typeof(original_identity)='object'),
 PRIMARY KEY(organization_id,kind,resource_id),
 FOREIGN KEY(manifest_id,organization_id,station_id,unit_id)
  REFERENCES farm.legacy_pond_imports(manifest_id,organization_id,station_id,unit_id)
);
DO $$ DECLARE table_name text; BEGIN
 FOREACH table_name IN ARRAY ARRAY['legacy_pond_imports','legacy_pond_import_items'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',table_name);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',table_name);
  EXECUTE format('CREATE POLICY legacy_pond_private_read ON farm.%I FOR SELECT TO huahai_farm_iot_read_owner USING(true)',table_name);
  EXECUTE format('GRANT SELECT ON farm.%I TO huahai_farm_iot_read_owner',table_name);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_farm_runtime,huahai_admin_login',table_name);
  EXECUTE format('CREATE TRIGGER legacy_mapping_immutable BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',table_name);
 END LOOP;
END $$;

CREATE FUNCTION farm.legacy_pond_target(selected_unit uuid,kind text,resource_id text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE result jsonb;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF kind IS NULL OR kind NOT IN('CHANNEL_EVENT','INSPECTION','ADVICE','GATEWAY','POINT','LEGACY_OBSERVATION')
  OR resource_id IS NULL OR length(resource_id) NOT BETWEEN 1 AND 200 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 SELECT jsonb_build_object('manifest_id',m.manifest_id,'manifest_hash',m.manifest_hash,
  'basis','LEGACY_CONFIRMED','organization_id',i.organization_id,'station_id',i.station_id,
  'unit_id',i.unit_id,'kind',i.kind,'resource_id',i.resource_id,'cutoff_at',m.cutoff_at,
  'original_identity_hash',i.original_identity_hash,'expected_identity_hash',i.original_identity_hash,
  'original_identity',i.original_identity,'recorded_at',m.recorded_at,
  'imported_by_admin_id',m.imported_by_admin_id,'control_eligible',false)
 INTO result FROM farm.legacy_pond_import_items i JOIN farm.legacy_pond_imports m USING(manifest_id)
 WHERE i.organization_id=farm.company() AND i.unit_id=selected_unit
  AND i.kind=legacy_pond_target.kind AND i.resource_id=legacy_pond_target.resource_id;
 RETURN result;
END $$;
ALTER FUNCTION farm.legacy_pond_target(uuid,text,text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.legacy_pond_target(uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.legacy_pond_target(uuid,text,text) TO huahai_farm_runtime;
COMMIT;
