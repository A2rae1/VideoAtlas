ALTER TABLE work_job ADD COLUMN deadline_at BIGINT NOT NULL DEFAULT 0;
UPDATE work_job SET deadline_at=created + CASE
    WHEN kind='ASK' THEN 600000
    WHEN kind='INGEST' THEN 14400000
    ELSE 3600000 END
WHERE state IN ('QUEUED','READY','RUNNING');
CREATE INDEX idx_job_deadline ON work_job(state,deadline_at);
