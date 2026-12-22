-- 0015_extraction_limits: the deployment limits in the key of an extraction record (M07-3; the
-- binding ruling of the M07-2 Architect review).
--
--   * A too_large or timeout failure depends on max_item_bytes and the extraction timeout, so its
--     row holds both, and they are part of the key. Every other row holds neither.
--   * Rows of those two reasons written before this have no limits. No deployment has one (no
--     adapter existed); a development database may. They are removed with the links that name
--     them, so those revisions are pending at the next run.

DELETE FROM revision_extractions WHERE extraction_id IN (
    SELECT id FROM extractions WHERE status = 'failed' AND reason IN ('too_large', 'timeout')
);
DELETE FROM extractions WHERE status = 'failed' AND reason IN ('too_large', 'timeout');

ALTER TABLE extractions
    ADD COLUMN max_item_bytes bigint,
    ADD COLUMN timeout_ms integer,
    ADD CONSTRAINT extractions_max_item_bytes_iff_limit CHECK (
        (status = 'failed' AND coalesce(reason IN ('too_large', 'timeout'), false))
        = (max_item_bytes IS NOT NULL)
    ),
    ADD CONSTRAINT extractions_timeout_ms_iff_limit CHECK (
        (status = 'failed' AND coalesce(reason IN ('too_large', 'timeout'), false))
        = (timeout_ms IS NOT NULL)
    ),
    ADD CONSTRAINT extractions_max_item_bytes_range
        CHECK (max_item_bytes BETWEEN 1 AND 4294967296),
    ADD CONSTRAINT extractions_timeout_ms_range CHECK (timeout_ms BETWEEN 1 AND 86400000),
    DROP CONSTRAINT extractions_key,
    ADD CONSTRAINT extractions_key UNIQUE NULLS NOT DISTINCT
        (content_hash, media_type, extractor, extractor_version, max_item_bytes, timeout_ms);

COMMENT ON COLUMN extractions.max_item_bytes IS
    'The size limit that applied, for a too_large or timeout failure only.';
COMMENT ON COLUMN extractions.timeout_ms IS
    'The extraction timeout that applied, for a too_large or timeout failure only.';
