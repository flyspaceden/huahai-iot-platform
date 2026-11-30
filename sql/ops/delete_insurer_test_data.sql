-- 运维脚本：删除上线走查时建的测试保险公司（用户 2026-11-29 定：测试保险公司用完要删）。
--   平台后台和 admin_rpc 没有“删除保险公司”的功能（070–077 只有建、改、停用 / 恢复），所以用这个脚本。
--
-- 用法（以超级用户或带 BYPASSRLS 的属主执行；有几张表开着强制行级安全）。必须同时给编号和名称（名称要和库里
--   farm.insurers.name 完全一致，防止编号贴错删到别家）。生产建议先试跑（dry_run=1：执行全部删除、打印每张表的
--   影响行数，然后整体回滚，库里什么都不变），核对数字后再真跑（dry_run 不传或 =0）：
--   docker exec -i huahai-iot-postgres-1 psql -U huahai_owner -X -v ON_ERROR_STOP=1 \
--     -v insurer_id=<保险公司编号> -v insurer_name='<保险公司名称>' -v dry_run=1 < sql/ops/delete_insurer_test_data.sql
--   核对无误后去掉 -v dry_run=1（或写 -v dry_run=0）再跑一次。本机有 psql 时也可以
--   psql "<连接串>" -v insurer_id=… -v insurer_name=… [-v dry_run=1] -f sql/ops/delete_insurer_test_data.sql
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
--      退役前逐个自查（照 019 release_shadow_phone 只放出成员影子账号的做法）：账号必须登记在这家的
--      iam.insurer_display_accounts（大屏幕账号，登录名不以 sms_ / released_ 开头）或被删人的
--      iam.insurer_screen_accounts（保险电脑账号，登录名是 sms_<64 位摘要>），且此刻没有 VIEWER 以外的角色
--      （平台超管等）；任何一个不满足就报错，整体回滚，什么都不删。
--   8. farm.insurers 本行。
-- 保留不删（审计 / 只增表，按项目惯例不可删）：iot.audit_logs（平台操作审计，只存前后值摘要）、
--   iam.security_audit_events、iam.login_events、iam.admin_session_tokens、iam.idempotency_requests（操作编号重放缓存）、
--   farm.person_claim_events（解绑微信等事件）。本脚本自己再记一条 iam.security_audit_events
--   （action = ops.insurer.delete_test_data）。
-- 养殖公司的数据（公司、基地、塘、预警、资料等）一律不动；授权里引用的基地 / 塘只删授权关系本身。
\set ON_ERROR_STOP on
\if :{?insurer_id}
\else
  \echo '缺少参数：psql -v insurer_id=<保险公司编号> -v insurer_name=<保险公司名称> [-v dry_run=1] -f sql/ops/delete_insurer_test_data.sql'
  DO $missing$ BEGIN RAISE EXCEPTION '缺少参数 insurer_id，未做任何改动'; END $missing$;
\endif
\if :{?insurer_name}
\else
  \echo '缺少参数：-v insurer_name=<保险公司名称>（与库里名称一致才删）'
  DO $missing$ BEGIN RAISE EXCEPTION '缺少参数 insurer_name，未做任何改动'; END $missing$;
\endif
\if :{?dry_run}
\else
  \set dry_run 0
\endif

BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
SELECT pg_catalog.set_config('ops.delete_insurer_id', :'insurer_id', true) AS insurer_id,
       pg_catalog.set_config('ops.delete_insurer_name', :'insurer_name', true) AS insurer_name,
       pg_catalog.set_config('ops.delete_dry_run', :'dry_run', true) AS dry_run;

DO $ops$
DECLARE
  v_insurer uuid := pg_catalog.current_setting('ops.delete_insurer_id')::uuid;
  v_name text := pg_catalog.current_setting('ops.delete_insurer_name');
  v_dry text := pg_catalog.current_setting('ops.delete_dry_run');
  v_display uuid[];
  v_person_accounts uuid[] := ARRAY[]::uuid[];
  v_registered uuid;
  n_grant_units integer; n_grant_stations integer; n_screen integer := 0; n_app_sessions integer := 0;
  n_wechat integer := 0; n_challenges integer := 0; n_phone_ids integer := 0;
  c_sessions integer; c_wechat integer; c_challenges integer;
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
  -- dry_run 只认 0 / 1：别的值在 psql 的 \if 里会被当成假而真执行，所以在这里先拒绝
  IF v_dry NOT IN ('0', '1') THEN RAISE EXCEPTION 'dry_run 只能是 0 或 1（现在是 %），未做任何改动', v_dry; END IF;
  IF NOT coalesce((SELECT r.rolsuper OR r.rolbypassrls FROM pg_catalog.pg_roles r WHERE r.rolname = current_user), false) THEN
    RAISE EXCEPTION '需要以超级用户或带 BYPASSRLS 的角色执行（当前 %）', current_user;
  END IF;

  SELECT * INTO ins FROM farm.insurers i WHERE i.insurer_id = v_insurer FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION '保险公司 % 不存在', v_insurer; END IF;
  IF ins.status <> 'SUSPENDED' THEN
    RAISE EXCEPTION '保险公司「%」现在是 %，只能删除已停用（SUSPENDED）的保险公司：先在平台后台停用再删', ins.name, ins.status;
  END IF;
  IF ins.name IS DISTINCT FROM v_name THEN
    RAISE EXCEPTION '名称不符：编号 % 在库里叫「%」，参数 insurer_name 是「%」，未做任何改动', v_insurer, ins.name, v_name;
  END IF;

  -- 与 070 加保险人员 / 071 养殖公司加人同一把手机号锁（按号码排序取，避免互相等待）
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || x.phone, 0))
  FROM (SELECT DISTINCT b.phone FROM farm.insurer_members m JOIN farm.business_users b ON b.user_id = m.user_id
        WHERE m.insurer_id = v_insurer AND b.phone IS NOT NULL ORDER BY b.phone) x;

  SELECT coalesce(pg_catalog.array_agg(g.grant_id), ARRAY[]::uuid[]) INTO v_grants
  FROM farm.insurer_grants g WHERE g.insurer_id = v_insurer;
  SELECT coalesce(pg_catalog.array_agg(m.user_id), ARRAY[]::uuid[]) INTO v_people
  FROM farm.insurer_members m WHERE m.insurer_id = v_insurer;
  SELECT coalesce(pg_catalog.array_agg(d.admin_user_id), ARRAY[]::uuid[]) INTO v_display
  FROM iam.insurer_display_accounts d WHERE d.insurer_id = v_insurer;
  v_retire := v_display;
  SELECT count(*) INTO n_grant_units FROM farm.insurer_grant_units gu WHERE gu.grant_id = ANY (v_grants);
  SELECT count(*) INTO n_grant_stations FROM farm.insurer_grant_stations gs WHERE gs.grant_id = ANY (v_grants);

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
      v_registered := NULL;
      DELETE FROM iam.insurer_screen_accounts a WHERE a.user_id = person.user_id RETURNING a.admin_user_id INTO v_registered;
      -- 变量不随子事务撤回：行数先记在局部，人删成功后再累加
      DELETE FROM farm.app_sessions s WHERE s.user_id = person.user_id;
      GET DIAGNOSTICS c_sessions = ROW_COUNT;
      DELETE FROM farm.wechat_identities w WHERE w.user_id = person.user_id;
      GET DIAGNOSTICS c_wechat = ROW_COUNT;
      DELETE FROM farm.phone_bind_challenges c WHERE c.user_id = person.user_id;
      GET DIAGNOSTICS c_challenges = ROW_COUNT;
      DELETE FROM farm.business_users b WHERE b.user_id = person.user_id;
      n_people_deleted := n_people_deleted + 1;
      n_app_sessions := n_app_sessions + c_sessions;
      n_wechat := n_wechat + c_wechat;
      n_challenges := n_challenges + c_challenges;
      IF v_registered IS NOT NULL THEN n_screen := n_screen + 1; END IF;
      IF person.linked_admin_user_id IS NOT NULL THEN
        v_retire := v_retire || person.linked_admin_user_id;
        -- 只有登记在保险电脑账号表里的那个账号才算“他的保险电脑账号”（下面自查用）
        IF v_registered = person.linked_admin_user_id THEN
          v_person_accounts := v_person_accounts || person.linked_admin_user_id;
        END IF;
      END IF;
    EXCEPTION WHEN foreign_key_violation THEN
      -- 养殖公司那边还有他的历史：这一段整体撤回，人原样保留
      n_people_kept := n_people_kept + 1;
      RAISE NOTICE '人员 % 在养殖公司侧有历史，保留（已不是保险人员）', person.user_id;
    END;
  END LOOP;

  -- 退役电脑账号：仍被别处登记或关联的不动（防御：正常不会出现）
  FOR account IN SELECT u.user_id, u.login_name::text AS login_name FROM iam.admin_users u
                 WHERE u.user_id = ANY (v_retire) ORDER BY u.user_id FOR UPDATE LOOP
    IF EXISTS (SELECT 1 FROM farm.business_users b WHERE b.linked_admin_user_id = account.user_id)
       OR EXISTS (SELECT 1 FROM iam.insurer_screen_accounts a WHERE a.admin_user_id = account.user_id)
       OR EXISTS (SELECT 1 FROM iam.insurer_display_accounts d WHERE d.admin_user_id = account.user_id)
       OR EXISTS (SELECT 1 FROM iam.screen_accounts s WHERE s.admin_user_id = account.user_id) THEN
      RAISE NOTICE '电脑账号 % 仍被别处使用，未退役', account.user_id;
      CONTINUE;
    END IF;
    -- 自查：只退役这家保险公司自己的账号，绝不改到平台管理员或别的后台账号（不满足整体回滚）
    IF NOT ((account.user_id = ANY (v_display) AND account.login_name !~ '^(sms_|released_)')
            OR (account.user_id = ANY (v_person_accounts) AND account.login_name ~ '^sms_[0-9a-f]{64}$')) THEN
      RAISE EXCEPTION '自查不通过：电脑账号 % 不是这家保险公司登记的大屏幕账号或保险电脑账号，未做任何改动', account.user_id;
    END IF;
    IF EXISTS (SELECT 1 FROM iam.user_roles ur JOIN iam.roles r ON r.role_id = ur.role_id
               WHERE ur.user_id = account.user_id AND r.role_code <> 'VIEWER'
                 AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now())) THEN
      RAISE EXCEPTION '自查不通过：电脑账号 % 带有 VIEWER 以外的角色（如平台管理员），未做任何改动', account.user_id;
    END IF;
    PERFORM admin_rpc.revoke_user_sessions(account.user_id, pg_catalog.clock_timestamp());
    DELETE FROM iam.phone_identities i WHERE i.user_id = account.user_id;
    GET DIAGNOSTICS n = ROW_COUNT; n_phone_ids := n_phone_ids + n;
    UPDATE iam.admin_users u SET status = 'DISABLED',
      login_name = 'released_' || pg_catalog.replace(account.user_id::text, '-', '')
    WHERE u.user_id = account.user_id;
    n_accounts := n_accounts + 1;
  END LOOP;

  DELETE FROM farm.insurers i WHERE i.insurer_id = v_insurer;

  INSERT INTO iam.security_audit_events(trace_id, actor_hint, action, target_hint, result, reason_code)
  VALUES (gen_random_uuid(), current_user, 'ops.insurer.delete_test_data', v_insurer::text, 'RECORDED',
          'INSURER_TEST_DATA_DELETED');

  RAISE NOTICE '%保险公司「%」(%)：
  farm.insurer_alert_deliveries      %
  farm.insurer_alert_subscriptions   %
  farm.insurer_grants                %（insurer_grant_units %、insurer_grant_stations % 级联）
  iam.insurer_display_accounts       %
  farm.insurer_members               %
  farm.insurer_channel_bindings      %
  iam.insurer_screen_accounts        %
  farm.app_sessions                  %
  farm.wechat_identities             %
  farm.phone_bind_challenges         %
  farm.business_users                %（保留 %：养殖公司侧有历史；仍在别家保险公司 %）
  iam.admin_users 退役               %（iam.phone_identities 删 %）
  farm.insurers                      1',
    CASE WHEN v_dry = '1' THEN '【试跑，结束后整体回滚，库里不变】' ELSE '已删除' END, ins.name, v_insurer,
    n_deliveries, n_subscriptions, n_grants, n_grant_units, n_grant_stations, n_displays, n_members, n_bindings,
    n_screen, n_app_sessions, n_wechat, n_challenges, n_people_deleted, n_people_kept, n_people_elsewhere,
    n_accounts, n_phone_ids;
END
$ops$;

\if :dry_run
  ROLLBACK;
  \echo '试跑结束：已整体回滚，库里没有任何改动。'
\else
  COMMIT;
\endif
