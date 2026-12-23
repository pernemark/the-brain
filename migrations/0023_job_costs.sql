-- 0023_job_costs: job time and fetched bytes per source (M12-21).
--
--   * job_costs: totals of the job attempts that ended, per source, job kind and outcome ('dead'
--     is 'failed'). Totals only grow, so the size is bounded by sources and kinds and nothing is
--     purged. No row names a job, a run or an item. Nothing here decides who may see content.
--   * sync_runs.fetched_bytes: the length of the content fetched by the run's attempts. Runs
--     that exist have 0: the values start with the upgrade.

CREATE TABLE job_costs (
    source_id uuid NOT NULL,
    kind text NOT NULL,
    outcome text NOT NULL,
    attempts bigint NOT NULL,
    seconds double precision NOT NULL,
    PRIMARY KEY (source_id, kind, outcome),
    CONSTRAINT job_costs_source_fk FOREIGN KEY (source_id)
        REFERENCES sources (id) ON DELETE CASCADE,
    CONSTRAINT job_costs_outcome_check CHECK (outcome IN ('succeeded', 'failed')),
    CONSTRAINT job_costs_attempts_check CHECK (attempts >= 0),
    CONSTRAINT job_costs_seconds_check CHECK (seconds >= 0)
);
COMMENT ON TABLE job_costs IS
    'Attempts and seconds of ended job attempts per source, job kind and outcome.';

ALTER TABLE sync_runs
    ADD COLUMN fetched_bytes bigint NOT NULL DEFAULT 0,
    ADD CONSTRAINT sync_runs_fetched_bytes_check CHECK (fetched_bytes >= 0);
