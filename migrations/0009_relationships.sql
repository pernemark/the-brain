-- 0009_relationships: the relationship store (M09-2): relationships between assets and the evidence
-- that supports each one. Spec D10, D4, D6, D8, D13 and standing rule 2.
--
-- Rules the schema encodes:
--   * A relationship is (subject asset, predicate, object key). The object key is the normalised
--     reference target; the resolved object asset may change without changing the identity.
--   * Every claim is a row of relationship_evidence: the evidence asset and revision, the anchor
--     text, the method, a review status, an optional qualifier and, for inferred methods, a score.
--   * Nothing here is a permission decision. Reads filter deleted assets and non-current revisions.

CREATE TABLE relationships (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_asset_id uuid NOT NULL REFERENCES assets (id) ON DELETE CASCADE,
    predicate text NOT NULL,
    object_key text NOT NULL,
    object_asset_id uuid REFERENCES assets (id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT relationships_identity_key UNIQUE (subject_asset_id, predicate, object_key),
    CONSTRAINT relationships_predicate_form CHECK (predicate ~ '^[a-z][a-z_]{0,62}$'),
    CONSTRAINT relationships_object_key_form CHECK (object_key ~ '^[a-z][a-z0-9_]{0,31}:.'),
    CONSTRAINT relationships_object_key_size CHECK (octet_length(object_key) <= 2048)
);
CREATE INDEX relationships_object_asset_idx ON relationships (object_asset_id);
CREATE INDEX relationships_object_key_idx ON relationships (object_key);
COMMENT ON TABLE relationships IS
    'One row per (subject asset, predicate, object key). Catalog data, not content and not a '
    'permission decision: reads filter deleted assets and non-current revisions (standing rule 2).';
COMMENT ON COLUMN relationships.object_key IS
    'The normalised reference target (a prefix, a colon and a rest). It comes from the evidence '
    'asset''s content, so it is shown only with visible evidence. Not a permission decision.';
COMMENT ON COLUMN relationships.object_asset_id IS
    'The resolved object asset, or NULL. May change on a new resolution. Reads treat a deleted '
    'object asset as unresolved. Not a permission decision.';

CREATE TABLE relationship_evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    relationship_id uuid NOT NULL REFERENCES relationships (id) ON DELETE CASCADE,
    evidence_asset_id uuid NOT NULL,
    evidence_revision_id uuid NOT NULL,
    anchor text NOT NULL,
    method text NOT NULL,
    review_status text NOT NULL,
    qualifier text,
    score double precision,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    reviewed_at timestamptz,
    CONSTRAINT relationship_evidence_revision_fk FOREIGN KEY (evidence_asset_id, evidence_revision_id)
        REFERENCES asset_revisions (asset_id, id) ON DELETE CASCADE,
    CONSTRAINT relationship_evidence_claim_key
        UNIQUE NULLS NOT DISTINCT (relationship_id, evidence_revision_id, method, anchor, qualifier),
    CONSTRAINT relationship_evidence_review_status_check
        CHECK (review_status IN ('explicit', 'candidate', 'confirmed', 'rejected')),
    CONSTRAINT relationship_evidence_method_form CHECK (method ~ '^[a-z][a-z_]{0,62}$'),
    CONSTRAINT relationship_evidence_anchor_form CHECK (anchor <> '' AND char_length(anchor) <= 4096),
    CONSTRAINT relationship_evidence_qualifier_form
        CHECK (qualifier IS NULL OR (qualifier <> '' AND octet_length(qualifier) <= 1024)),
    CONSTRAINT relationship_evidence_score_matches_status
        CHECK ((review_status = 'explicit') = (score IS NULL)),
    CONSTRAINT relationship_evidence_score_range
        CHECK (score IS NULL OR (score = score AND score >= 0 AND score <= 1)),
    CONSTRAINT relationship_evidence_reviewed_not_explicit
        CHECK (reviewed_at IS NULL OR review_status <> 'explicit')
);
CREATE INDEX relationship_evidence_relationship_idx ON relationship_evidence (relationship_id);
CREATE INDEX relationship_evidence_revision_idx
    ON relationship_evidence (evidence_asset_id, evidence_revision_id);
COMMENT ON TABLE relationship_evidence IS
    'The support of a relationship: evidence asset, revision, anchor text and method. Only the '
    'current revision of the evidence asset is read. Not a permission decision; reads filter '
    'deleted assets and non-current revisions (standing rule 2).';
COMMENT ON COLUMN relationship_evidence.review_status IS
    'explicit for an explicit method; candidate, confirmed or rejected for an inferred one. '
    'Not a permission decision.';
COMMENT ON COLUMN relationship_evidence.reviewed_at IS
    'When set_review last changed an inferred row; orders reviews so one carries to a new revision.';
