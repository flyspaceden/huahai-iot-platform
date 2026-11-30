-- 回退 062_lab_document_category：恢复 farm.invalidate_quality_reports 原函数体（md5 0c73a59e978e799983d026a2fca1c53e），
--   删除分类 / 归属约束、station_ids 索引和四列，恢复原 cardinality(unit_ids)>0 与 lab_document_subject_shape。
-- 前提：读取方（后端、网页、小程序）已先回退；库里只能有塘级检测报告且无有效期（否则报错停止，不删任何数据）。可重复执行。
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

-- 检查前先锁表：防止检查之后、删列之前又写进公司级 / 资质资料，随列一起被删掉。
DO $lock$
BEGIN
  IF to_regclass('farm.lab_documents') IS NOT NULL THEN
    LOCK TABLE farm.lab_documents IN SHARE ROW EXCLUSIVE MODE;
  END IF;
END $lock$;

DO $guard$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'farm' AND table_name = 'lab_documents' AND column_name = 'scope_level') THEN
    IF EXISTS (SELECT 1 FROM farm.lab_documents
               WHERE scope_level <> 'UNIT' OR category <> 'LAB_REPORT' OR valid_until IS NOT NULL) THEN
      RAISE EXCEPTION '存在公司级或基地级资料（或资质/其他资料、有效期），不能回退 062';
    END IF;
  END IF;
END $guard$;

CREATE OR REPLACE FUNCTION farm.invalidate_quality_reports() RETURNS trigger
 LANGUAGE plpgsql SECURITY DEFINER
 SET search_path TO 'pg_catalog', 'pg_temp'
 AS $$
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

ALTER TABLE farm.lab_documents
  DROP CONSTRAINT IF EXISTS lab_document_category,
  DROP CONSTRAINT IF EXISTS lab_document_scope_level,
  DROP CONSTRAINT IF EXISTS lab_document_scope_shape,
  DROP CONSTRAINT IF EXISTS lab_document_valid_until_category,
  DROP CONSTRAINT IF EXISTS lab_document_subject_shape,
  DROP CONSTRAINT IF EXISTS lab_documents_unit_ids_check;

DROP INDEX IF EXISTS farm.lab_document_station_ids;

ALTER TABLE farm.lab_documents
  DROP COLUMN IF EXISTS valid_until,
  DROP COLUMN IF EXISTS station_ids,
  DROP COLUMN IF EXISTS scope_level,
  DROP COLUMN IF EXISTS category;

ALTER TABLE farm.lab_documents
  ADD CONSTRAINT lab_document_subject_shape CHECK (
    (model_version = 1 AND ((unit_id IS NULL) <> (batch_id IS NULL)))
    OR (model_version = 2 AND unit_id IS NULL AND batch_id IS NULL)),
  ADD CONSTRAINT lab_documents_unit_ids_check CHECK (cardinality(unit_ids) > 0);
COMMIT;
