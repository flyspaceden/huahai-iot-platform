BEGIN;

-- 国内基地首次建立农事管理组时即可记账；已有时区和归档日期保持原值。
CREATE OR REPLACE FUNCTION farm.initialize_station_defaults()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, farm
AS $$
BEGIN
  INSERT INTO farm.site_settings(station_id, organization_id, business_timezone, farm_enabled_at)
  VALUES (NEW.station_id, NEW.organization_id, 'Asia/Shanghai', clock_timestamp())
  ON CONFLICT (station_id) DO NOTHING;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION farm.initialize_station_defaults() FROM PUBLIC;

CREATE TRIGGER farm_group_station_defaults
AFTER INSERT ON farm.management_groups
FOR EACH ROW WHEN (farm.actor() IS NOT NULL)
EXECUTE FUNCTION farm.initialize_station_defaults();

COMMIT;
