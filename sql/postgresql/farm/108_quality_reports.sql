-- 质量与数据追溯报告；只增量结构/任务，不回填源事实或限值。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.quality_reports (
 organization_id uuid NOT NULL,report_id uuid NOT NULL DEFAULT gen_random_uuid(),report_type text NOT NULL CHECK(report_type IN('POND_PERIOD','BATCH')),
 unit_id uuid,batch_id uuid,unit_ids uuid[] NOT NULL,title text NOT NULL,date_from date NOT NULL,date_to date NOT NULL,
 time_from timestamptz NOT NULL,time_to timestamptz NOT NULL,time_zone text NOT NULL,
 latest_version integer,expected_generation bigint NOT NULL DEFAULT 1,pending_update boolean NOT NULL DEFAULT true,
 created_by uuid NOT NULL REFERENCES farm.business_users,created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,report_id),UNIQUE(report_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id),
 CHECK(time_to>time_from AND date_to>=date_from),CHECK(cardinality(unit_ids)>0),
 CHECK((report_type='POND_PERIOD' AND unit_id IS NOT NULL AND batch_id IS NULL) OR(report_type='BATCH' AND batch_id IS NOT NULL AND unit_id IS NULL))
);
CREATE UNIQUE INDEX quality_report_pond_key ON farm.quality_reports(organization_id,unit_id,date_from,date_to,time_zone) WHERE report_type='POND_PERIOD';
CREATE UNIQUE INDEX quality_report_batch_key ON farm.quality_reports(organization_id,batch_id) WHERE report_type='BATCH';
CREATE TABLE farm.quality_report_jobs (
 organization_id uuid NOT NULL,job_id uuid NOT NULL DEFAULT gen_random_uuid(),report_id uuid NOT NULL,
 target_generation bigint NOT NULL CHECK(target_generation>0),data_cutoff_at timestamptz,status text NOT NULL DEFAULT 'PENDING' CHECK(status IN('PENDING','RUNNING','SUCCEEDED','FAILED')),
 created_by uuid NOT NULL REFERENCES farm.business_users,automatic boolean NOT NULL DEFAULT false,admin_user_id uuid,
 lease_token uuid,lease_until timestamptz,llm_attempted_at timestamptz,llm_input_sha256 text,llm_result jsonb,attempts integer NOT NULL DEFAULT 0,result_version integer,error text NOT NULL DEFAULT '',reason text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK(status<>'RUNNING' OR (lease_token IS NOT NULL AND lease_until IS NOT NULL)),
 PRIMARY KEY(organization_id,job_id),UNIQUE(job_id),FOREIGN KEY(organization_id,report_id) REFERENCES farm.quality_reports(organization_id,report_id)
);
CREATE UNIQUE INDEX quality_report_one_pending ON farm.quality_report_jobs(organization_id,report_id) WHERE status='PENDING';
CREATE INDEX quality_report_job_claim_idx ON farm.quality_report_jobs(organization_id,status,lease_until,created_at);
CREATE TABLE farm.quality_report_versions (
 organization_id uuid NOT NULL,report_id uuid NOT NULL,version integer NOT NULL CHECK(version>0),input_generation bigint NOT NULL,
 content_sha256 text NOT NULL,sources_sha256 text NOT NULL,pdf_sha256 text NOT NULL,asset_id uuid NOT NULL,
 snapshot_key text NOT NULL,snapshot_sha256 text NOT NULL,unit_ids uuid[] NOT NULL,data_cutoff_at timestamptz NOT NULL,
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,report_id,version),UNIQUE(organization_id,report_id,content_sha256),
 FOREIGN KEY(organization_id,report_id) REFERENCES farm.quality_reports(organization_id,report_id),
 FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE TABLE farm.quality_report_sources (
 organization_id uuid NOT NULL,report_id uuid NOT NULL,version integer NOT NULL,position integer NOT NULL,
 kind text NOT NULL,source_id text NOT NULL,revision_id uuid,label text NOT NULL,
 PRIMARY KEY(organization_id,report_id,version,position),
 FOREIGN KEY(organization_id,report_id,version) REFERENCES farm.quality_report_versions(organization_id,report_id,version)
);
CREATE INDEX quality_report_source_reverse_idx ON farm.quality_report_sources(organization_id,source_id);
CREATE TABLE farm.lab_documents (
 organization_id uuid NOT NULL,document_id uuid NOT NULL DEFAULT gen_random_uuid(),unit_id uuid,batch_id uuid,unit_ids uuid[] NOT NULL,
 title text NOT NULL,current_version integer NOT NULL,status text NOT NULL CHECK(status IN('ACTIVE','INACTIVE')),
 created_by uuid NOT NULL REFERENCES farm.business_users,created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,document_id),UNIQUE(document_id),CHECK((unit_id IS NULL)<>(batch_id IS NULL)),CHECK(cardinality(unit_ids)>0),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id)
);
CREATE TABLE farm.lab_document_versions (
 organization_id uuid NOT NULL,document_id uuid NOT NULL,version integer NOT NULL,asset_id uuid NOT NULL,
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object'),created_by uuid NOT NULL REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,document_id,version),
 FOREIGN KEY(organization_id,document_id) REFERENCES farm.lab_documents(organization_id,document_id),
 FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE INDEX lab_document_asset_reference ON farm.lab_document_versions(organization_id,asset_id);
CREATE TABLE farm.report_standards (
 organization_id uuid NOT NULL,standard_id uuid NOT NULL DEFAULT gen_random_uuid(),version integer NOT NULL,
 category text NOT NULL CHECK(category IN('WATER','PRODUCT','COMPANY')),payload jsonb NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(organization_id,standard_id),UNIQUE(standard_id)
);
CREATE TABLE farm.report_standard_versions (
 organization_id uuid NOT NULL,standard_id uuid NOT NULL,version integer NOT NULL,payload jsonb NOT NULL,
 created_by uuid NOT NULL REFERENCES farm.business_users,created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(organization_id,standard_id,version),FOREIGN KEY(organization_id,standard_id) REFERENCES farm.report_standards(organization_id,standard_id)
);
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['quality_reports','quality_report_jobs','quality_report_versions','quality_report_sources','lab_documents','lab_document_versions','report_standards','report_standard_versions'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t);
  EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t);
  EXECUTE format('REVOKE ALL ON farm.%I FROM PUBLIC,huahai_farm_runtime',t);
  EXECUTE format('GRANT SELECT,INSERT ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['quality_reports','quality_report_jobs','lab_documents','report_standards'] LOOP
  EXECUTE format('GRANT UPDATE ON farm.%I TO huahai_farm_runtime',t);
 END LOOP;
 FOREACH t IN ARRAY ARRAY['quality_report_versions','quality_report_sources','lab_document_versions','report_standard_versions'] LOOP
  EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
 END LOOP;
END $$;
ALTER TABLE farm.media_assets DROP CONSTRAINT media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check CHECK(upload_purpose IS NULL OR upload_purpose IN('POND_MAP','ALERT_RULE_IMPORT','LAB_REPORT','QUALITY_REPORT'));

-- 本函数只登记轻量任务，不读取报告数据、不渲染/调用供应商。合并未领取任务。
CREATE FUNCTION farm.queue_quality_report(target uuid,why text) RETURNS uuid
LANGUAGE plpgsql SET search_path=pg_catalog,farm AS $$
DECLARE r farm.quality_reports%ROWTYPE;result uuid;
BEGIN
 SELECT * INTO r FROM farm.quality_reports WHERE report_id=target AND organization_id=farm.company() FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 UPDATE farm.quality_reports SET expected_generation=expected_generation+1,pending_update=true,updated_at=clock_timestamp()
 WHERE organization_id=r.organization_id AND report_id=r.report_id RETURNING * INTO r;
 UPDATE farm.quality_report_jobs SET target_generation=r.expected_generation,reason=why,automatic=true,updated_at=clock_timestamp()
 WHERE organization_id=r.organization_id AND report_id=r.report_id AND status='PENDING' RETURNING job_id INTO result;
 IF result IS NULL THEN
  INSERT INTO farm.quality_report_jobs(organization_id,report_id,target_generation,created_by,automatic,reason)
  VALUES(r.organization_id,r.report_id,r.expected_generation,r.created_by,true,why) RETURNING job_id INTO result;
 END IF;
 RETURN result;
END $$;
REVOKE ALL ON FUNCTION farm.queue_quality_report(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.queue_quality_report(uuid,text) TO huahai_farm_runtime,huahai_farm_iot_read_owner;

CREATE FUNCTION farm.invalidate_quality_reports() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,farm,iot AS $$
DECLARE company uuid;u uuid;rec record;candidate record;target_report uuid;ids uuid[];first_at timestamptz;last_at timestamptz;zone text;
BEGIN
 IF TG_TABLE_SCHEMA='iot' AND TG_TABLE_NAME='production_batches' THEN
  SELECT organization_id INTO company FROM iot.stations WHERE station_id=NEW.station_id;
  IF company IS DISTINCT FROM farm.company() THEN RETURN NEW; END IF;
  IF NEW.status='COMPLETED' AND coalesce(OLD.status,'') IS DISTINCT FROM 'COMPLETED' THEN
   SELECT array_agg(DISTINCT c.unit_id ORDER BY c.unit_id),NULL::timestamptz,max(c.closed_at) INTO ids,first_at,last_at
   FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
   JOIN farm.business_records b ON b.current_revision_id=l.introduced_by_revision_id
   WHERE l.organization_id=company AND l.batch_id=NEW.batch_id AND l.valid_until IS NULL AND c.state<>'VOIDED';
   SELECT min(i.arrival_at) INTO first_at FROM farm.batch_intakes i
   JOIN farm.production_event_lines e ON e.line_id=i.source_line_id
   JOIN farm.business_records b ON b.current_revision_id=e.revision_id
   JOIN farm.record_revisions r ON r.revision_id=e.revision_id
   WHERE i.organization_id=company AND i.batch_id=NEW.batch_id AND r.operation<>'VOID';
   SELECT business_timezone INTO zone FROM farm.site_settings WHERE organization_id=company AND station_id=NEW.station_id;
   IF ids IS NOT NULL AND first_at IS NOT NULL AND last_at>first_at AND zone IS NOT NULL THEN
    INSERT INTO farm.quality_reports(organization_id,report_type,batch_id,unit_ids,title,date_from,date_to,time_from,time_to,time_zone,created_by)
    VALUES(company,'BATCH',NEW.batch_id,ids,'批次养殖报告',(first_at AT TIME ZONE zone)::date,(last_at AT TIME ZONE zone)::date,first_at,last_at+interval '1 microsecond',zone,farm.actor())
    ON CONFLICT DO NOTHING;
   END IF;
  END IF;
 ELSIF TG_TABLE_SCHEMA='iot' AND TG_TABLE_NAME='channel_ingest' THEN
  SELECT organization_id INTO company FROM iot.stations WHERE station_id=NEW.station_id;
 ELSE company:=NEW.organization_id; END IF;
 IF company IS DISTINCT FROM farm.company() THEN RETURN NEW; END IF;
 FOR candidate IN SELECT report_id FROM farm.quality_reports WHERE organization_id=company ORDER BY report_id LOOP
  PERFORM farm.queue_quality_report(candidate.report_id,'来源资料发生变化');
 END LOOP;
 RETURN NEW;
END $$;
-- 同事务源变更捕获；高频采样限定发生区间，避免改变无关未来时段。
CREATE FUNCTION farm.invalidate_quality_sample() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE company uuid;r record;old_company text;
BEGIN
 IF NEW.state<>'STORED' OR (TG_OP='UPDATE' AND OLD.state='STORED') THEN RETURN NEW; END IF;
 SELECT organization_id INTO company FROM iot.stations WHERE station_id=NEW.station_id;
 old_company:=current_setting('farm.organization_id',true);PERFORM set_config('farm.organization_id',company::text,true);
 FOR r IN SELECT report_id FROM farm.quality_reports WHERE organization_id=company
  AND to_timestamp(NEW.observed_at_ms/1000.0)>=time_from AND to_timestamp(NEW.observed_at_ms/1000.0)<time_to ORDER BY report_id LOOP
  PERFORM farm.queue_quality_report(r.report_id,'收到报告区间内的采样');
 END LOOP;
 PERFORM set_config('farm.organization_id',coalesce(old_company,''),true);RETURN NEW;
END $$;
ALTER FUNCTION farm.invalidate_quality_sample() OWNER TO huahai_farm_iot_read_owner;
GRANT SELECT,INSERT,UPDATE ON farm.quality_reports,farm.quality_report_jobs TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.invalidate_quality_sample() FROM PUBLIC;
CREATE TRIGGER quality_report_sample AFTER INSERT OR UPDATE OF state ON iot.channel_ingest FOR EACH ROW EXECUTE FUNCTION farm.invalidate_quality_sample();
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['business_records','production_units','unit_group_history','photo_records','record_reviews','record_discrepancies','collection_resources','pond_source_stage_versions','alert_point_profile_versions','site_settings','alert_weather_batches','alert_weather_source_versions','pond_alert_events','lab_document_versions','report_standard_versions'] LOOP
  EXECUTE format('CREATE TRIGGER quality_report_source_change AFTER INSERT OR UPDATE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.invalidate_quality_reports()',t);
 END LOOP;
END $$;
CREATE TRIGGER quality_report_batch_completion AFTER UPDATE OF status ON iot.production_batches FOR EACH ROW EXECUTE FUNCTION farm.invalidate_quality_reports();
-- 旧后台基地更新不携带农事GUC；触发器只按父行身份登记已有报告，不扩大原调用者表权限。
CREATE FUNCTION farm.invalidate_quality_base() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE r record;old_company text;
BEGIN
 old_company:=current_setting('farm.organization_id',true);
 PERFORM set_config('farm.organization_id',NEW.organization_id::text,true);
 FOR r IN SELECT report_id FROM farm.quality_reports WHERE organization_id=NEW.organization_id ORDER BY report_id LOOP
  PERFORM farm.queue_quality_report(r.report_id,'基地资料发生变化');
 END LOOP;
 PERFORM set_config('farm.organization_id',coalesce(old_company,''),true);RETURN NEW;
END $$;
ALTER FUNCTION farm.invalidate_quality_base() OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.invalidate_quality_base() FROM PUBLIC,huahai_farm_runtime;
CREATE TRIGGER quality_report_base_change AFTER UPDATE ON iot.stations
 FOR EACH ROW EXECUTE FUNCTION farm.invalidate_quality_base();

CREATE FUNCTION farm.quality_report_job_unit_allowed(target_job uuid,token uuid,target_unit uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
 SELECT EXISTS(SELECT 1 FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=target_job AND j.lease_token=token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation
 AND target_unit=ANY(r.unit_ids))
$$;
ALTER FUNCTION farm.quality_report_job_unit_allowed(uuid,uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_job_unit_allowed(uuid,uuid,uuid) FROM PUBLIC,huahai_farm_runtime;
GRANT SELECT ON farm.alert_point_profile_changes,farm.alert_point_profile_versions,
 farm.pond_source_stage_changes,farm.pond_source_stage_versions,farm.alert_baseline_versions,
 farm.pond_species_alert_versions,farm.species_alert_standard_versions TO huahai_farm_iot_read_owner;
CREATE POLICY quality_report_job_read ON farm.alert_point_profile_changes FOR SELECT TO huahai_farm_iot_read_owner
 USING(organization_id=farm.company() AND farm.quality_report_job_unit_allowed(
 NULLIF(current_setting('farm.report_job_id',true),'')::uuid,NULLIF(current_setting('farm.report_lease',true),'')::uuid,unit_id));
CREATE POLICY quality_report_job_read ON farm.alert_point_profile_versions FOR SELECT TO huahai_farm_iot_read_owner
 USING(organization_id=farm.company() AND farm.quality_report_job_unit_allowed(
 NULLIF(current_setting('farm.report_job_id',true),'')::uuid,NULLIF(current_setting('farm.report_lease',true),'')::uuid,unit_id));
CREATE FUNCTION farm.quality_report_point_context(target_job uuid,token uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,farm AS $$
DECLARE result jsonb;old_job text;old_lease text;cutoff timestamptz;
 report_row farm.quality_reports%ROWTYPE;points jsonb;stages jsonb;baselines jsonb;protection jsonb;standards jsonb;
BEGIN
 SELECT r.* INTO report_row FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id)
 WHERE j.organization_id=farm.company() AND j.job_id=target_job AND j.lease_token=token
 AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation;
 IF NOT FOUND THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
 SELECT data_cutoff_at INTO cutoff FROM farm.quality_report_jobs WHERE organization_id=farm.company() AND job_id=target_job;
 IF cutoff IS NULL THEN RAISE EXCEPTION 'HUAI_REASON:REPORT_LEASE_CONFLICT'; END IF;
 old_job:=current_setting('farm.report_job_id',true);old_lease:=current_setting('farm.report_lease',true);
 PERFORM set_config('farm.report_job_id',target_job::text,true),set_config('farm.report_lease',token::text,true);
 WITH eligible AS MATERIALIZED (
 SELECT v.* FROM farm.alert_point_profile_versions v JOIN farm.alert_point_profile_changes c
 ON c.organization_id=v.organization_id AND c.unit_id=v.unit_id AND c.point_id=v.point_id
 AND c.change_id=v.change_id AND c.current_version=v.version
 WHERE v.organization_id=farm.company() AND v.unit_id=ANY(report_row.unit_ids)
 AND v.actual_at<report_row.time_to AND v.recorded_at<=cutoff AND v.operation<>'VOID')
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.actual_at,v.change_id),'[]') INTO points
 FROM eligible v WHERE v.actual_at>=report_row.time_from
 OR NOT EXISTS(SELECT 1 FROM eligible newer WHERE newer.unit_id=v.unit_id AND newer.point_id=v.point_id
 AND newer.actual_at>v.actual_at AND newer.actual_at<report_row.time_from)
 OR (v.position_action='MOVE' AND NOT EXISTS(SELECT 1 FROM eligible newer
 WHERE newer.unit_id=v.unit_id AND newer.point_id=v.point_id AND newer.position_action='MOVE'
 AND newer.actual_at>v.actual_at AND newer.actual_at<report_row.time_from));
 WITH eligible AS MATERIALIZED (
 SELECT v.*,c.origin,c.source_record_id FROM farm.pond_source_stage_versions v
 JOIN farm.pond_source_stage_changes c USING(organization_id,change_id,unit_id,entry_id)
 JOIN farm.pond_species_alert_versions p ON p.organization_id=v.organization_id
 AND p.unit_id=v.unit_id AND p.version=v.protection_version
 LEFT JOIN farm.unit_cycles cy ON cy.organization_id=p.organization_id AND cy.cycle_id=p.cycle_id
 WHERE v.organization_id=farm.company() AND v.unit_id=ANY(report_row.unit_ids)
 AND v.version=c.current_version AND v.recorded_at<=cutoff AND v.lower_bound<report_row.time_to
 AND v.operation<>'VOID' AND (p.cycle_id IS NULL OR (cy.state<>'VOIDED' AND cy.opened_at<report_row.time_to
 AND (cy.closed_at IS NULL OR cy.closed_at>=report_row.time_from))))
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.lower_bound,v.change_id),'[]') INTO stages
 FROM eligible v WHERE v.upper_bound>=report_row.time_from
 OR NOT EXISTS(SELECT 1 FROM eligible newer WHERE newer.unit_id=v.unit_id AND newer.entry_id=v.entry_id
 AND newer.lower_bound>v.upper_bound AND newer.upper_bound<report_row.time_from);
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.baseline_id,v.version),'[]') INTO baselines
 FROM farm.alert_baseline_versions v WHERE v.organization_id=farm.company()
 AND v.unit_id=ANY(report_row.unit_ids) AND v.created_at<=cutoff
 AND v.valid_from<report_row.time_to AND v.valid_until>report_row.time_from;
 SELECT coalesce(jsonb_agg(to_jsonb(v) ORDER BY v.unit_id,v.version),'[]') INTO protection
 FROM farm.pond_species_alert_versions v WHERE v.organization_id=farm.company()
 AND v.unit_id=ANY(report_row.unit_ids) AND v.changed_at<=cutoff
 AND (v.changed_at<report_row.time_to OR EXISTS(SELECT 1 FROM jsonb_array_elements(stages) e
 WHERE e->>'unit_id'=v.unit_id::text AND (e->>'protection_version')::bigint=v.version));
 SELECT coalesce(jsonb_agg(jsonb_build_object('version',v.version,'changed_at',v.changed_at,
 'revision_id',v.revision_id,'standards',chosen.items) ORDER BY v.version),'[]') INTO standards
 FROM farm.species_alert_standard_versions v
 CROSS JOIN LATERAL (SELECT jsonb_agg(item) AS items FROM jsonb_array_elements(v.standards) item
 WHERE EXISTS(SELECT 1 FROM jsonb_array_elements(stages) e WHERE e->>'standard_id'=item->>'standard_id')
 OR EXISTS(SELECT 1 FROM jsonb_array_elements(protection) pv CROSS JOIN LATERAL jsonb_array_elements(pv->'entries') e
 WHERE e->>'standard_id'=item->>'standard_id')) chosen
 WHERE v.organization_id=farm.company() AND v.changed_at<=cutoff AND v.changed_at<report_row.time_to
 AND chosen.items IS NOT NULL;
 result:=jsonb_build_object('point_changes',points,'stage_versions',stages,'baseline_versions',baselines,
 'protection_versions',protection,'species_standard_versions',standards);
 PERFORM set_config('farm.report_job_id',coalesce(old_job,''),true),set_config('farm.report_lease',coalesce(old_lease,''),true);
 RETURN result;
END $$;
ALTER FUNCTION farm.quality_report_point_context(uuid,uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_point_context(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.quality_report_point_context(uuid,uuid) TO huahai_farm_runtime;
CREATE FUNCTION farm.quality_report_channel_rows(selected_job uuid,selected_token uuid,selected_unit uuid,since_ms bigint,until_ms bigint)
RETURNS TABLE(event_id uuid,observed_at_ms bigint,received_at timestamptz,frozen jsonb,provenance jsonb,channel jsonb)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,farm,iot AS $$
DECLARE target uuid;latest_only boolean:=false;selected_gateway uuid:=NULL;selected_channel text:=NULL;selected_metric integer:=NULL;
BEGIN
 IF selected_unit IS NULL OR NOT EXISTS(SELECT 1 FROM farm.quality_report_jobs j JOIN farm.quality_reports r USING(organization_id,report_id) WHERE j.organization_id=farm.company() AND j.job_id=selected_job AND j.lease_token=selected_token AND j.status='RUNNING' AND j.lease_until>clock_timestamp() AND j.target_generation=r.expected_generation AND selected_unit=ANY(r.unit_ids) AND since_ms>=ceil(extract(epoch FROM r.time_from)*1000)::bigint AND until_ms<=ceil(extract(epoch FROM r.time_to)*1000)::bigint AND j.data_cutoff_at IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT u.station_id INTO target FROM farm.production_units u
 WHERE u.organization_id=farm.company() AND u.unit_id=selected_unit;
 IF latest_only IS NULL OR (selected_metric IS NOT NULL AND selected_metric NOT BETWEEN 10000 AND 99999)
  OR (since_ms IS NOT NULL AND since_ms NOT BETWEEN 0 AND 4102444800000)
  OR (until_ms IS NOT NULL AND until_ms NOT BETWEEN 0 AND 4102444800000)
  OR (since_ms IS NOT NULL AND until_ms IS NOT NULL AND since_ms>=until_ms)
  OR (NOT latest_only AND (since_ms IS NULL OR until_ms IS NULL OR until_ms-since_ms>2678400000))
  OR (selected_gateway IS NULL)<>(selected_channel IS NULL)
  OR (selected_channel IS NOT NULL AND selected_channel !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$') THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED'; END IF;

 RETURN QUERY
 WITH managed AS MATERIALIZED (
  SELECT r.event_id,r.observed_at_ms,r.received_at,
   r.frozen||jsonb_build_object('data_truth',e.frozen->'data_truth','test_only',e.frozen->'test_only') AS frozen,
   r.provenance,r.channel FROM farm.collection_channel_rows(target,selected_unit,since_ms,until_ms,
   latest_only,selected_gateway,selected_channel,selected_metric) r
  JOIN iot.channel_ingest e ON e.event_id=r.event_id
  WHERE r.received_at<=(SELECT data_cutoff_at FROM farm.quality_report_jobs WHERE organization_id=farm.company() AND job_id=selected_job)
 ), eligible AS MATERIALIZED (
  SELECT e.*,g.auth_status,g.node_id AS current_node,g.station_id AS current_station,g.gateway_code,
   v.node_id AS archived_node,v.station_id AS archived_station,v.revision,v.payload_hash AS config_hash,
   cs.reported_revision,cs.reported_hash,d,c,o,
   farm.screen_pond_channel_identity(e.event_id) AS identity
  FROM iot.channel_ingest e JOIN iot.gateways g USING(gateway_id)
  JOIN iot.stations s ON s.station_id=e.station_id AND s.organization_id=farm.company()
  JOIN iot.stations current_station ON current_station.station_id=g.station_id
   AND current_station.organization_id=s.organization_id
  JOIN iot.sensor_configuration_versions v ON v.gateway_id=e.gateway_id
   AND v.revision::text=e.frozen->>'config_revision'
  LEFT JOIN iot.sensor_configuration_state cs ON cs.gateway_id=g.gateway_id
  CROSS JOIN LATERAL jsonb_array_elements(v.canonical_payload::jsonb->'devices') d
  CROSS JOIN LATERAL jsonb_array_elements(d->'channels') c
  CROSS JOIN LATERAL jsonb_array_elements(d#>'{template,outputs}') o
  WHERE e.station_id=target AND e.state='STORED' AND e.stored_at IS NOT NULL
  AND e.received_at<=(SELECT data_cutoff_at FROM farm.quality_report_jobs WHERE organization_id=farm.company() AND job_id=selected_job)
   AND e.station_id=v.station_id AND e.frozen->>'station_id'=v.station_id::text
   AND e.frozen->>'gateway_id'=e.gateway_id::text AND e.frozen->>'node_id'=v.node_id
   AND e.frozen->>'asset_id'=d->>'asset_id' AND e.frozen->>'point_id'=d->>'point_id'
   AND e.frozen->>'channel_id'=c->>'channel_id'
   AND e.frozen->>'binding_revision'=c->>'binding_revision'
   AND o->>'channel_key'=c->>'channel_key' AND o->>'metric_code'=e.frozen->>'metric_code'
   AND o->>'unit'=e.frozen->>'unit'
   AND (since_ms IS NULL OR e.observed_at_ms>=since_ms)
   AND (until_ms IS NULL OR e.observed_at_ms<until_ms)
   AND (selected_gateway IS NULL OR e.gateway_id=selected_gateway AND c->>'channel_id'=selected_channel)
   AND (selected_metric IS NULL OR e.frozen->>'metric_code'=selected_metric::text)
   AND NOT EXISTS(SELECT 1 FROM managed r WHERE r.event_id=e.event_id)
 ), evidence AS MATERIALIZED (
  SELECT e.*,bindings.unit_count,bindings.only_unit,
   farm.legacy_pond_target(selected_unit,'CHANNEL_EVENT',e.event_id::text) AS imported,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',to_timestamp(e.observed_at_ms/1000.0)) AS logical_then,
   farm.collection_pond_target(e.gateway_id,e.d->>'asset_id',now()) AS logical_now
  FROM eligible e CROSS JOIN LATERAL (
   SELECT count(DISTINCT b.unit_id) AS unit_count,min(b.unit_id::text) AS only_unit
   FROM farm.unit_point_bindings b WHERE b.organization_id=farm.company() AND b.station_id=target
    AND b.point_id::text=e.d->>'point_id' AND b.valid_from<=to_timestamp(e.observed_at_ms/1000.0)
    AND (b.valid_until IS NULL OR b.valid_until>to_timestamp(e.observed_at_ms/1000.0))
  ) bindings
  WHERE NOT farm.screen_pond_actual_history_started(e.gateway_id,e.d->>'asset_id',e.d->>'point_id',
   to_timestamp(e.observed_at_ms/1000.0))
 ), attributed AS MATERIALIZED (
  SELECT e.*,CASE WHEN unit_count=1 AND only_unit=selected_unit::text THEN 'EXPLICIT_POINT_BINDING'
   WHEN unit_count=0 AND imported IS NOT NULL AND imported->'original_identity'=identity
    AND imported->>'expected_identity_hash'=encode(public.digest(convert_to(identity::text,'UTF8'),'sha256'),'hex')
    AND e.observed_at_ms<=extract(epoch FROM (imported->>'cutoff_at')::timestamptz)*1000
   THEN 'LEGACY_CONFIRMED' END AS basis
  FROM evidence e
  WHERE (logical_then IS NULL OR logical_then->>'resolution_state'='RESOLVED'
    AND logical_then->>'unit_id'=selected_unit::text)
   AND (NOT latest_only OR e.auth_status='ACTIVE' AND current_node=archived_node
    AND current_station=archived_station AND reported_revision=revision AND reported_hash=config_hash
    AND d->>'enabled'='true' AND c->>'enabled'='true'
    AND logical_now->>'resolution_state'='RESOLVED' AND logical_now->>'unit_id'=selected_unit::text
    AND logical_now->>'current_gateway_id'=e.gateway_id::text)
 ), legacy AS (
  SELECT e.event_id,e.observed_at_ms,e.received_at,e.frozen,
   jsonb_build_object('managed',false,'resolution_state','RESOLVED','unit_id',selected_unit,
    'business_station_id',target,'basis',basis,'is_current',latest_only,
    'manifest_id',CASE WHEN basis='LEGACY_CONFIRMED' THEN imported->'manifest_id' END,
    'control_eligible',false) AS provenance,
   jsonb_build_object('gateway_id',e.gateway_id,'gateway_code',e.gateway_code,
    'gateway_name',CASE WHEN latest_only THEN e.gateway_code ELSE '历史盒子' END,
    'channel_id',e.c->>'channel_id','asset_id',e.d->>'asset_id','point_id',e.d->>'point_id',
    'metric_code',CASE WHEN e.o->>'metric_code' ~ '^[1-9][0-9]{4}$' THEN (e.o->>'metric_code')::integer END,
    'unit',e.o->>'unit','config_revision',e.revision,
    'binding_revision',CASE WHEN e.c->>'binding_revision' ~ '^[1-9][0-9]{0,17}$' THEN (e.c->>'binding_revision')::bigint END,
    'point_name',NULL,'bus_id',e.d->>'bus_id') AS channel
  FROM attributed e WHERE basis IS NOT NULL
 )
 SELECT r.* FROM managed r
 UNION ALL
 SELECT r.* FROM legacy r WHERE NOT latest_only OR NOT EXISTS(
  SELECT 1 FROM legacy n WHERE n.channel->>'gateway_id'=r.channel->>'gateway_id'
   AND n.channel->>'channel_id'=r.channel->>'channel_id'
   AND (n.observed_at_ms,n.event_id)>(r.observed_at_ms,r.event_id));
END $$;

ALTER FUNCTION farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.quality_report_channel_rows(uuid,uuid,uuid,bigint,bigint) TO huahai_farm_runtime;
COMMIT;
