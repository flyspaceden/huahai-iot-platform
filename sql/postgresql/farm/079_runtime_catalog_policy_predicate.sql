-- 当前版本只读策略与旧全角色策略会同时求值；只授予无副作用的鉴权谓词执行权。
BEGIN;
GRANT EXECUTE ON FUNCTION iam.phase5_capability_action_is(text[]) TO huahai_farm_iot_read_owner;
COMMIT;
