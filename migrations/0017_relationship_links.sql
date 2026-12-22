-- 0017_relationship_links: which current revision the link job has parsed (M09-8; spec D4, D9,
-- D10).
--
--   * relationship_links: one row per parsed revision, holding what the parse was made from
--     (extraction record, digest of the asset location, digest of the tracker keys, method
--     version), for level triggering, and what came of it.
--   * extraction_id is compared, never joined.
--   * An asset keeps one row, for the revision last recorded.
--   No column holds content text, a path, a title, a URL or a key. Nothing here decides who may
--   see content.

CREATE TABLE relationship_links (
    revision_id uuid PRIMARY KEY REFERENCES asset_revisions (id) ON DELETE CASCADE,
    asset_id uuid NOT NULL,
    extraction_id uuid,
    location_digest text NOT NULL,
    keys_digest text NOT NULL,
    method_version integer NOT NULL,
    file_parser text,
    refused text,
    truncated boolean NOT NULL,
    parsed_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT relationship_links_location_hex CHECK (location_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT relationship_links_keys_hex CHECK (keys_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT relationship_links_version CHECK (method_version >= 1),
    CONSTRAINT relationship_links_file_parser CHECK (file_parser IN ('maven', 'openapi', 'sql')),
    CONSTRAINT relationship_links_refused_form CHECK (refused ~ '^[a-z_]{1,32}$'),
    CONSTRAINT relationship_links_refused_parser CHECK (refused IS NULL OR file_parser IS NOT NULL)
);
CREATE INDEX relationship_links_asset_idx ON relationship_links (asset_id);
COMMENT ON TABLE relationship_links IS
    'The inputs a current revision was last parsed for references from. Ids, digests and fixed '
    'reason codes only.';
