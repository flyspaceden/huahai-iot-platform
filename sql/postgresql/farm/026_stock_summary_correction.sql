-- 本地候选：首放摘要只可同步到当前生效更正；来源、塘期及历史不改写。
BEGIN;
SET LOCAL lock_timeout='10s';
CREATE OR REPLACE FUNCTION iot.enforce_batch_state()
RETURNS TRIGGER LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
  IF NEW.farm_managed THEN
    IF current_user <> 'huahai_farm_runtime'
       OR nullif(current_setting('farm.actor_id',true),'') IS NULL
       OR NOT EXISTS (SELECT 1 FROM iot.stations s WHERE s.station_id=NEW.station_id
         AND s.organization_id::text=current_setting('farm.organization_id',true) AND s.status='ACTIVE') THEN
      RAISE EXCEPTION 'HUAI_REASON:STATE_TRANSITION_INVALID';
    END IF;
    IF TG_OP='INSERT' THEN
      IF NEW.status<>'ACTIVE' THEN RAISE EXCEPTION 'farm batches begin ACTIVE'; END IF;
      RETURN NEW;
    END IF;
    IF NOT OLD.farm_managed OR
       (to_jsonb(NEW)-ARRAY['status','end_date','updated_at','version','start_date','initial_quantity'])
       IS DISTINCT FROM
       (to_jsonb(OLD)-ARRAY['status','end_date','updated_at','version','start_date','initial_quantity']) THEN
      RAISE EXCEPTION 'farm batch identity is immutable';
    END IF;
    IF (NEW.start_date IS DISTINCT FROM OLD.start_date
        OR NEW.initial_quantity IS DISTINCT FROM OLD.initial_quantity) AND NOT EXISTS (
      SELECT 1 FROM farm.batch_profiles p
      JOIN farm.business_records b ON b.record_id=p.created_from_record_id
        AND b.organization_id=p.organization_id AND b.record_kind='STOCK'
      JOIN farm.record_revisions r ON r.revision_id=b.current_revision_id
        AND r.record_id=b.record_id AND r.organization_id=p.organization_id
      JOIN farm.production_events e ON e.revision_id=r.revision_id
        AND e.organization_id=p.organization_id AND e.station_id=p.station_id AND e.event_type='STOCK'
      JOIN farm.production_event_lines l ON l.revision_id=e.revision_id
        AND l.organization_id=p.organization_id AND l.station_id=p.station_id AND l.direction='IN'
      JOIN farm.batch_intakes i ON i.source_line_id=l.line_id AND i.batch_id=p.batch_id
        AND i.organization_id=p.organization_id AND i.intake_kind='STOCK' AND i.arrival_at=r.occurred_at
      WHERE p.batch_id=NEW.batch_id AND p.station_id=NEW.station_id
        AND p.organization_id::text=current_setting('farm.organization_id',true)
        AND r.operation='CORRECT' AND r.submitted_by::text=current_setting('farm.actor_id',true)
        AND NEW.start_date IS NOT DISTINCT FROM r.business_date
        AND NEW.initial_quantity IS NOT DISTINCT FROM l.count_value
    ) THEN RAISE EXCEPTION 'farm stock summary requires current correction evidence'; END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
      SELECT 1 FROM farm.batch_profiles p JOIN farm.batch_lifecycle_events e
        ON e.lifecycle_event_id=p.last_lifecycle_event_id AND e.batch_id=p.batch_id
      JOIN farm.record_revisions r ON r.revision_id=e.trigger_revision_id
      WHERE p.batch_id=NEW.batch_id AND p.organization_id::text=current_setting('farm.organization_id',true)
        AND r.submitted_by::text=current_setting('farm.actor_id',true)
        AND ((OLD.status='ACTIVE' AND NEW.status='COMPLETED' AND e.action='AUTO_COMPLETE')
          OR (OLD.status='COMPLETED' AND NEW.status='ACTIVE' AND e.action='AUTO_REOPEN')
          OR (OLD.status IN ('ACTIVE','COMPLETED') AND NEW.status='CANCELLED' AND e.action='AUTO_CANCEL'))
    ) THEN RAISE EXCEPTION 'farm lifecycle evidence is required'; END IF;
    RETURN NEW;
  END IF;
  IF TG_OP='UPDATE' AND OLD.farm_managed THEN
    RAISE EXCEPTION 'farm ownership is immutable';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'PLANNED' THEN
      RAISE EXCEPTION 'production batch initial status must be PLANNED';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.status <> 'PLANNED' AND (
    NEW.station_id IS DISTINCT FROM OLD.station_id
    OR NEW.batch_code IS DISTINCT FROM OLD.batch_code
    OR NEW.species IS DISTINCT FROM OLD.species
    OR NEW.start_date IS DISTINCT FROM OLD.start_date
  ) THEN
    RAISE EXCEPTION 'active or terminal batch identity is immutable';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
    (OLD.status = 'PLANNED' AND NEW.status IN ('ACTIVE', 'CANCELLED')) OR
    (OLD.status = 'ACTIVE' AND NEW.status IN ('COMPLETED', 'CANCELLED'))
  ) THEN
    RAISE EXCEPTION 'invalid production batch transition % -> %', OLD.status, NEW.status;
  END IF;
  IF NEW.status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM iot.stations WHERE station_id = NEW.station_id AND status = 'ACTIVE'
  ) THEN RAISE EXCEPTION 'ACTIVE batch requires ACTIVE station'; END IF;
  IF OLD.status IN ('COMPLETED', 'CANCELLED') AND NEW IS DISTINCT FROM OLD THEN
    RAISE EXCEPTION 'terminal production batch is immutable';
  END IF;
  RETURN NEW;
END
$$;
COMMIT;
