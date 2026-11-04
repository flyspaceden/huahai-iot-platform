-- 机构资料图片外发设置，未配置的公司默认关闭；不自动更改既有任务。
CREATE TABLE farm.lab_external_settings (
 organization_id uuid PRIMARY KEY REFERENCES iot.organizations(organization_id),
 enabled boolean NOT NULL,
 version integer NOT NULL CHECK(version > 0),
 updated_by uuid NOT NULL REFERENCES farm.business_users(user_id),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE farm.lab_external_setting_versions (
 organization_id uuid NOT NULL REFERENCES iot.organizations(organization_id),
 version integer NOT NULL CHECK(version > 0),
 enabled boolean NOT NULL,
 changed_by uuid NOT NULL REFERENCES farm.business_users(user_id),
 changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(organization_id,version)
);

DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['lab_external_settings','lab_external_setting_versions'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_farm_runtime',t);
 END LOOP;
END $$;
GRANT SELECT,INSERT,UPDATE ON farm.lab_external_settings TO huahai_farm_runtime;
GRANT SELECT,INSERT ON farm.lab_external_setting_versions TO huahai_farm_runtime;
