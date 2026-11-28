-- 回退 047_platform_drug_detail_switch：删 admin_rpc.set_platform_setting / get_platform_settings / platform_settings_json、
-- farm.pathogen_drug_detail_enabled()、修改记录只追加触发器与两张表 farm.platform_settings / farm.platform_setting_events。
-- 注意：删表会丢掉开关当前值与全部修改记录（审计日志 iot.audit_logs 里的切换记录保留）；再执行 047 后开关回到默认关。
-- 上线顺序：农事服务启动检查要求 farm.pathogen_drug_detail_enabled() 存在——回退时先回退代码，再执行本脚本。
-- 不涉及历史投影函数指纹契约（sql/postgresql/farm/150*、159*、160*）。可重复执行（047 未执行时什么都不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 回退顺序守卫：047 之外的数据库函数若引用了开关表或读取函数（后续迁移在 047 之上加的依赖），
-- 先删它们会让那些函数调用时报错。必须先回退那些迁移，最后才回退 047。
DO $$
DECLARE
  dependent text;
BEGIN
  SELECT string_agg(p.oid::regprocedure::text, ', ' ORDER BY p.oid::regprocedure::text) INTO dependent
  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND p.prokind IN ('f', 'p')
    AND p.oid NOT IN (
      SELECT o FROM (VALUES (to_regprocedure('farm.pathogen_drug_detail_enabled()')),
                            (to_regprocedure('farm.platform_setting_events_append_only()')),
                            (to_regprocedure('admin_rpc.platform_settings_json()')),
                            (to_regprocedure('admin_rpc.get_platform_settings()')),
                            (to_regprocedure('admin_rpc.set_platform_setting(text,boolean,bigint,text,jsonb)'))) v(o)
      WHERE o IS NOT NULL)
    AND (p.prosrc LIKE '%platform_settings%' OR p.prosrc LIKE '%platform_setting_events%'
         OR p.prosrc LIKE '%pathogen_drug_detail_enabled%' OR p.prosrc LIKE '%set_platform_setting%');
  IF dependent IS NOT NULL THEN
    RAISE EXCEPTION '047 回退被拒绝：这些函数仍依赖平台开关（%），先回退引入它们的迁移', dependent
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS admin_rpc.set_platform_setting(text, boolean, bigint, text, jsonb);
DROP FUNCTION IF EXISTS admin_rpc.get_platform_settings();
DROP FUNCTION IF EXISTS admin_rpc.platform_settings_json();
DROP FUNCTION IF EXISTS farm.pathogen_drug_detail_enabled();
-- 删表会一并删掉其上的触发器、索引、序列与授权
DROP TABLE IF EXISTS farm.platform_setting_events;
DROP TABLE IF EXISTS farm.platform_settings;
DROP FUNCTION IF EXISTS farm.platform_setting_events_append_only();

COMMIT;
