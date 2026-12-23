-- 0019_code_index: the manifest of the code index (M08-5; spec D4, D5).
--
-- Zoekt holds an archive of a repository's files under a snapshot id. These tables say which asset
-- revision each archived file is, so a hit is mapped through the exact snapshot it came from, and
-- through nothing else.
--   * code_index_snapshots: one row per snapshot; the job keeps the two newest of a repository.
--   * code_index_files: one row per archived file. A hit without a row is dropped.
--   * Every foreign key cascades: a manifest never outlives its source, asset or revision, and
--     without its row a shard's file is never shown.
--   Nothing here decides who may see content.

CREATE TABLE code_index_snapshots (
    source_id uuid NOT NULL,
    repo_key text NOT NULL,
    snapshot char(64) NOT NULL,
    created_at timestamptz NOT NULL,
    files integer NOT NULL,
    PRIMARY KEY (source_id, repo_key, snapshot),
    CONSTRAINT code_index_snapshots_source_fk FOREIGN KEY (source_id)
        REFERENCES sources (id) ON DELETE CASCADE,
    CONSTRAINT code_index_snapshots_repo_key_check CHECK (repo_key ~ '^r[1-9][0-9]{0,18}$'),
    CONSTRAINT code_index_snapshots_snapshot_hex CHECK (snapshot ~ '^[0-9a-f]{64}$'),
    CONSTRAINT code_index_snapshots_files_check CHECK (files >= 1)
);
COMMENT ON TABLE code_index_snapshots IS
    'The archives of a repository given to the code index, the newest and the one before it.';
COMMENT ON COLUMN code_index_snapshots.created_at IS
    'When the snapshot was last given to the indexer; a snapshot used again counts as the newest.';
COMMENT ON COLUMN code_index_snapshots.files IS
    'The number of files archived. With fewer rows in code_index_files (a cascade) the shard holds '
    'files that nothing names.';

CREATE TABLE code_index_files (
    source_id uuid NOT NULL,
    repo_key text NOT NULL,
    snapshot char(64) NOT NULL,
    path text NOT NULL,
    asset_id uuid NOT NULL,
    revision_id uuid NOT NULL,
    PRIMARY KEY (source_id, repo_key, snapshot, path),
    CONSTRAINT code_index_files_snapshot_fk FOREIGN KEY (source_id, repo_key, snapshot)
        REFERENCES code_index_snapshots (source_id, repo_key, snapshot) ON DELETE CASCADE,
    CONSTRAINT code_index_files_revision_fk FOREIGN KEY (asset_id, revision_id)
        REFERENCES asset_revisions (asset_id, id) ON DELETE CASCADE,
    CONSTRAINT code_index_files_path_not_blank CHECK (btrim(path) <> '')
);
CREATE INDEX code_index_files_revision_idx ON code_index_files (asset_id, revision_id);
COMMENT ON TABLE code_index_files IS 'Which asset revision each file of an archive is.';
COMMENT ON COLUMN code_index_files.path IS 'The path in the repository, percent-escaped.';
