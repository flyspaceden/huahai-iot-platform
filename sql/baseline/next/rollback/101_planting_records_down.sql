-- 回退 101_planting_records：删除种植记录表 farm.planting_records（连同其上的策略、索引、触发器）
-- 和触发器函数 farm.planting_records_require_field()。
-- 拒绝执行的情形：
--   · 执行角色不能绕过行级安全（既不是超级用户、也没有 BYPASSRLS）：表强制行级安全，看不全会把有数据读成 0 条；
--   · 表里还有种植记录（含已作废的）：回退会把它们一并删掉。记录是理赔依据，不设跳过开关；
--     确认不要时先导出备份、清空表，再重新执行本脚本。
-- 回退顺序：先回代码（后台 / 小程序 / 保险侧不再读写种植记录、报告快照不再取 planting），再执行本脚本。
-- 不涉及历史投影函数指纹契约。可重复执行（101 未执行时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（检查写法同 097 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '101 回退被拒绝：当前角色 % 不能绕过行级安全，守卫看不全数据；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫：表里还有记录时拒绝（101 未执行时表不存在，用 to_regclass 判断后再读）
DO $$
DECLARE
  records bigint := 0;
BEGIN
  IF to_regclass('farm.planting_records') IS NOT NULL THEN
    SELECT count(*) INTO records FROM farm.planting_records;
  END IF;
  IF records > 0 THEN
    RAISE EXCEPTION '101 回退被拒绝：还有种植记录 % 条（含已作废的）；回退会把它们一并删掉。确认不要时先导出备份、清空表，然后重新回退',
      records USING ERRCODE = '55000';
  END IF;
END $$;

DROP TABLE IF EXISTS farm.planting_records;
DROP FUNCTION IF EXISTS farm.planting_records_require_field();

COMMIT;
