CREATE TABLE visual_receipt (
  id VARCHAR(64) PRIMARY KEY,
  job_id VARCHAR(36) NOT NULL,
  owner_id VARCHAR(36) NOT NULL,
  asset_id VARCHAR(36) NOT NULL,
  revision INT NOT NULL,
  video_sha VARCHAR(64) NOT NULL,
  frame_sha VARCHAR(64) NOT NULL,
  time_ms BIGINT NOT NULL,
  object_key VARCHAR(240) NOT NULL,
  byte_size BIGINT NOT NULL,
  created BIGINT NOT NULL
);
CREATE INDEX ix_visual_job ON visual_receipt(job_id);
