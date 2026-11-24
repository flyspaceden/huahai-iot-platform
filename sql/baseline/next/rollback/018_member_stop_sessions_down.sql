-- 回退 018_member_stop_sessions：删停用即退出的触发器与函数（已作废的会话不恢复；之后停用回到“会话保留但看不到数据”）。可重复执行。
BEGIN;

DROP TRIGGER IF EXISTS revoke_stopped_member_sessions ON farm.company_memberships;
DROP FUNCTION IF EXISTS farm.revoke_stopped_member_sessions();
-- 018 补的授权（015 及之前没有给 huahai_owner 这项授权）
DO $$
BEGIN
  IF to_regprocedure('iam.is_member_shadow_account(uuid)') IS NOT NULL THEN
    REVOKE EXECUTE ON FUNCTION iam.is_member_shadow_account(uuid) FROM huahai_owner;
  END IF;
END
$$;

COMMIT;
