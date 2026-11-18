BEGIN;

ALTER TABLE farm.document_jobs ADD COLUMN started_at timestamptz;
ALTER TABLE farm.counting_jobs ADD COLUMN started_at timestamptz;

COMMIT;
