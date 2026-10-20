-- 空塘现场观察只绑定塘与发生时间；不创建或事后推断养殖轮次。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.production_events
 ADD COLUMN observation_unit_id uuid,
 ADD COLUMN observation_measurement_basis text,
 ADD COLUMN frozen_group_id uuid,
 ADD COLUMN group_context_basis text,
 ADD CONSTRAINT observation_unit_company_fk FOREIGN KEY(organization_id,station_id,observation_unit_id)
  REFERENCES farm.production_units(organization_id,station_id,unit_id),
 ADD CONSTRAINT observation_group_company_fk FOREIGN KEY(organization_id,frozen_group_id)
  REFERENCES farm.management_groups(organization_id,group_id),
 ADD CONSTRAINT production_cycle_or_observation CHECK(
  (primary_cycle_id IS NOT NULL AND observation_unit_id IS NULL
   AND observation_measurement_basis IS NULL AND frozen_group_id IS NULL AND group_context_basis IS NULL)
  OR (primary_cycle_id IS NULL AND event_type='OBSERVATION' AND observation_unit_id IS NOT NULL
   AND observation_measurement_basis IS NOT NULL AND group_context_basis IS NOT NULL
   AND observation_measurement_basis IN('REPORTED','ESTIMATED','MEASURED')
   AND group_context_basis IN('PERIOD_FROZEN','UNPROVEN')));

CREATE FUNCTION farm.freeze_cycleless_observation_group() RETURNS trigger LANGUAGE plpgsql
 SET search_path=pg_catalog,pg_temp AS $$
DECLARE selected_time timestamptz;
BEGIN
 NEW.frozen_group_id:=NULL;NEW.group_context_basis:=NULL;
 IF NEW.observation_unit_id IS NOT NULL THEN
  SELECT occurred_at INTO selected_time FROM farm.record_revisions
   WHERE organization_id=NEW.organization_id AND revision_id=NEW.revision_id;
  NEW.frozen_group_id:=farm.unit_group_at(NEW.observation_unit_id,selected_time);
  NEW.group_context_basis:=CASE WHEN NEW.frozen_group_id IS NULL THEN 'UNPROVEN' ELSE 'PERIOD_FROZEN' END;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION farm.freeze_cycleless_observation_group() FROM PUBLIC;
CREATE TRIGGER freeze_cycleless_observation_group BEFORE INSERT ON farm.production_events
 FOR EACH ROW EXECUTE FUNCTION farm.freeze_cycleless_observation_group();

-- 只读地点投影；实际数量行仍保持非空cycle及其原外键约束。
CREATE VIEW farm.production_record_locations WITH(security_invoker=true) AS
 SELECT l.line_id,l.organization_id,l.station_id,l.revision_id,c.unit_id,l.cycle_id,l.direction,
  l.count_value,l.weight_kg,l.measurement_basis,l.frozen_group_id,l.group_context_basis
 FROM farm.production_event_lines l JOIN farm.unit_cycles c
 ON c.organization_id=l.organization_id AND c.cycle_id=l.cycle_id
 UNION ALL
 SELECT NULL::uuid,e.organization_id,e.station_id,e.revision_id,e.observation_unit_id,NULL::uuid,
  'OBSERVATION'::text,NULL::numeric(18,3),NULL::numeric(18,3),e.observation_measurement_basis,
  e.frozen_group_id,e.group_context_basis
 FROM farm.production_events e WHERE e.observation_unit_id IS NOT NULL;
REVOKE ALL ON farm.production_record_locations FROM PUBLIC;
GRANT SELECT ON farm.production_record_locations TO huahai_farm_runtime;
COMMIT;
