-- 0016_search_index: the ledger of the document index (M08-3; spec D4, D5, D9).
--
--   * search_index_entries: one row per asset that has documents in the index, saying what they
--     were made from. An asset whose row differs from the catalog is indexed again.
--   * The foreign keys RESTRICT, so a purge of an asset, revision or source fails until it has
--     removed the documents and the row (M12-6): purged text never stays in the index unnoticed.
--   * extraction_id and evidence_id are copies with no foreign key: extraction records can be
--     removed by a later migration, and a changed id makes the asset pending anyway.
--   No column holds text, a title or a path. Nothing here decides who may see content.

CREATE TABLE search_index_entries (
    asset_id uuid PRIMARY KEY,
    source_id uuid NOT NULL,
    revision_id uuid NOT NULL,
    link_outcome text,
    extraction_id uuid,
    evidence_id uuid,
    meta_digest bytea NOT NULL,
    terms_layout text NOT NULL,
    index_name text NOT NULL,
    chunks integer NOT NULL,
    reason text,
    indexed_at timestamptz NOT NULL,
    CONSTRAINT search_index_entries_asset_fk FOREIGN KEY (asset_id)
        REFERENCES assets (id) ON DELETE RESTRICT,
    CONSTRAINT search_index_entries_source_fk FOREIGN KEY (source_id)
        REFERENCES sources (id) ON DELETE RESTRICT,
    CONSTRAINT search_index_entries_revision_fk FOREIGN KEY (revision_id)
        REFERENCES asset_revisions (id) ON DELETE RESTRICT,
    CONSTRAINT search_index_entries_link_outcome_check
        CHECK (link_outcome IN ('extracted', 'failed', 'no_extractor')),
    CONSTRAINT search_index_entries_meta_digest_length CHECK (octet_length(meta_digest) = 32),
    CONSTRAINT search_index_entries_chunks_range CHECK (chunks BETWEEN 1 AND 10000),
    CONSTRAINT search_index_entries_reason_check CHECK (reason IN (
        'unavailable', 'timeout', 'rate_limited', 'unauthorised', 'rejected',
        'invalid_response', 'adapter_error', 'too_many_chunks'
    ))
);
CREATE INDEX search_index_entries_source_idx ON search_index_entries (source_id, asset_id);
CREATE INDEX search_index_entries_revision_idx ON search_index_entries (revision_id);
COMMENT ON TABLE search_index_entries IS
    'What the documents of one asset in the search index were made from.';
COMMENT ON COLUMN search_index_entries.reason IS
    'Why the documents are incomplete: an embeddings failure reason or too_many_chunks.';
