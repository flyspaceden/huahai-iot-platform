BEGIN;

DO $patch$
DECLARE
  definition text;
  previous text := 'current_user <> ''huahai_farm_runtime''';
BEGIN
  SELECT pg_get_functiondef(oid) INTO definition
  FROM pg_proc WHERE oid = 'iot.enforce_batch_state()'::regprocedure
    AND md5(prosrc) = '3bba882e0a6207deee568d00d2e66db2';
  IF definition IS NULL OR strpos(definition, previous) = 0 THEN
    RAISE EXCEPTION '批次状态校验版本不匹配，请先核对已部署版本';
  END IF;
  -- API账号已与后台任务拆分；两者仍须满足原公司、人员及批次证据校验。
  EXECUTE replace(definition, previous,
    'current_user NOT IN (''huahai_farm_runtime'', ''huahai_farm_api'')');
END
$patch$;

COMMIT;
