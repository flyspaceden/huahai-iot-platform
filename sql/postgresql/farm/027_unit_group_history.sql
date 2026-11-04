-- 单元换组仅改变当前归属；已记录事实按发生时可证明的组冻结，不回填旧事实。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE TABLE farm.unit_group_history (
 history_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 unit_id uuid NOT NULL,from_group_id uuid,to_group_id uuid NOT NULL,unit_version bigint NOT NULL,
 effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 basis text NOT NULL CHECK(basis IN ('BASELINE_OBSERVATION','UNIT_CREATED','GROUP_MOVED')),
 created_by uuid REFERENCES farm.business_users,reason text,
 UNIQUE(unit_id,unit_version),
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id),
 FOREIGN KEY(organization_id,station_id,to_group_id) REFERENCES farm.management_groups(organization_id,station_id,group_id),
 FOREIGN KEY(organization_id,from_group_id) REFERENCES farm.management_groups(organization_id,group_id)
);
ALTER TABLE farm.unit_group_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.unit_group_history FORCE ROW LEVEL SECURITY;
CREATE POLICY company_boundary ON farm.unit_group_history
 USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON farm.unit_group_history FROM PUBLIC;
GRANT SELECT,INSERT ON farm.unit_group_history TO huahai_farm_runtime;
CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.unit_group_history
 FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
CREATE INDEX unit_group_time_idx ON farm.unit_group_history(organization_id,unit_id,effective_at DESC);
-- 只证明此刻观察到的组，不把当前组追溯成未知历史。
INSERT INTO farm.unit_group_history(organization_id,station_id,unit_id,to_group_id,unit_version,effective_at,basis)
 SELECT organization_id,station_id,unit_id,group_id,version,transaction_timestamp(),'BASELINE_OBSERVATION'
 FROM farm.production_units;
CREATE FUNCTION farm.unit_group_at(selected_unit uuid,selected_time timestamptz) RETURNS uuid
 LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
 SELECT h.to_group_id FROM farm.unit_group_history h
 WHERE h.organization_id=farm.company() AND h.unit_id=selected_unit AND h.effective_at<=selected_time
 ORDER BY h.effective_at DESC,h.unit_version DESC LIMIT 1
$$;
REVOKE ALL ON FUNCTION farm.unit_group_at(uuid,timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.unit_group_at(uuid,timestamptz) TO huahai_farm_runtime;
CREATE FUNCTION farm.guard_unit_group_history() RETURNS trigger LANGUAGE plpgsql
 SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  INSERT INTO farm.unit_group_history(organization_id,station_id,unit_id,to_group_id,unit_version,basis,created_by)
  VALUES(NEW.organization_id,NEW.station_id,NEW.unit_id,NEW.group_id,NEW.version,'UNIT_CREATED',NEW.created_by);
 ELSIF NEW.group_id IS DISTINCT FROM OLD.group_id THEN
  IF NEW.organization_id IS DISTINCT FROM OLD.organization_id OR NEW.station_id IS DISTINCT FROM OLD.station_id
   OR NEW.version<>OLD.version+1 OR NOT EXISTS(
    SELECT 1 FROM farm.unit_group_history h WHERE h.organization_id=NEW.organization_id AND h.unit_id=NEW.unit_id
     AND h.station_id=NEW.station_id AND h.from_group_id=OLD.group_id AND h.to_group_id=NEW.group_id
     AND h.unit_version=NEW.version AND h.basis='GROUP_MOVED' AND h.created_by=farm.actor()
     AND h.xmin=pg_current_xact_id()::xid
   ) THEN RAISE EXCEPTION 'HUAI_REASON:GROUP_MOVE_EVIDENCE_REQUIRED'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER unit_group_created AFTER INSERT ON farm.production_units
 FOR EACH ROW EXECUTE FUNCTION farm.guard_unit_group_history();
CREATE TRIGGER unit_group_move_guard BEFORE UPDATE OF group_id ON farm.production_units
 FOR EACH ROW EXECUTE FUNCTION farm.guard_unit_group_history();

ALTER TABLE farm.production_event_lines ADD COLUMN frozen_group_id uuid,ADD COLUMN group_context_basis text;
ALTER TABLE farm.photo_assignment_revisions ADD COLUMN frozen_group_id uuid,ADD COLUMN group_context_basis text;
ALTER TABLE farm.inventory_line_versions ADD COLUMN frozen_group_id uuid,ADD COLUMN group_context_basis text;
ALTER TABLE farm.material_allocations ADD COLUMN frozen_group_id uuid,ADD COLUMN group_context_basis text;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['production_event_lines','photo_assignment_revisions','inventory_line_versions','material_allocations'] LOOP
  EXECUTE format('ALTER TABLE farm.%I ADD CONSTRAINT frozen_group_company_fk FOREIGN KEY(organization_id,frozen_group_id) REFERENCES farm.management_groups(organization_id,group_id)',t);
  EXECUTE format('ALTER TABLE farm.%I ADD CONSTRAINT group_context_basis_valid CHECK(group_context_basis IN (''PERIOD_FROZEN'',''EXPLICIT_GROUP'',''UNPROVEN'',''NOT_APPLICABLE''))',t);
 END LOOP;
END $$;
CREATE FUNCTION farm.freeze_fact_group() RETURNS trigger LANGUAGE plpgsql
 SET search_path=pg_catalog,pg_temp AS $$
DECLARE selected_unit uuid; selected_time timestamptz; source_group uuid;
BEGIN
 NEW.frozen_group_id:=NULL;
 NEW.group_context_basis:='NOT_APPLICABLE';
 IF TG_TABLE_NAME='production_event_lines' THEN
  SELECT c.unit_id,r.occurred_at INTO selected_unit,selected_time FROM farm.unit_cycles c
   JOIN farm.record_revisions r ON r.revision_id=NEW.revision_id
   WHERE c.cycle_id=NEW.cycle_id AND c.organization_id=NEW.organization_id AND r.organization_id=NEW.organization_id;
 ELSIF TG_TABLE_NAME='photo_assignment_revisions' THEN
  selected_unit:=NEW.unit_id;
  SELECT c.effective_capture_at INTO selected_time FROM farm.photo_records p
   JOIN farm.business_records b ON b.record_id=p.record_id JOIN farm.photo_content_revisions c ON c.revision_id=b.current_revision_id
   WHERE p.photo_id=NEW.photo_id AND p.organization_id=NEW.organization_id;
 ELSIF TG_TABLE_NAME='inventory_line_versions' THEN
  IF NEW.recipient_group_id IS NOT NULL THEN
   NEW.frozen_group_id:=NEW.recipient_group_id;NEW.group_context_basis:='EXPLICIT_GROUP';RETURN NEW;
  END IF;
  selected_unit:=NEW.recipient_unit_id;
  SELECT occurred_at INTO selected_time FROM farm.record_revisions WHERE revision_id=NEW.revision_id AND organization_id=NEW.organization_id;
  IF NEW.return_allocation_id IS NOT NULL THEN
   SELECT to_unit_id INTO selected_unit FROM farm.material_allocations
    WHERE allocation_id=NEW.return_allocation_id AND revision_id=NEW.return_allocation_revision_id AND organization_id=NEW.organization_id;
  ELSIF NEW.return_issue_line_id IS NOT NULL THEN
   SELECT recipient_unit_id,recipient_group_id INTO selected_unit,source_group FROM farm.inventory_line_versions
    WHERE line_id=NEW.return_issue_line_id AND revision_id=NEW.return_issue_revision_id AND organization_id=NEW.organization_id;
   IF source_group IS NOT NULL THEN
    NEW.frozen_group_id:=source_group;NEW.group_context_basis:='EXPLICIT_GROUP';RETURN NEW;
   END IF;
  END IF;
 ELSIF TG_TABLE_NAME='material_allocations' THEN
  selected_unit:=NEW.to_unit_id;
  SELECT occurred_at INTO selected_time FROM farm.record_revisions WHERE revision_id=NEW.revision_id AND organization_id=NEW.organization_id;
 END IF;
 IF selected_unit IS NOT NULL THEN
  NEW.frozen_group_id:=farm.unit_group_at(selected_unit,selected_time);
  NEW.group_context_basis:=CASE WHEN NEW.frozen_group_id IS NULL THEN 'UNPROVEN' ELSE 'PERIOD_FROZEN' END;
 END IF;
 RETURN NEW;
END $$;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['production_event_lines','photo_assignment_revisions','inventory_line_versions','material_allocations'] LOOP
  EXECUTE format('CREATE TRIGGER freeze_fact_group BEFORE INSERT ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.freeze_fact_group()',t);
 END LOOP;
END $$;
REVOKE ALL ON FUNCTION farm.guard_unit_group_history(),farm.freeze_fact_group() FROM PUBLIC;
COMMIT;
