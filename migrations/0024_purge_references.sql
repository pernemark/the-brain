-- 0024_purge_references: what the purge of unused blobs reads (M12-29; spec D13).
--
--   * An index on each column that refers to a blob, so that the purge finds a blob's references
--     without reading the whole table: asset_revisions.content_hash and extractions.result_hash.
--   * An index on the links to an extraction record: the foreign key makes PostgreSQL look for them
--     at every record that is deleted.
--   * content_objects.stored_at is from now on the time of the last put, not of the first: a put of
--     bytes the store already holds sets it again, before and after it writes the object.

CREATE INDEX asset_revisions_content_hash_idx ON asset_revisions (content_hash)
    WHERE content_hash IS NOT NULL;
CREATE INDEX extractions_result_hash_idx ON extractions (result_hash)
    WHERE result_hash IS NOT NULL;
CREATE INDEX revision_extractions_extraction_idx ON revision_extractions (extraction_id)
    WHERE extraction_id IS NOT NULL;

COMMENT ON COLUMN content_objects.stored_at IS
    'When the bytes were last put. The purge leaves a blob alone until this is a day old.';
