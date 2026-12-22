-- 0018_coverage_sources: whether a source's latest finished pass observed all of it (M10-10, D4, D9).
--
--   * sync_checkpoints.pass_partial: whether a committed batch of the sync pass in progress was
--     partial. It commits and rolls back with the checkpoint, so a resumed pass keeps it.
--   * coverage_sources: one row per source that has finished a pass, sync or reconcile; written
--     only by brain.core.coverage, under the source's checkpoint row lock. No row: no finished
--     pass, read as partial.
--   * Back-fill: every source with a succeeded run is recorded as not partial, as of its latest one.

ALTER TABLE sync_checkpoints ADD COLUMN pass_partial boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN sync_checkpoints.pass_partial IS
    'Whether a committed batch of the sync pass in progress did not observe the whole source.';

CREATE TABLE coverage_sources (
    source_id uuid PRIMARY KEY,
    partial boolean NOT NULL,
    finished_at timestamptz NOT NULL,
    CONSTRAINT coverage_sources_source_fk FOREIGN KEY (source_id) REFERENCES sources (id)
);
COMMENT ON TABLE coverage_sources IS
    'The outcome of each source''s latest finished pass. A source without a row has none.';
COMMENT ON COLUMN coverage_sources.source_id IS 'The source.';
COMMENT ON COLUMN coverage_sources.partial IS
    'True: the latest finished pass did not observe the whole source.';
COMMENT ON COLUMN coverage_sources.finished_at IS 'When that pass finished.';

INSERT INTO coverage_sources (source_id, partial, finished_at)
SELECT source_id, false, max(finished_at) FROM sync_runs WHERE status = 'succeeded'
GROUP BY source_id;
