-- 0013_relationship_inference: document vectors and the record of inferred revisions (M09-9;
-- spec D7, D10).
--
--   * relationship_vectors: one vector per revision and embedding space, little-endian float32,
--     tagged with the extraction record its text came from.
--   * relationship_inferences: which current revision was inferred under which space, method
--     version, extraction record and explicit targets, for level triggering.
--   No column holds content text. Nothing here decides who may see content.

CREATE TABLE relationship_vectors (
    revision_id uuid NOT NULL,
    asset_id uuid NOT NULL,
    space_key text NOT NULL,
    dimension integer NOT NULL,
    vector bytea NOT NULL,
    extraction_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (revision_id, space_key),
    CONSTRAINT relationship_vectors_revision_fk FOREIGN KEY (asset_id, revision_id)
        REFERENCES asset_revisions (asset_id, id) ON DELETE CASCADE,
    CONSTRAINT relationship_vectors_space_key_form CHECK (btrim(space_key) <> ''),
    CONSTRAINT relationship_vectors_dimension_range CHECK (dimension BETWEEN 1 AND 4096),
    CONSTRAINT relationship_vectors_length CHECK (octet_length(vector) = 4 * dimension)
);
CREATE INDEX relationship_vectors_space_idx ON relationship_vectors (space_key, revision_id);
COMMENT ON TABLE relationship_vectors IS
    'One document vector per revision and embedding space. Derived from content, so it is never '
    'returned by any surface. Not a permission decision.';

CREATE TABLE relationship_inferences (
    revision_id uuid PRIMARY KEY,
    asset_id uuid NOT NULL,
    space_key text,
    extraction_id uuid,
    targets_digest text NOT NULL,
    method_version integer NOT NULL,
    inferred_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT relationship_inferences_revision_fk FOREIGN KEY (asset_id, revision_id)
        REFERENCES asset_revisions (asset_id, id) ON DELETE CASCADE,
    CONSTRAINT relationship_inferences_space_key_form CHECK (btrim(space_key) <> ''),
    CONSTRAINT relationship_inferences_digest_hex CHECK (targets_digest ~ '^[0-9a-f]{64}$')
);
COMMENT ON TABLE relationship_inferences IS
    'The inputs a current revision was last inferred from. extraction_id is compared, never '
    'joined.';
