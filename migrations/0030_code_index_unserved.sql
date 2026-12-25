-- 0030_code_index_unserved: a repository that the code index does not serve is recorded (M08-31;
-- spec D9, D13).
--
-- What the code index jobs saw of the newest manifest of each repository, for the gap report alone.
--   * unserved: how many jobs in a row found its archive taken by the indexer and not served by
--     Zoekt. It counts what the jobs saw, not the archives given.
--   * waited: whether the last job found an archive of the repository still waiting for the indexer.
--   No column holds a name or a path. Nothing here decides who may see content.

ALTER TABLE code_index_snapshots
    ADD COLUMN unserved integer NOT NULL DEFAULT 0,
    ADD COLUMN waited boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT code_index_snapshots_unserved_check CHECK (unserved >= 0);
COMMENT ON COLUMN code_index_snapshots.unserved IS
    'How many code index jobs in a row found the archive taken and not served.';
COMMENT ON COLUMN code_index_snapshots.waited IS
    'Whether an archive of the repository still waited when the last code index job looked.';
