-- 0007_coverage: the coverage inventory (M02-6, spec D9, D8, D13, ADR 0003 rule 2).
--
--   * coverage_items: one row per live asset, with exactly one state and, for denied, skipped,
--     failed and stale, the reason code. A deleted asset or a tombstone has no row. The engine
--     writes a row in the same transaction as the catalog change that causes it, under the
--     source's sync_checkpoints row lock (brain.core.coverage); nothing else writes it.
--   * coverage_counts: per (source_id, collection_id) a count per state and a total, over the
--     live assets only (assets.deleted_at IS NULL). The total counts live assets, not coverage
--     rows, so an asset without a row shows as a gap: the six counts then sum to less than the
--     total. An asset without a collection is its own group (collection_id NULL).
--     The view is raw and unfiltered: it is operator data. Counts for callers are filtered by
--     brain.permissions (M03-4) and never read this view.
--   * Existing live assets get their row from the catalog (see the end).

-- Lets coverage_items name the asset's source, so a row cannot sit under another source.
ALTER TABLE assets ADD CONSTRAINT assets_id_source_key UNIQUE (id, source_id);

CREATE TABLE coverage_items (
    asset_id uuid PRIMARY KEY,
    source_id uuid NOT NULL,
    collection_id uuid,
    state text NOT NULL,
    reason text,
    updated_at timestamptz NOT NULL,
    CONSTRAINT coverage_items_asset_fk FOREIGN KEY (asset_id, source_id)
        REFERENCES assets (id, source_id) ON DELETE CASCADE,
    CONSTRAINT coverage_items_collection_fk FOREIGN KEY (collection_id, source_id)
        REFERENCES collections (id, source_id),
    CONSTRAINT coverage_items_state_check
        CHECK (state IN ('discovered', 'indexed', 'stale', 'denied', 'skipped', 'failed')),
    CONSTRAINT coverage_items_reason_required
        CHECK (state NOT IN ('denied', 'skipped', 'failed') OR reason IS NOT NULL),
    CONSTRAINT coverage_items_reason_absent
        CHECK (state NOT IN ('discovered', 'indexed') OR reason IS NULL),
    CONSTRAINT coverage_items_reason_clean
        CHECK (reason IS NULL OR (btrim(reason) <> '' AND char_length(reason) <= 200))
);
CREATE INDEX coverage_items_source_state_idx ON coverage_items (source_id, state);
COMMENT ON TABLE coverage_items IS
    'The coverage state of each live asset (D9). One row per live asset; none for a deleted asset or '
    'a tombstone. Written only by brain.core.coverage, in the transaction of the catalog change.';
COMMENT ON COLUMN coverage_items.reason IS
    'A fixed reason code, never exception text: the error class for failed, denied for denied, the '
    'rule or the reason discover reported for skipped, newer_revision for stale. NULL for '
    'discovered and indexed.';
COMMENT ON COLUMN coverage_items.collection_id IS
    'The asset''s collection when the row was written (a copy; the counts view reads assets).';

CREATE VIEW coverage_counts AS
SELECT
    a.source_id,
    a.collection_id,
    count(*) FILTER (WHERE c.state = 'discovered') AS discovered,
    count(*) FILTER (WHERE c.state = 'indexed') AS indexed,
    count(*) FILTER (WHERE c.state = 'stale') AS stale,
    count(*) FILTER (WHERE c.state = 'denied') AS denied,
    count(*) FILTER (WHERE c.state = 'skipped') AS skipped,
    count(*) FILTER (WHERE c.state = 'failed') AS failed,
    count(*) AS total
FROM assets a
LEFT JOIN coverage_items c ON c.asset_id = a.id
WHERE a.deleted_at IS NULL
GROUP BY a.source_id, a.collection_id;
COMMENT ON VIEW coverage_counts IS
    'Operator-only, unfiltered coverage counts per source and collection over live assets. Never '
    'serve it to a caller: counts for callers go through brain.permissions (ADR 0003 rule 2).';

-- Existing live assets: the state their current revision says. An asset with no current revision
-- is failed when its latest change is a failure record (reason 'unrecorded': the code was not
-- kept), otherwise discovered (known, nothing fetched; a reconcile ingests it, except an asset
-- that only a skipped listing without a revision created, which stays discovered).
INSERT INTO coverage_items (asset_id, source_id, collection_id, state, reason, updated_at)
SELECT
    a.id,
    a.source_id,
    a.collection_id,
    CASE
        WHEN r.crawl_status = 'fetched' THEN 'indexed'
        WHEN r.crawl_status IS NOT NULL THEN r.crawl_status
        WHEN l.kind = 'failed' THEN 'failed'
        ELSE 'discovered'
    END,
    CASE
        WHEN r.crawl_status IN ('failed', 'denied', 'skipped') THEN r.reason
        WHEN r.crawl_status IS NULL AND l.kind = 'failed' THEN 'unrecorded'
    END,
    now()
FROM assets a
LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id
LEFT JOIN LATERAL (
    SELECT c.kind FROM asset_changes c WHERE c.asset_id = a.id ORDER BY c.seq DESC LIMIT 1
) l ON true
WHERE a.deleted_at IS NULL;
