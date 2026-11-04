ALTER TABLE farm.media_assets ADD COLUMN upload_expires_at timestamptz;
UPDATE farm.media_assets SET upload_expires_at=created_at+interval '15 minutes' WHERE upload_state<>'VERIFIED';
