-- 独立业务运行角色，仅访问当前认证公司的原IoT目录及farm管理批次。
GRANT USAGE ON SCHEMA iam TO huahai_farm_runtime;
GRANT EXECUTE ON FUNCTION iam.capability_allows(uuid,uuid),iam.capability_allows_station(uuid) TO huahai_farm_runtime;
CREATE POLICY farm_runtime_company ON iot.organizations FOR SELECT TO huahai_farm_runtime
 USING(organization_id=farm.company() OR EXISTS(SELECT 1 FROM farm.company_directory_settings d WHERE d.organization_id=organizations.organization_id AND d.public_join_enabled)
 OR EXISTS(SELECT 1 FROM farm.company_memberships m WHERE m.organization_id=organizations.organization_id AND m.user_id=farm.actor() AND m.status='ACTIVE'));
CREATE POLICY farm_runtime_station ON iot.stations FOR SELECT TO huahai_farm_runtime USING(organization_id=farm.company());
CREATE POLICY farm_runtime_batch ON iot.production_batches TO huahai_farm_runtime
 USING(EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=production_batches.station_id AND s.organization_id=farm.company()))
 WITH CHECK(farm_managed AND EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=production_batches.station_id AND s.organization_id=farm.company()));
CREATE POLICY farm_runtime_point ON iot.measurement_points FOR SELECT TO huahai_farm_runtime
 USING(EXISTS(SELECT 1 FROM iot.stations s WHERE s.station_id=measurement_points.station_id AND s.organization_id=farm.company()));
