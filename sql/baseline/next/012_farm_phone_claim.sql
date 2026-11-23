-- 小程序首登按手机号认领预建人员、换绑与合并（2026-11-23，用户系统简化第一期，
-- 设计见 docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md §5.7「不是空白时」表与 §5.9）：
--   farm.phone_claim_outcome(target)   以 farm.actor() 为当前人，判定 NEW / CLAIM / MERGE / REBIND / CONFLICT
--   farm.claim_person_by_phone(target) 短信验证通过后按判定结果执行，返回之后的 user_id
--   farm.phone_in_use_by_other(target) 放宽为“判定结果是 CONFLICT”（向后兼容旧调用方）
-- 新函数一律 SECURITY DEFINER + search_path=pg_catalog + 全限定名 + REVOKE PUBLIC，EXECUTE 只给 huahai_farm_runtime；
-- 属主 huahai_owner（以上三张表与成员表的属主，无需补授权）。不授 BYPASSRLS；跨人写入在函数内用
-- set_config('farm.actor_id', <要写的人>, true) / set_config('farm.organization_id', <公司>, true)
-- 满足 identity_boundary / session_boundary / user_boundary / membership_boundary，结束前切回当前人。
-- 从不删除人员（审计表只追加）：“退役”= status='DISABLED' + phone 置空，历史保留。
-- 只加或放宽、可重复执行；不改任何已有数据。
-- 回退：sql/baseline/next/rollback/012_farm_phone_claim_down.sql（恢复 004 版 phone_in_use_by_other，删两个新函数）
BEGIN;

-- 判定规则（当前人 = farm.actor()；对方 = 手机号等于 target 的另一人）：
--   NEW      没有对方
--   CONFLICT 对方已停用（第一期不处理恢复 / 另一个人）
--   REBIND   对方在用、绑着微信，当前人是空白
--   CLAIM    对方在用、没有微信（管理员预建未认领，或被解除了微信绑定），当前人是空白
--   MERGE    对方在用、没有微信、没有历史，当前人不是空白，且合并不破坏结构（见下）
--   CONFLICT 其余（双方都有历史；当前人不是空白而对方绑着微信；等等）
-- “空白”= 刚由微信登录建出的记录：在用、有微信身份、没有影子后台账号、phone_verified_at 为空，
--   且没有任何 farm.company_memberships、farm.company_join_requests（user_id）行。
-- 对方“有历史”（宁可判有历史 → CONFLICT，也不静默合并）：
--   phone_verified_at 不为空（验证过手机号 = 本人用过），或
--   任何 schema 中任何以单列外键引用 farm.business_users(user_id) 的列里出现他，除了：
--     farm.company_memberships.user_id（成员关系，合并时整行移给当前人；成员范围 member_scopes 等挂在
--       membership_id 上，随之移动）、farm.wechat_identities.user_id（MERGE 本就要求对方没有微信）、
--     farm.phone_bind_challenges.user_id（验证码记录，不是业务记录）。
--   影子后台账号关联（linked_admin_user_id）不是外键引用 business_users，不算历史，合并时移给当前人。
--   按 011 之后的库，排除上述 3 列后共 81 张表的 91 个外键列，其中包括：company_join_requests（user_id / decided_by）、
--   join_request_profile_history、business_records.original_author_id（养殖记录主表）、record_revisions、
--   record_reviews、collection_changes、collection_reviews、media_assets、command_receipts（任何写命令回执）、
--   app_sessions（登录过小程序）、company_permission_owners（user_id / appointed_by）、
--   company_permission_owner_events、member_permission_audits、member_scopes.granted_by、admin_identity_events、
--   admin_profile_changes、alert_recipients / alert_channel_bindings / pond_alert_subscriptions 等通知订阅、
--   runtime_task_actors、production_units.created_by 等全部养殖 / 告警 / 化验 / 地图业务表。以后新增的外键自动纳入。
-- MERGE 额外的结构条件（不满足一律 CONFLICT）：
--   双方不能同时有影子后台账号（linked_admin_user_id 唯一，当前人的不能丢）；
--   双方不能在同一家公司都有成员关系（company_memberships (organization_id, user_id) 唯一）；
--   对方有影子后台账号而当前人没有时，当前人不能是任何公司的 farm 侧负责人（company_permission_owners
--     state='ACTIVE'）——关联后负责人判定改走 iam（business_user_is_company_permission_owner），会丢失该身份。
CREATE OR REPLACE FUNCTION farm.phone_claim_outcome(target text)
RETURNS text
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me farm.business_users%ROWTYPE;
  other farm.business_users%ROWTYPE;
  me_blank boolean;
  ref record;
  referenced boolean;
BEGIN
  IF farm.actor() IS NULL OR target IS NULL THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO other FROM farm.business_users b WHERE b.phone = target AND b.user_id <> farm.actor();
  IF NOT FOUND THEN RETURN 'NEW'; END IF;
  IF other.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;
  SELECT * INTO me FROM farm.business_users b WHERE b.user_id = farm.actor();
  IF NOT FOUND OR me.status <> 'ACTIVE' THEN RETURN 'CONFLICT'; END IF;

  me_blank := me.phone_verified_at IS NULL AND me.linked_admin_user_id IS NULL
    AND EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = me.user_id)
    AND NOT EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = me.user_id)
    AND NOT EXISTS (SELECT 1 FROM farm.company_join_requests j WHERE j.user_id = me.user_id);

  IF EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = other.user_id) THEN
    RETURN CASE WHEN me_blank THEN 'REBIND' ELSE 'CONFLICT' END;
  END IF;
  IF me_blank THEN RETURN 'CLAIM'; END IF;

  -- 以下为 MERGE 候选：对方必须没有历史
  IF other.phone_verified_at IS NOT NULL THEN RETURN 'CONFLICT'; END IF;
  FOR ref IN
    SELECT n.nspname AS schema_name, c.relname AS table_name, a.attname AS column_name
    FROM pg_catalog.pg_constraint k
    JOIN pg_catalog.pg_class c ON c.oid = k.conrelid
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_catalog.pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
    WHERE k.contype = 'f' AND k.confrelid = 'farm.business_users'::pg_catalog.regclass
      AND pg_catalog.array_length(k.conkey, 1) = 1
      AND (n.nspname, c.relname, a.attname) NOT IN (
        ('farm', 'company_memberships', 'user_id'),
        ('farm', 'wechat_identities', 'user_id'),
        ('farm', 'phone_bind_challenges', 'user_id'))
    ORDER BY 1, 2, 3
  LOOP
    EXECUTE pg_catalog.format('SELECT EXISTS (SELECT 1 FROM %I.%I WHERE %I = $1)',
                              ref.schema_name, ref.table_name, ref.column_name)
      INTO referenced USING other.user_id;
    IF referenced THEN RETURN 'CONFLICT'; END IF;
  END LOOP;

  -- MERGE 结构条件
  IF me.linked_admin_user_id IS NOT NULL AND other.linked_admin_user_id IS NOT NULL THEN RETURN 'CONFLICT'; END IF;
  IF EXISTS (
    SELECT 1 FROM farm.company_memberships a JOIN farm.company_memberships b ON b.organization_id = a.organization_id
    WHERE a.user_id = me.user_id AND b.user_id = other.user_id) THEN
    RETURN 'CONFLICT';
  END IF;
  IF other.linked_admin_user_id IS NOT NULL AND me.linked_admin_user_id IS NULL AND EXISTS (
    SELECT 1 FROM farm.company_permission_owners p WHERE p.user_id = me.user_id AND p.state = 'ACTIVE') THEN
    RETURN 'CONFLICT';
  END IF;
  RETURN 'MERGE';
END
$$;
ALTER FUNCTION farm.phone_claim_outcome(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_claim_outcome(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_claim_outcome(text) TO huahai_farm_runtime;

-- 按判定结果执行（调用方须已在同一事务里验证过 target 的短信验证码）：
--   NEW            → 不改数据，返回当前人（由调用方继续写手机号）
--   CLAIM / REBIND → 删除对方原有微信身份、作废对方全部小程序会话；当前人的微信身份移到对方；
--                    对方 phone_verified_at=now()；当前人（空白）作废全部会话、status='DISABLED'、phone 置空；返回对方
--   MERGE          → 对方的成员关系 user_id 改为当前人；对方 linked_admin_user_id 移到当前人（先置空对方）；
--                    对方 status='DISABLED'、phone 置空；当前人 phone=target、phone_verified_at=now()；返回当前人
--   CONFLICT       → 报 HUAI_REASON:PHONE_BELONGS_TO_OTHER
-- 并发：与开通公司（admin_rpc.provision_company_super_admin）共用同号咨询锁，再按 user_id 顺序锁住双方行后重新判定。
CREATE OR REPLACE FUNCTION farm.claim_person_by_phone(target text)
RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  me_id uuid := farm.actor();
  previous_company text := pg_catalog.current_setting('farm.organization_id', true);
  other farm.business_users%ROWTYPE;
  outcome text;
  moved farm.wechat_identities[];
  membership record;
BEGIN
  IF me_id IS NULL OR target IS NULL OR target !~ '^\+861[3-9][0-9]{9}$' THEN
    RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
  END IF;
  PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('company-super-admin-phone:' || target, 0));
  PERFORM 1 FROM farm.business_users b WHERE b.user_id = me_id OR b.phone = target ORDER BY b.user_id FOR UPDATE;

  outcome := farm.phone_claim_outcome(target);
  IF outcome = 'NEW' THEN RETURN me_id; END IF;
  IF outcome NOT IN ('CLAIM', 'REBIND', 'MERGE') THEN
    RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER';
  END IF;
  SELECT * INTO STRICT other FROM farm.business_users b WHERE b.phone = target AND b.user_id <> me_id;

  IF outcome IN ('CLAIM', 'REBIND') THEN
    -- 当前人（空白）：取出微信身份后删除（身份行策略只允许写本人行，故先删后以对方身份插入）、作废会话、退役
    SELECT coalesce(pg_catalog.array_agg(w), ARRAY[]::farm.wechat_identities[]) INTO moved
    FROM farm.wechat_identities w WHERE w.user_id = me_id;
    IF pg_catalog.cardinality(moved) = 0 THEN RAISE EXCEPTION 'HUAI_REASON:PHONE_BELONGS_TO_OTHER'; END IF;
    DELETE FROM farm.wechat_identities w WHERE w.user_id = me_id;
    UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = me_id AND s.revoked_at IS NULL;
    UPDATE farm.business_users b SET status = 'DISABLED', phone = NULL, version = b.version + 1
    WHERE b.user_id = me_id;

    -- 对方：一个人同一时间只绑一个微信——删原有微信身份、作废全部会话，挂上当前微信，记为已验证
    PERFORM pg_catalog.set_config('farm.actor_id', other.user_id::text, true);
    DELETE FROM farm.wechat_identities w WHERE w.user_id = other.user_id;
    UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = other.user_id AND s.revoked_at IS NULL;
    INSERT INTO farm.wechat_identities(identity_id, user_id, appid, openid, unionid, created_at, last_login_at)
    SELECT m.identity_id, other.user_id, m.appid, m.openid, m.unionid, m.created_at, m.last_login_at
    FROM pg_catalog.unnest(moved) m;
    UPDATE farm.business_users b SET phone_verified_at = now(), version = b.version + 1
    WHERE b.user_id = other.user_id;
    PERFORM pg_catalog.set_config('farm.actor_id', me_id::text, true);
    RETURN other.user_id;
  END IF;

  -- MERGE：对方（无历史的空壳）先退役并让出手机号、影子账号，再把成员关系逐家移给当前人
  PERFORM pg_catalog.set_config('farm.actor_id', other.user_id::text, true);
  UPDATE farm.business_users b SET status = 'DISABLED', phone = NULL, linked_admin_user_id = NULL,
    version = b.version + 1
  WHERE b.user_id = other.user_id;
  UPDATE farm.app_sessions s SET revoked_at = now() WHERE s.user_id = other.user_id AND s.revoked_at IS NULL;
  FOR membership IN
    SELECT m.membership_id, m.organization_id FROM farm.company_memberships m
    WHERE m.user_id = other.user_id ORDER BY m.organization_id
  LOOP
    PERFORM pg_catalog.set_config('farm.organization_id', membership.organization_id::text, true);
    -- 只改 user_id：成员表守卫触发器（只在 role_code / status 变化时触发）不经过
    UPDATE farm.company_memberships m SET user_id = me_id, version = m.version + 1
    WHERE m.membership_id = membership.membership_id;
  END LOOP;
  PERFORM pg_catalog.set_config('farm.organization_id', coalesce(previous_company, ''), true);
  PERFORM pg_catalog.set_config('farm.actor_id', me_id::text, true);
  UPDATE farm.business_users b SET phone = target, phone_verified_at = now(),
    linked_admin_user_id = coalesce(other.linked_admin_user_id, b.linked_admin_user_id), version = b.version + 1
  WHERE b.user_id = me_id;
  RETURN me_id;
END
$$;
ALTER FUNCTION farm.claim_person_by_phone(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.claim_person_by_phone(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.claim_person_by_phone(text) TO huahai_farm_runtime;

-- 放宽：只有判定为 CONFLICT 才算“被别人占用”（预建未认领、可换绑、可合并的号码都不算）。
CREATE OR REPLACE FUNCTION farm.phone_in_use_by_other(target text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT farm.phone_claim_outcome(target) = 'CONFLICT'
$$;
ALTER FUNCTION farm.phone_in_use_by_other(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_in_use_by_other(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_in_use_by_other(text) TO huahai_farm_runtime;
COMMIT;
