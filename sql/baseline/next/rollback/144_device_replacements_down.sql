-- 回退 144：去掉换新单和三个函数。还有没换完的单时拒绝：先做完或取消。可重复执行。
-- 先退回不依赖 144 的代码（新代码启动时要核对这张表和这三个函数）；要退 136 的，先退本文件。
-- 已经换好的盒子、探头、名字都不动，只是没有换新单的记录了。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $guard$
DECLARE pending boolean;
BEGIN
  IF to_regclass('farm.device_replacements') IS NULL THEN RETURN; END IF;
  LOCK TABLE farm.device_replacements IN ACCESS EXCLUSIVE MODE;
  -- 表强制行级安全，执行的人看不见别公司的行；临时放开只在本事务里，拒绝时一并撤销
  ALTER TABLE farm.device_replacements NO FORCE ROW LEVEL SECURITY;
  ALTER TABLE farm.device_replacements DISABLE ROW LEVEL SECURITY;
  EXECUTE 'SELECT EXISTS (SELECT 1 FROM farm.device_replacements WHERE state = ''OPEN'')' INTO pending;
  IF pending THEN
    RAISE EXCEPTION '144 rollback blocked: farm.device_replacements has OPEN rows, finish or cancel them first';
  END IF;
END $guard$;
DROP FUNCTION IF EXISTS farm.device_replacement_rename(uuid);
DROP FUNCTION IF EXISTS farm.device_replacement_allowed();
DROP FUNCTION IF EXISTS farm.screen_followed_channels(uuid, jsonb);
DO $revoke$ BEGIN
  IF to_regprocedure('iot.set_gateway_display_name(uuid,text)') IS NOT NULL THEN
    REVOKE EXECUTE ON FUNCTION iot.set_gateway_display_name(uuid, text) FROM huahai_farm_iot_read_owner;
  END IF;
END $revoke$;
DROP TABLE IF EXISTS farm.device_replacements;
COMMIT;
