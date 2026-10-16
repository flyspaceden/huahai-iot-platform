-- 原采集信息不覆盖；后补时间和位置进入内容修订，作为新自动归档依据。
ALTER TABLE farm.photo_content_revisions ADD COLUMN location_override jsonb;
