ALTER TABLE asset ADD COLUMN index_key VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE asset ADD COLUMN parser_fingerprint VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE asset ADD COLUMN embedding_model VARCHAR(180) NOT NULL DEFAULT '';
ALTER TABLE correction ADD COLUMN parser_fingerprint VARCHAR(64) NOT NULL DEFAULT '';
CREATE INDEX ix_job_asset_kind ON work_job(asset_id,kind,state);
