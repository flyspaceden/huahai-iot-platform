-- Allow the isolated document worker to inspect parser-only quarantined PDFs.
-- Does not change document state, IAM checks, evidence, lease or idempotency.
-- Fail closed on an unexpected installed function definition.
BEGIN;
DO $migration$
DECLARE target regprocedure; definition text; old_guard text := 'document.state <> ''READY''';
DECLARE new_guard text := '(document.state <> ''READY'' AND NOT coalesce((document.state = ''QUARANTINED'' AND document.quarantine_reason = ''PARSER_UNSUPPORTED'' AND document.media_type IN (''application/pdf'', ''application/vnd.openxmlformats-officedocument.wordprocessingml.document'')), false))';
BEGIN
  FOREACH target IN ARRAY ARRAY[
    'admin_rpc.sensor_extraction_enqueue(uuid,bigint,text,text,uuid)'::regprocedure,
    'service_rpc.sensor_document_extraction_document(uuid,integer,uuid)'::regprocedure
  ] LOOP
    definition := pg_get_functiondef(target);
    IF position(new_guard in definition) > 0 THEN CONTINUE; END IF;
    IF (length(definition) - length(replace(definition, old_guard, ''))) / length(old_guard) <> 1 THEN
      RAISE EXCEPTION 'HUAI_REASON:DOCUMENT_MIGRATION_DEFINITION_MISMATCH';
    END IF;
    EXECUTE replace(definition, old_guard, new_guard);
  END LOOP;
END
$migration$;
COMMIT;
