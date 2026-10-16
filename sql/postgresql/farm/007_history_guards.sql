-- 业务历史只追加。派生来源解释通过新版本及valid_until保留，不删除历史。
CREATE FUNCTION farm.reject_history_mutation() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'farm immutable history cannot be updated or deleted'; END $$;
DO $$ DECLARE t text; BEGIN
 FOREACH t IN ARRAY ARRAY['record_revisions','record_reviews','command_receipts','command_records','production_events','production_event_lines','batch_intakes','lineage_edges','unit_quantity_entries','batch_lifecycle_events','inventory_documents','inventory_line_keys','inventory_line_versions','inventory_ledger','material_allocations','material_uses','photo_content_revisions','photo_assignment_revisions','photo_batch_contexts','record_media_links','form_template_versions','document_job_items'] LOOP
  EXECUTE format('CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON farm.%I FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation()',t);
  EXECUTE format('REVOKE UPDATE ON farm.%I FROM huahai_farm_runtime',t);
 END LOOP;
END $$;
REVOKE ALL ON FUNCTION farm.reject_history_mutation() FROM PUBLIC;
