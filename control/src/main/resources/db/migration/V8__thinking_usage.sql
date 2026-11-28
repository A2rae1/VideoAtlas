ALTER TABLE model_call ADD COLUMN call_profile VARCHAR(32) NOT NULL DEFAULT 'standard';
ALTER TABLE model_call ADD COLUMN reasoning_tokens BIGINT NOT NULL DEFAULT 0;
