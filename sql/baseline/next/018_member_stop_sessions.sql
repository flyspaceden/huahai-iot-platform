-- 停用成员立即退出（2026-11-24，用户系统简化第三期验收 F5；设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md §5.9
-- “被停用的人在电脑和小程序上立即退出”）：
--   farm.revoke_stopped_member_sessions（成员表 AFTER UPDATE OF status 触发器；只在 ACTIVE → 非 ACTIVE 时动作）：
--     小程序：作废此人在本公司的 farm.app_sessions；此人已没有别的在用成员关系时，连同身份会话（IDENTITY）全部作废。
--     电脑：此人关联的是成员影子账号（iam.is_member_shadow_account）且已没有别的在用成员关系时，
--           作废该账号全部 iam.admin_sessions（revoke_reason='MEMBER_STOPPED'）与 admin_session_tokens；
--           还在别家公司在用 → 电脑会话保留，只由 015 的 sync_member_shadow_scope 结束本公司范围。
--     已关联的旧后台账号（有非 VIEWER 角色）不动：那是独立的后台账号，由后台账号管理停用。
--   与 015 sync_member_shadow_scope 同一触发时机、互不依赖；停用路径（成员页停用 / 离开、平台代办、旧停用数据清理）都经过它。
-- 属主 huahai_owner（与 012 同：生产与本机测试库为超级用户 / BYPASSRLS，可读写别人的会话行）；SECURITY DEFINER +
-- search_path=pg_catalog + 全限定名 + REVOKE PUBLIC。跨人写会话行时按 012 写法临时 set_config('farm.actor_id')，结束前切回。
-- 只加触发器，不改已有数据；可重复执行。
-- 回退：sql/baseline/next/rollback/018_member_stop_sessions_down.sql（删触发器与函数；已作废的会话不恢复）
BEGIN;

CREATE OR REPLACE FUNCTION farm.revoke_stopped_member_sessions() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  admin_id uuid;
  elsewhere boolean;
  previous_actor text := pg_catalog.current_setting('farm.actor_id', true);
  stopped_at timestamptz := pg_catalog.now();
BEGIN
  IF OLD.status IS DISTINCT FROM 'ACTIVE' OR NEW.status = 'ACTIVE' THEN
    RETURN NULL;
  END IF;
  elsewhere := EXISTS (
    SELECT 1 FROM farm.company_memberships m
    WHERE m.user_id = NEW.user_id AND m.status = 'ACTIVE' AND m.membership_id <> NEW.membership_id);

  PERFORM pg_catalog.set_config('farm.actor_id', NEW.user_id::text, true);
  UPDATE farm.app_sessions s SET revoked_at = stopped_at
  WHERE s.user_id = NEW.user_id AND s.revoked_at IS NULL
    AND (s.organization_id = NEW.organization_id OR NOT elsewhere);
  PERFORM pg_catalog.set_config('farm.actor_id', coalesce(previous_actor, ''), true);

  IF NOT elsewhere THEN
    SELECT b.linked_admin_user_id INTO admin_id FROM farm.business_users b WHERE b.user_id = NEW.user_id;
    IF admin_id IS NOT NULL AND iam.is_member_shadow_account(admin_id) THEN
      UPDATE iam.admin_sessions s SET revoked_at = coalesce(s.revoked_at, greatest(stopped_at, s.issued_at)),
        revoke_reason = coalesce(s.revoke_reason, 'MEMBER_STOPPED')
      WHERE s.user_id = admin_id AND s.revoked_at IS NULL;
      UPDATE iam.admin_session_tokens t SET revoked_at = coalesce(t.revoked_at, greatest(stopped_at, t.issued_at))
      FROM iam.admin_sessions s
      WHERE s.session_id = t.session_id AND s.user_id = admin_id AND t.revoked_at IS NULL;
    END IF;
  END IF;
  RETURN NULL;
END
$$;
-- 触发器函数以 huahai_owner 身份调用 015 的 iam.is_member_shadow_account（属主 huahai_admin_rpc_owner、已 REVOKE PUBLIC）：
-- 显式授予，不依赖 huahai_owner 是超级用户。
GRANT EXECUTE ON FUNCTION iam.is_member_shadow_account(uuid) TO huahai_owner;
ALTER FUNCTION farm.revoke_stopped_member_sessions() OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.revoke_stopped_member_sessions() FROM PUBLIC;
DROP TRIGGER IF EXISTS revoke_stopped_member_sessions ON farm.company_memberships;
CREATE TRIGGER revoke_stopped_member_sessions
  AFTER UPDATE OF status ON farm.company_memberships
  FOR EACH ROW EXECUTE FUNCTION farm.revoke_stopped_member_sessions();

COMMIT;
