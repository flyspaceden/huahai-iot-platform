-- 062：检测资料分类（资质证照 / 检测报告 / 其他资料）与归属层级（公司 / 基地 / 塘）
--   （用户已确认，见 docs/plans/LAB_DOCUMENT_CATEGORY_DESIGN_20261129.md、LAB_DOCUMENT_CATEGORY_PLAN_20261129.md Task 1）。
--   farm.lab_documents 加四列：
--     category    text NOT NULL DEFAULT 'LAB_REPORT'（QUALIFICATION / LAB_REPORT / OTHER）
--     scope_level text NOT NULL DEFAULT 'UNIT'（COMPANY / STATION / UNIT）
--     station_ids uuid[] NOT NULL DEFAULT '{}'（基地级资料的基地，GIN 索引 lab_document_station_ids）
--     valid_until date NULL（只有资质证照可填）
--   已有资料全部为 LAB_REPORT + UNIT，unit_ids 不变。
--   归属形状 lab_document_scope_shape 替代原 lab_documents_unit_ids_check（cardinality(unit_ids)>0）：
--     UNIT 必须有塘、无基地；STATION 必须有基地、无塘；COMPANY 两者都空。
--   lab_document_subject_shape 只约束塘级（原 v1/v2 规则）；非塘级 unit_id、batch_id 都必须为 NULL。
--   farm.invalidate_quality_reports：lab_document_versions 只有“新建就是资质/其他”的第一版（INSERT 且 version=1 且
--     payload.category 存在且不是 LAB_REPORT，缺省视为 LAB_REPORT）不触发质量报告失效；之后任何版本照常失效
--     （检测报告改成资质/其他时，引用过它的报告必须重算）。其余逻辑逐字不变，属主 / SECURITY DEFINER / search_path / 授权保持。
--   不改 RLS、不改授权（新列在同表内，沿用表级授权）。
-- 可重复执行。回退：sql/baseline/next/rollback/062_lab_document_category_down.sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

ALTER TABLE farm.lab_documents
  ADD COLUMN IF NOT EXISTS category text NOT NULL DEFAULT 'LAB_REPORT',
  ADD COLUMN IF NOT EXISTS scope_level text NOT NULL DEFAULT 'UNIT',
  ADD COLUMN IF NOT EXISTS station_ids uuid[] NOT NULL DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS valid_until date;

ALTER TABLE farm.lab_documents
  DROP CONSTRAINT IF EXISTS lab_documents_unit_ids_check,
  DROP CONSTRAINT IF EXISTS lab_document_subject_shape,
  DROP CONSTRAINT IF EXISTS lab_document_category,
  DROP CONSTRAINT IF EXISTS lab_document_scope_level,
  DROP CONSTRAINT IF EXISTS lab_document_scope_shape,
  DROP CONSTRAINT IF EXISTS lab_document_valid_until_category;

ALTER TABLE farm.lab_documents
  ADD CONSTRAINT lab_document_category CHECK (category IN ('QUALIFICATION','LAB_REPORT','OTHER')),
  ADD CONSTRAINT lab_document_scope_level CHECK (scope_level IN ('COMPANY','STATION','UNIT')),
  ADD CONSTRAINT lab_document_scope_shape CHECK (
    (scope_level = 'UNIT' AND cardinality(unit_ids) > 0 AND cardinality(station_ids) = 0)
    OR (scope_level = 'STATION' AND cardinality(station_ids) > 0 AND cardinality(unit_ids) = 0)
    OR (scope_level = 'COMPANY' AND cardinality(unit_ids) = 0 AND cardinality(station_ids) = 0)),
  ADD CONSTRAINT lab_document_subject_shape CHECK (
    (scope_level = 'UNIT' AND (
      (model_version = 1 AND ((unit_id IS NULL) <> (batch_id IS NULL)))
      OR (model_version = 2 AND unit_id IS NULL AND batch_id IS NULL)))
    OR (scope_level <> 'UNIT' AND unit_id IS NULL AND batch_id IS NULL)),
  ADD CONSTRAINT lab_document_valid_until_category CHECK (valid_until IS NULL OR category = 'QUALIFICATION');

CREATE INDEX IF NOT EXISTS lab_document_station_ids ON farm.lab_documents USING gin (station_ids);

CREATE OR REPLACE FUNCTION farm.invalidate_quality_reports() RETURNS trigger
 LANGUAGE plpgsql SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
 AS $$
DECLARE company uuid;u uuid;rec record;candidate record;target_report uuid;ids uuid[];first_at timestamptz;last_at timestamptz;zone text;
BEGIN
 IF TG_TABLE_SCHEMA='farm' AND TG_TABLE_NAME='lab_document_versions' THEN
  IF TG_OP='INSERT' AND NEW.version=1 AND coalesce(NEW.payload->>'category','LAB_REPORT')<>'LAB_REPORT' THEN RETURN NEW; END IF;
 END IF;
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
COMMIT;
