-- 回退 140：删掉触发器、三个函数和自动登记的记录。已经加进基地气象来源的测点留着，以后由人在页面上改。
-- 先把 API 和任务进程切回不依赖 140 的版本（新代码启动核对要求这张表）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DROP TRIGGER IF EXISTS weather_auto_point_pending ON iot.sensor_configuration_versions;
DROP FUNCTION IF EXISTS farm.weather_auto_point_pending();
DROP FUNCTION IF EXISTS farm.weather_point_stations(uuid, uuid);
DROP FUNCTION IF EXISTS farm.weather_point_in_use(uuid, uuid, text);
DROP TABLE IF EXISTS farm.alert_weather_auto_points;

COMMIT;
