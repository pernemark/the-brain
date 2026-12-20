-- 0002_catalog: the catalog (M02-1): sources, collections, assets, revisions, the change log and the
-- raw permission evidence connectors report. Spec section 5 "Asset and revision", D1, D6, D8, D13.
--
-- Rules the schema encodes:
--   * Every key is a UUID and every time is timestamptz.
--   * An asset is identified by (source_id, external_id). Re-applying a change never duplicates it.
--   * Deleting an asset at its source sets deleted_at; nothing is removed physically (retention is
--     an owner decision, D13). Rows are removed only by explicit deletes: deleting a source or a
--     collection that still has assets fails, deleting an asset removes its own history.
--   * Permission evidence is stored raw. Nothing in brain.core interprets principals; only
--     brain.permissions decides who may see content (ADR 0003, D5).

CREATE TABLE sources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    connector_type text NOT NULL,
    name text NOT NULL,
    config jsonb NOT NULL DEFAULT '{}',
    schedule text,
    reconcile_schedule text,
    enabled boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT sources_name_key UNIQUE (name),
    CONSTRAINT sources_connector_type_not_blank CHECK (btrim(connector_type) <> ''),
    CONSTRAINT sources_name_not_blank CHECK (btrim(name) <> ''),
    CONSTRAINT sources_config_is_object CHECK (jsonb_typeof(config) = 'object'),
    CONSTRAINT sources_schedule_not_blank CHECK (schedule IS NULL OR btrim(schedule) <> ''),
    CONSTRAINT sources_reconcile_schedule_not_blank
        CHECK (reconcile_schedule IS NULL OR btrim(reconcile_schedule) <> '')
);
COMMENT ON TABLE sources IS 'One row per configured source instance (D1).';
COMMENT ON COLUMN sources.config IS
    'Connector settings. Holds no secrets: credentials are a credential_ref naming a secret file.';

CREATE TABLE collections (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid NOT NULL,
    external_id text NOT NULL,
    name text NOT NULL,
    CONSTRAINT collections_source_fk FOREIGN KEY (source_id) REFERENCES sources (id),
    CONSTRAINT collections_source_external_key UNIQUE (source_id, external_id),
    -- Lets assets reference (collection, source) so an asset cannot sit in another source's collection.
    CONSTRAINT collections_id_source_key UNIQUE (id, source_id),
    CONSTRAINT collections_external_id_not_blank CHECK (btrim(external_id) <> '')
);
COMMENT ON TABLE collections IS 'A repository, space, project or share inside a source.';

CREATE TABLE assets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid NOT NULL,
    collection_id uuid,
    external_id text NOT NULL,
    path text NOT NULL,
    title text,
    canonical_url text,
    current_revision_id uuid,
    current_evidence_id uuid,
    deleted_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT assets_source_fk FOREIGN KEY (source_id) REFERENCES sources (id),
    CONSTRAINT assets_collection_fk FOREIGN KEY (collection_id, source_id)
        REFERENCES collections (id, source_id),
    CONSTRAINT assets_source_external_key UNIQUE (source_id, external_id),
    CONSTRAINT assets_external_id_not_blank CHECK (btrim(external_id) <> ''),
    CONSTRAINT assets_path_not_blank CHECK (btrim(path) <> '')
);
CREATE INDEX assets_collection_idx ON assets (collection_id) WHERE collection_id IS NOT NULL;
COMMENT ON TABLE assets IS
    'One row per item, identified by (source_id, external_id). A rename keeps the row; a deletion '
    'sets deleted_at in the transaction that observes it (D13).';
COMMENT ON COLUMN assets.current_evidence_id IS
    'The permission evidence that currently applies. NULL means no evidence, and no evidence reads '
    'as no access (D5): an unknown permission is never a grant. Interpreted only in brain.permissions.';
COMMENT ON COLUMN assets.current_revision_id IS
    'The latest revision observed, whatever its crawl_status; readers check the status.';
COMMENT ON COLUMN assets.deleted_at IS 'Set when the source deletes the item; cleared on restore.';

CREATE TABLE permission_evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id uuid NOT NULL,
    status text NOT NULL,
    principals text[] NOT NULL DEFAULT '{}',
    read_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT permission_evidence_asset_fk FOREIGN KEY (asset_id)
        REFERENCES assets (id) ON DELETE CASCADE,
    CONSTRAINT permission_evidence_asset_id_key UNIQUE (asset_id, id),
    CONSTRAINT permission_evidence_status_check CHECK (status IN ('known', 'unknown', 'error')),
    CONSTRAINT permission_evidence_principals_only_when_known
        CHECK (status = 'known' OR principals = '{}'),
    CONSTRAINT permission_evidence_principals_clean
        CHECK (array_position(principals, NULL) IS NULL AND array_position(principals, '') IS NULL)
);
CREATE INDEX permission_evidence_asset_idx ON permission_evidence (asset_id, recorded_at);
COMMENT ON TABLE permission_evidence IS
    'Raw permission evidence as a connector reported it, with when it was read. Stored, never '
    'interpreted, in brain.core: status unknown or error, or no row, reads as no access (D5).';
COMMENT ON COLUMN permission_evidence.principals IS
    'Normalised principals, only with status known. Written through brain.core.catalog.evidence.';

CREATE TABLE asset_revisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id uuid NOT NULL,
    source_revision text NOT NULL,
    content_hash char(64),
    media_type text,
    owner text,
    canonical_url text,
    crawl_status text NOT NULL,
    evidence_id uuid,
    fetched_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT asset_revisions_asset_fk FOREIGN KEY (asset_id)
        REFERENCES assets (id) ON DELETE CASCADE,
    CONSTRAINT asset_revisions_asset_revision_key UNIQUE (asset_id, source_revision),
    CONSTRAINT asset_revisions_asset_id_key UNIQUE (asset_id, id),
    CONSTRAINT asset_revisions_evidence_fk FOREIGN KEY (asset_id, evidence_id)
        REFERENCES permission_evidence (asset_id, id),
    CONSTRAINT asset_revisions_source_revision_not_blank CHECK (btrim(source_revision) <> ''),
    CONSTRAINT asset_revisions_crawl_status_check
        CHECK (crawl_status IN ('fetched', 'failed', 'denied', 'skipped')),
    CONSTRAINT asset_revisions_content_hash_hex CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT asset_revisions_hash_iff_fetched
        CHECK ((crawl_status = 'fetched') = (content_hash IS NOT NULL))
);
COMMENT ON TABLE asset_revisions IS 'What was observed of an asset at one source revision (D1).';
COMMENT ON COLUMN asset_revisions.content_hash IS
    'Lower-case hex SHA-256 of the content; present exactly when crawl_status is fetched.';
COMMENT ON COLUMN asset_revisions.evidence_id IS
    'The evidence in force when the revision was recorded (history only). Decisions use '
    'assets.current_evidence_id, in brain.permissions.';

ALTER TABLE assets
    ADD CONSTRAINT assets_current_revision_fk FOREIGN KEY (id, current_revision_id)
        REFERENCES asset_revisions (asset_id, id),
    ADD CONSTRAINT assets_current_evidence_fk FOREIGN KEY (id, current_evidence_id)
        REFERENCES permission_evidence (asset_id, id);

CREATE TABLE asset_changes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    asset_id uuid NOT NULL,
    kind text NOT NULL,
    source_revision text,
    old_path text,
    new_path text,
    change_key text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT asset_changes_asset_fk FOREIGN KEY (asset_id)
        REFERENCES assets (id) ON DELETE CASCADE,
    CONSTRAINT asset_changes_asset_change_key UNIQUE (asset_id, change_key),
    CONSTRAINT asset_changes_kind_check
        CHECK (kind IN ('added', 'changed', 'renamed', 'deleted', 'restored', 'ignored')),
    CONSTRAINT asset_changes_change_key_not_blank CHECK (btrim(change_key) <> ''),
    CONSTRAINT asset_changes_rename_has_both_paths
        CHECK (kind <> 'renamed' OR (old_path IS NOT NULL AND new_path IS NOT NULL
                                     AND old_path <> new_path))
);
CREATE INDEX asset_changes_asset_idx ON asset_changes (asset_id, observed_at);
COMMENT ON TABLE asset_changes IS
    'The change log. change_key identifies one observed event, so applying it again is a no-op (D8). '
    'Kind ignored records an event that changed nothing (for example a stale change to a deleted '
    'asset), so that replaying its key stays a no-op.';
