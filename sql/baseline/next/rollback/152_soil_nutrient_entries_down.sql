-- 回退 152_soil_nutrient_entries：删除 farm.soil_nutrient_entry_events、farm.soil_nutrient_entries
-- （连同其上的策略、索引、触发器）和触发器函数 farm.soil_nutrient_entries_require_field()。
-- 拒绝执行的情形：
--   · 执行角色不能绕过行级安全（既不是超级用户、也没有 BYPASSRLS）：表强制行级安全，看不全会把有数据读成 0 条；
--   · 表里还有数据（含停用的和修改记录）：回退会一并删掉，不设跳过开关；
--     确认不要时先导出备份，再把两张表一起 TRUNCATE，然后重新执行本脚本。
-- 回退顺序：先回代码（新后端取数会读这张表，表没了大屏地块画面、小程序地块详情、保险公司页面和报告都会报错），
-- 再执行本脚本。历史投影函数指纹契约前后不变。可重复执行（152 未执行时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
CREATE TEMP TABLE _m152_contract ON COMMIT DROP AS
  SELECT farm._history_contract_ok() AS ok_before, farm._history_contract_hash() AS hash_before;

-- 执行角色守卫（检查写法同 097、101 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '152 回退被拒绝：当前角色 % 不能绕过行级安全，守卫看不全数据；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫（先锁表，防止点数之后、删表之前又写进来）
DO $$
DECLARE
  entries bigint := 0;
BEGIN
  IF to_regclass('farm.soil_nutrient_entries') IS NOT NULL THEN
    LOCK TABLE farm.soil_nutrient_entries IN ACCESS EXCLUSIVE MODE;
    SELECT count(*) INTO entries FROM farm.soil_nutrient_entries;
  END IF;
  IF entries > 0 THEN
    RAISE EXCEPTION '152 回退被拒绝：还有直接填写的化验值 % 条（含停用的）；回退会把它们和修改记录一并删掉。确认不要时先导出备份、清空两张表，然后重新回退',
      entries USING ERRCODE = '55000';
  END IF;
END $$;

DROP TABLE IF EXISTS farm.soil_nutrient_entry_events;
DROP TABLE IF EXISTS farm.soil_nutrient_entries;
DROP FUNCTION IF EXISTS farm.soil_nutrient_entries_require_field();

DO $post$
BEGIN
  IF (SELECT ok_before IS DISTINCT FROM farm._history_contract_ok()
        OR hash_before IS DISTINCT FROM farm._history_contract_hash() FROM _m152_contract) THEN
    RAISE EXCEPTION '152 回退被拒绝：历史合同被改动'; END IF;
END $post$;
COMMIT;
