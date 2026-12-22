-- 0012_extraction_records: extraction results and failures, and which record each fetched
-- revision uses (M07-2; spec D4, D9).
--
--   * extractions: one row per (source blob, media type essence, extractor, version). It holds the
--     hash of the stored result blob, or a failure reason code. Rows are never updated, so an id
--     names one immutable result or failure.
--   * revision_extractions: the record a fetched revision uses, or the outcome no_extractor.
--   No column holds extracted text, a title or a path. Nothing here decides who may see content.
--   The reason list is the FAILURE_REASONS of brain.extraction.document_policy (a test ties them).

CREATE TABLE extractions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    content_hash text NOT NULL,
    media_type text NOT NULL,
    extractor text NOT NULL,
    extractor_version text NOT NULL,
    status text NOT NULL,
    reason text,
    result_hash text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT extractions_key UNIQUE (content_hash, media_type, extractor, extractor_version),
    CONSTRAINT extractions_content_hash_hex CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT extractions_status_check CHECK (status IN ('extracted', 'failed')),
    CONSTRAINT extractions_reason_iff_failed CHECK ((status = 'failed') = (reason IS NOT NULL)),
    CONSTRAINT extractions_reason_check CHECK (reason IN (
        'unsupported_media_type', 'too_large', 'encrypted', 'corrupt',
        'timeout', 'extractor_error', 'invalid_output', 'output_too_large'
    )),
    CONSTRAINT extractions_result_iff_extracted
        CHECK ((status = 'extracted') = (result_hash IS NOT NULL)),
    CONSTRAINT extractions_result_hash_hex CHECK (result_hash ~ '^[0-9a-f]{64}$')
);
COMMENT ON TABLE extractions IS
    'One immutable extraction result or failure per source blob, media type, extractor and version.';
COMMENT ON COLUMN extractions.result_hash IS
    'The blob of the encoded result. A purge must count it as a reference to that blob (M12-6).';

CREATE TABLE revision_extractions (
    revision_id uuid PRIMARY KEY,
    asset_id uuid NOT NULL,
    selection text NOT NULL,
    outcome text NOT NULL,
    extraction_id uuid,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT revision_extractions_revision_fk FOREIGN KEY (revision_id)
        REFERENCES asset_revisions (id) ON DELETE CASCADE,
    CONSTRAINT revision_extractions_asset_revision_fk FOREIGN KEY (asset_id, revision_id)
        REFERENCES asset_revisions (asset_id, id) ON DELETE CASCADE,
    CONSTRAINT revision_extractions_extraction_fk FOREIGN KEY (extraction_id)
        REFERENCES extractions (id),
    CONSTRAINT revision_extractions_outcome_check
        CHECK (outcome IN ('extracted', 'failed', 'no_extractor')),
    CONSTRAINT revision_extractions_record_iff_extractor
        CHECK ((outcome <> 'no_extractor') = (extraction_id IS NOT NULL))
);
COMMENT ON TABLE revision_extractions IS
    'The extraction record a fetched revision uses, and the extractor selection it was made under.';
