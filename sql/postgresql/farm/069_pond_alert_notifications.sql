-- 用户仅停止本人的这一代提醒；风险状态不变。微信普通订阅每次授权独立记账。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.pond_alert_mutes (
 organization_id uuid NOT NULL,event_id uuid NOT NULL REFERENCES farm.pond_alert_events,
 user_id uuid NOT NULL REFERENCES farm.business_users,notification_generation bigint NOT NULL CHECK(notification_generation>0),
 created_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,event_id,user_id)
);
CREATE TABLE farm.pond_alert_subscriptions (
 grant_id uuid NOT NULL,organization_id uuid NOT NULL,user_id uuid NOT NULL REFERENCES farm.business_users,
 appid text NOT NULL,template_id text NOT NULL,result text NOT NULL CHECK(result IN('accept','reject','ban','filter')),
 available boolean NOT NULL,source text NOT NULL DEFAULT 'CLIENT_REPORTED' CHECK(source='CLIENT_REPORTED'),
 created_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,user_id,grant_id,template_id)
);
CREATE INDEX pond_alert_subscription_available ON farm.pond_alert_subscriptions(organization_id,user_id,template_id,created_at)
 WHERE available;
CREATE TABLE farm.pond_alert_deliveries (
 delivery_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,
 outbox_id uuid NOT NULL REFERENCES farm.pond_alert_outbox,event_id uuid NOT NULL REFERENCES farm.pond_alert_events,
 user_id uuid NOT NULL REFERENCES farm.business_users,notification_generation bigint NOT NULL,
 status text NOT NULL CHECK(status IN('SENDING','SENT','UNKNOWN','FAILED','SKIPPED')),
 reason text,retryable boolean NOT NULL DEFAULT false,grant_id uuid,template_id text,provider_message_id text,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(outbox_id,user_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['pond_alert_mutes','pond_alert_subscriptions','pond_alert_deliveries'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT,UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
END $$;
CREATE POLICY own_mute ON farm.pond_alert_mutes AS RESTRICTIVE USING(user_id=farm.actor()) WITH CHECK(user_id=farm.actor());
CREATE POLICY own_subscription ON farm.pond_alert_subscriptions AS RESTRICTIVE USING(user_id=farm.actor()) WITH CHECK(user_id=farm.actor());
COMMIT;
