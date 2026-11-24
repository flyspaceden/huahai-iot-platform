-- 回退 018_member_stop_sessions：删停用即退出的触发器与函数（已作废的会话不恢复；之后停用回到“会话保留但看不到数据”）。可重复执行。
BEGIN;

DROP TRIGGER IF EXISTS revoke_stopped_member_sessions ON farm.company_memberships;
DROP FUNCTION IF EXISTS farm.revoke_stopped_member_sessions();

COMMIT;
