-- 0022_extraction_stalls: revisions the extract job set aside, and why (M07-10 decision 1; spec D9).
--
--   * extraction_stalls: one row per revision that could not be extracted now. A stall says
--     something about this deployment at this time, not about the content, so it is no extraction
--     record and its reasons are not in FAILURE_REASONS. The row is deleted when the problem ends.
--   No column holds a hash, a path, a title, an endpoint or exception text. Nothing here decides who
--   may see content.

CREATE TABLE extraction_stalls (
    revision_id uuid PRIMARY KEY,
    asset_id uuid NOT NULL,
    selection text NOT NULL,
    reason text NOT NULL,
    extractor text,
    attempts integer NOT NULL,
    first_at timestamptz NOT NULL,
    last_at timestamptz NOT NULL,
    CONSTRAINT extraction_stalls_revision_fk FOREIGN KEY (revision_id)
        REFERENCES asset_revisions (id) ON DELETE CASCADE,
    CONSTRAINT extraction_stalls_asset_revision_fk FOREIGN KEY (asset_id, revision_id)
        REFERENCES asset_revisions (asset_id, id) ON DELETE CASCADE,
    CONSTRAINT extraction_stalls_reason_check CHECK (reason IN (
        'service_unavailable', 'blob_missing', 'blob_damaged', 'result_not_reproduced'
    )),
    CONSTRAINT extraction_stalls_extractor_iff_service
        CHECK ((reason = 'service_unavailable') = (extractor IS NOT NULL)),
    CONSTRAINT extraction_stalls_attempts_check CHECK (attempts >= 1)
);
COMMENT ON TABLE extraction_stalls IS
    'A revision the extract job could not extract now, with a fixed reason code and counts.';
