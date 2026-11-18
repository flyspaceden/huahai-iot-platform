-- 人员重做：一个手机号对应一个人。小程序首次登录用短信验证一次手机号，之后微信直接登录。
-- 回退：sql/baseline/next/rollback/004_farm_person_phone_down.sql
BEGIN;
ALTER TABLE farm.business_users
  ADD COLUMN IF NOT EXISTS phone text CHECK (phone IS NULL OR phone ~ '^\+861[3-9][0-9]{9}$'),
  ADD COLUMN IF NOT EXISTS phone_verified_at timestamptz;
CREATE UNIQUE INDEX IF NOT EXISTS business_users_phone_unique ON farm.business_users(phone) WHERE phone IS NOT NULL;
COMMENT ON COLUMN farm.business_users.phone IS '短信验证过的手机号（+86），一个号码只属于一个人';

CREATE TABLE IF NOT EXISTS farm.phone_bind_challenges (
    challenge_id text PRIMARY KEY CHECK (length(challenge_id) BETWEEN 32 AND 128),
    user_id uuid NOT NULL REFERENCES farm.business_users(user_id),
    phone text NOT NULL CHECK (phone ~ '^\+861[3-9][0-9]{9}$'),
    code_hash text NOT NULL,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 10),
    delivered boolean,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    consumed_at timestamptz
);
CREATE INDEX IF NOT EXISTS phone_bind_challenges_user_idx ON farm.phone_bind_challenges(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS phone_bind_challenges_phone_idx ON farm.phone_bind_challenges(phone, created_at DESC);
COMMENT ON TABLE farm.phone_bind_challenges IS '小程序绑定手机号的短信验证码；只存验证码摘要';
ALTER TABLE farm.phone_bind_challenges OWNER TO huahai_owner;
ALTER TABLE farm.phone_bind_challenges ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.phone_bind_challenges FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS own_challenges ON farm.phone_bind_challenges;
-- 本人只能看/改自己的验证码；同号频率统计走下方受限函数。
CREATE POLICY own_challenges ON farm.phone_bind_challenges
    USING (user_id = farm.actor()) WITH CHECK (user_id = farm.actor());
REVOKE ALL ON farm.phone_bind_challenges FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON farm.phone_bind_challenges TO huahai_farm_runtime;

-- 同一手机号近一小时发送次数（跨人统计，只返回数字，不暴露是谁）。
CREATE OR REPLACE FUNCTION farm.phone_bind_recent_sends(target text)
RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT count(*)::integer FROM farm.phone_bind_challenges
  WHERE phone = target AND created_at > clock_timestamp() - interval '1 hour'
$$;
ALTER FUNCTION farm.phone_bind_recent_sends(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_bind_recent_sends(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_bind_recent_sends(text) TO huahai_farm_runtime;

-- 手机号是否已被其他人使用（只返回真假）。
CREATE OR REPLACE FUNCTION farm.phone_in_use_by_other(target text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path TO 'pg_catalog' AS $$
  SELECT EXISTS(SELECT 1 FROM farm.business_users WHERE phone = target AND user_id <> farm.actor())
$$;
ALTER FUNCTION farm.phone_in_use_by_other(text) OWNER TO huahai_owner;
REVOKE ALL ON FUNCTION farm.phone_in_use_by_other(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.phone_in_use_by_other(text) TO huahai_farm_runtime;
COMMIT;
