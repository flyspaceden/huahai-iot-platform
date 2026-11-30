-- 运维脚本：删除上线走查时建的测试保险公司（用户 2026-11-29 定：测试保险公司用完要删）。
--   平台后台和 admin_rpc 没有“删除保险公司”的功能（070–077 只有建、改、停用 / 恢复），所以用这个脚本。
--
-- 用法（以超级用户或带 BYPASSRLS 的属主执行；有几张表开着强制行级安全）：
--   psql "<连接串>" -v insurer_id=<保险公司编号> -f sql/ops/delete_insurer_test_data.sql
--
-- 前提：这家保险公司已在平台后台停用（status = SUSPENDED）。没停用一律拒绝——停用那一步（077 admin_rpc.insurer_update）
--   会作废这家人员的小程序 / 电脑会话、把大屏幕账号的电脑账号改成 DISABLED，本脚本在那之后做删除。
--
-- 单个事务，任何一步出错整体回滚。删除范围与顺序：
--   1. farm.insurer_alert_deliveries      这家保险公司的预警发送记录（insurer_id）
--   2. farm.insurer_alert_subscriptions   这家保险公司授权上的订阅额度（grant_id 属于这家；表上没有外键，按授权删）
--   3. farm.insurer_grants                这家的授权（insurer_grant_stations / insurer_grant_units 随之级联删除）
--   4. iam.insurer_display_accounts       这家的大屏幕账号登记（对应的电脑账号见第 7 步）
--   5. farm.insurer_members               这家的人员。手机号互斥没有单独的登记表，就是 insurer_members 的在用行
--                                         （farm.person_is_active_insurer），删掉即放开手机号。
--   6. 逐个处理这家的人（不在别家保险公司的）：
--        farm.insurer_channel_bindings     服务号绑定（只给保险提醒用）删掉；
--        然后试着把这个人整个删掉：iam.insurer_screen_accounts 登记、farm.app_sessions、farm.wechat_identities、
--        farm.phone_bind_challenges、farm.business_users。他在养殖公司那边留有任何历史（成员关系、加入申请、
--        记录等任何外键引用）时删不掉，这个人原样保留（只是不再是保险人员；他的保险电脑账号登记也保留，
--        这样那个电脑账号仍只认保险接口、显示“已不能查看”，不会变成普通的无公司范围账号；以后他加入养殖公司时
--        075 的 ensure_member_shadow_account 会自动清掉这条登记）。
--        还在别家保险公司的人：只删本家的行，人和他的绑定、登记都不动。
--   7. 电脑账号（大屏幕账号的、被删掉的人的保险电脑账号）：iam.admin_users 不能物理删除——角色分配
--      （iam.user_roles）按项目惯例是保留的历史、删除会被触发器拒绝，登录记录 iam.login_events 和会话令牌
--      iam.admin_session_tokens 是只增不改的表。所以照 019 admin_rpc.release_shadow_phone 的惯例“退役”：
--      作废全部电脑会话、删手机号身份、状态改 DISABLED、登录名改 released_<账号编号>（原登录名放开可复用）。
--   8. farm.insurers 本行。
-- 保留不删（审计 / 只增表，按项目惯例不可删）：iot.audit_logs（平台操作审计，只存前后值摘要）、
--   iam.security_audit_events、iam.login_events、iam.admin_session_tokens、iam.idempotency_requests（操作编号重放缓存）、
--   farm.person_claim_events（解绑微信等事件）。本脚本自己再记一条 iam.security_audit_events
--   （action = ops.insurer.delete_test_data）。
-- 养殖公司的数据（公司、基地、塘、预警、资料等）一律不动；授权里引用的基地 / 塘只删授权关系本身。
\set ON_ERROR_STOP on
\if :{?insurer_id}
\else
  \echo '缺少参数：psql -v insurer_id=<保险公司编号> -f sql/ops/delete_insurer_test_data.sql'
  DO $missing$ BEGIN RAISE EXCEPTION '缺少参数 insurer_id，未做任何改动'; END $missing$;
\endif

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
SELECT pg_catalog.set_config('ops.delete_insurer_id', :'insurer_id', true) AS insurer_id;

DO $ops$
DECLARE
  v_insurer uuid := pg_catalog.current_setting('ops.delete_insurer_id')::uuid;
  ins farm.insurers%ROWTYPE;
  v_grants uuid[];
  v_people uuid[];
  v_retire uuid[];
  person farm.business_users%ROWTYPE;
  account record;
  n_deliveries integer; n_subscriptions integer; n_grants integer; n_displays integer; n_members integer;
  n_bindings integer := 0; n_people_deleted integer := 0; n_people_kept integer := 0; n_people_elsewhere integer := 0;
  n_accounts integer := 0; n integer;
BEGIN
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '需要以超级用户或带 BYPASSRLS 的角色执行（当前 %）', current_user;
  END IF;

  SELECT * INTO ins FROM farm.insurers i WHERE i.insurer_id = v_insurer FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION '保险公司 % 不存在', v_insurer; END IF;
  IF ins.status <> 'SUSPENDED' THEN
    RAISE EXCEPTION '保险公司「%」现在是 %，只能删除已停用（SUSPENDED）的保险公司：先在平台后台停用再删', ins.name, ins.status;
  END IF;

  -- 与 070 加保险人员 / 071 养殖公司加人同一把手机号锁（按号码排序取，避免互相等待）
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || x.phone, 0))
  FROM (SELECT DISTINCT b.phone FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
        WHERE m.insurer_id = v_insurer AND b.phone IS NOT NULL ORDER BY b.phone) x;

  SELECT coalesce(pg_catalog.array_agg(g.grant_id), ARRAY[]::uuid[]) INTO v_grants
  FROM farm.insurer_grants g WHERE g.insurer_id = v_insurer;
  SELECT coalesce(pg_catalog.array_agg(m.user_id), ARRAY[]::uuid[]) INTO v_people
  FROM farm.insurer_members m WHERE m.insurer_id = v_insurer;
  SELECT coalesce(pg_catalog.array_agg(d.admin_user_id), ARRAY[]::uuid[]) INTO v_retire
  FROM iam.insurer_display_accounts d WHERE d.insurer_id = v_insurer;

  DELETE FROM farm.insurer_alert_deliveries d WHERE d.insurer_id = v_insurer;
  GET DIAGNOSTICS n_deliveries = ROW_COUNT;
  DELETE FROM farm.insurer_alert_subscriptions s WHERE s.grant_id = ANY (v_grants);
  GET DIAGNOSTICS n_subscriptions = ROW_COUNT;
  DELETE FROM farm.insurer_grants g WHERE g.insurer_id = v_insurer;
  GET DIAGNOSTICS n_grants = ROW_COUNT;
  DELETE FROM iam.insurer_display_accounts d WHERE d.insurer_id = v_insurer;
  GET DIAGNOSTICS n_displays = ROW_COUNT;
  DELETE FROM farm.insurer_members m WHERE m.insurer_id = v_insurer;
  GET DIAGNOSTICS n_members = ROW_COUNT;

  FOR person IN SELECT * FROM farm.business_users b WHERE b.user_id = ANY (v_people) ORDER BY b.user_id FOR UPDATE LOOP
    IF EXISTS (SELECT 1 FROM farm.insurer_members m WHERE m.user_id = person.user_id) THEN
      n_people_elsewhere := n_people_elsewhere + 1;
      CONTINUE;
    END IF;
    DELETE FROM farm.insurer_channel_bindings cb WHERE cb.user_id = person.user_id;
    GET DIAGNOSTICS n = ROW_COUNT;
    n_bindings := n_bindings + n;
    BEGIN
      DELETE FROM iam.insurer_screen_accounts a WHERE a.user_id = person.user_id;
      DELETE FROM farm.app_sessions s WHERE s.user_id = person.user_id;
      DELETE FROM farm.wechat_identities w WHERE w.user_id = person.user_id;
      DELETE FROM farm.phone_bind_challenges c WHERE c.user_id = person.user_id;
      DELETE FROM farm.business_users b WHERE b.user_id = person.user_id;
      n_people_deleted := n_people_deleted + 1;
      IF person.linked_admin_user_id IS NOT NULL THEN v_retire := v_retire || person.linked_admin_user_id; END IF;
    EXCEPTION WHEN foreign_key_violation THEN
      -- 养殖公司那边还有他的历史：这一段整体撤回，人原样保留
      n_people_kept := n_people_kept + 1;
      RAISE NOTICE '人员 % 在养殖公司侧有历史，保留（已不是保险人员）', person.user_id;
    END;
  END LOOP;

  -- 退役电脑账号：仍被别处登记或关联的不动（防御：正常不会出现）
  FOR account IN SELECT u.user_id FROM iam.admin_users u WHERE u.user_id = ANY (v_retire) ORDER BY u.user_id FOR UPDATE LOOP
    IF EXISTS (SELECT 1 FROM farm.business_users b WHERE b.linked_admin_user_id = account.user_id)
       OR EXISTS (SELECT 1 FROM iam.insurer_screen_accounts a WHERE a.admin_user_id = account.user_id)
       OR EXISTS (SELECT 1 FROM iam.insurer_display_accounts d WHERE d.admin_user_id = account.user_id)
       OR EXISTS (SELECT 1 FROM iam.screen_accounts s WHERE s.admin_user_id = account.user_id) THEN
      RAISE NOTICE '电脑账号 % 仍被别处使用，未退役', account.user_id;
      CONTINUE;
    END IF;
    PERFORM admin_rpc.revoke_user_sessions(account.user_id, pg_catalog.clock_timestamp());
    DELETE FROM iam.phone_identities i WHERE i.user_id = account.user_id;
    UPDATE iam.admin_users u SET status = 'DISABLED',
      login_name = 'released_' || pg_catalog.replace(account.user_id::text, '-', '')
    WHERE u.user_id = account.user_id;
    n_accounts := n_accounts + 1;
  END LOOP;

  DELETE FROM farm.insurers i WHERE i.insurer_id = v_insurer;

  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
  VALUES (gen_random_uuid(), current_user, 'ops.insurer.delete_test_data', v_insurer::text, 'RECORDED',
          'INSURER_TEST_DATA_DELETED');

  RAISE NOTICE '已删除保险公司「%」(%): 发送记录 %、订阅额度 %、授权 %、大屏幕账号登记 %、人员关系 %、服务号绑定 %；人员删除 % / 保留 % / 仍在别家 %；电脑账号退役 %',
    ins.name, v_insurer, n_deliveries, n_subscriptions, n_grants, n_displays, n_members, n_bindings,
    n_people_deleted, n_people_kept, n_people_elsewhere, n_accounts;
END
$ops$;

COMMIT;
