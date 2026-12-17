-- 回退 121_orchard_camera_intake：删除 6 个对外函数、5 个内部函数、五张收图表和角色 huahai_camera_intake。
-- 拒绝执行的情形：
--   · 执行角色不能绕过行级安全（既不是超级用户、也没有 BYPASSRLS）：会把有数据读成 0 条；
--   · 还有照片或上传单（含作废的）：不设跳过开关；确认不要时先导出备份，再执行
--       TRUNCATE farm.camera_photos, farm.camera_uploads;
--     （camera_photos 只追加，DELETE 会被触发器拦住），然后重新执行本脚本；
--   · huahai_camera_intake 还有可登录的成员（如 huahai_camera_intake_login）：先停收图服务、删掉登录账号。
-- 只剩轮次和“没拍到”的上报时不拒绝，会一并删掉，并打 NOTICE 说明条数。
-- 回退顺序：先停收图服务和例行任务 camera-routine，回退 122，再执行本脚本，最后才是 120。
-- 同一实例的别的库里还有授给这个角色的对象时保留角色（只打 NOTICE）。
-- 不涉及历史投影函数指纹契约。可重复执行（121 未执行时什么也不做）。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

-- 执行角色守卫（检查写法同 120 回退）
DO $$
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r
                   WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '121 回退被拒绝：当前角色 % 不能绕过行级安全，守卫看不全数据；请用超级用户或带 BYPASSRLS 的角色（如 huahai_owner）执行', current_user
      USING ERRCODE = '55000';
  END IF;
END $$;

-- 数据守卫
DO $$
DECLARE
  t text;
  n bigint;
BEGIN
  FOREACH t IN ARRAY ARRAY['camera_photos', 'camera_uploads', 'camera_rounds', 'camera_round_failures'] LOOP
    IF to_regclass('farm.' || t) IS NOT NULL THEN
      -- 先锁住再数，数完到删表之间不会有新照片进来
      EXECUTE format('LOCK TABLE farm.%I IN ACCESS EXCLUSIVE MODE', t);
      EXECUTE format('SELECT count(*) FROM farm.%I', t) INTO n;
      IF n > 0 AND t IN ('camera_photos', 'camera_uploads') THEN
        RAISE EXCEPTION '121 回退被拒绝：farm.% 还有 % 条数据；回退会把它们一并删掉。确认不要时先导出备份，再执行 TRUNCATE farm.camera_photos, farm.camera_uploads; 然后重新回退', t, n
          USING ERRCODE = '55000';
      ELSIF n > 0 THEN
        RAISE NOTICE '121 回退：farm.% 的 % 条数据一并删除', t, n;
      END IF;
    END IF;
  END LOOP;
END $$;

-- 登录账号守卫
DO $$
DECLARE
  logins text;
BEGIN
  SELECT string_agg(member.rolname, '、') INTO logins
  FROM pg_catalog.pg_auth_members m
  JOIN pg_catalog.pg_roles parent ON parent.oid = m.roleid
  JOIN pg_catalog.pg_roles member ON member.oid = m.member
  WHERE parent.rolname = 'huahai_camera_intake' AND member.rolcanlogin AND NOT member.rolsuper;
  IF logins IS NOT NULL THEN
    RAISE EXCEPTION '121 回退被拒绝：登录账号 % 还在用 huahai_camera_intake，先停收图服务并删掉登录账号', logins
      USING ERRCODE = '55000';
  END IF;
END $$;

DROP FUNCTION IF EXISTS farm.camera_intake_plan(text, text);
DROP FUNCTION IF EXISTS farm.camera_intake_begin(text, text, jsonb, jsonb, text[]);
DROP FUNCTION IF EXISTS farm.camera_intake_target(text, uuid, text);
DROP FUNCTION IF EXISTS farm.camera_intake_complete(text, uuid, integer, integer, text, bigint);
DROP FUNCTION IF EXISTS farm.camera_intake_reject(text, uuid, text, text);
DROP FUNCTION IF EXISTS farm.camera_round_ensure(uuid, timestamptz);
DROP FUNCTION IF EXISTS farm._camera_round_create(uuid, uuid, timestamptz, boolean);
DROP FUNCTION IF EXISTS farm._camera_intake_time(text);
DROP FUNCTION IF EXISTS farm._camera_views_at(uuid, uuid, timestamptz);
DROP FUNCTION IF EXISTS farm._camera_intake_enter(text, text);
DROP FUNCTION IF EXISTS farm._camera_intake_gateway(text);
DROP TABLE IF EXISTS farm.camera_photos;
DROP TABLE IF EXISTS farm.camera_uploads;
DROP TABLE IF EXISTS farm.camera_upload_nonces;
DROP TABLE IF EXISTS farm.camera_round_failures;
DROP TABLE IF EXISTS farm.camera_rounds;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'huahai_camera_intake') THEN
    REVOKE USAGE ON SCHEMA farm FROM huahai_camera_intake;
    BEGIN
      DROP ROLE huahai_camera_intake;
    EXCEPTION WHEN dependent_objects_still_exist THEN
      RAISE NOTICE '保留 huahai_camera_intake：其他库仍有授权';
    END;
  END IF;
END $$;

COMMIT;
