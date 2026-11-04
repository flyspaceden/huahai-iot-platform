-- 持续塘口预警与通知发件箱。无默认养殖阈值，不启动调度，不回填历史。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.pond_alert_settings (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,version bigint NOT NULL CHECK(version>0),
 rules jsonb NOT NULL CHECK(jsonb_typeof(rules)='array'),
 notification_policy jsonb NOT NULL CHECK(jsonb_typeof(notification_policy)='object'),
 updated_by uuid NOT NULL REFERENCES farm.business_users,updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,unit_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE TABLE farm.pond_alert_setting_audits (
 audit_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,
 unit_id uuid NOT NULL,actor_id uuid NOT NULL REFERENCES farm.business_users,
 previous_value jsonb NOT NULL,new_value jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE TABLE farm.pond_alert_events (
 event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,unit_id uuid NOT NULL,
 station_id uuid NOT NULL,rule_id uuid,rule_version bigint NOT NULL,fingerprint text NOT NULL,
 alert_type text NOT NULL CHECK(alert_type IN('LOW','HIGH','OFFLINE','DATA_QUALITY')),
 severity text NOT NULL CHECK(severity IN('WARNING','CRITICAL')),
 status text NOT NULL CHECK(status IN('ACTIVE','RECOVERED','RETIRED')),
 metric_code integer NOT NULL,metric_label text NOT NULL,value text,unit text NOT NULL,
 threshold_text text NOT NULL,base_name text NOT NULL,pond_code text NOT NULL,pond_name text NOT NULL,
 title text NOT NULL,message text NOT NULL,source_type text NOT NULL,test_only boolean NOT NULL DEFAULT false,
 notification_generation bigint NOT NULL DEFAULT 1 CHECK(notification_generation>0),revision bigint NOT NULL DEFAULT 1,
 evidence jsonb NOT NULL DEFAULT '{}',triggered_at timestamptz NOT NULL,observed_at timestamptz,
 recovered_at timestamptz,updated_at timestamptz NOT NULL,
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE UNIQUE INDEX pond_alert_one_active ON farm.pond_alert_events(organization_id,fingerprint)
 WHERE status='ACTIVE';
CREATE INDEX pond_alert_center_idx ON farm.pond_alert_events(organization_id,unit_id,triggered_at DESC,event_id DESC);
CREATE TABLE farm.pond_alert_states (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,rule_id uuid NOT NULL,sensor_key text NOT NULL,
 rule_version bigint NOT NULL,state jsonb NOT NULL,updated_at timestamptz NOT NULL,
 PRIMARY KEY(organization_id,unit_id,rule_id,sensor_key),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE TABLE farm.pond_alert_evaluations (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,actor_id uuid NOT NULL REFERENCES farm.business_users,
 evaluated_at timestamptz NOT NULL,sensor_count integer NOT NULL,stale_count integer NOT NULL,
 rule_count integer NOT NULL,evaluation_state text NOT NULL,
 PRIMARY KEY(organization_id,unit_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE TABLE farm.pond_alert_outbox (
 outbox_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,
 event_id uuid NOT NULL REFERENCES farm.pond_alert_events,unit_id uuid NOT NULL,
 recipient_user_id uuid REFERENCES farm.business_users,channel text NOT NULL CHECK(channel='MINIAPP'),
 status text NOT NULL DEFAULT 'PENDING' CHECK(status IN('PENDING','SENT','FAILED','SKIPPED')),
 attempts integer NOT NULL DEFAULT 0,next_attempt_at timestamptz NOT NULL,
 payload jsonb NOT NULL,test_only boolean NOT NULL DEFAULT false,repeat_slot bigint NOT NULL DEFAULT 0,
 notification_generation bigint NOT NULL DEFAULT 1 CHECK(notification_generation>0),
 created_at timestamptz NOT NULL,last_error text,
 UNIQUE(event_id,notification_generation,repeat_slot),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['pond_alert_settings','pond_alert_setting_audits','pond_alert_events',
 'pond_alert_states','pond_alert_evaluations','pond_alert_outbox'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC',t);
  EXECUTE format('GRANT SELECT,INSERT,UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
END $$;
REVOKE UPDATE ON farm.pond_alert_setting_audits FROM huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.pond_alert_setting_audits
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
COMMIT;
