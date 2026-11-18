-- 150: incremental, canonical-verified history projection. Requires approved migration149.
-- Original observations/public canonical readers remain unchanged.
-- Internal history-v1-149 is the fixed algorithm identifier; this installation step is150.
BEGIN;
SET LOCAL lock_timeout='10s';

DO $roles$
DECLARE candidate record;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_history_write_owner') THEN
  CREATE ROLE huahai_history_write_owner NOLOGIN NOINHERIT NOBYPASSRLS;
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_history_indexer') THEN
  CREATE ROLE huahai_history_indexer LOGIN NOINHERIT NOBYPASSRLS;
 END IF;
 FOR candidate IN SELECT * FROM pg_roles WHERE rolname IN('huahai_history_write_owner','huahai_history_indexer') LOOP
  IF candidate.rolsuper OR candidate.rolcreatedb OR candidate.rolcreaterole OR candidate.rolreplication
   OR candidate.rolbypassrls OR candidate.rolinherit
   OR candidate.rolcanlogin<>(candidate.rolname='huahai_history_indexer') THEN
   RAISE EXCEPTION '149 history role attributes differ from the approved contract'; END IF;
 END LOOP;
 IF EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid OR r.oid=m.member
  WHERE r.rolname IN('huahai_history_write_owner','huahai_history_indexer')) THEN
  RAISE EXCEPTION '149 history roles must have no role memberships'; END IF;
END $roles$;
GRANT USAGE ON SCHEMA farm TO huahai_history_write_owner,huahai_history_indexer;
GRANT USAGE ON SCHEMA public TO huahai_history_write_owner;

CREATE FUNCTION farm._history_function_fingerprint(signature text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT md5(jsonb_build_object('body_md5',md5(p.prosrc),'owner',r.rolname,
 'security_definer',p.prosecdef,'volatility',p.provolatile,'language',l.lanname,'config',p.proconfig,
 'acl',coalesce((SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(a.grantor),
 CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,a.privilege_type,a.is_grantable)
 ORDER BY pg_get_userbyid(a.grantor),CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
 a.privilege_type,a.is_grantable) FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a),'[]'::jsonb))::text)
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=to_regprocedure(signature)
$$;
ALTER FUNCTION farm._history_function_fingerprint(text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_function_fingerprint(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_function_fingerprint(text) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_contract_entry_fingerprint(signature text) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE parts text[];result text;
BEGIN
 IF left(signature,10)='table_acl:' THEN
  WITH trusted_relation AS(SELECT c.* FROM pg_class c WHERE c.oid=to_regclass(substring(signature FROM 11))),
  snapshot AS(
   SELECT jsonb_build_object('owner',pg_get_userbyid(c.relowner),
    'acl',coalesce((SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(x.grantor),
     CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
     ORDER BY pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
      x.privilege_type,x.is_grantable) FROM aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) x),'[]'::jsonb),
    'column_acl',coalesce((SELECT jsonb_agg(jsonb_build_array(a.attname,
     coalesce((SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(x.grantor),
      CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
      ORDER BY pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
       x.privilege_type,x.is_grantable) FROM aclexplode(a.attacl) x),'[]'::jsonb)) ORDER BY a.attnum)
     FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
      AND a.attacl IS NOT NULL),'[]'::jsonb)) value FROM trusted_relation c
  ) SELECT md5(value::text) INTO result FROM snapshot;
  RETURN result;
 END IF;
 IF left(signature,8)<>'trigger:' THEN RETURN farm._history_function_fingerprint(signature); END IF;
 parts:=string_to_array(substring(signature FROM 9),'.');
 IF cardinality(parts)<>3 THEN RETURN NULL; END IF;
 SELECT md5(jsonb_build_object('enabled',t.tgenabled,'definition',pg_get_triggerdef(t.oid),
  'function',t.tgfoid::regprocedure::text,'internal',t.tgisinternal)::text) INTO result
 FROM pg_trigger t WHERE t.tgrelid=to_regclass(format('%I.%I',parts[1],parts[2])) AND t.tgname=parts[3];
 RETURN result;
END $$;
ALTER FUNCTION farm._history_contract_entry_fingerprint(text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_contract_entry_fingerprint(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_contract_entry_fingerprint(text) TO huahai_history_write_owner;

CREATE TABLE farm.history_projection_contract (
 version text NOT NULL,signature text PRIMARY KEY,expected_fingerprint text NOT NULL
 CHECK(expected_fingerprint ~ '^[0-9a-f]{32}$'),expected_count integer NOT NULL DEFAULT 0
);
INSERT INTO farm.history_projection_contract(version,signature,expected_fingerprint)
SELECT 'history-v1-149',signature,fingerprint FROM(VALUES
 ('farm.actor()','987a35bef4baa6af87e3d2c62da22346'),
 ('farm.can_read_unit(uuid)','e4bac1fc19407d27ddf711e723f07d45'),
 ('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)','13c519b761eb37337ac7d19ce79a595f'),
 ('farm.collection_channel_semantic(jsonb,text,text)','dfd7135946350fdd47fc60301b8e3f88'),
 ('farm.collection_managed(uuid,text,text)','d99c206fb5483f576a78c15b839ab8ae'),
 ('farm.collection_managed_pre_pond_084(uuid,text,text)','7ce65e1f93870dd52424e8ea90fcb09f'),
 ('farm.collection_pond_assignment(uuid,timestamp with time zone)','1f4dab0a24efde4d6545b3cbef92fdf3'),
 ('farm.collection_pond_target(uuid,text,timestamp with time zone)','a75efc3ab7c7a0007414dd8c854c51ee'),
 ('farm.collection_revision_for(uuid)','d605439f03f945a4b062fa8950269d38'),
 ('farm.collection_same_installation_basis(uuid,uuid)','63ca9bd981043c8288495631a4440f9c'),
 ('farm.collection_telemetry_item(uuid,jsonb)','3006e4fd4e88daa94f84abd5aa234f76'),
 ('farm.company()','ca178055d3278c479ee64f78cc6f0826'),
 ('farm.current_actor_is_company_permission_owner()','a36ffb57633a279dbc2a945d23ed3d5a'),
 ('farm.legacy_pond_target(uuid,text,text)','1f11ea586fc0b8ecc7d5727193947386'),
 ('farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamp with time zone,integer)','6a7acfb5ddf5e182bda66dfe69d9c0c7'),
 ('farm.resolve_collection_source_pre_pond_084(uuid,bigint,bigint,text,text,text,bigint,timestamp with time zone,integer)','09db25fcbc72d1cb641b1411e70041c3'),
 ('farm.screen_pond_actual_history_started(uuid,text,text,timestamp with time zone)','ac2d6b74d25ef293121de0762016c640'),
 ('farm.screen_pond_channel_identity(uuid)','f38b18e9027aae1fc31cef509d8561f6'),
 ('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)','df5a6f00b3369192df3e423fc9d24fc1'),
 ('iam.company_full_access_active(uuid,uuid)','3095f934b06c75e4bc5e4648c264365d'),
 ('iam.company_member_access_allowed(uuid,uuid)','e1bc7a27eeb0b72477942f50d8636fae'),
 ('iam.company_permission_owner_active(uuid,uuid)','1044f268485ac817d5e13dfddcf3ef99'),
 ('iot.channel_ingest_identity_immutable()','35595ae5b8ac13bedb22d610a8c29072'),
 ('farm.reject_history_mutation()','19bb17dc948019ebfab1516f34b02075'),
 ('trigger:iot.channel_ingest.channel_ingest_identity_guard','8175ab425c18254cb5995133d61e17d7'),
 ('trigger:farm.gateway_pond_targets.pond_target_immutable','76e97bfe2616ba5b226e381e163a50d7'),
 ('trigger:farm.sensor_config_pond_targets.pond_target_immutable','d7552a78b463b175d7216c6c907a9217'),
 ('trigger:farm.physical_sensor_assets.immutable_collection','cd61194be73c022a072cfec087ea8214'),
 ('trigger:farm.sensor_channel_instances.immutable_collection','705cfa8966022ef7e722c991df15e472'),
 ('trigger:farm.legacy_pond_imports.legacy_mapping_immutable','1d7b561d1f75882eba78ff77fe13d577'),
 ('trigger:farm.legacy_pond_import_items.legacy_mapping_immutable','693c32eaa6885ad7955199492feafaf3'),
 ('table_acl:iot.sensor_configuration_versions','4e37931861bef3fd20d9e3347570467f')
) approved(signature,fingerprint);
DO $baseline$
BEGIN
 IF EXISTS(SELECT 1 FROM farm.history_projection_contract c
  WHERE farm._history_contract_entry_fingerprint(c.signature) IS DISTINCT FROM c.expected_fingerprint) THEN
  RAISE EXCEPTION '149 canonical history dependency contract differs; no index installed'; END IF;
END $baseline$;

-- The approved body/owner/ACL/config footprints above are checked first.
-- These literal declaration-aware footprints additionally seal STRICT/defaults/
-- return shape/parallel declarations; no current catalog hash is auto-approved.
CREATE OR REPLACE FUNCTION farm._history_function_fingerprint(signature text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT md5(jsonb_build_object('body_md5',md5(p.prosrc),'definition_md5',md5(pg_get_functiondef(p.oid)),'owner',r.rolname,
 'security_definer',p.prosecdef,'volatility',p.provolatile,'language',l.lanname,'config',p.proconfig,
 'acl',coalesce((SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(a.grantor),
 CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,a.privilege_type,a.is_grantable)
 ORDER BY pg_get_userbyid(a.grantor),CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
 a.privilege_type,a.is_grantable) FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a),'[]'::jsonb))::text)
 FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner JOIN pg_language l ON l.oid=p.prolang
 WHERE p.oid=to_regprocedure(signature)
$$;
UPDATE farm.history_projection_contract c SET expected_fingerprint=approved.fingerprint
FROM(VALUES
 ('farm.actor()','4fed5526fd0b6093422e1d113b70bc85'),
 ('farm.can_read_unit(uuid)','4327e9aec5f25fc8b5d7ae79bd2bee23'),
 ('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)','aa5bf20241410ca9c99cb0dadc741fc6'),
 ('farm.collection_channel_semantic(jsonb,text,text)','e4da746fc4da90701252b9657ceb01db'),
 ('farm.collection_managed(uuid,text,text)','83af25b97335d74a4d2858500ac07984'),
 ('farm.collection_managed_pre_pond_084(uuid,text,text)','1ec76a590aa063f7a4205803ccd197c2'),
 ('farm.collection_pond_assignment(uuid,timestamp with time zone)','7c1fb5ba917855c2694fa7acc5eeb7b5'),
 ('farm.collection_pond_target(uuid,text,timestamp with time zone)','8d9b8cf304dab11a35228f8c3af5d5bc'),
 ('farm.collection_revision_for(uuid)','2dfc9f213e3aef2f4dc99a200d95eb0d'),
 ('farm.collection_same_installation_basis(uuid,uuid)','1cbccdf4710ec6573db3159f3da6c8e0'),
 ('farm.collection_telemetry_item(uuid,jsonb)','124b7e2ee7ca274d929fb32095f02b7a'),
 ('farm.company()','29c4823205a311ced7a52bd7c9c7d6e8'),
 ('farm.current_actor_is_company_permission_owner()','5db30fc61cc6b63c88c9502c7866596d'),
 ('farm.legacy_pond_target(uuid,text,text)','ee4a2a63652be16b9841247842f03aad'),
 ('farm.resolve_collection_source(uuid,bigint,bigint,text,text,text,bigint,timestamp with time zone,integer)','ae41b569362f3ac0f6bb44a8bf56c34d'),
 ('farm.resolve_collection_source_pre_pond_084(uuid,bigint,bigint,text,text,text,bigint,timestamp with time zone,integer)','46c3e96d0edb85bf2f1667eac3507f80'),
 ('farm.screen_pond_actual_history_started(uuid,text,text,timestamp with time zone)','f5b6c801e08098d74ae331e4f2e16d1a'),
 ('farm.screen_pond_channel_identity(uuid)','c962c5c42dc29c2c6bd906d5fe2af067'),
 ('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)','7133d289492ec54f1d95582709266bd5'),
 ('iam.company_full_access_active(uuid,uuid)','29f426269bd2d8a51d237d44abde8900'),
 ('iam.company_member_access_allowed(uuid,uuid)','6f4749d270d54488081a40c3c2d183d8'),
 ('iam.company_permission_owner_active(uuid,uuid)','5f99716230b4dee1898e53de0fab160d'),
 ('iot.channel_ingest_identity_immutable()','cbafba2246d71e48e05103f511d06e1a'),
 ('farm.reject_history_mutation()','1f4d17ec2e00fb2ff21f8b5927e86a7a')
) approved(signature,fingerprint) WHERE approved.signature=c.signature;
DO $declarations$ BEGIN
 IF EXISTS(SELECT 1 FROM farm.history_projection_contract c WHERE farm._history_contract_entry_fingerprint(c.signature)
  IS DISTINCT FROM c.expected_fingerprint) THEN RAISE EXCEPTION '150 canonical declaration contract differs';END IF;
END $declarations$;


CREATE TABLE farm.history_projection_heads (
 organization_id uuid NOT NULL REFERENCES iot.organizations,gateway_id uuid NOT NULL REFERENCES iot.gateways,
 input_epoch bigint NOT NULL DEFAULT 1 CHECK(input_epoch>0),updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(organization_id,gateway_id)
);
CREATE TABLE farm.history_sample_projection (
 event_id uuid PRIMARY KEY REFERENCES iot.channel_ingest,organization_id uuid NOT NULL,
 technical_station_id uuid NOT NULL,gateway_id uuid NOT NULL,observed_at_ms bigint NOT NULL,
 state text NOT NULL CHECK(state IN('RESOLVED','UNPROVEN','TECH_INVALID','NOT_STORED')),
 business_station_id uuid,unit_id uuid,physical_asset_id uuid,asset_id text,channel_id text,point_id text,
 metric_code integer,output_unit text,source_type text,source_identity jsonb,source_key text,
 frozen_hash text NOT NULL CHECK(frozen_hash ~ '^[0-9a-f]{64}$'),proof jsonb NOT NULL DEFAULT '{}',reason_code text,
 input_descriptor jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(input_descriptor)='object'),
 input_epoch bigint NOT NULL CHECK(input_epoch>0),contract_hash text NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(organization_id,gateway_id) REFERENCES farm.history_projection_heads,
 FOREIGN KEY(organization_id,business_station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id),
 CHECK((state='RESOLVED')=(unit_id IS NOT NULL AND business_station_id IS NOT NULL AND source_identity IS NOT NULL AND source_key IS NOT NULL)),
 CHECK(source_key IS NULL OR source_key ~ '^[0-9a-f]{64}$')
);
CREATE INDEX history_sample_source_seek ON farm.history_sample_projection
 (organization_id,unit_id,source_key,observed_at_ms DESC,event_id DESC) WHERE state='RESOLVED';
CREATE INDEX history_sample_gateway_range ON farm.history_sample_projection(organization_id,gateway_id,observed_at_ms DESC,event_id);
CREATE INDEX history_sample_unit_time ON farm.history_sample_projection(organization_id,unit_id,observed_at_ms,event_id)
 WHERE state='RESOLVED';
CREATE TABLE farm.history_source_buckets (
 organization_id uuid NOT NULL,unit_id uuid NOT NULL,gateway_id uuid NOT NULL,source_key text NOT NULL,
 source_identity jsonb NOT NULL,bucket_seconds integer NOT NULL CHECK(bucket_seconds IN(60,3600)),bucket_index bigint NOT NULL,
 sample_count bigint NOT NULL CHECK(sample_count>0),first_ms bigint NOT NULL,last_ms bigint NOT NULL,
 source_types jsonb NOT NULL CHECK(jsonb_typeof(source_types)='array'),contract_hash text NOT NULL,
 PRIMARY KEY(organization_id,unit_id,gateway_id,source_key,bucket_seconds,bucket_index),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 CHECK(first_ms<=last_ms AND first_ms>=bucket_index*bucket_seconds::bigint*1000
  AND last_ms<(bucket_index+1)*bucket_seconds::bigint*1000)
);
CREATE INDEX history_bucket_window ON farm.history_source_buckets
 (organization_id,unit_id,bucket_seconds,bucket_index,source_key);
CREATE TABLE farm.history_projection_tasks (
 task_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,organization_id uuid NOT NULL,gateway_id uuid NOT NULL,
 kind text NOT NULL CHECK(kind IN('EVENT','RANGE','BOOTSTRAP')),event_id uuid REFERENCES iot.channel_ingest,
 since_ms bigint NOT NULL,until_ms bigint NOT NULL CHECK(until_ms>since_ms),
 task_revision bigint NOT NULL DEFAULT 1 CHECK(task_revision>0),requested_epoch bigint NOT NULL CHECK(requested_epoch>0),
 input_descriptor jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(input_descriptor)='object'),
 phase text NOT NULL DEFAULT 'PENDING' CHECK(phase IN('PENDING','ENQUEUED','DONE')),
 attempts integer NOT NULL DEFAULT 0,error_code text,reason_code text NOT NULL DEFAULT 'STORED_CHANGE',
 retry_at timestamptz NOT NULL DEFAULT clock_timestamp(),scan_until_ms bigint,cursor_ms bigint,cursor_event_id uuid,
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(organization_id,gateway_id) REFERENCES farm.history_projection_heads,
 CHECK((kind='EVENT')=(event_id IS NOT NULL))
);
CREATE UNIQUE INDEX history_event_task_unique ON farm.history_projection_tasks(event_id) WHERE kind='EVENT';
CREATE UNIQUE INDEX history_bootstrap_task_unique ON farm.history_projection_tasks
 (organization_id,gateway_id,since_ms,until_ms) WHERE kind='BOOTSTRAP';
CREATE INDEX history_task_pending ON farm.history_projection_tasks(organization_id,gateway_id,kind,since_ms,task_id)
 WHERE phase<>'DONE';
CREATE INDEX history_event_pending_priority ON farm.history_projection_tasks
 (organization_id,gateway_id,(reason_code='STORED_CHANGE') DESC,since_ms DESC,task_id)
 WHERE kind='EVENT' AND phase='PENDING';
CREATE TABLE farm.history_projection_coverage (
 organization_id uuid NOT NULL,gateway_id uuid NOT NULL,utc_hour_index bigint NOT NULL,
 bootstrap_complete boolean NOT NULL DEFAULT false,discovery_epoch bigint NOT NULL,
 contract_hash text NOT NULL,updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(organization_id,gateway_id,utc_hour_index),
 FOREIGN KEY(organization_id,gateway_id) REFERENCES farm.history_projection_heads
);

DO $private_tables$
DECLARE name text;
BEGIN
 FOREACH name IN ARRAY ARRAY['history_projection_contract','history_projection_heads','history_sample_projection',
  'history_source_buckets','history_projection_tasks','history_projection_coverage'] LOOP
  EXECUTE format('ALTER TABLE farm.%I OWNER TO %I',name,
   CASE WHEN name='history_projection_contract' THEN 'huahai_farm_iot_read_owner' ELSE 'huahai_history_write_owner' END);
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',name);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',name);
  IF name='history_projection_contract' THEN
   EXECUTE format('CREATE POLICY history_internal_writer ON farm.%I FOR SELECT TO huahai_history_write_owner USING(true)',name);
   EXECUTE format('GRANT SELECT ON farm.%I TO huahai_history_write_owner',name);
  ELSE
   EXECUTE format('CREATE POLICY history_internal_writer ON farm.%I TO huahai_history_write_owner USING(true) WITH CHECK(true)',name);
  END IF;
  EXECUTE format('CREATE POLICY history_internal_reader ON farm.%I FOR SELECT TO huahai_farm_iot_read_owner USING(true)',name);
  EXECUTE format('GRANT SELECT ON farm.%I TO huahai_farm_iot_read_owner',name);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_farm_runtime,huahai_admin_login,huahai_history_indexer',name);
 END LOOP;
END $private_tables$;

-- Copy only the approved implementation. No actor is fabricated. All private
-- callers still prove the unit/company FK; ordinary RPCs keep their original ACL.
DO $private_canonical$
DECLARE entry record;definition text;body text;replacement text;guard text;trusted text;
BEGIN
 guard:=' IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN';
 trusted:=' IF selected_unit IS NULL OR NOT EXISTS(SELECT 1 FROM farm.production_units u JOIN iot.stations st ON st.station_id=u.station_id AND st.organization_id=u.organization_id JOIN iot.organizations o ON o.organization_id=u.organization_id WHERE u.unit_id=selected_unit AND u.organization_id=farm.company() AND st.status=''ACTIVE'' AND o.status=''ACTIVE'') THEN';
 FOR entry IN SELECT * FROM(VALUES
  ('farm.legacy_pond_target(uuid,text,text)','farm.legacy_pond_target','farm._history_legacy_target','6e403cba5462d9cd943a64b183363989','6683cf85a3811aaf566689bc5a3ba32b'),
  ('farm.screen_pond_channel_rows(uuid,bigint,bigint,boolean,uuid,text,integer)','farm.screen_pond_channel_rows','farm._history_canonical_rows','b18c97ebb991d12c463a8017497bccc7','80580d24d88a9f5766cf15a070daa1f7')
 ) approved(signature,old_name,new_name,old_md5,new_md5) LOOP
  IF to_regprocedure(replace(entry.signature,entry.old_name,entry.new_name)) IS NOT NULL THEN
   RAISE EXCEPTION '149 private canonical name is already present'; END IF;
  SELECT pg_get_functiondef(oid),prosrc INTO definition,body FROM pg_proc WHERE oid=to_regprocedure(entry.signature);
  IF md5(body) IS DISTINCT FROM entry.old_md5 OR (length(body)-length(replace(body,guard,'')))/length(guard)<>1 THEN
   RAISE EXCEPTION '149 private canonical baseline differs'; END IF;
  replacement:=replace(body,guard,trusted);
  IF entry.new_name='farm._history_canonical_rows' THEN
   replacement:=replace(replacement,E'\nBEGIN\n',E'\nBEGIN\n IF latest_only IS DISTINCT FROM false THEN RAISE EXCEPTION ''HUAI_REASON:HISTORY_PRIVATE_HISTORY_ONLY''; END IF;\n');
   replacement:=replace(replacement,'farm.legacy_pond_target(','farm._history_legacy_target(');
  END IF;
  IF md5(replacement)<>entry.new_md5 THEN RAISE EXCEPTION '149 private canonical approved delta differs'; END IF;
  definition:=replace(definition,'FUNCTION '||entry.old_name||'(','FUNCTION '||entry.new_name||'(');
  definition:=replace(definition,body,replacement);
  EXECUTE definition;
 END LOOP;
END $private_canonical$;
ALTER FUNCTION farm._history_legacy_target(uuid,text,text) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm._history_canonical_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
 OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_legacy_target(uuid,text,text),farm._history_canonical_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
 FROM PUBLIC,huahai_farm_runtime,huahai_admin_login,huahai_history_indexer;
GRANT EXECUTE ON FUNCTION farm._history_legacy_target(uuid,text,text),farm._history_canonical_rows(uuid,bigint,bigint,boolean,uuid,text,integer)
 TO huahai_history_write_owner;

-- Canonical clones differ only by bounded PK input and trusted private entry.
DO $selected_copy$
DECLARE original text;candidate text;definition text;
BEGIN
 SELECT prosrc INTO original FROM pg_proc WHERE oid=to_regprocedure('farm.collection_channel_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer)');
 IF md5(original) IS DISTINCT FROM '11fb5844c6cdfb760cf0e08570d69b34' THEN
  RAISE EXCEPTION '150 selected managed canonical baseline differs';END IF;
 IF (length(original)-length(replace(original,$raw$SELECT e.* FROM iot.channel_ingest e
   WHERE latest_only IS FALSE$raw$,'')))/length($raw$SELECT e.* FROM iot.channel_ingest e
   WHERE latest_only IS FALSE$raw$)<>1 THEN RAISE EXCEPTION '150 selected managed marker differs';END IF;
 candidate:=replace(replace(original,'WITH gateway_scope AS MATERIALIZED (',$input$WITH selected_input AS MATERIALIZED(
 SELECT e.* FROM(SELECT DISTINCT value AS event_id FROM unnest(selected_events) value) requested
 CROSS JOIN LATERAL(SELECT e.* FROM iot.channel_ingest e WHERE e.event_id=requested.event_id OFFSET 0) e
), gateway_scope AS MATERIALIZED ($input$),
  $raw$SELECT e.* FROM iot.channel_ingest e
   WHERE latest_only IS FALSE$raw$,$raw$SELECT e.* FROM selected_input e
   WHERE latest_only IS FALSE$raw$);
 candidate:=E'\nBEGIN\n'||$guard$ IF selected_events IS NULL OR cardinality(selected_events) NOT BETWEEN 1 AND 500
 OR array_position(selected_events,NULL) IS NOT NULL OR latest_only IS DISTINCT FROM false THEN
 RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';END IF;
$guard$||E' RETURN QUERY\n'||rtrim(btrim(candidate,E' \t\n\r'),';')||E';\nEND;\n';
 IF md5(candidate)<>'747fd06816ac7213c24478a7916c865f' THEN RAISE EXCEPTION '150 selected managed approved delta differs';END IF;
 EXECUTE format($definition$CREATE FUNCTION farm._history_selected_collection_rows(target uuid,selected_unit uuid,since_ms bigint,until_ms bigint,latest_only boolean,selected_gateway uuid,selected_channel text,selected_metric integer,selected_events uuid[])
 RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot SET plan_cache_mode=force_generic_plan SET jit=off AS %L$definition$,candidate);

 SELECT prosrc INTO original FROM pg_proc WHERE oid=to_regprocedure('farm._history_canonical_rows(uuid,bigint,bigint,boolean,uuid,text,integer)');
 IF md5(original) IS DISTINCT FROM '80580d24d88a9f5766cf15a070daa1f7' THEN
  RAISE EXCEPTION '150 selected screen canonical baseline differs';END IF;
 IF (length(original)-length(replace(original,$raw$SELECT e.* FROM iot.channel_ingest e
   WHERE NOT latest_only$raw$,'')))/length($raw$SELECT e.* FROM iot.channel_ingest e
   WHERE NOT latest_only$raw$)<>1 THEN RAISE EXCEPTION '150 selected screen marker differs';END IF;
 candidate:=replace(original,E'BEGIN\n',E'BEGIN\n'||$guard$ IF selected_events IS NULL OR cardinality(selected_events) NOT BETWEEN 1 AND 500
 OR array_position(selected_events,NULL) IS NOT NULL OR latest_only IS DISTINCT FROM false THEN
 RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';END IF;
$guard$);
 candidate:=replace(candidate,'WITH managed AS MATERIALIZED (',$input$WITH selected_input AS MATERIALIZED(
 SELECT e.* FROM(SELECT DISTINCT value AS event_id FROM unnest(selected_events) value) requested
 CROSS JOIN LATERAL(SELECT e.* FROM iot.channel_ingest e WHERE e.event_id=requested.event_id OFFSET 0) e
), managed AS MATERIALIZED ($input$);
 candidate:=replace(candidate,$raw$SELECT e.* FROM iot.channel_ingest e
   WHERE NOT latest_only$raw$,$raw$SELECT e.* FROM selected_input e
   WHERE NOT latest_only$raw$);
 candidate:=replace(candidate,$call$farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric)$call$,$call$farm._history_selected_collection_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric,selected_events)$call$);
 IF md5(candidate)<>'db9bf5b96921a1b1e9cb289582e9a591' THEN RAISE EXCEPTION '150 selected screen approved delta differs';END IF;
 EXECUTE format($definition$CREATE FUNCTION farm._history_selected_rows(selected_unit uuid,since_ms bigint,until_ms bigint,latest_only boolean,selected_gateway uuid,selected_channel text,selected_metric integer,selected_events uuid[])
 RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot SET plan_cache_mode=force_generic_plan SET jit=off AS %L$definition$,candidate);
END $selected_copy$;
ALTER FUNCTION farm._history_selected_collection_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer,uuid[]) OWNER TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm._history_selected_rows(uuid,bigint,bigint,boolean,uuid,text,integer,uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_selected_collection_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer,uuid[]),farm._history_selected_rows(uuid,bigint,bigint,boolean,uuid,text,integer,uuid[]) FROM PUBLIC,huahai_farm_runtime,huahai_admin_login,huahai_history_indexer;


CREATE FUNCTION farm._history_gateway_company(selected_gateway uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT s.organization_id FROM iot.gateways g JOIN iot.stations s USING(station_id)
 WHERE g.gateway_id=selected_gateway
$$;
ALTER FUNCTION farm._history_gateway_company(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_gateway_company(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_gateway_company(uuid) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_source_identity(row_value jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('gateway_id',row_value#>>'{channel,gateway_id}',
 'channel_id',row_value#>>'{channel,channel_id}','point_id',row_value#>>'{channel,point_id}',
 'metric_code',(row_value#>>'{channel,metric_code}')::integer,'unit',row_value#>>'{channel,unit}',
 'physical_asset_id',row_value#>>'{provenance,physical_asset_id}','asset_id',row_value#>>'{channel,asset_id}')
$$;
ALTER FUNCTION farm._history_source_identity(jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_source_identity(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_source_identity(jsonb) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_input_descriptor(frozen jsonb) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('config_revision',frozen->>'config_revision','channel_id',frozen->>'channel_id',
 'binding_revision',frozen->>'binding_revision','asset_id',frozen->>'asset_id','point_id',frozen->>'point_id')
$$;
ALTER FUNCTION farm._history_input_descriptor(jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_input_descriptor(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_input_descriptor(jsonb) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_event_inputs(selected_event uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE e iot.channel_ingest%ROWTYPE;v iot.sensor_configuration_versions%ROWTYPE;
DECLARE company uuid;result jsonb;device jsonb;channel jsonb;output jsonb;epoch bigint;managed jsonb;
DECLARE candidates uuid[];binding_count integer;bound_unit uuid;mapped_unit uuid;
BEGIN
 SELECT * INTO e FROM iot.channel_ingest WHERE event_id=selected_event;
 IF e.event_id IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:HISTORY_SOURCE_MISSING'; END IF;
 SELECT organization_id INTO company FROM iot.stations WHERE station_id=e.station_id;
 IF company IS NULL OR company IS DISTINCT FROM farm.company() THEN
  RAISE EXCEPTION 'HUAI_REASON:HISTORY_SOURCE_COMPANY_MISMATCH'; END IF;
 result:=jsonb_build_object('event_id',e.event_id,'organization_id',company,'technical_station_id',e.station_id,
  'gateway_id',e.gateway_id,'observed_at_ms',e.observed_at_ms,'source_type',e.frozen->>'source_type',
  'input_descriptor',farm._history_input_descriptor(e.frozen),
  'frozen_hash',encode(public.digest(convert_to(e.frozen::text,'UTF8'),'sha256'),'hex'));
 IF e.state<>'STORED' OR e.stored_at IS NULL THEN
  RETURN result||jsonb_build_object('state','NOT_STORED','reason_code','SOURCE_NOT_STORED'); END IF;
 IF jsonb_typeof(e.frozen) IS DISTINCT FROM 'object'
  OR e.observed_at_ms NOT BETWEEN 0 AND 4102444799999
  OR farm._history_gateway_company(e.gateway_id) IS DISTINCT FROM company THEN
  RETURN result||jsonb_build_object('state','TECH_INVALID','reason_code','TECHNICAL_SOURCE_INVALID'); END IF;
 SELECT * INTO v FROM iot.sensor_configuration_versions
 WHERE gateway_id=e.gateway_id AND revision::text=e.frozen->>'config_revision';
 IF v.gateway_id IS NULL THEN
  RETURN result||jsonb_build_object('state','UNPROVEN','reason_code','CONFIGURATION_ARCHIVE_MISSING'); END IF;
 -- Same technical equality gates as the canonical history branch. Quality is
 -- deliberately not used as an eligibility predicate.
 SELECT d,c,o INTO device,channel,output
 FROM jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
 CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
 WHERE v.station_id=e.station_id AND e.frozen->>'station_id'=v.station_id::text
 AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
 AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
 AND e.frozen->>'channel_id'=c->>'channel_id' AND e.frozen->>'binding_revision'=c->>'binding_revision'
 AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
 AND o->>'unit'=e.frozen->>'unit' LIMIT 1;
 IF channel IS NULL OR channel->>'channel_id' !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' THEN
  RETURN result||jsonb_build_object('state','TECH_INVALID','reason_code','TECHNICAL_IDENTITY_UNPROVEN'); END IF;
 result:=result||jsonb_build_object('asset_id',device->>'asset_id','point_id',device->>'point_id',
  'channel_id',channel->>'channel_id','metric_code',(output->>'metric_code')::integer,'output_unit',output->>'unit');
 epoch:=CASE WHEN e.frozen->>'config_epoch' ~ '^[1-9][0-9]{0,17}$'
  THEN (e.frozen->>'config_epoch')::bigint END;
 managed:=farm.resolve_collection_source(e.gateway_id,epoch,v.revision,v.payload_hash::text,
  device->>'asset_id',channel->>'channel_id',(channel->>'binding_revision')::bigint,
  to_timestamp(e.observed_at_ms/1000.0),(output->>'metric_code')::integer);
 IF managed->>'resolution_state'='RESOLVED' THEN
  candidates:=array_append(candidates,(managed->>'unit_id')::uuid); END IF;
 SELECT count(DISTINCT b.unit_id),(array_agg(DISTINCT b.unit_id))[1]
 INTO binding_count,bound_unit FROM farm.unit_point_bindings b
 WHERE b.organization_id=company AND b.station_id=e.station_id AND b.point_id::text=device->>'point_id'
 AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
 AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0));
 IF binding_count=1 THEN candidates:=array_append(candidates,bound_unit); END IF;
 SELECT unit_id INTO mapped_unit FROM farm.legacy_pond_import_items
 WHERE organization_id=company AND kind='CHANNEL_EVENT' AND resource_id=e.event_id::text;
 IF mapped_unit IS NOT NULL THEN candidates:=array_append(candidates,mapped_unit); END IF;
 RETURN result||jsonb_build_object('state','CANDIDATE','candidates',coalesce(to_jsonb(candidates),'[]'),
  'reason_code',coalesce(managed->>'reason_code','SOURCE_ASSIGNMENT_UNPROVEN'));
END $$;
ALTER FUNCTION farm._history_event_inputs(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_event_inputs(uuid) FROM PUBLIC;

CREATE FUNCTION farm._history_classify_batch(selected_events uuid[]) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE inputs jsonb:='{}';matches jsonb:='{}';results jsonb:='{}';selected_event uuid;value jsonb;group_value record;
DECLARE group_events uuid[];row_value jsonb;match_value jsonb;match_count integer;entry record;error_value text;saved_matches jsonb;
BEGIN
 IF selected_events IS NULL OR cardinality(selected_events)>32 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 FOREACH selected_event IN ARRAY selected_events LOOP
  BEGIN value:=farm._history_event_inputs(selected_event);
  EXCEPTION WHEN OTHERS THEN
   GET STACKED DIAGNOSTICS error_value=RETURNED_SQLSTATE;
   value:=jsonb_build_object('event_id',selected_event,'state','ERROR','reason_code',error_value);
  END;
  inputs:=jsonb_set(inputs,ARRAY[selected_event::text],value,true);
 END LOOP;
 FOR group_value IN SELECT u.unit_id,u.station_id,(e.value->>'gateway_id')::uuid gateway_id,
  floor((e.value->>'observed_at_ms')::numeric/3600000)::bigint hour_index,
  min((e.value->>'observed_at_ms')::bigint) first_ms,max((e.value->>'observed_at_ms')::bigint) last_ms
 FROM jsonb_each(inputs) e
 CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(e.value->'candidates','[]')) candidate
 JOIN farm.production_units u ON u.unit_id=candidate::uuid AND u.organization_id=farm.company()
 JOIN iot.stations st ON st.station_id=u.station_id AND st.organization_id=u.organization_id AND st.status='ACTIVE'
 JOIN iot.organizations org ON org.organization_id=u.organization_id AND org.status='ACTIVE'
 WHERE e.value->>'state'='CANDIDATE'
 GROUP BY u.unit_id,u.station_id,(e.value->>'gateway_id')::uuid,
  floor((e.value->>'observed_at_ms')::numeric/3600000)::bigint LOOP
  SELECT array_agg(e.key::uuid) INTO group_events FROM jsonb_each(inputs) e
  WHERE e.value->>'state'='CANDIDATE' AND e.value->>'gateway_id'=group_value.gateway_id::text
   AND floor((e.value->>'observed_at_ms')::numeric/3600000)::bigint=group_value.hour_index
   AND e.value->'candidates' @> jsonb_build_array(group_value.unit_id::text);
  -- Every original event keeps its own proof. The shared call only reuses a
  -- bounded canonical SQL plan/metadata, never a representative stream proof.
  saved_matches:=matches;
  BEGIN
  FOR row_value IN SELECT to_jsonb(r) FROM farm._history_canonical_rows(group_value.unit_id,
   group_value.first_ms,group_value.last_ms+1,false,NULL,NULL,NULL) r
   WHERE r.event_id=ANY(group_events) AND r.channel->>'gateway_id'=group_value.gateway_id::text LOOP
   selected_event:=(row_value->>'event_id')::uuid;
   match_value:=matches->selected_event::text;
   match_count:=coalesce((match_value->>'count')::integer,0)+1;
   matches:=jsonb_set(matches,ARRAY[selected_event::text],jsonb_build_object('count',match_count,
    'unit_id',group_value.unit_id,'business_station_id',group_value.station_id,
    'row',row_value||jsonb_build_object('resolved_unit_id',group_value.unit_id)),true);
  END LOOP;
  EXCEPTION WHEN OTHERS THEN
   matches:=saved_matches;
   FOREACH selected_event IN ARRAY group_events LOOP
    BEGIN
     value:=inputs->selected_event::text;
     FOR row_value IN SELECT to_jsonb(r) FROM farm._history_canonical_rows(group_value.unit_id,
      (value->>'observed_at_ms')::bigint,(value->>'observed_at_ms')::bigint+1,false,
      group_value.gateway_id,value->>'channel_id',(value->>'metric_code')::integer) r
      WHERE r.event_id=selected_event LOOP
      match_value:=matches->selected_event::text;match_count:=coalesce((match_value->>'count')::integer,0)+1;
      matches:=jsonb_set(matches,ARRAY[selected_event::text],jsonb_build_object('count',match_count,
       'unit_id',group_value.unit_id,'business_station_id',group_value.station_id,
       'row',row_value||jsonb_build_object('resolved_unit_id',group_value.unit_id)),true);
     END LOOP;
    EXCEPTION WHEN OTHERS THEN
     GET STACKED DIAGNOSTICS error_value=RETURNED_SQLSTATE;
     inputs:=jsonb_set(inputs,ARRAY[selected_event::text],value||jsonb_build_object('state','ERROR','reason_code',error_value),true);
    END;
   END LOOP;
  END;
 END LOOP;
 FOR entry IN SELECT * FROM jsonb_each(inputs) LOOP
  value:=entry.value;
  IF value->>'state'='CANDIDATE' THEN
   match_value:=matches->entry.key;match_count:=coalesce((match_value->>'count')::integer,0);
   IF match_count=0 THEN value:=value||jsonb_build_object('state','UNPROVEN');
   ELSIF match_count=1 THEN value:=value||jsonb_build_object('state','RESOLVED','reason_code',NULL,
    'unit_id',match_value->'unit_id','business_station_id',match_value->'business_station_id',
    'row',match_value->'row','source_identity',farm._history_source_identity(match_value->'row'));
   ELSE value:=value||jsonb_build_object('state','ERROR','reason_code','HISTORY_CANONICAL_AMBIGUOUS'); END IF;
  END IF;
  results:=jsonb_set(results,ARRAY[entry.key],value,true);
 END LOOP;
 RETURN results;
END $$;
ALTER FUNCTION farm._history_classify_batch(uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_classify_batch(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_classify_batch(uuid[]) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_classify_event(selected_event uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE value jsonb;
BEGIN
 value:=farm._history_classify_batch(ARRAY[selected_event])->selected_event::text;
 IF value->>'state'='ERROR' THEN RAISE EXCEPTION 'HUAI_REASON:HISTORY_CANONICAL_RECHECK_FAILED'; END IF;
 RETURN value;
END $$;
ALTER FUNCTION farm._history_classify_event(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_classify_event(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_classify_event(uuid) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_enqueue_event(company uuid,selected_gateway uuid,selected_event uuid,observed_ms bigint,
 selected_descriptor jsonb DEFAULT NULL)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE epoch_value bigint;task_ms bigint;
BEGIN
 task_ms:=greatest(0,least(4102444800000,observed_ms));
 -- No head UPDATE/row lock on the normal STORED path. New events never wait
 -- for a processor's head SHARE lock; only the same event task can conflict.
 SELECT input_epoch INTO epoch_value FROM farm.history_projection_heads
 WHERE organization_id=company AND gateway_id=selected_gateway;
 IF epoch_value IS NULL THEN
  INSERT INTO farm.history_projection_heads(organization_id,gateway_id)
  VALUES(company,selected_gateway) ON CONFLICT DO NOTHING;
  SELECT input_epoch INTO epoch_value FROM farm.history_projection_heads
  WHERE organization_id=company AND gateway_id=selected_gateway;
 END IF;
 INSERT INTO farm.history_projection_tasks(organization_id,gateway_id,kind,event_id,since_ms,until_ms,requested_epoch,input_descriptor)
 VALUES(company,selected_gateway,'EVENT',selected_event,task_ms,task_ms+1,epoch_value,coalesce(selected_descriptor,'{}'))
 ON CONFLICT(event_id) WHERE kind='EVENT' DO UPDATE SET
 task_revision=history_projection_tasks.task_revision+1,requested_epoch=excluded.requested_epoch,
 input_descriptor=excluded.input_descriptor,
 phase='PENDING',reason_code='STORED_CHANGE',attempts=0,error_code=NULL,retry_at=clock_timestamp(),updated_at=clock_timestamp();
 -- Coverage initialization belongs to the consumer. The collector never
 -- touches a row whose bootstrap-complete update may be held by an indexer.
END $$;
ALTER FUNCTION farm._history_enqueue_event(uuid,uuid,uuid,bigint,jsonb) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_enqueue_event(uuid,uuid,uuid,bigint,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_enqueue_event(uuid,uuid,uuid,bigint,jsonb) TO huahai_farm_iot_read_owner;

CREATE FUNCTION farm._history_stored_outbox() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE company uuid;was_stored boolean:=false;is_stored boolean;
BEGIN
 is_stored:=NEW.state='STORED' AND NEW.stored_at IS NOT NULL;
 IF TG_OP='UPDATE' THEN was_stored:=OLD.state='STORED' AND OLD.stored_at IS NOT NULL; END IF;
 IF is_stored=was_stored THEN RETURN NEW; END IF;
 SELECT organization_id INTO company FROM iot.stations WHERE station_id=NEW.station_id;
 PERFORM farm._history_enqueue_event(company,NEW.gateway_id,NEW.event_id,NEW.observed_at_ms,
  farm._history_input_descriptor(NEW.frozen));
 RETURN NEW;
END $$;
ALTER FUNCTION farm._history_stored_outbox() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_stored_outbox() FROM PUBLIC;

CREATE FUNCTION farm._history_dirty_range(company uuid,selected_gateway uuid,selected_since bigint,selected_until bigint,why text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE epoch_value bigint;left_ms bigint;right_ms bigint;
BEGIN
 left_ms:=greatest(0,selected_since);right_ms:=least(4102444800001,selected_until);
 IF left_ms>=right_ms THEN RETURN; END IF;
 SELECT input_epoch INTO epoch_value FROM farm.history_projection_heads
 WHERE organization_id=company AND gateway_id=selected_gateway;
 IF epoch_value IS NULL THEN
  INSERT INTO farm.history_projection_heads(organization_id,gateway_id)
  VALUES(company,selected_gateway) ON CONFLICT DO NOTHING;
  SELECT input_epoch INTO epoch_value FROM farm.history_projection_heads
  WHERE organization_id=company AND gateway_id=selected_gateway;
 END IF;
 -- Append-only invalidation is visible with the source commit. The worker
 -- advances the epoch before rebuilding; no source save waits for a head lock.
 INSERT INTO farm.history_projection_tasks(organization_id,gateway_id,kind,since_ms,until_ms,requested_epoch,reason_code)
 VALUES(company,selected_gateway,'RANGE',left_ms,right_ms,epoch_value,why);
END $$;
ALTER FUNCTION farm._history_dirty_range(uuid,uuid,bigint,bigint,text) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_dirty_range(uuid,uuid,bigint,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_dirty_range(uuid,uuid,bigint,bigint,text) TO huahai_farm_iot_read_owner;

CREATE FUNCTION farm._history_dirty_known_input(company uuid,selected_gateway uuid,selected_since bigint,
 selected_until bigint,why text,descriptor jsonb DEFAULT '{}') RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE wanted jsonb:=coalesce(descriptor,'{}');first_value bigint;last_value bigint;left_ms bigint;right_ms bigint;
BEGIN
 IF selected_since IS NULL OR selected_until IS NULL OR selected_since>=selected_until
  OR jsonb_typeof(wanted)<>'object' OR EXISTS(SELECT 1 FROM jsonb_object_keys(wanted) key
   WHERE key NOT IN('config_from','config_to','channel_id','binding_revision','asset_id','point_id')) THEN
  RAISE EXCEPTION 'HUAI_REASON:HISTORY_DIRTY_INPUT_INVALID'; END IF;
 -- Discovery may have no committed EVENT/projection yet. Its visible interval
 -- is unknown input until publication; completed coverage stays precise.
 WITH in_flight AS MATERIALIZED(
  SELECT greatest(0,selected_since,t.since_ms) first_ms,
   least(4102444800001,selected_until,t.until_ms) until_ms
  FROM farm.history_projection_tasks t WHERE t.organization_id=company AND t.gateway_id=selected_gateway
   AND t.kind IN('BOOTSTRAP','RANGE') AND t.phase<>'DONE'
   AND t.since_ms<selected_until AND t.until_ms>selected_since
  UNION ALL
  SELECT greatest(0,selected_since,c.utc_hour_index*3600000),
   least(4102444800001,selected_until,(c.utc_hour_index+1)*3600000)
  FROM farm.history_projection_coverage c WHERE c.organization_id=company AND c.gateway_id=selected_gateway
   AND NOT c.bootstrap_complete AND c.utc_hour_index*3600000<selected_until
   AND (c.utc_hour_index+1)*3600000>selected_since
 ), known AS MATERIALIZED(
  SELECT p.observed_at_ms,p.input_descriptor FROM farm.history_sample_projection p
  WHERE p.organization_id=company AND p.gateway_id=selected_gateway
   AND p.observed_at_ms>=greatest(0,selected_since) AND p.observed_at_ms<least(4102444800001,selected_until)
  UNION ALL
  SELECT t.since_ms,t.input_descriptor FROM farm.history_projection_tasks t
  WHERE t.organization_id=company AND t.gateway_id=selected_gateway AND t.kind='EVENT' AND t.phase<>'DONE'
   AND t.since_ms>=greatest(0,selected_since) AND t.since_ms<least(4102444800001,selected_until)
  UNION ALL SELECT f.first_ms,'{}'::jsonb FROM in_flight f WHERE f.first_ms<f.until_ms
  UNION ALL SELECT f.until_ms-1,'{}'::jsonb FROM in_flight f WHERE f.first_ms<f.until_ms
 ), matching AS(
  SELECT k.observed_at_ms FROM known k WHERE k.input_descriptor='{}' OR (
   (wanted->>'channel_id' IS NULL OR k.input_descriptor->>'channel_id'=wanted->>'channel_id')
   AND (wanted->>'binding_revision' IS NULL OR k.input_descriptor->>'binding_revision'=wanted->>'binding_revision')
   AND (wanted->>'asset_id' IS NULL OR k.input_descriptor->>'asset_id'=wanted->>'asset_id')
   AND (wanted->>'point_id' IS NULL OR k.input_descriptor->>'point_id'=wanted->>'point_id')
   AND ((wanted->>'config_from' IS NULL AND wanted->>'config_to' IS NULL) OR EXISTS(
    SELECT 1 FROM iot.sensor_configuration_versions v WHERE v.gateway_id=selected_gateway
     AND v.revision::text=k.input_descriptor->>'config_revision'
     AND (wanted->>'config_from' IS NULL OR v.revision>=(wanted->>'config_from')::bigint)
     AND (wanted->>'config_to' IS NULL OR v.revision<=(wanted->>'config_to')::bigint)))
  ))
 SELECT min(observed_at_ms),max(observed_at_ms) INTO first_value,last_value FROM matching;
 IF first_value IS NULL THEN RETURN; END IF;
 left_ms:=greatest(0,selected_since,first_value);right_ms:=least(4102444800001,selected_until,last_value+1);
 IF left_ms<right_ms THEN PERFORM farm._history_dirty_range(company,selected_gateway,left_ms,right_ms,why); END IF;
END $$;
ALTER FUNCTION farm._history_dirty_known_input(uuid,uuid,bigint,bigint,text,jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_dirty_known_input(uuid,uuid,bigint,bigint,text,jsonb) FROM PUBLIC;

CREATE FUNCTION farm._history_period_key(resource_kind text,period_value jsonb) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE basis_value jsonb;channels jsonb;
BEGIN
 SELECT to_jsonb(c.record_id) INTO basis_value FROM farm.collection_changes c
 WHERE c.change_id=nullif(period_value->>'basis_change_id','')::uuid;
 basis_value:=coalesce(basis_value,period_value->'basis_change_id','null'::jsonb);
 IF resource_kind='GATEWAY' THEN RETURN jsonb_build_object('station_id',period_value->'station_id',
  'unit_id',period_value->'unit_id','basis_record_id',basis_value); END IF;
 SELECT coalesce(jsonb_agg(DISTINCT value ORDER BY value),'[]') INTO channels
 FROM jsonb_array_elements(coalesce(period_value->'channel_instance_ids','[]'));
 RETURN jsonb_build_object('gateway_id',period_value->'gateway_id','technical_asset_id',period_value->'technical_asset_id',
 'point_id',period_value->'point_id','bus_id',period_value->'bus_id','modbus_address',period_value->'modbus_address',
 'channels',channels,'resolution_state',period_value->'resolution_state',
 'discrepancy_codes',period_value->'discrepancy_codes','related_change_ids',period_value->'related_change_ids',
 'basis_record_id',basis_value);
END $$;
ALTER FUNCTION farm._history_period_key(text,jsonb) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_period_key(text,jsonb) FROM PUBLIC;

CREATE FUNCTION farm._history_collection_dirty() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE resource_value jsonb;resource_kind text;resource_id uuid;array_name text;id_name text;
DECLARE old_periods jsonb;new_periods jsonb;slice_value record;old_key jsonb;new_key jsonb;selected_gateway uuid;
BEGIN
 IF NEW.change_kind NOT IN('REGISTER','DEPLOY','TRANSFER') THEN RETURN NEW; END IF;
 FOR resource_value IN SELECT value FROM jsonb_array_elements(NEW.resources)
  ORDER BY value->>'kind',value->>'id' LOOP
  resource_kind:=resource_value->>'kind';resource_id:=(resource_value->>'id')::uuid;
  array_name:=CASE WHEN resource_kind='GATEWAY' THEN 'deployments' ELSE 'installations' END;
  id_name:=CASE WHEN resource_kind='GATEWAY' THEN 'gateway_id' ELSE 'physical_asset_id' END;
  SELECT coalesce(jsonb_agg(value),'[]') INTO old_periods
  FROM jsonb_array_elements(coalesce(NEW.before_value->array_name,'[]'))
  WHERE value->>id_name=resource_id::text;
  SELECT coalesce(jsonb_agg(value),'[]') INTO new_periods
  FROM jsonb_array_elements(coalesce(NEW.after_value->array_name,'[]'))
  WHERE value->>id_name=resource_id::text;
  FOR slice_value IN WITH periods AS(
   SELECT value FROM jsonb_array_elements(old_periods) UNION ALL SELECT value FROM jsonb_array_elements(new_periods)
  ), edges AS(
   SELECT 0::bigint edge UNION SELECT 4102444800001::bigint
   UNION SELECT greatest(0::numeric,least(4102444800001::numeric,
    ceil(extract(epoch FROM (value->>'valid_from')::timestamptz)*1000)))::bigint FROM periods
   UNION SELECT greatest(0::numeric,least(4102444800001::numeric,
    ceil(extract(epoch FROM (value->>'valid_until')::timestamptz)*1000)))::bigint
   FROM periods WHERE value->>'valid_until' IS NOT NULL
  ) SELECT edge lower_ms,lead(edge) OVER(ORDER BY edge) upper_ms FROM edges ORDER BY edge LOOP
   IF slice_value.upper_ms IS NULL OR slice_value.lower_ms>=slice_value.upper_ms THEN CONTINUE; END IF;
   SELECT coalesce(jsonb_agg(farm._history_period_key(resource_kind,value)
     ORDER BY farm._history_period_key(resource_kind,value)::text),'[]') INTO old_key
   FROM jsonb_array_elements(old_periods)
   WHERE ceil(extract(epoch FROM (value->>'valid_from')::timestamptz)*1000)<=slice_value.lower_ms
    AND (value->>'valid_until' IS NULL OR ceil(extract(epoch FROM (value->>'valid_until')::timestamptz)*1000)>slice_value.lower_ms);
   SELECT coalesce(jsonb_agg(farm._history_period_key(resource_kind,value)
     ORDER BY farm._history_period_key(resource_kind,value)::text),'[]') INTO new_key
   FROM jsonb_array_elements(new_periods)
   WHERE ceil(extract(epoch FROM (value->>'valid_from')::timestamptz)*1000)<=slice_value.lower_ms
    AND (value->>'valid_until' IS NULL OR ceil(extract(epoch FROM (value->>'valid_until')::timestamptz)*1000)>slice_value.lower_ms);
   IF old_key IS NOT DISTINCT FROM new_key THEN CONTINUE; END IF;
   IF resource_kind='GATEWAY' THEN
    PERFORM farm._history_dirty_range(NEW.organization_id,resource_id,slice_value.lower_ms,slice_value.upper_ms,
     'COLLECTION_'||NEW.operation);
   ELSE
    -- Include all old/new/origin gateways for a moved physical probe. This
    -- does not move old raw rows to its current box.
    FOR selected_gateway IN SELECT gateway_id FROM (
     SELECT (value->>'gateway_id')::uuid gateway_id FROM jsonb_array_elements(old_periods||new_periods)
     UNION SELECT origin_gateway_id FROM farm.physical_sensor_assets WHERE physical_asset_id=resource_id
     UNION SELECT gateway_id FROM farm.sensor_channel_instances WHERE physical_asset_id=resource_id
    ) gateways WHERE gateway_id IS NOT NULL ORDER BY gateway_id LOOP
     PERFORM farm._history_dirty_range(NEW.organization_id,selected_gateway,slice_value.lower_ms,slice_value.upper_ms,
      'COLLECTION_'||NEW.operation);
    END LOOP;
   END IF;
  END LOOP;
 END LOOP;
 RETURN NEW;
END $$;
ALTER FUNCTION farm._history_collection_dirty() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_collection_dirty() FROM PUBLIC;

CREATE FUNCTION farm._history_contract_hash() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT encode(public.digest(convert_to(string_agg(signature||':'||expected_fingerprint,E'\n' ORDER BY signature),
 'UTF8'),'sha256'),'hex') FROM farm.history_projection_contract WHERE version='history-v1-149'
$$;
ALTER FUNCTION farm._history_contract_hash() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_contract_hash() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_contract_hash() TO huahai_history_write_owner;

CREATE FUNCTION farm._history_contract_ok() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT count(*)>=24 AND count(*)=min(expected_count) AND count(*)=max(expected_count)
 AND bool_and(version='history-v1-149' AND farm._history_contract_entry_fingerprint(signature)
  IS NOT DISTINCT FROM expected_fingerprint) FROM farm.history_projection_contract
$$;
ALTER FUNCTION farm._history_contract_ok() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_contract_ok() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_contract_ok() TO huahai_history_write_owner;

CREATE FUNCTION farm._history_rebuild_bucket(company uuid,selected_unit uuid,selected_gateway uuid,
 selected_source text,selected_bucket bigint,selected_width integer,approved_contract text)
RETURNS void LANGUAGE plpgsql SET search_path=pg_catalog,farm AS $$
DECLARE found_identity jsonb;identities integer;sample_total bigint;first_value bigint;last_value bigint;types_value jsonb;
BEGIN
 IF selected_width NOT IN(60,3600) THEN RAISE EXCEPTION 'HUAI_REASON:HISTORY_BUCKET_INVALID'; END IF;
 IF selected_width=60 THEN
  SELECT count(*),min(p.observed_at_ms),max(p.observed_at_ms),jsonb_agg(DISTINCT p.source_type),
   count(DISTINCT p.source_identity),(jsonb_agg(p.source_identity))->0
  INTO sample_total,first_value,last_value,types_value,identities,found_identity
  FROM farm.history_sample_projection p WHERE p.organization_id=company AND p.unit_id=selected_unit
   AND p.gateway_id=selected_gateway AND p.source_key=selected_source AND p.state='RESOLVED'
   AND p.contract_hash=approved_contract AND p.observed_at_ms>=selected_bucket*60000
   AND p.observed_at_ms<(selected_bucket+1)*60000;
 ELSE
  SELECT coalesce(sum(b.sample_count),0),min(b.first_ms),max(b.last_ms),count(DISTINCT b.source_identity),
   (jsonb_agg(b.source_identity))->0 INTO sample_total,first_value,last_value,identities,found_identity
  FROM farm.history_source_buckets b WHERE b.organization_id=company AND b.unit_id=selected_unit
   AND b.gateway_id=selected_gateway AND b.source_key=selected_source AND b.bucket_seconds=60
   AND b.contract_hash=approved_contract AND b.bucket_index>=selected_bucket*60 AND b.bucket_index<(selected_bucket+1)*60;
  SELECT jsonb_agg(DISTINCT value) INTO types_value FROM farm.history_source_buckets b
  CROSS JOIN LATERAL jsonb_array_elements_text(b.source_types) value
  WHERE b.organization_id=company AND b.unit_id=selected_unit AND b.gateway_id=selected_gateway
   AND b.source_key=selected_source AND b.bucket_seconds=60 AND b.contract_hash=approved_contract
   AND b.bucket_index>=selected_bucket*60 AND b.bucket_index<(selected_bucket+1)*60;
 END IF;
 IF identities>1 THEN RAISE EXCEPTION 'HUAI_REASON:HISTORY_SOURCE_KEY_COLLISION'; END IF;
 IF sample_total=0 THEN
  DELETE FROM farm.history_source_buckets WHERE organization_id=company AND unit_id=selected_unit
   AND gateway_id=selected_gateway AND source_key=selected_source
   AND bucket_seconds=selected_width AND bucket_index=selected_bucket;
 ELSE
  INSERT INTO farm.history_source_buckets(organization_id,unit_id,gateway_id,source_key,source_identity,
   bucket_seconds,bucket_index,sample_count,first_ms,last_ms,source_types,contract_hash)
  VALUES(company,selected_unit,selected_gateway,selected_source,found_identity,selected_width,selected_bucket,
   sample_total,first_value,last_value,types_value,approved_contract)
  ON CONFLICT(organization_id,unit_id,gateway_id,source_key,bucket_seconds,bucket_index) DO UPDATE
  SET source_identity=excluded.source_identity,sample_count=excluded.sample_count,first_ms=excluded.first_ms,
   last_ms=excluded.last_ms,source_types=excluded.source_types,contract_hash=excluded.contract_hash;
 END IF;
END $$;
ALTER FUNCTION farm._history_rebuild_bucket(uuid,uuid,uuid,text,bigint,integer,text) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_rebuild_bucket(uuid,uuid,uuid,text,bigint,integer,text) FROM PUBLIC;

CREATE FUNCTION farm._history_publish_event(classified jsonb,selected_epoch bigint,approved_contract text)
RETURNS jsonb LANGUAGE plpgsql SET search_path=pg_catalog,farm AS $$
DECLARE previous farm.history_sample_projection%ROWTYPE;identity_value jsonb;source_value text;item jsonb;
DECLARE target_unit uuid;target_station uuid;affected_keys jsonb;
BEGIN
 SELECT * INTO previous FROM farm.history_sample_projection WHERE event_id=(classified->>'event_id')::uuid FOR UPDATE;
 IF classified->>'state'='RESOLVED' THEN
  identity_value:=classified->'source_identity';
  source_value:=encode(public.digest(convert_to(identity_value::text,'UTF8'),'sha256'),'hex');
  item:=classified->'row';target_unit:=(classified->>'unit_id')::uuid;
  target_station:=(classified->>'business_station_id')::uuid;
 END IF;
 INSERT INTO farm.history_sample_projection(event_id,organization_id,technical_station_id,gateway_id,observed_at_ms,
  state,business_station_id,unit_id,physical_asset_id,asset_id,channel_id,point_id,metric_code,output_unit,
  source_type,source_identity,source_key,frozen_hash,proof,reason_code,input_descriptor,input_epoch,contract_hash)
 VALUES((classified->>'event_id')::uuid,(classified->>'organization_id')::uuid,
  (classified->>'technical_station_id')::uuid,(classified->>'gateway_id')::uuid,(classified->>'observed_at_ms')::bigint,
  classified->>'state',target_station,target_unit,(identity_value->>'physical_asset_id')::uuid,
  coalesce(identity_value->>'asset_id',classified->>'asset_id'),
  coalesce(identity_value->>'channel_id',classified->>'channel_id'),coalesce(identity_value->>'point_id',classified->>'point_id'),
  coalesce((identity_value->>'metric_code')::integer,(classified->>'metric_code')::integer),
  coalesce(identity_value->>'unit',classified->>'output_unit'),classified->>'source_type',identity_value,source_value,
  classified->>'frozen_hash',coalesce(item->'provenance','{}'),classified->>'reason_code',
  coalesce(classified->'input_descriptor','{}'),selected_epoch,approved_contract)
 ON CONFLICT(event_id) DO UPDATE SET organization_id=excluded.organization_id,
  technical_station_id=excluded.technical_station_id,gateway_id=excluded.gateway_id,observed_at_ms=excluded.observed_at_ms,
  state=excluded.state,business_station_id=excluded.business_station_id,unit_id=excluded.unit_id,
  physical_asset_id=excluded.physical_asset_id,asset_id=excluded.asset_id,channel_id=excluded.channel_id,
  point_id=excluded.point_id,metric_code=excluded.metric_code,output_unit=excluded.output_unit,
  source_type=excluded.source_type,source_identity=excluded.source_identity,source_key=excluded.source_key,
  frozen_hash=excluded.frozen_hash,proof=excluded.proof,reason_code=excluded.reason_code,
  input_descriptor=excluded.input_descriptor,
  input_epoch=excluded.input_epoch,contract_hash=excluded.contract_hash,updated_at=clock_timestamp();
 SELECT coalesce(jsonb_agg(to_jsonb(affected)),'[]') INTO affected_keys FROM(
 SELECT DISTINCT organization_id,unit_id,gateway_id,source_key,observed_at_ms FROM (
  SELECT previous.organization_id,previous.unit_id,previous.gateway_id,previous.source_key,previous.observed_at_ms
  WHERE previous.state='RESOLVED'
  UNION ALL SELECT (classified->>'organization_id')::uuid,target_unit,(classified->>'gateway_id')::uuid,
   source_value,(classified->>'observed_at_ms')::bigint WHERE classified->>'state'='RESOLVED'
 ) targets) affected;
 RETURN affected_keys;
END $$;
ALTER FUNCTION farm._history_publish_event(jsonb,bigint,text) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_publish_event(jsonb,bigint,text) FROM PUBLIC;

CREATE FUNCTION farm._history_rebuild_keys(affected_keys jsonb,approved_contract text) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog,farm AS $$
DECLARE affected record;
BEGIN
 FOR affected IN SELECT DISTINCT (value->>'organization_id')::uuid organization_id,
  (value->>'unit_id')::uuid unit_id,(value->>'gateway_id')::uuid gateway_id,value->>'source_key' source_key,
  floor((value->>'observed_at_ms')::numeric/60000)::bigint bucket
  FROM jsonb_array_elements(affected_keys) LOOP
  PERFORM farm._history_rebuild_bucket(affected.organization_id,affected.unit_id,affected.gateway_id,
   affected.source_key,affected.bucket,60,approved_contract);
 END LOOP;
 FOR affected IN SELECT DISTINCT (value->>'organization_id')::uuid organization_id,
  (value->>'unit_id')::uuid unit_id,(value->>'gateway_id')::uuid gateway_id,value->>'source_key' source_key,
  floor((value->>'observed_at_ms')::numeric/3600000)::bigint bucket
  FROM jsonb_array_elements(affected_keys) LOOP
  PERFORM farm._history_rebuild_bucket(affected.organization_id,affected.unit_id,affected.gateway_id,
   affected.source_key,affected.bucket,3600,approved_contract);
 END LOOP;
END $$;
ALTER FUNCTION farm._history_rebuild_keys(jsonb,text) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_rebuild_keys(jsonb,text) FROM PUBLIC;

CREATE FUNCTION farm._history_raw_bounds(selected_gateway uuid) RETURNS TABLE(first_ms bigint,last_ms bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
 SELECT (SELECT e.observed_at_ms FROM iot.channel_ingest e JOIN iot.stations s USING(station_id)
  WHERE e.gateway_id=selected_gateway AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND s.organization_id=farm.company() AND e.observed_at_ms BETWEEN 0 AND 4102444799999 ORDER BY e.observed_at_ms LIMIT 1),
 (SELECT e.observed_at_ms FROM iot.channel_ingest e JOIN iot.stations s USING(station_id)
  WHERE e.gateway_id=selected_gateway AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND s.organization_id=farm.company() AND e.observed_at_ms BETWEEN 0 AND 4102444799999 ORDER BY e.observed_at_ms DESC LIMIT 1)
$$;
ALTER FUNCTION farm._history_raw_bounds(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_raw_bounds(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_raw_bounds(uuid) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_raw_page(selected_gateway uuid,selected_since bigint,selected_until bigint,
 selected_cursor_ms bigint,selected_cursor_id uuid,maximum integer)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,input_descriptor jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,iot AS $$
BEGIN
 IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 128 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_cursor_id IS NULL THEN
  RETURN QUERY SELECT e.event_id,e.observed_at_ms,farm._history_input_descriptor(e.frozen)
  FROM iot.channel_ingest e JOIN iot.stations s USING(station_id)
  WHERE e.gateway_id=selected_gateway AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND s.organization_id=farm.company() AND e.observed_at_ms>=selected_since AND e.observed_at_ms<selected_until
  ORDER BY e.observed_at_ms DESC,e.event_id LIMIT maximum;
 ELSE
  RETURN QUERY SELECT e.event_id,e.observed_at_ms,farm._history_input_descriptor(e.frozen)
  FROM iot.channel_ingest e JOIN iot.stations s USING(station_id)
  WHERE e.gateway_id=selected_gateway AND e.state='STORED' AND e.stored_at IS NOT NULL
   AND s.organization_id=farm.company() AND e.observed_at_ms>=selected_since AND e.observed_at_ms<selected_until
   AND e.observed_at_ms<=selected_cursor_ms
   AND (e.observed_at_ms<selected_cursor_ms OR e.event_id>selected_cursor_id)
  ORDER BY e.observed_at_ms DESC,e.event_id LIMIT maximum;
 END IF;
END $$;
ALTER FUNCTION farm._history_raw_page(uuid,bigint,bigint,bigint,uuid,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_raw_page(uuid,bigint,bigint,bigint,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_raw_page(uuid,bigint,bigint,bigint,uuid,integer) TO huahai_history_write_owner;

CREATE FUNCTION farm._history_discovery_page(company uuid,selected_gateway uuid,selected_since bigint,selected_until bigint,
 selected_cursor_ms bigint,selected_cursor_id uuid,maximum integer)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,input_descriptor jsonb)
LANGUAGE plpgsql STABLE SET search_path=pg_catalog,farm AS $$
BEGIN
 IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 128 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF selected_cursor_id IS NULL THEN
  RETURN QUERY WITH raw_page AS MATERIALIZED(
   SELECT * FROM farm._history_raw_page(selected_gateway,selected_since,selected_until,NULL,NULL,maximum)
  ), projection_page AS MATERIALIZED(
   SELECT p.event_id,p.observed_at_ms,p.input_descriptor FROM farm.history_sample_projection p
   WHERE p.organization_id=company AND p.gateway_id=selected_gateway
    AND p.observed_at_ms>=selected_since AND p.observed_at_ms<selected_until
   ORDER BY p.observed_at_ms DESC,p.event_id LIMIT maximum
  ) SELECT page.event_id,page.observed_at_ms,page.input_descriptor FROM(
   SELECT DISTINCT ON(candidates.event_id) candidates.event_id,candidates.observed_at_ms,candidates.input_descriptor FROM(
    SELECT r.*,0 priority FROM raw_page r UNION ALL SELECT p.*,1 priority FROM projection_page p) candidates
   ORDER BY candidates.event_id,candidates.priority) page
   ORDER BY page.observed_at_ms DESC,page.event_id LIMIT maximum;
 ELSE
  RETURN QUERY WITH raw_page AS MATERIALIZED(
   SELECT * FROM farm._history_raw_page(selected_gateway,selected_since,selected_until,selected_cursor_ms,selected_cursor_id,maximum)
  ), projection_page AS MATERIALIZED(
   SELECT p.event_id,p.observed_at_ms,p.input_descriptor FROM farm.history_sample_projection p
   WHERE p.organization_id=company AND p.gateway_id=selected_gateway
    AND p.observed_at_ms>=selected_since AND p.observed_at_ms<selected_until AND p.observed_at_ms<=selected_cursor_ms
    AND (p.observed_at_ms<selected_cursor_ms OR p.event_id>selected_cursor_id)
   ORDER BY p.observed_at_ms DESC,p.event_id LIMIT maximum
  ) SELECT page.event_id,page.observed_at_ms,page.input_descriptor FROM(
   SELECT DISTINCT ON(candidates.event_id) candidates.event_id,candidates.observed_at_ms,candidates.input_descriptor FROM(
    SELECT r.*,0 priority FROM raw_page r UNION ALL SELECT p.*,1 priority FROM projection_page p) candidates
   ORDER BY candidates.event_id,candidates.priority) page
   ORDER BY page.observed_at_ms DESC,page.event_id LIMIT maximum;
 END IF;
END $$;
ALTER FUNCTION farm._history_discovery_page(uuid,uuid,bigint,bigint,bigint,uuid,integer) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_discovery_page(uuid,uuid,bigint,bigint,bigint,uuid,integer) FROM PUBLIC;

CREATE FUNCTION farm._history_bootstrap_gateway(selected_gateway uuid,selected_since bigint,selected_until bigint)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE company uuid;day_value bigint;epoch_value bigint;total integer:=0;changed integer;
BEGIN
 IF selected_since IS NULL OR selected_until IS NULL OR selected_since<0 OR selected_until>4102444800000
  OR selected_since>=selected_until OR selected_until-selected_since>2678400000 THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 company:=farm._history_gateway_company(selected_gateway);
 IF company IS NULL OR (farm.company() IS NOT NULL AND farm.company()<>company) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 INSERT INTO farm.history_projection_heads(organization_id,gateway_id) VALUES(company,selected_gateway) ON CONFLICT DO NOTHING;
 SELECT input_epoch INTO epoch_value FROM farm.history_projection_heads
 WHERE organization_id=company AND gateway_id=selected_gateway;
 FOR day_value IN SELECT generate_series(floor((selected_until-1)::numeric/3600000)::bigint,
  floor(selected_since::numeric/3600000)::bigint,-1) LOOP
  INSERT INTO farm.history_projection_coverage(organization_id,gateway_id,utc_hour_index,discovery_epoch,contract_hash)
  VALUES(company,selected_gateway,day_value,epoch_value,farm._history_contract_hash()) ON CONFLICT DO NOTHING;
  INSERT INTO farm.history_projection_tasks(organization_id,gateway_id,kind,since_ms,until_ms,requested_epoch,reason_code)
  VALUES(company,selected_gateway,'BOOTSTRAP',day_value*3600000,(day_value+1)*3600000,epoch_value,'BOOTSTRAP_REQUEST')
  ON CONFLICT(organization_id,gateway_id,since_ms,until_ms) WHERE kind='BOOTSTRAP' DO NOTHING;
  GET DIAGNOSTICS changed=ROW_COUNT;total:=total+changed;
 END LOOP;
 RETURN total;
END $$;
ALTER FUNCTION farm._history_bootstrap_gateway(uuid,bigint,bigint) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm._history_bootstrap_gateway(uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm._history_bootstrap_gateway(uuid,bigint,bigint) TO huahai_farm_iot_read_owner;

CREATE FUNCTION farm.history_process_batch(maximum integer DEFAULT 8) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE head record;job farm.history_projection_tasks%ROWTYPE;classified jsonb;approved_contract text;
DECLARE started timestamptz:=clock_timestamp();processed integer:=0;queued integer:=0;errors integer:=0;changed integer;advanced integer:=0;
DECLARE raw_first bigint;raw_last bigint;projected_first bigint;projected_last bigint;left_ms bigint;right_ms bigint;
DECLARE page_count integer;page_last_ms bigint;page_last_id uuid;
DECLARE old_company text:=current_setting('farm.organization_id',true);old_actor text:=current_setting('farm.actor_id',true);
DECLARE old_admin text:=current_setting('farm.admin_id',true);error_value text;affected_keys jsonb;
DECLARE selected_jobs bigint[];event_batch uuid[];classified_batch jsonb;
DECLARE missing_hour record;
BEGIN
 IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 32 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF NOT farm._history_contract_ok() THEN RETURN jsonb_build_object('state','CONTRACT_MISMATCH',
  'processed',0,'queued',0,'errors',0); END IF;
 approved_contract:=farm._history_contract_hash();
 FOR head IN SELECT h.* FROM farm.history_projection_heads h WHERE EXISTS(
  SELECT 1 FROM farm.history_projection_tasks t WHERE t.organization_id=h.organization_id AND t.gateway_id=h.gateway_id
   AND t.phase<>'DONE' AND t.retry_at<=clock_timestamp()) ORDER BY h.updated_at,h.organization_id,h.gateway_id LOOP
  -- One publisher per gateway avoids aggregate lost updates. Try before the
  -- head/task locks so no waiting publisher holds up metadata processing.
  IF NOT pg_try_advisory_xact_lock(hashtextextended('history149:'||head.organization_id||':'||head.gateway_id,0)) THEN CONTINUE; END IF;
  SELECT h.* INTO head FROM farm.history_projection_heads h
   WHERE h.organization_id=head.organization_id AND h.gateway_id=head.gateway_id FOR NO KEY UPDATE SKIP LOCKED;
  IF NOT FOUND THEN CONTINUE; END IF;
  PERFORM set_config('farm.organization_id',head.organization_id::text,true);
  PERFORM set_config('farm.actor_id','',true);PERFORM set_config('farm.admin_id','',true);
  FOR missing_hour IN SELECT DISTINCT floor(t.since_ms::numeric/3600000)::bigint hour_index
   FROM farm.history_projection_tasks t LEFT JOIN farm.history_projection_coverage c
    ON c.organization_id=t.organization_id AND c.gateway_id=t.gateway_id
     AND c.utc_hour_index=floor(t.since_ms::numeric/3600000)::bigint
   WHERE t.organization_id=head.organization_id AND t.gateway_id=head.gateway_id
    AND t.kind='EVENT' AND t.phase='PENDING' AND t.since_ms BETWEEN 0 AND 4102444799999
    AND c.utc_hour_index IS NULL ORDER BY hour_index DESC LIMIT 1 LOOP
   PERFORM farm._history_bootstrap_gateway(head.gateway_id,missing_hour.hour_index*3600000,(missing_hour.hour_index+1)*3600000);
  END LOOP;
  SELECT * INTO job FROM farm.history_projection_tasks t
  WHERE t.organization_id=head.organization_id AND t.gateway_id=head.gateway_id AND t.kind IN('RANGE','BOOTSTRAP')
   AND t.phase='PENDING' AND t.retry_at<=clock_timestamp()
   ORDER BY (t.kind='RANGE') DESC,t.since_ms DESC,(t.cursor_ms IS NOT NULL) DESC,t.task_id
   LIMIT 1 FOR UPDATE SKIP LOCKED;
  IF FOUND THEN
   IF job.cursor_ms IS NULL THEN
    IF job.kind='RANGE' THEN
     UPDATE farm.history_projection_heads SET input_epoch=input_epoch+1,updated_at=clock_timestamp()
     WHERE organization_id=head.organization_id AND gateway_id=head.gateway_id RETURNING input_epoch INTO head.input_epoch;
     SELECT * INTO raw_first,raw_last FROM farm._history_raw_bounds(head.gateway_id);
     SELECT min(observed_at_ms),max(observed_at_ms) INTO projected_first,projected_last
     FROM farm.history_sample_projection WHERE organization_id=head.organization_id AND gateway_id=head.gateway_id
      AND observed_at_ms BETWEEN 0 AND 4102444799999;
     left_ms:=greatest(job.since_ms,least(raw_first,projected_first));
     right_ms:=least(job.until_ms,greatest(raw_last,projected_last)+1);
     IF (raw_first IS NULL AND projected_first IS NULL) OR left_ms>=right_ms THEN
      UPDATE farm.history_projection_tasks SET phase='DONE',requested_epoch=head.input_epoch,updated_at=clock_timestamp()
      WHERE task_id=job.task_id;
      advanced:=advanced+1;EXIT;
     END IF;
    ELSE left_ms:=job.since_ms;right_ms:=job.until_ms;END IF;
    UPDATE farm.history_projection_tasks SET cursor_ms=left_ms,scan_until_ms=right_ms,requested_epoch=head.input_epoch
    WHERE task_id=job.task_id;
   ELSE left_ms:=job.cursor_ms;right_ms:=job.scan_until_ms;END IF;
   -- This cursor is only a bounded iterator, never a completeness watermark.
   -- New and late commits below it always have the transactional event outbox.
   WITH page AS MATERIALIZED(SELECT * FROM farm._history_discovery_page(head.organization_id,head.gateway_id,
    job.since_ms,right_ms,job.cursor_ms,job.cursor_event_id,128)), inserted AS (
   INSERT INTO farm.history_projection_tasks(organization_id,gateway_id,kind,event_id,since_ms,until_ms,
    requested_epoch,reason_code,input_descriptor)
   SELECT head.organization_id,head.gateway_id,'EVENT',e.event_id,e.observed_at_ms,e.observed_at_ms+1,
    head.input_epoch,'RANGE_REBUILD',e.input_descriptor
   FROM page e
   ON CONFLICT(event_id) WHERE kind='EVENT' DO UPDATE SET task_revision=history_projection_tasks.task_revision+1,
    phase='PENDING',requested_epoch=excluded.requested_epoch,input_descriptor=excluded.input_descriptor,
    error_code=NULL,attempts=0,retry_at=clock_timestamp(),
    reason_code=CASE WHEN history_projection_tasks.phase<>'DONE' AND history_projection_tasks.reason_code='STORED_CHANGE'
     THEN 'STORED_CHANGE' ELSE 'RANGE_REBUILD' END,updated_at=clock_timestamp() RETURNING event_id)
   SELECT count(*),(SELECT p.observed_at_ms FROM page p ORDER BY p.observed_at_ms,p.event_id DESC LIMIT 1),
    (SELECT p.event_id FROM page p ORDER BY p.observed_at_ms,p.event_id DESC LIMIT 1)
   INTO page_count,page_last_ms,page_last_id FROM inserted;
   queued:=queued+page_count;
   advanced:=advanced+1;
   UPDATE farm.history_projection_tasks SET cursor_ms=coalesce(page_last_ms,cursor_ms),
    cursor_event_id=coalesce(page_last_id,cursor_event_id),
    phase=CASE WHEN page_count=0 THEN 'ENQUEUED' ELSE 'PENDING' END,updated_at=clock_timestamp()
   WHERE task_id=job.task_id;
   IF job.kind='BOOTSTRAP' AND page_count=0 THEN
    UPDATE farm.history_projection_coverage SET bootstrap_complete=true,discovery_epoch=head.input_epoch,
     contract_hash=approved_contract,updated_at=clock_timestamp()
    WHERE organization_id=head.organization_id AND gateway_id=head.gateway_id AND utc_hour_index=floor(job.since_ms::numeric/3600000)::bigint;
   END IF;
  END IF;
  affected_keys:='[]';selected_jobs:='{}';event_batch:='{}';
  FOR job IN SELECT * FROM farm.history_projection_tasks t WHERE t.organization_id=head.organization_id
   AND t.gateway_id=head.gateway_id AND t.kind='EVENT' AND t.phase='PENDING' AND t.retry_at<=clock_timestamp()
   ORDER BY (t.reason_code='STORED_CHANGE') DESC,t.since_ms DESC,t.task_id LIMIT maximum FOR UPDATE SKIP LOCKED LOOP
   selected_jobs:=array_append(selected_jobs,job.task_id);event_batch:=array_append(event_batch,job.event_id);
  END LOOP;
  classified_batch:=farm._history_classify_batch(event_batch);
  FOR job IN SELECT * FROM farm.history_projection_tasks t WHERE t.task_id=ANY(selected_jobs)
   ORDER BY (t.reason_code='STORED_CHANGE') DESC,t.since_ms DESC,t.task_id LOOP
   BEGIN
    classified:=classified_batch->job.event_id::text;
    IF classified IS NULL OR classified->>'state'='ERROR' THEN
     RAISE EXCEPTION 'HUAI_REASON:HISTORY_CANONICAL_RECHECK_FAILED'; END IF;
    IF (classified->>'organization_id')::uuid<>head.organization_id OR (classified->>'gateway_id')::uuid<>head.gateway_id THEN
     RAISE EXCEPTION 'HUAI_REASON:HISTORY_SOURCE_COMPANY_MISMATCH'; END IF;
    affected_keys:=affected_keys||farm._history_publish_event(classified,head.input_epoch,approved_contract);
    UPDATE farm.history_projection_tasks SET phase='DONE',error_code=NULL,attempts=attempts+1,updated_at=clock_timestamp()
    WHERE task_id=job.task_id AND task_revision=job.task_revision;
    processed:=processed+1;
   EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS error_value=RETURNED_SQLSTATE;
    UPDATE farm.history_projection_tasks SET error_code=error_value,attempts=attempts+1,
     retry_at=clock_timestamp()+interval '30 seconds',updated_at=clock_timestamp() WHERE task_id=job.task_id;
    errors:=errors+1;
   END;
   -- Finish every already-validated event in this bounded batch. Stopping
   -- midway would repeatedly revalidate the remaining events on slow CPUs.
   EXIT WHEN processed+errors>=maximum;
  END LOOP;
  PERFORM farm._history_rebuild_keys(affected_keys,approved_contract);
  UPDATE farm.history_projection_tasks r SET phase='DONE',updated_at=clock_timestamp()
  WHERE r.organization_id=head.organization_id AND r.gateway_id=head.gateway_id AND r.kind IN('RANGE','BOOTSTRAP')
   AND r.phase='ENQUEUED' AND NOT EXISTS(SELECT 1 FROM farm.history_projection_tasks e
    WHERE e.organization_id=r.organization_id AND e.gateway_id=r.gateway_id AND e.kind='EVENT' AND e.phase<>'DONE'
     AND e.since_ms>=r.since_ms AND e.since_ms<r.until_ms);
  GET DIAGNOSTICS changed=ROW_COUNT;advanced:=advanced+changed;
  UPDATE farm.history_projection_heads SET updated_at=clock_timestamp()
  WHERE organization_id=head.organization_id AND gateway_id=head.gateway_id;
  EXIT WHEN processed+errors>=maximum OR queued>0 OR advanced>0 OR clock_timestamp()-started>=interval '250 milliseconds';
 END LOOP;
 IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION 'HUAI_REASON:HISTORY_CONTRACT_CHANGED'; END IF;
 PERFORM set_config('farm.organization_id',coalesce(old_company,''),true);PERFORM set_config('farm.actor_id',coalesce(old_actor,''),true);
 PERFORM set_config('farm.admin_id',coalesce(old_admin,''),true);
 RETURN jsonb_build_object('state',CASE WHEN processed+queued+errors+advanced=0 THEN 'IDLE' ELSE 'READY' END,
  'processed',processed,'queued',queued,'errors',errors,'advanced',advanced,'contract_hash',approved_contract);
END $$;
ALTER FUNCTION farm.history_process_batch(integer) OWNER TO huahai_history_write_owner;
REVOKE ALL ON FUNCTION farm.history_process_batch(integer) FROM PUBLIC,huahai_farm_runtime,huahai_admin_login;
GRANT EXECUTE ON FUNCTION farm.history_process_batch(integer) TO huahai_history_indexer;

CREATE INDEX history_configuration_station_lookup ON iot.sensor_configuration_versions(station_id,gateway_id);

CREATE FUNCTION farm._history_unit_gateways(selected_unit uuid,selected_since bigint,selected_until bigint)
RETURNS SETOF uuid LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH target AS MATERIALIZED(SELECT * FROM farm.production_units
  WHERE unit_id=selected_unit AND organization_id=farm.company()), candidates AS(
  SELECT v.gateway_id FROM target u JOIN iot.sensor_configuration_versions v ON v.station_id=u.station_id
  LEFT JOIN LATERAL(SELECT min(p.valid_from) first_actual FROM farm.gateway_deployment_periods p
   JOIN farm.collection_resources r ON r.organization_id=p.organization_id AND r.kind='GATEWAY'
    AND r.id=p.gateway_id AND r.timeline_version=p.version
   WHERE p.organization_id=u.organization_id AND p.gateway_id=v.gateway_id) legacy_bounds ON true
  WHERE legacy_bounds.first_actual IS NULL OR legacy_bounds.first_actual>to_timestamp(selected_since/1000.0)
  UNION
  SELECT p.gateway_id FROM target u JOIN farm.gateway_deployment_periods p
   ON p.organization_id=u.organization_id AND p.unit_id=u.unit_id
  JOIN farm.collection_resources r ON r.organization_id=p.organization_id AND r.kind='GATEWAY'
   AND r.id=p.gateway_id AND r.timeline_version=p.version
  WHERE p.valid_from<to_timestamp(selected_until/1000.0)
   AND (p.valid_until IS NULL OR p.valid_until>to_timestamp(selected_since/1000.0))
  UNION
  SELECT p.gateway_id FROM target u JOIN farm.gateway_pond_targets p
   ON p.organization_id=u.organization_id AND p.unit_id=u.unit_id
  LEFT JOIN LATERAL(SELECT min(d.valid_from) first_actual FROM farm.gateway_deployment_periods d
   JOIN farm.collection_resources r ON r.organization_id=d.organization_id AND r.kind='GATEWAY'
    AND r.id=d.gateway_id AND r.timeline_version=d.version WHERE d.gateway_id=p.gateway_id) bounds ON true
  WHERE greatest(p.recorded_at,to_timestamp(selected_since/1000.0))
   <least(bounds.first_actual,to_timestamp(selected_until/1000.0))
  UNION
  -- Keep old gateways after a correction/VOID moves the current metadata away.
  -- Otherwise a stale bucket could escape the pending-dirty coverage checks.
  SELECT b.gateway_id FROM target u JOIN farm.history_source_buckets b
   ON b.organization_id=u.organization_id AND b.unit_id=u.unit_id
  WHERE b.bucket_seconds=3600 AND b.bucket_index>=floor(selected_since::numeric/3600000)::bigint
   AND b.bucket_index<=floor((selected_until-1)::numeric/3600000)::bigint
 ) SELECT DISTINCT c.gateway_id FROM candidates c JOIN iot.gateways g USING(gateway_id)
 JOIN iot.stations s ON s.station_id=g.station_id AND s.organization_id=farm.company()
$$;
ALTER FUNCTION farm._history_unit_gateways(uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_unit_gateways(uuid,bigint,bigint) FROM PUBLIC;

CREATE FUNCTION farm._history_ready(selected_unit uuid,selected_since bigint,selected_until bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE gateways uuid[];pending uuid[];approved_contract text;missing boolean;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_since IS NULL OR selected_until IS NULL OR selected_since<0 OR selected_until>4102444800000
  OR selected_since>=selected_until OR selected_until-selected_since>2678400000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF NOT farm._history_contract_ok() THEN RETURN jsonb_build_object('state','CONTRACT_MISMATCH'); END IF;
 approved_contract:=farm._history_contract_hash();
 SELECT coalesce(array_agg(value),'{}'::uuid[]) INTO gateways
 FROM farm._history_unit_gateways(selected_unit,selected_since,selected_until) value;
 IF EXISTS(SELECT 1 FROM farm.history_projection_tasks t WHERE t.organization_id=farm.company()
  AND t.gateway_id=ANY(gateways) AND t.kind='RANGE' AND t.phase<>'DONE'
  AND t.since_ms<selected_until AND t.until_ms>selected_since) THEN
  RETURN jsonb_build_object('state','BUILDING','reason_code','HISTORY_INDEX_METADATA_DIRTY','contract_hash',approved_contract); END IF;
 WITH missing_hours AS MATERIALIZED(
  SELECT gateway,greatest(selected_since,hour_value*3600000) first_ms,
   least(selected_until,(hour_value+1)*3600000) last_ms FROM unnest(gateways) gateway
  CROSS JOIN generate_series(floor(selected_since::numeric/3600000)::bigint,
   floor((selected_until-1)::numeric/3600000)::bigint) hour_value
  LEFT JOIN farm.history_projection_coverage c ON c.organization_id=farm.company()
   AND c.gateway_id=gateway AND c.utc_hour_index=hour_value
  WHERE c.bootstrap_complete IS DISTINCT FROM true OR c.contract_hash IS DISTINCT FROM approved_contract
 ) SELECT EXISTS(SELECT 1 FROM missing_hours m CROSS JOIN LATERAL(
   SELECT 1 FROM iot.channel_ingest e JOIN iot.stations s USING(station_id)
   WHERE e.gateway_id=m.gateway AND s.organization_id=farm.company() AND e.state='STORED' AND e.stored_at IS NOT NULL
    AND e.observed_at_ms>=m.first_ms AND e.observed_at_ms<m.last_ms LIMIT 1 OFFSET 0
  ) actual_stored) INTO missing;
 IF missing THEN RETURN jsonb_build_object('state','BUILDING','reason_code','HISTORY_INDEX_MISSING_COVERAGE',
  'contract_hash',approved_contract); END IF;
 SELECT coalesce(array_agg(event_id),'{}'::uuid[]) INTO pending FROM(
  SELECT t.event_id FROM farm.history_projection_tasks t WHERE t.organization_id=farm.company()
   AND t.gateway_id=ANY(gateways) AND t.kind='EVENT' AND t.phase<>'DONE'
   AND t.since_ms>=selected_since AND t.since_ms<selected_until ORDER BY t.task_id LIMIT 33) candidates;
 IF cardinality(pending)>32 THEN RETURN jsonb_build_object('state','BUILDING','reason_code','HISTORY_INDEX_BACKLOG',
  'contract_hash',approved_contract); END IF;
 RETURN jsonb_build_object('state','READY','contract_hash',approved_contract,'gateways',gateways,'pending',pending);
END $$;
ALTER FUNCTION farm._history_ready(uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_ready(uuid,bigint,bigint) FROM PUBLIC;

CREATE FUNCTION farm.history_request_window(selected_unit uuid,selected_since bigint,selected_until bigint)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE gateway uuid;total integer:=0;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF selected_since IS NULL OR selected_until IS NULL OR selected_since<0 OR selected_until>4102444800000
  OR selected_since>=selected_until OR selected_until-selected_since>2678400000 THEN RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 IF NOT farm._history_contract_ok() THEN RETURN 0; END IF;
 FOR gateway IN SELECT value FROM farm._history_unit_gateways(selected_unit,selected_since,selected_until) value LOOP
  total:=total+farm._history_bootstrap_gateway(gateway,selected_since,selected_until);
 END LOOP;
 RETURN total;
END $$;
ALTER FUNCTION farm.history_request_window(uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.history_request_window(uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.history_request_window(uuid,bigint,bigint) TO huahai_farm_runtime;

CREATE FUNCTION farm._history_pending_projection(selected_unit uuid,selected_events uuid[])
RETURNS TABLE(event_id uuid,gateway_id uuid,observed_at_ms bigint,source_identity jsonb,source_key text,source_type text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE classified jsonb;
BEGIN
 FOR classified IN SELECT value FROM jsonb_each(farm._history_classify_batch(selected_events)) LOOP
  IF classified->>'state'='ERROR' THEN RAISE EXCEPTION 'HUAI_REASON:HISTORY_CANONICAL_RECHECK_FAILED'; END IF;
  IF classified->>'state'='RESOLVED' AND (classified->>'unit_id')::uuid=selected_unit THEN
   event_id:=(classified->>'event_id')::uuid;gateway_id:=(classified->>'gateway_id')::uuid;
   observed_at_ms:=(classified->>'observed_at_ms')::bigint;
   source_identity:=classified->'source_identity';
   source_key:=encode(public.digest(convert_to(source_identity::text,'UTF8'),'sha256'),'hex');
   source_type:=classified->>'source_type';RETURN NEXT;
  END IF;
 END LOOP;
END $$;
ALTER FUNCTION farm._history_pending_projection(uuid,uuid[]) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_pending_projection(uuid,uuid[]) FROM PUBLIC;

CREATE FUNCTION farm._history_catalog_items(selected_unit uuid,selected_since bigint,selected_until bigint,
 selected_gateways uuid[],pending_events uuid[],approved_contract text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 WITH pending AS MATERIALIZED(
  SELECT t.gateway_id,t.since_ms FROM farm.history_projection_tasks t
  WHERE t.organization_id=farm.company() AND t.kind='EVENT' AND t.event_id=ANY(pending_events)
 ), changed_hours AS MATERIALIZED(
  SELECT DISTINCT gateway_id,floor(since_ms::numeric/3600000)::bigint bucket FROM pending
 ), changed_minutes AS MATERIALIZED(
  SELECT DISTINCT gateway_id,floor(since_ms::numeric/60000)::bigint bucket FROM pending
 ), fragments AS MATERIALIZED(
  SELECT b.source_key,b.source_identity,b.first_ms,b.last_ms,b.source_types FROM farm.history_source_buckets b
  WHERE b.organization_id=farm.company() AND b.unit_id=selected_unit AND b.gateway_id=ANY(selected_gateways)
   AND b.contract_hash=approved_contract AND b.bucket_seconds=3600
   AND b.bucket_index>=ceil(selected_since::numeric/3600000)::bigint
   AND b.bucket_index<floor(selected_until::numeric/3600000)::bigint
   AND NOT EXISTS(SELECT 1 FROM changed_hours c WHERE c.gateway_id=b.gateway_id AND c.bucket=b.bucket_index)
  UNION ALL
  SELECT b.source_key,b.source_identity,b.first_ms,b.last_ms,b.source_types FROM farm.history_source_buckets b
  WHERE b.organization_id=farm.company() AND b.unit_id=selected_unit AND b.gateway_id=ANY(selected_gateways)
   AND b.contract_hash=approved_contract AND b.bucket_seconds=60
   AND b.bucket_index>=ceil(selected_since::numeric/60000)::bigint
   AND b.bucket_index<floor(selected_until::numeric/60000)::bigint
   AND (b.bucket_index*60000<ceil(selected_since::numeric/3600000)::bigint*3600000
    OR b.bucket_index*60000>=floor(selected_until::numeric/3600000)::bigint*3600000
    OR EXISTS(SELECT 1 FROM changed_hours c WHERE c.gateway_id=b.gateway_id AND c.bucket=b.bucket_index/60))
   AND NOT EXISTS(SELECT 1 FROM changed_minutes c WHERE c.gateway_id=b.gateway_id AND c.bucket=b.bucket_index)
  UNION ALL
  SELECT e.source_key,e.source_identity,min(e.observed_at_ms),max(e.observed_at_ms),jsonb_agg(DISTINCT e.source_type)
  FROM(
   SELECT p.source_key,p.source_identity,p.observed_at_ms,p.source_type FROM farm.history_sample_projection p
   WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.gateway_id=ANY(selected_gateways)
    AND p.state='RESOLVED' AND p.contract_hash=approved_contract AND NOT(p.event_id=ANY(pending_events))
    AND p.observed_at_ms>=selected_since
    AND p.observed_at_ms<least(selected_until,ceil(selected_since::numeric/60000)::bigint*60000)
   UNION ALL
   SELECT p.source_key,p.source_identity,p.observed_at_ms,p.source_type FROM farm.history_sample_projection p
   WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.gateway_id=ANY(selected_gateways)
    AND p.state='RESOLVED' AND p.contract_hash=approved_contract AND NOT(p.event_id=ANY(pending_events))
    AND p.observed_at_ms>=greatest(selected_since,floor(selected_until::numeric/60000)::bigint*60000)
    AND p.observed_at_ms<selected_until
   UNION ALL
   SELECT p.source_key,p.source_identity,p.observed_at_ms,p.source_type FROM changed_minutes c
   CROSS JOIN LATERAL(SELECT p.* FROM farm.history_sample_projection p
    WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.gateway_id=c.gateway_id
     AND p.state='RESOLVED' AND p.contract_hash=approved_contract AND NOT(p.event_id=ANY(pending_events))
     AND p.observed_at_ms>=greatest(selected_since,c.bucket*60000)
     AND p.observed_at_ms<least(selected_until,(c.bucket+1)*60000)) p
   UNION ALL SELECT d.source_key,d.source_identity,d.observed_at_ms,d.source_type
   FROM farm._history_pending_projection(selected_unit,pending_events) d
   WHERE d.observed_at_ms>=selected_since AND d.observed_at_ms<selected_until
  ) e GROUP BY e.source_key,e.source_identity
 ), stats AS(
  SELECT source_key,source_identity,min(first_ms) first_ms,max(last_ms) last_ms
  FROM fragments GROUP BY source_key,source_identity
 ), types AS(
  SELECT source_key,jsonb_agg(DISTINCT value) source_types FROM fragments
  CROSS JOIN LATERAL jsonb_array_elements_text(source_types) value GROUP BY source_key
 ), labeled AS(
  SELECT jsonb_build_object('gateway_id',s.source_identity->>'gateway_id','channel_id',s.source_identity->>'channel_id',
   'point_id',s.source_identity->>'point_id','metric_code',(s.source_identity->>'metric_code')::integer,
   'unit',s.source_identity->>'unit','name',coalesce(m.name,'指标待核对'),'point_name',NULL,
   'physical_asset_id',s.source_identity->>'physical_asset_id','asset_id',s.source_identity->>'asset_id',
   'first_observed_at',to_timestamp(s.first_ms/1000.0),'last_observed_at',to_timestamp(s.last_ms/1000.0),
   'source_types',t.source_types,'read_only',true) item
  FROM stats s JOIN types t USING(source_key)
  LEFT JOIN iot.metric_definitions m ON m.code=(s.source_identity->>'metric_code')::integer
 ) SELECT coalesce(jsonb_agg(item ORDER BY item->>'gateway_id',item->>'channel_id',item->>'point_id',
  item->>'physical_asset_id',item->>'asset_id',item->>'unit'),'[]'::jsonb) FROM labeled
$$;
ALTER FUNCTION farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text) FROM PUBLIC;

CREATE FUNCTION farm.history_index_catalog(selected_unit uuid,selected_since bigint,selected_until bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE readiness jsonb;items jsonb;gateways uuid[];pending uuid[];
BEGIN
 readiness:=farm._history_ready(selected_unit,selected_since,selected_until);
 IF readiness->>'state'<>'READY' THEN RETURN jsonb_build_object('state',readiness->>'state','items','[]'::jsonb,
  'reason_code',readiness->>'reason_code','contract_hash',readiness->>'contract_hash'); END IF;
 SELECT coalesce(array_agg(value::uuid),'{}'::uuid[]) INTO gateways FROM jsonb_array_elements_text(readiness->'gateways') value;
 SELECT coalesce(array_agg(value::uuid),'{}'::uuid[]) INTO pending FROM jsonb_array_elements_text(readiness->'pending') value;
 BEGIN
  items:=farm._history_catalog_items(selected_unit,selected_since,selected_until,gateways,pending,readiness->>'contract_hash');
 EXCEPTION WHEN OTHERS THEN RETURN jsonb_build_object('state','STALE','items','[]'::jsonb,
  'reason_code','HISTORY_INDEX_RECHECK_FAILED','contract_hash',readiness->>'contract_hash'); END;
 IF jsonb_array_length(items)>1000 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_POND_CHANNEL_LIMIT'; END IF;
 RETURN jsonb_build_object('state','READY','items',items,'contract_hash',readiness->>'contract_hash');
END $$;
ALTER FUNCTION farm.history_index_catalog(uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.history_index_catalog(uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.history_index_catalog(uuid,bigint,bigint) TO huahai_farm_runtime;

CREATE FUNCTION farm.history_index_series(selected_unit uuid,selected_metric integer,selected_since bigint,selected_until bigint,
 latest_only boolean,selected_gateway uuid,selected_channel text,selected_point uuid,selected_physical uuid,
 selected_asset text,selected_buckets integer,selected_output_unit text,unregistered_source boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE readiness jsonb;gateways uuid[];pending uuid[];target uuid;identity_value jsonb;key_value text;
DECLARE choices jsonb;choice_count integer;picked_count integer;verified_count integer;result jsonb;
BEGIN
 IF selected_unit IS NULL OR NOT farm.can_read_unit(selected_unit) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF latest_only IS DISTINCT FROM false OR selected_buckets IS NULL OR selected_buckets NOT BETWEEN 1 AND 500
  OR (selected_asset IS NOT NULL AND length(selected_asset) NOT BETWEEN 1 AND 128)
  OR (selected_output_unit IS NOT NULL AND length(selected_output_unit)>64)
  OR unregistered_source IS NULL OR unregistered_source AND selected_physical IS NOT NULL
  OR selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$' THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;
 readiness:=farm._history_ready(selected_unit,selected_since,selected_until);
 IF readiness->>'state'<>'READY' THEN RETURN jsonb_build_object('state',readiness->>'state','items','[]'::jsonb,
  'reason_code',readiness->>'reason_code','contract_hash',readiness->>'contract_hash'); END IF;
 SELECT station_id INTO target FROM farm.production_units WHERE organization_id=farm.company() AND unit_id=selected_unit;
 SELECT coalesce(array_agg(value::uuid),'{}'::uuid[]) INTO gateways FROM jsonb_array_elements_text(readiness->'gateways') value;
 SELECT coalesce(array_agg(value::uuid),'{}'::uuid[]) INTO pending FROM jsonb_array_elements_text(readiness->'pending') value;
 BEGIN
  IF selected_gateway IS NOT NULL AND selected_channel IS NOT NULL AND selected_point IS NOT NULL
   AND selected_metric IS NOT NULL AND selected_asset IS NOT NULL AND selected_output_unit IS NOT NULL
   AND selected_output_unit<>'' AND (selected_physical IS NOT NULL OR unregistered_source) THEN
   identity_value:=jsonb_build_object('gateway_id',selected_gateway::text,'channel_id',selected_channel,
    'point_id',selected_point::text,'metric_code',selected_metric,'unit',selected_output_unit,
    'physical_asset_id',selected_physical::text,'asset_id',selected_asset);
  ELSE
   choices:=farm._history_catalog_items(selected_unit,selected_since,selected_until,gateways,pending,readiness->>'contract_hash');
   SELECT count(*),(jsonb_agg(farm._history_source_identity(jsonb_build_object('channel',value,
    'provenance',jsonb_build_object('physical_asset_id',value->'physical_asset_id')))))->0
   INTO choice_count,identity_value FROM jsonb_array_elements(choices) value
   WHERE (selected_gateway IS NULL OR value->>'gateway_id'=selected_gateway::text AND value->>'channel_id'=selected_channel)
    AND (selected_metric IS NULL OR (value->>'metric_code')::integer=selected_metric)
    AND (selected_point IS NULL OR value->>'point_id'=selected_point::text)
    AND (selected_physical IS NULL OR value->>'physical_asset_id'=selected_physical::text)
    AND (NOT unregistered_source OR value->>'physical_asset_id' IS NULL)
    AND (selected_asset IS NULL OR value->>'asset_id'=selected_asset)
    AND (selected_output_unit IS NULL OR coalesce(value->>'unit','')=selected_output_unit);
   IF choice_count>1 THEN RAISE EXCEPTION 'HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED'; END IF;
  END IF;
  IF identity_value IS NULL THEN RETURN jsonb_build_object('state','READY','items','[]'::jsonb,
   'contract_hash',readiness->>'contract_hash'); END IF;
  key_value:=encode(public.digest(convert_to(identity_value::text,'UTF8'),'sha256'),'hex');
  WITH delta AS MATERIALIZED(
   SELECT d.*,encode(public.digest(convert_to(e.frozen::text,'UTF8'),'sha256'),'hex') source_frozen_hash
   FROM farm._history_pending_projection(selected_unit,pending) d JOIN iot.channel_ingest e ON e.event_id=d.event_id
   WHERE d.source_key=key_value AND d.source_identity=identity_value
    AND d.observed_at_ms>=selected_since AND d.observed_at_ms<selected_until
  ), picked AS MATERIALIZED(
   SELECT best.event_id,best.observed_at_ms,best.source_frozen_hash FROM generate_series(0,selected_buckets-1) bucket
   CROSS JOIN LATERAL(
    SELECT candidate.event_id,candidate.observed_at_ms,candidate.source_frozen_hash FROM(
     (SELECT p.event_id,p.observed_at_ms,p.frozen_hash source_frozen_hash FROM farm.history_sample_projection p
      WHERE p.organization_id=farm.company() AND p.unit_id=selected_unit AND p.state='RESOLVED'
       AND p.gateway_id=ANY(gateways) AND p.contract_hash=readiness->>'contract_hash'
       AND p.source_key=key_value AND p.source_identity=identity_value AND NOT(p.event_id=ANY(pending))
       AND p.observed_at_ms>=ceil(selected_since::numeric+bucket*(selected_until-selected_since)::numeric/selected_buckets)::bigint
       AND p.observed_at_ms<ceil(selected_since::numeric+(bucket+1)*(selected_until-selected_since)::numeric/selected_buckets)::bigint
      ORDER BY p.observed_at_ms DESC,p.event_id DESC LIMIT 1)
     UNION ALL
     (SELECT d.event_id,d.observed_at_ms,d.source_frozen_hash FROM delta d
      WHERE d.observed_at_ms>=ceil(selected_since::numeric+bucket*(selected_until-selected_since)::numeric/selected_buckets)::bigint
       AND d.observed_at_ms<ceil(selected_since::numeric+(bucket+1)*(selected_until-selected_since)::numeric/selected_buckets)::bigint
      ORDER BY d.observed_at_ms DESC,d.event_id DESC LIMIT 1)
    ) candidate ORDER BY candidate.observed_at_ms DESC,candidate.event_id DESC LIMIT 1
   ) best
  ), selected AS MATERIALIZED(
   SELECT array_agg(p.event_id) event_ids,min(p.observed_at_ms) first_ms,max(p.observed_at_ms) last_ms
   FROM picked p HAVING count(*)>0
  ), canonical AS MATERIALIZED(
   SELECT r.* FROM selected s CROSS JOIN LATERAL farm._history_selected_rows(selected_unit,s.first_ms,s.last_ms+1,false,
    (identity_value->>'gateway_id')::uuid,identity_value->>'channel_id',(identity_value->>'metric_code')::integer,s.event_ids) r
  ), verified AS MATERIALIZED(
   SELECT p.event_id,p.observed_at_ms,to_jsonb(r) row_value,r.provenance
   FROM picked p JOIN canonical r ON r.event_id=p.event_id
   JOIN iot.channel_ingest e ON e.event_id=p.event_id
   WHERE e.state='STORED' AND e.stored_at IS NOT NULL
    AND encode(public.digest(convert_to(e.frozen::text,'UTF8'),'sha256'),'hex')=p.source_frozen_hash
    AND farm._history_source_identity(to_jsonb(r))=identity_value
  ), projected AS(
   SELECT farm.collection_telemetry_item(target,v.row_value)||jsonb_build_object('collection_provenance',v.provenance,
    'unit_id',selected_unit,'physical_asset_id',v.provenance->'physical_asset_id','read_only',true) item,
    v.event_id,v.observed_at_ms FROM verified v
  ) SELECT (SELECT count(*) FROM picked),count(*),coalesce(jsonb_agg(item ORDER BY observed_at_ms,event_id),'[]'::jsonb)
   INTO picked_count,verified_count,result FROM projected;
  IF picked_count<>verified_count THEN RETURN jsonb_build_object('state','STALE','items','[]'::jsonb,
   'reason_code','HISTORY_INDEX_RECHECK_FAILED','contract_hash',readiness->>'contract_hash'); END IF;
 EXCEPTION WHEN raise_exception THEN
  IF SQLERRM LIKE '%HUAI_REASON:SCREEN_SOURCE_IDENTITY_REQUIRED%' THEN RAISE; END IF;
  RETURN jsonb_build_object('state','STALE','items','[]'::jsonb,'reason_code','HISTORY_INDEX_RECHECK_FAILED',
   'contract_hash',readiness->>'contract_hash');
 WHEN OTHERS THEN RETURN jsonb_build_object('state','STALE','items','[]'::jsonb,
  'reason_code','HISTORY_INDEX_RECHECK_FAILED','contract_hash',readiness->>'contract_hash');
 END;
 RETURN jsonb_build_object('state','READY','items',result,'contract_hash',readiness->>'contract_hash');
END $$;
ALTER FUNCTION farm.history_index_series(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)
 OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.history_index_series(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)
 FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.history_index_series(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)
 TO huahai_farm_runtime;

-- WIP fragment for 149, appended after core helpers and before final contract registration.
-- No raw scan, source mutation, actor fabrication, or collector resolver call.
DO $metadata_dependencies$
BEGIN
 IF to_regprocedure('farm._history_dirty_known_input(uuid,uuid,bigint,bigint,text,jsonb)') IS NULL
  OR to_regprocedure('farm._history_enqueue_event(uuid,uuid,uuid,bigint,jsonb)') IS NULL THEN
  RAISE EXCEPTION '149 metadata dependencies are incomplete'; END IF;
END $metadata_dependencies$;

CREATE FUNCTION farm._history_metadata_points(selected_gateway uuid,selected_revision bigint,
 selected_station uuid,selected_node text) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT coalesce(array_agg(DISTINCT d->>'point_id' ORDER BY d->>'point_id'),'{}'::text[])
 FROM iot.sensor_configuration_versions v
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 WHERE v.gateway_id=selected_gateway AND v.revision=selected_revision
 AND v.station_id=selected_station AND v.node_id=selected_node
$$;

CREATE FUNCTION farm._history_metadata_first_actual(selected_gateway uuid) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT CASE WHEN min(p.valid_from) IS NOT NULL THEN greatest(0::numeric,least(4102444800000::numeric,ceil(extract(epoch FROM min(p.valid_from))*1000)))::bigint END
 FROM farm.gateway_deployment_periods p JOIN farm.collection_resources r
 ON r.kind='GATEWAY' AND r.id=p.gateway_id AND r.timeline_version=p.version
 WHERE p.gateway_id=selected_gateway
$$;

CREATE FUNCTION farm._history_metadata_point_gateways(company uuid,selected_point text)
RETURNS TABLE(gateway_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT DISTINCT v.gateway_id FROM iot.sensor_configuration_versions v
 JOIN iot.stations s ON s.station_id=v.station_id AND s.organization_id=company
 CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
 WHERE d->>'point_id'=selected_point
 UNION SELECT c.gateway_id FROM farm.sensor_channel_instances c
 WHERE c.organization_id=company AND c.point_id=selected_point
$$;

CREATE FUNCTION farm._history_metadata_state_points(company uuid,selected_gateway uuid,
 old_points text[],new_points text[],why text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE binding record;first_actual bigint;left_ms bigint;right_ms bigint;
DECLARE previous_company text:=current_setting('farm.organization_id',true);
BEGIN
 IF old_points IS NOT DISTINCT FROM new_points THEN RETURN; END IF;
 PERFORM set_config('farm.organization_id',company::text,true);
 IF EXISTS(SELECT 1 FROM farm.gateway_pond_targets WHERE gateway_id=selected_gateway) THEN
  PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);RETURN; END IF;
 first_actual:=coalesce(farm._history_metadata_first_actual(selected_gateway),4102444800000);
 -- The no-plan fallback requires bindings for every point. Include both sets,
 -- including unchanged points: removing an unbound point can make the rest unique.
 FOR binding IN SELECT DISTINCT b.valid_from,b.valid_until FROM farm.unit_point_bindings b
 WHERE b.organization_id=company AND b.point_id::text=ANY(old_points||new_points) LOOP
  left_ms:=greatest(0::numeric,ceil(extract(epoch FROM binding.valid_from)*1000))::bigint;
  right_ms:=least(first_actual::numeric,coalesce(ceil(extract(epoch FROM binding.valid_until)*1000),4102444800000))::bigint;
  IF left_ms<right_ms THEN
   PERFORM farm._history_dirty_known_input(company,selected_gateway,left_ms,right_ms,why,'{}');
  END IF;
 END LOOP;
 PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);
END $$;

CREATE FUNCTION farm._history_metadata_configuration() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE company uuid;selected_gateway uuid;gateway iot.gateways%ROWTYPE;selected_revision bigint;old_revision bigint;
DECLARE old_points text[];new_points text[];
BEGIN
 selected_gateway:=coalesce(to_jsonb(NEW)->>'gateway_id',to_jsonb(OLD)->>'gateway_id')::uuid;
 SELECT * INTO gateway FROM iot.gateways WHERE gateway_id=selected_gateway;
 SELECT organization_id INTO company FROM iot.stations WHERE station_id=gateway.station_id;
 IF company IS NULL THEN RETURN CASE WHEN TG_OP='DELETE' THEN OLD ELSE NEW END; END IF;
 IF TG_TABLE_NAME='sensor_configuration_versions' THEN
  PERFORM farm._history_dirty_known_input(company,selected_gateway,0,4102444800000,'CONFIGURATION_ARCHIVE',
   jsonb_build_object('config_from',NEW.revision,'config_to',NEW.revision));
  SELECT coalesce(reported_revision,desired_revision) INTO selected_revision
  FROM iot.sensor_configuration_state WHERE gateway_id=selected_gateway;
  IF selected_revision=NEW.revision THEN
   PERFORM farm._history_metadata_state_points(company,selected_gateway,'{}',
    farm._history_metadata_points(selected_gateway,NEW.revision,gateway.station_id,gateway.node_id),'CONFIGURATION_CURRENT_POINTS');
  END IF;
 ELSE
  selected_revision:=coalesce(NEW.reported_revision,NEW.desired_revision);
  IF TG_OP IN('UPDATE','DELETE') THEN old_revision:=coalesce(OLD.reported_revision,OLD.desired_revision); END IF;
  IF old_revision IS NOT DISTINCT FROM selected_revision THEN RETURN NEW; END IF;
  old_points:=farm._history_metadata_points(selected_gateway,old_revision,gateway.station_id,gateway.node_id);
  new_points:=farm._history_metadata_points(selected_gateway,selected_revision,gateway.station_id,gateway.node_id);
  PERFORM farm._history_metadata_state_points(company,selected_gateway,old_points,new_points,'CONFIGURATION_CURRENT_POINTS');
 END IF;
 RETURN CASE WHEN TG_OP='DELETE' THEN OLD ELSE NEW END;
END $$;

CREATE FUNCTION farm._history_metadata_asset() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE selected_gateway uuid;company uuid;left_ms bigint;right_ms bigint;config_created timestamptz;first_install timestamptz;
BEGIN
 selected_gateway:=coalesce(to_jsonb(NEW)->>'origin_gateway_id',to_jsonb(NEW)->>'gateway_id')::uuid;
 SELECT s.organization_id INTO company FROM iot.gateways g JOIN iot.stations s USING(station_id)
 WHERE g.gateway_id=selected_gateway;
 IF company IS DISTINCT FROM NEW.organization_id THEN RETURN NEW; END IF;
 IF TG_TABLE_NAME='sensor_channel_instances' THEN
  PERFORM farm._history_dirty_known_input(company,selected_gateway,0,4102444800000,'CHANNEL_INSTANCE',
   jsonb_build_object('config_from',NEW.config_revision,'channel_id',NEW.channel_id,'binding_revision',NEW.binding_revision::text));
 ELSIF TG_TABLE_NAME='physical_sensor_assets' THEN
  PERFORM farm._history_dirty_known_input(company,selected_gateway,0,4102444800000,'PHYSICAL_ASSET',
   jsonb_build_object('asset_id',NEW.origin_technical_asset_id));
 ELSIF TG_TABLE_NAME='gateway_pond_targets' THEN
  -- Inserting a plan also removes the old no-plan fallback before recorded_at.
  right_ms:=coalesce(farm._history_metadata_first_actual(selected_gateway),4102444800000);
  IF right_ms>0 THEN PERFORM farm._history_dirty_known_input(company,selected_gateway,0,right_ms,'GATEWAY_PLAN','{}'); END IF;
 ELSE
  SELECT created_at INTO config_created FROM iot.sensor_configuration_versions
  WHERE gateway_id=selected_gateway AND revision=NEW.config_revision;
  left_ms:=greatest(0::numeric,ceil(extract(epoch FROM greatest(NEW.recorded_at,config_created))*1000))::bigint;
  SELECT min(p.valid_from) INTO first_install FROM farm.sensor_installation_periods p JOIN farm.collection_resources r
  ON r.kind='SENSOR' AND r.id=p.physical_asset_id AND r.timeline_version=p.version WHERE p.physical_asset_id=NEW.physical_asset_id;
  right_ms:=least(4102444800000::numeric,coalesce(ceil(extract(epoch FROM first_install)*1000),4102444800000))::bigint;
  IF left_ms<right_ms THEN PERFORM farm._history_dirty_known_input(company,selected_gateway,left_ms,right_ms,'SENSOR_CONFIG_PLAN',
   jsonb_build_object('config_from',NEW.config_revision,'config_to',NEW.config_revision,'asset_id',NEW.technical_asset_id)); END IF;
 END IF;
 RETURN NEW;
END $$;

CREATE FUNCTION farm._history_metadata_point_binding() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE value jsonb;gateway record;left_ms bigint;right_ms bigint;company uuid;first_actual bigint;
BEGIN
 IF TG_OP='UPDATE' AND (OLD.organization_id,OLD.station_id,OLD.unit_id,OLD.point_id,OLD.valid_from,OLD.valid_until) IS NOT DISTINCT FROM
  (NEW.organization_id,NEW.station_id,NEW.unit_id,NEW.point_id,NEW.valid_from,NEW.valid_until) THEN RETURN NEW; END IF;
 FOR value IN SELECT DISTINCT item FROM jsonb_array_elements(
  CASE WHEN TG_OP='INSERT' THEN jsonb_build_array(to_jsonb(NEW))
   WHEN TG_OP='DELETE' THEN jsonb_build_array(to_jsonb(OLD)) ELSE jsonb_build_array(to_jsonb(OLD),to_jsonb(NEW)) END) item LOOP
  company:=(value->>'organization_id')::uuid;
  left_ms:=greatest(0::numeric,ceil(extract(epoch FROM (value->>'valid_from')::timestamptz)*1000))::bigint;
  right_ms:=least(4102444800000::numeric,coalesce(ceil(extract(epoch FROM (value->>'valid_until')::timestamptz)*1000),4102444800000))::bigint;
  FOR gateway IN SELECT * FROM farm._history_metadata_point_gateways(company,value->>'point_id') LOOP
   first_actual:=coalesce(farm._history_metadata_first_actual(gateway.gateway_id),4102444800000);
   IF left_ms<least(right_ms,first_actual) THEN
    PERFORM farm._history_dirty_known_input(company,gateway.gateway_id,left_ms,least(right_ms,first_actual),'POINT_BINDING','{}');
   END IF;
  END LOOP;
 END LOOP;
 RETURN CASE WHEN TG_OP='DELETE' THEN OLD ELSE NEW END;
END $$;

CREATE FUNCTION farm._history_metadata_legacy_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE source iot.channel_ingest%ROWTYPE;company uuid;
BEGIN
 IF NEW.kind<>'CHANNEL_EVENT' OR NEW.resource_id !~ '^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$' THEN RETURN NEW; END IF;
 -- One immutable source PK lookup, never a raw range scan or caller-supplied company.
 SELECT * INTO source FROM iot.channel_ingest WHERE event_id=NEW.resource_id::uuid;
 SELECT organization_id INTO company FROM iot.stations WHERE station_id=source.station_id;
 IF source.event_id IS NOT NULL AND company=NEW.organization_id THEN
  PERFORM farm._history_enqueue_event(company,source.gateway_id,source.event_id,source.observed_at_ms,
   farm._history_input_descriptor(source.frozen));
 END IF;
 RETURN NEW;
END $$;

CREATE FUNCTION farm._history_metadata_station_windows(company uuid,selected_station uuid)
RETURNS TABLE(gateway_id uuid,since_ms bigint,until_ms bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
 SELECT p.gateway_id,greatest(0::numeric,ceil(extract(epoch FROM p.valid_from)*1000))::bigint,
  least(4102444800000::numeric,coalesce(ceil(extract(epoch FROM p.valid_until)*1000),4102444800000))::bigint
 FROM farm.gateway_deployment_periods p JOIN farm.collection_resources r
 ON r.kind='GATEWAY' AND r.id=p.gateway_id AND r.timeline_version=p.version
 WHERE p.organization_id=company AND p.station_id=selected_station
 UNION SELECT p.gateway_id,greatest(0::numeric,ceil(extract(epoch FROM p.recorded_at)*1000))::bigint,
  coalesce(farm._history_metadata_first_actual(p.gateway_id),4102444800000)
 FROM farm.gateway_pond_targets p WHERE p.organization_id=company AND p.station_id=selected_station
 UNION SELECT g.gateway_id,greatest(0::numeric,ceil(extract(epoch FROM b.valid_from)*1000))::bigint,
  least(coalesce(farm._history_metadata_first_actual(g.gateway_id),4102444800000)::numeric,
    coalesce(ceil(extract(epoch FROM b.valid_until)*1000),4102444800000))::bigint
 FROM farm.unit_point_bindings b CROSS JOIN LATERAL farm._history_metadata_point_gateways(company,b.point_id::text) g
 WHERE b.organization_id=company AND b.station_id=selected_station
 UNION SELECT b.gateway_id,min(b.first_ms),max(b.last_ms)+1
 FROM farm.history_source_buckets b JOIN farm.production_units u
 ON u.organization_id=b.organization_id AND u.unit_id=b.unit_id
 WHERE b.organization_id=company AND u.station_id=selected_station AND b.bucket_seconds=3600
 GROUP BY b.gateway_id
 UNION SELECT (i.original_identity->>'gateway_id')::uuid,(i.original_identity->>'observed_at_ms')::bigint,
  (i.original_identity->>'observed_at_ms')::bigint+1
 FROM farm.legacy_pond_import_items i WHERE i.organization_id=company AND i.station_id=selected_station
 AND i.kind='CHANNEL_EVENT' AND i.original_identity->>'gateway_id' ~ '^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$'
 AND i.original_identity->>'observed_at_ms' ~ '^[0-9]{1,13}$'
$$;

CREATE FUNCTION farm._history_metadata_status() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE gateway record;company uuid;new_company uuid;selected_revision bigint;old_points text[];new_points text[];
DECLARE previous_company text:=current_setting('farm.organization_id',true);
BEGIN
 IF TG_TABLE_NAME='gateways' THEN
  IF (OLD.node_id,OLD.station_id) IS NOT DISTINCT FROM (NEW.node_id,NEW.station_id) THEN RETURN NEW; END IF;
  SELECT coalesce(reported_revision,desired_revision) INTO selected_revision
  FROM iot.sensor_configuration_state WHERE gateway_id=NEW.gateway_id;
  SELECT organization_id INTO company FROM iot.stations WHERE station_id=OLD.station_id;
  old_points:=farm._history_metadata_points(NEW.gateway_id,selected_revision,OLD.station_id,OLD.node_id);
  new_points:=farm._history_metadata_points(NEW.gateway_id,selected_revision,NEW.station_id,NEW.node_id);
  PERFORM farm._history_metadata_state_points(company,NEW.gateway_id,old_points,new_points,'GATEWAY_TECHNICAL_IDENTITY');
  SELECT organization_id INTO new_company FROM iot.stations WHERE station_id=NEW.station_id;
  IF company IS DISTINCT FROM new_company THEN
   PERFORM farm._history_dirty_known_input(company,NEW.gateway_id,0,4102444800000,'GATEWAY_TECHNICAL_COMPANY','{}');
   PERFORM farm._history_dirty_known_input(new_company,NEW.gateway_id,0,4102444800000,'GATEWAY_TECHNICAL_COMPANY','{}');
  END IF;
  RETURN NEW;
 END IF;
 IF (OLD.status='ACTIVE') IS NOT DISTINCT FROM (NEW.status='ACTIVE') THEN RETURN NEW; END IF;
 PERFORM set_config('farm.organization_id',NEW.organization_id::text,true);
 IF TG_TABLE_NAME='organizations' THEN
  FOR gateway IN SELECT gateway_id FROM farm.history_projection_heads WHERE organization_id=NEW.organization_id LOOP
   PERFORM farm._history_dirty_known_input(NEW.organization_id,gateway.gateway_id,0,4102444800000,'ORGANIZATION_ACTIVE','{}');
  END LOOP;
 ELSE
  FOR gateway IN SELECT DISTINCT * FROM farm._history_metadata_station_windows(NEW.organization_id,NEW.station_id)
   WHERE since_ms<until_ms ORDER BY gateway_id,since_ms,until_ms LOOP
   PERFORM farm._history_dirty_known_input(NEW.organization_id,gateway.gateway_id,gateway.since_ms,gateway.until_ms,'STATION_ACTIVE','{}');
  END LOOP;
 END IF;
 PERFORM set_config('farm.organization_id',coalesce(previous_company,''),true);
 RETURN NEW;
END $$;

DO $metadata_acl$
DECLARE signature text;
BEGIN
 FOREACH signature IN ARRAY ARRAY[
  'farm._history_metadata_points(uuid,bigint,uuid,text)',
  'farm._history_metadata_first_actual(uuid)',
  'farm._history_metadata_point_gateways(uuid,text)',
  'farm._history_metadata_state_points(uuid,uuid,text[],text[],text)',
  'farm._history_metadata_configuration()', 'farm._history_metadata_asset()',
  'farm._history_metadata_point_binding()', 'farm._history_metadata_legacy_event()',
  'farm._history_metadata_station_windows(uuid,uuid)', 'farm._history_metadata_status()'] LOOP
  EXECUTE format('ALTER FUNCTION %s OWNER TO huahai_farm_iot_read_owner',signature);
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC,huahai_farm_runtime,huahai_admin_login,huahai_history_indexer',signature);
 END LOOP;
END $metadata_acl$;

CREATE TRIGGER history_metadata_configuration AFTER INSERT ON iot.sensor_configuration_versions
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_configuration();
CREATE TRIGGER history_metadata_configuration AFTER INSERT OR UPDATE OF reported_revision,desired_revision OR DELETE ON iot.sensor_configuration_state
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_configuration();
CREATE TRIGGER history_metadata_asset AFTER INSERT ON farm.physical_sensor_assets
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_asset();
CREATE TRIGGER history_metadata_channel AFTER INSERT ON farm.sensor_channel_instances
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_asset();
CREATE TRIGGER history_metadata_gateway_plan AFTER INSERT ON farm.gateway_pond_targets
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_asset();
CREATE TRIGGER history_metadata_sensor_plan AFTER INSERT ON farm.sensor_config_pond_targets
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_asset();
CREATE TRIGGER history_metadata_point_binding AFTER INSERT OR UPDATE OR DELETE ON farm.unit_point_bindings
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_point_binding();
CREATE TRIGGER history_metadata_legacy_event AFTER INSERT ON farm.legacy_pond_import_items
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_legacy_event();
CREATE TRIGGER history_metadata_active AFTER UPDATE OF status ON iot.organizations
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_status();
CREATE TRIGGER history_metadata_active AFTER UPDATE OF status ON iot.stations
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_status();
CREATE TRIGGER history_metadata_identity AFTER UPDATE OF station_id,node_id ON iot.gateways
 FOR EACH ROW EXECUTE FUNCTION farm._history_metadata_status();

CREATE TRIGGER history_stored_outbox AFTER INSERT OR UPDATE OF state,stored_at ON iot.channel_ingest
 FOR EACH ROW EXECUTE FUNCTION farm._history_stored_outbox();
CREATE TRIGGER history_collection_dirty AFTER INSERT ON farm.collection_changes
 FOR EACH ROW EXECUTE FUNCTION farm._history_collection_dirty();

-- Fixed signatures/attributes approved by the offline installer rehearsal.
INSERT INTO farm.history_projection_contract(version,signature,expected_fingerprint) VALUES
 ('history-v1-149','farm._history_bootstrap_gateway(uuid,bigint,bigint)','17393d795826d1295f670e5de04bcf4d'),
 ('history-v1-149','farm._history_canonical_rows(uuid,bigint,bigint,boolean,uuid,text,integer)','56f45b7034baf1233c9a72f0739ec15f'),
 ('history-v1-149','farm._history_catalog_items(uuid,bigint,bigint,uuid[],uuid[],text)','b252dac4bd294d7c0acd48130d71de68'),
 ('history-v1-149','farm._history_classify_batch(uuid[])','dad3b2ed113463e9cb7f50f05a0b16e6'),
 ('history-v1-149','farm._history_classify_event(uuid)','820b5b9db25c97ac467ba881d7ac046c'),
 ('history-v1-149','farm._history_collection_dirty()','4d6f89a0498f8e31ff63c0d96a63169b'),
 ('history-v1-149','farm._history_contract_entry_fingerprint(text)','d4af6587a840da8cbd858fdb120c5750'),
 ('history-v1-149','farm._history_contract_hash()','709af381dc07b00fa4ae1cfc39b6285c'),
 ('history-v1-149','farm._history_contract_ok()','537dd86910f28129bafdc353ee28f98d'),
 ('history-v1-149','farm._history_dirty_known_input(uuid,uuid,bigint,bigint,text,jsonb)','d85a3739cc22c2aff0633aac2605b09d'),
 ('history-v1-149','farm._history_dirty_range(uuid,uuid,bigint,bigint,text)','f7051bd1b237b0ebdc0105007387cd36'),
 ('history-v1-149','farm._history_discovery_page(uuid,uuid,bigint,bigint,bigint,uuid,integer)','2ff6207473a82c90001f3de36ee0a9ba'),
 ('history-v1-149','farm._history_enqueue_event(uuid,uuid,uuid,bigint,jsonb)','96ba5bf88191332d2f79dfbb871fd148'),
 ('history-v1-149','farm._history_event_inputs(uuid)','65aa720307df78629c587e9806e86952'),
 ('history-v1-149','farm._history_function_fingerprint(text)','e79d1aca866766918098c399fce694d4'),
 ('history-v1-149','farm._history_gateway_company(uuid)','2ae36e8b7debb6eaf9fa69eb93d25c70'),
 ('history-v1-149','farm._history_input_descriptor(jsonb)','b3cd105a90349c7ccfa0bad0c6b12357'),
 ('history-v1-149','farm._history_legacy_target(uuid,text,text)','02e6073d4acf58b6f9e9fe3e62be0089'),
 ('history-v1-149','farm._history_metadata_asset()','6d27213d550138cdb77f6ef45aa6afac'),
 ('history-v1-149','farm._history_metadata_configuration()','351b51281e845719259c2bb742b6f5ba'),
 ('history-v1-149','farm._history_metadata_first_actual(uuid)','c815adc408173df176318f9dd259894c'),
 ('history-v1-149','farm._history_metadata_legacy_event()','3ae670f0282616ddf25d3edf1bad18ba'),
 ('history-v1-149','farm._history_metadata_point_binding()','6e1f548bdd44dc36e75e762de038d626'),
 ('history-v1-149','farm._history_metadata_point_gateways(uuid,text)','69af194abcc277e0f641f2e4e4185033'),
 ('history-v1-149','farm._history_metadata_points(uuid,bigint,uuid,text)','906d5539b2498b743a875c77005b7003'),
 ('history-v1-149','farm._history_metadata_state_points(uuid,uuid,text[],text[],text)','0ef19039c1035cdf31d723b79f69db30'),
 ('history-v1-149','farm._history_metadata_station_windows(uuid,uuid)','ca4152c0f4e83e07ed44c43f8e596df0'),
 ('history-v1-149','farm._history_metadata_status()','91a4cf6d231438e8f486291f386ff6f5'),
 ('history-v1-149','farm._history_pending_projection(uuid,uuid[])','8c5f242ee801a2a8bf177f648627e44f'),
 ('history-v1-149','farm._history_period_key(text,jsonb)','500f4c177ab85f1fdf987827e7f0a129'),
 ('history-v1-149','farm._history_publish_event(jsonb,bigint,text)','e370335973f687d90a07a23e5a3c793a'),
 ('history-v1-149','farm._history_raw_bounds(uuid)','bcea809f8521371b03baabe9b0f10cc8'),
 ('history-v1-149','farm._history_raw_page(uuid,bigint,bigint,bigint,uuid,integer)','47a31ab320d2bad3fa71f80e306013a8'),
 ('history-v1-149','farm._history_ready(uuid,bigint,bigint)','5bedb203943f1d01ebd9a418392b0758'),
 ('history-v1-149','farm._history_rebuild_bucket(uuid,uuid,uuid,text,bigint,integer,text)','8cf8b4db0b6edfca707ff51777bad0a8'),
 ('history-v1-149','farm._history_rebuild_keys(jsonb,text)','33a929981e88034aa12e38b7c93c9df9'),
 ('history-v1-149','farm._history_selected_collection_rows(uuid,uuid,bigint,bigint,boolean,uuid,text,integer,uuid[])','83173c31ea175cd7402deec1763671d6'),
 ('history-v1-149','farm._history_selected_rows(uuid,bigint,bigint,boolean,uuid,text,integer,uuid[])','76e1d12650efe575f267179eb64c1d48'),
 ('history-v1-149','farm._history_source_identity(jsonb)','fc55b1de7f38f7dc6abc1458a2e7a705'),
 ('history-v1-149','farm._history_stored_outbox()','c0bc0b61f9abc9a939b6160c9971e8c5'),
 ('history-v1-149','farm._history_unit_gateways(uuid,bigint,bigint)','e27217e28f564dcb40212074275203f8'),
 ('history-v1-149','farm.history_index_catalog(uuid,bigint,bigint)','e146939b69e5f33d92d1ea2001ff9e5d'),
 ('history-v1-149','farm.history_index_series(uuid,integer,bigint,bigint,boolean,uuid,text,uuid,uuid,text,integer,text,boolean)','824a655919565865fc12528ca52d4cc9'),
 ('history-v1-149','farm.history_process_batch(integer)','12eacbc7a6ed3f84643851265527b236'),
 ('history-v1-149','farm.history_request_window(uuid,bigint,bigint)','9eb3f8a36c67776fced04afdbbc57d02'),
 ('history-v1-149','trigger:farm.collection_changes.history_collection_dirty','d12bfb4196049cf8ebde4513a02b6a8d'),
 ('history-v1-149','trigger:farm.gateway_pond_targets.history_metadata_gateway_plan','3aae4683c7226bc3be9921d739e5eb9f'),
 ('history-v1-149','trigger:farm.legacy_pond_import_items.history_metadata_legacy_event','bcde0219150e8b29bc924f4cf8672ae6'),
 ('history-v1-149','trigger:farm.physical_sensor_assets.history_metadata_asset','a17f99943937d9229e5859d01ad97a6c'),
 ('history-v1-149','trigger:farm.sensor_channel_instances.history_metadata_channel','89484a42961a3d3f92d131336b5a21d0'),
 ('history-v1-149','trigger:farm.sensor_config_pond_targets.history_metadata_sensor_plan','9ae5f383b86adf0a8897e787733a2500'),
 ('history-v1-149','trigger:farm.unit_point_bindings.history_metadata_point_binding','0250c735ed85649f65ad2034ada481fa'),
 ('history-v1-149','trigger:iot.channel_ingest.history_stored_outbox','59f539eeb1f66aff9e0249dd02926633'),
 ('history-v1-149','trigger:iot.gateways.history_metadata_identity','f95d156bbe11e2d2b6aabe245d00a263'),
 ('history-v1-149','trigger:iot.organizations.history_metadata_active','3837c7f2592e2019182771d8e0f6a7ae'),
 ('history-v1-149','trigger:iot.sensor_configuration_state.history_metadata_configuration','4e3eb11e321adda71bacb072100eb412'),
 ('history-v1-149','trigger:iot.sensor_configuration_versions.history_metadata_configuration','1d319dddb73aab2b8d8c69b782550c33'),
 ('history-v1-149','trigger:iot.stations.history_metadata_active','53574c1fb228002bd674a29a243b6f1d');
UPDATE farm.history_projection_contract SET expected_count=90;
DO $final$ BEGIN IF NOT farm._history_contract_ok() THEN RAISE EXCEPTION '150 installed contract differs';END IF;END $final$;
COMMIT;
