-- 0005_jobs: the durable job queue (M02-4, ADR 0001, spec D8).
--
-- Jobs live in PostgreSQL and are leased with FOR UPDATE SKIP LOCKED (brain.core.jobs); there is no
-- separate broker. Rules the schema encodes:
--   * `idempotency_key` is unique: enqueueing a key again never adds a row (D8).
--   * `state` is one of queued, running, succeeded, failed, dead. `failed` means "the last attempt
--     failed and a retry is scheduled at run_after"; `dead` means the attempts are used up.
--   * A job is `running` exactly when it has a lease owner and a lease expiry. A running job whose
--     `lease_until` has passed is leasable again (crash recovery), so a restarted worker never loses
--     a job and a job is never run by two workers while its lease holds.
--   * `attempts` counts leases taken (it is also the fencing token of the lease) and never exceeds
--     `max_attempts`.
--   * `last_error` holds at most 2000 characters: the failure's class name and a fixed text, never a
--     payload value or an exception's own text (the worker enforces what goes in).
--   * Every time is a timestamptz supplied by the caller's clock, never now(), so tests control it.

CREATE TABLE jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}',
    idempotency_key text NOT NULL,
    state text NOT NULL DEFAULT 'queued',
    attempts integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 5,
    run_after timestamptz NOT NULL,
    lease_owner text,
    lease_until timestamptz,
    last_error text,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    CONSTRAINT jobs_idempotency_key_key UNIQUE (idempotency_key),
    CONSTRAINT jobs_kind_not_blank CHECK (btrim(kind) <> ''),
    CONSTRAINT jobs_idempotency_key_not_blank CHECK (btrim(idempotency_key) <> ''),
    CONSTRAINT jobs_payload_is_object CHECK (jsonb_typeof(payload) = 'object'),
    CONSTRAINT jobs_state_check CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'dead')),
    CONSTRAINT jobs_max_attempts_check CHECK (max_attempts >= 1),
    CONSTRAINT jobs_attempts_check CHECK (attempts >= 0 AND attempts <= max_attempts),
    CONSTRAINT jobs_lease_matches_state CHECK (
        (state = 'running') = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)
        AND (lease_owner IS NULL) = (lease_until IS NULL)
    ),
    CONSTRAINT jobs_lease_owner_not_blank CHECK (lease_owner IS NULL OR btrim(lease_owner) <> ''),
    CONSTRAINT jobs_last_error_length CHECK (last_error IS NULL OR char_length(last_error) <= 2000)
);
COMMENT ON TABLE jobs IS 'The durable job queue: one row per job, leased by workers (ADR 0001).';
COMMENT ON COLUMN jobs.idempotency_key IS 'Unique; a second enqueue with the same key returns the existing job.';
COMMENT ON COLUMN jobs.state IS
    'queued, running, succeeded, failed (retry scheduled at run_after) or dead (attempts used up).';
COMMENT ON COLUMN jobs.attempts IS 'Leases taken so far; the lease of attempt n is fenced by n.';
COMMENT ON COLUMN jobs.last_error IS 'Failure class name and fixed text, at most 2000 characters; no payload or exception text.';

-- Leasing scans the live jobs in due order; finished jobs stay out of the index.
CREATE INDEX jobs_due_idx ON jobs (run_after, created_at, id)
    WHERE state IN ('queued', 'failed', 'running');
