-- 复用原IAM实时核验后Repository.run设置的可信平台上下文；不开放公司模板边界。
CREATE POLICY platform_shared_template_insert ON farm.form_templates FOR INSERT TO huahai_farm_runtime
 WITH CHECK(organization_id IS NULL AND current_setting('farm.platform_super_admin',true)='true'
 AND nullif(current_setting('farm.admin_id',true),'') IS NOT NULL AND farm.actor() IS NOT NULL);
CREATE POLICY platform_shared_template_update ON farm.form_templates FOR UPDATE TO huahai_farm_runtime
 USING(organization_id IS NULL AND current_setting('farm.platform_super_admin',true)='true'
 AND nullif(current_setting('farm.admin_id',true),'') IS NOT NULL AND farm.actor() IS NOT NULL)
 WITH CHECK(organization_id IS NULL AND current_setting('farm.platform_super_admin',true)='true'
 AND nullif(current_setting('farm.admin_id',true),'') IS NOT NULL AND farm.actor() IS NOT NULL);
CREATE POLICY platform_shared_template_version_insert ON farm.form_template_versions FOR INSERT TO huahai_farm_runtime
 WITH CHECK(organization_id IS NULL AND current_setting('farm.platform_super_admin',true)='true'
 AND nullif(current_setting('farm.admin_id',true),'') IS NOT NULL AND farm.actor() IS NOT NULL
 AND EXISTS(SELECT 1 FROM farm.form_templates t WHERE t.template_id=form_template_versions.template_id AND t.organization_id IS NULL));
