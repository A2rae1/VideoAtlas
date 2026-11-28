CREATE TABLE processing_preview (
  job_id VARCHAR(36) NOT NULL,generation INT NOT NULL,asset_id VARCHAR(36) NOT NULL,
  revision INT NOT NULL,span_id VARCHAR(100) NOT NULL,start_ms BIGINT NOT NULL,
  end_ms BIGINT NOT NULL,page_no INT,text_body TEXT NOT NULL,source VARCHAR(20) NOT NULL,
  PRIMARY KEY(job_id,generation,span_id)
);
CREATE INDEX ix_preview_asset ON processing_preview(asset_id,revision);
