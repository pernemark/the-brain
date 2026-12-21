-- 0010_maintenance: run ownership, the stale-run sweep and the retention of finished jobs (M12-9).
--
--   * sync_runs.job_attempt: the attempt of the job (its key is `job_key`) that started the run.
--     `runs.set_counts` and `runs.finish` write only while that attempt still owns the row, so a
--     late writer cannot overwrite a sweep or a newer attempt. Rows from before this migration
--     stay NULL (no backfill): the sweep treats them by age alone.
--   * sync_runs_running_idx serves the sweep's read of the `running` rows.
--   * jobs_finished_idx serves the purge of finished (`succeeded`, `dead`) jobs, oldest first.
--   * jobs_kind_source_due_idx serves the "newer job of the same kind and source" probe that keeps
--     the scheduler's newest key.
--   * jobs_pipeline_run_idx serves the "another job of the same run" probe that keeps pipeline keys.
--   Nothing existing is changed or dropped, and nothing is deleted or rewritten.

ALTER TABLE sync_runs ADD COLUMN job_attempt integer;
ALTER TABLE sync_runs ADD CONSTRAINT sync_runs_job_attempt_check
    CHECK (job_attempt IS NULL OR (job_key IS NOT NULL AND job_attempt >= 1));
COMMENT ON COLUMN sync_runs.job_attempt IS
    'The attempt of the job named by job_key that started this run; NULL for a run from before 0010.';

CREATE INDEX sync_runs_running_idx ON sync_runs (started_at) WHERE status = 'running';
CREATE INDEX jobs_finished_idx ON jobs (updated_at, id) WHERE state IN ('succeeded', 'dead');
CREATE INDEX jobs_kind_source_due_idx ON jobs (kind, (payload->>'source_id'), run_after);
CREATE INDEX jobs_pipeline_run_idx ON jobs ((payload->>'run_id'))
    WHERE idempotency_key LIKE 'pipeline:%';
