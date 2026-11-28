ALTER TABLE work_job ADD COLUMN total_attempts BIGINT NOT NULL DEFAULT 0;
ALTER TABLE work_job ADD COLUMN retry_round INT NOT NULL DEFAULT 0;
UPDATE work_job SET total_attempts=attempts;
