-- 标准原件单独授权；已保存的版本及条款继续由既有历史触发器保护。
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER TABLE farm.media_assets DROP CONSTRAINT media_assets_upload_purpose_check;
ALTER TABLE farm.media_assets ADD CONSTRAINT media_assets_upload_purpose_check
 CHECK(upload_purpose IS NULL OR upload_purpose IN(
  'POND_MAP','ALERT_RULE_IMPORT','LAB_REPORT','QUALITY_REPORT','REPORT_STANDARD_SOURCE'
 ));
ALTER TABLE farm.report_standard_versions ADD COLUMN source_asset_id uuid,
 ADD CONSTRAINT standard_version_source_asset_fk FOREIGN KEY(organization_id,source_asset_id)
  REFERENCES farm.media_assets(organization_id,asset_id),
 ADD CONSTRAINT standard_version_source_payload_check CHECK(
  (source_asset_id IS NULL AND NOT (payload ? 'source_attachment'))
  OR (source_asset_id IS NOT NULL AND (
   payload->>'asset_id'=source_asset_id::text
   AND payload->'source_attachment'->>'asset_id'=source_asset_id::text
   AND payload->'source_attachment'->>'content_type'='application/pdf'
   AND payload->'source_attachment'->>'index_version'='STANDARD_PDF_PAGE_INDEX_V1'
   AND payload->'source_attachment'->>'sha256' ~ '^[0-9a-f]{64}$'
   AND (payload->'source_attachment'->>'page_count')::integer BETWEEN 1 AND 1000
   AND (payload->'source_attachment'->>'byte_size')::integer BETWEEN 1 AND 20000000
  ) IS TRUE)
 );
CREATE INDEX standard_version_source_asset ON farm.report_standard_versions(organization_id,source_asset_id)
 WHERE source_asset_id IS NOT NULL;
COMMIT;
