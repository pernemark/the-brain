-- 0006_sync: the sync engine's tables and the catalog changes it needs (M02-5, spec D3, D5, D8, D13).
--
--   * sync_checkpoints: one row per source, the position in its change stream. A NULL checkpoint
--     means "no checkpoint": a row inserted only to be locked (insert, then SELECT ... FOR UPDATE)
--     never turns the source's first sync into an incremental one. The row lock serialises the
--     syncs and reconciliations of one source (lock order: this row, then asset rows).
--   * sync_runs: one row per run, written in its own short transaction, so a batch that rolls back
--     still leaves its run with a non-success status and the error class in `counts`.
--   * asset_revisions.reason: a fixed reason code for failed, denied and skipped, NULL for fetched.
--   * asset_changes.seq orders the changes of an asset, also those written in one transaction.
--   * asset_changes.kind gains `failed` (an item that could not be recorded as the source reported).
--   * permission_evidence is append-only: no UPDATE of a row, ever. Cached permission decisions are
--     keyed on the evidence id and assume the row behind it never changes (M03-2, M02-10 6).
--   * jobs_expired_lease_idx serves the expired-lease scans of the job queue (M02-4).

CREATE TABLE sync_checkpoints (
    source_id uuid PRIMARY KEY,
    checkpoint jsonb,
    updated_at timestamptz NOT NULL,
    CONSTRAINT sync_checkpoints_source_fk FOREIGN KEY (source_id) REFERENCES sources (id),
    CONSTRAINT sync_checkpoints_is_string CHECK (checkpoint IS NULL OR jsonb_typeof(checkpoint) = 'string')
);
COMMENT ON TABLE sync_checkpoints IS
    'The last committed position in a source''s change stream. NULL checkpoint: none (a backfill).';

CREATE TABLE sync_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid NOT NULL,
    kind text NOT NULL,
    job_key text,
    started_at timestamptz NOT NULL,
    finished_at timestamptz,
    status text NOT NULL DEFAULT 'running',
    counts jsonb NOT NULL DEFAULT '{}',
    CONSTRAINT sync_runs_source_fk FOREIGN KEY (source_id) REFERENCES sources (id),
    CONSTRAINT sync_runs_kind_check CHECK (kind IN ('backfill', 'incremental', 'reconcile')),
    CONSTRAINT sync_runs_status_check CHECK (status IN ('running', 'succeeded', 'failed')),
    CONSTRAINT sync_runs_counts_is_object CHECK (jsonb_typeof(counts) = 'object'),
    CONSTRAINT sync_runs_finished_when_not_running CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE INDEX sync_runs_source_idx ON sync_runs (source_id, started_at);
-- A retried reconcile job reuses its own run (found by the job's idempotency key), so its per-run
-- change keys are replayed, never new ones.
CREATE UNIQUE INDEX sync_runs_reconcile_job_key ON sync_runs (job_key)
    WHERE kind = 'reconcile' AND job_key IS NOT NULL;
COMMENT ON TABLE sync_runs IS 'One row per sync or reconcile run, with its outcome and counts.';

ALTER TABLE asset_revisions ADD COLUMN reason text;
UPDATE asset_revisions SET reason = 'unrecorded' WHERE crawl_status <> 'fetched';
ALTER TABLE asset_revisions
    ADD CONSTRAINT asset_revisions_reason_iff_not_fetched
        CHECK ((crawl_status = 'fetched') = (reason IS NULL)),
    ADD CONSTRAINT asset_revisions_reason_not_blank CHECK (reason IS NULL OR btrim(reason) <> '');
COMMENT ON COLUMN asset_revisions.reason IS
    'A fixed reason code for a revision that is not fetched (failed: the error class; denied; '
    'skipped: the rule or the reason discover reported). Never exception text. NULL when fetched.';

-- The order of an asset's changes: `now()` is the same for a whole transaction, so `observed_at`
-- cannot order rows written together. Reconcile re-ingests an asset whose latest change is `failed`.
ALTER TABLE asset_changes ADD COLUMN seq bigint GENERATED ALWAYS AS IDENTITY;
CREATE INDEX asset_changes_asset_seq_idx ON asset_changes (asset_id, seq);

ALTER TABLE asset_changes DROP CONSTRAINT asset_changes_kind_check;
ALTER TABLE asset_changes ADD CONSTRAINT asset_changes_kind_check
    CHECK (kind IN ('added', 'changed', 'renamed', 'deleted', 'restored', 'ignored', 'failed'));

-- (The BEGIN below opens a PL/pgSQL block, not a transaction: the migration runner supplies that.)
CREATE FUNCTION permission_evidence_refuse_update() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'permission evidence is append-only: record new evidence instead'
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;
CREATE TRIGGER permission_evidence_append_only BEFORE UPDATE ON permission_evidence
    FOR EACH ROW EXECUTE FUNCTION permission_evidence_refuse_update();

CREATE INDEX jobs_expired_lease_idx ON jobs (lease_until) WHERE state = 'running';
