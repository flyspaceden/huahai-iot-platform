-- 来源关系解释追加版本，旧解释保留，修订后按发生时间重建有效图。
ALTER TABLE farm.cycle_batch_links ADD COLUMN interpretation_version bigint NOT NULL DEFAULT 1;
ALTER TABLE farm.cycle_batch_links DROP CONSTRAINT cycle_batch_links_cycle_id_batch_id_introduced_by_revision__key;
ALTER TABLE farm.cycle_batch_links ADD UNIQUE(cycle_id,batch_id,introduced_by_revision_id,interpretation_version);
ALTER TABLE farm.form_template_versions ADD COLUMN required_attachments integer NOT NULL DEFAULT 0 CHECK(required_attachments BETWEEN 0 AND 20);
ALTER TABLE farm.production_events ADD COLUMN template_id uuid;
ALTER TABLE farm.production_events ADD COLUMN template_version integer;
ALTER TABLE farm.production_events ADD FOREIGN KEY(template_id,template_version) REFERENCES farm.form_template_versions(template_id,version);
