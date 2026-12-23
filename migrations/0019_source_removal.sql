-- 0019_source_removal: a source the operator removed for good (M13-4, spec D5, D13).
--
--   * sources.removed_at: when the source was removed; NULL for every existing row. The CHECK makes
--     a removed source a disabled one whatever code writes it, so everything that asks `enabled`
--     (permission decisions, scheduler, engine) hides or skips it with no test of its own.
--   * Written only by brain.core.catalog.source_removal. Nothing clears it. The row keeps its name,
--     configuration, assets and runs; stored copies go with the retention purge (M12-6).
--   * sync_runs_source_kind_idx: the latest run of a kind of one source is one index read, also
--     for a source with a long history of other kinds.

ALTER TABLE sources ADD COLUMN removed_at timestamptz;
ALTER TABLE sources ADD CONSTRAINT sources_removed_is_disabled
    CHECK (removed_at IS NULL OR NOT enabled);
COMMENT ON COLUMN sources.removed_at IS
    'When the operator removed the source; NULL: not removed. A removed source is disabled and is '
    'never revived; its name stays taken.';

CREATE INDEX sync_runs_source_kind_idx ON sync_runs (source_id, kind, started_at);
