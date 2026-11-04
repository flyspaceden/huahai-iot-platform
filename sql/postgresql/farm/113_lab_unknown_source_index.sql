-- 同公司重复原件的已尝试记录按原件查询，不跨公司读取。
CREATE INDEX lab_unknown_source_attempt ON farm.lab_extraction_jobs(organization_id,source_sha256)
 WHERE model_attempted_at IS NOT NULL;
