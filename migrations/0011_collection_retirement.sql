-- 0011_collection_retirement: the retired state of a collection (M12-12).
--
--   * collections.retired_at: when an operator retired the collection; NULL means live. The
--     permission evaluator reads a retired collection's items as deleted, so they are invisible in
--     every decision. Only brain.permissions.collection_states writes it.
--   No default, no backfill, no index, no trigger: every existing collection stays live, and
--   nothing existing is changed or dropped.

ALTER TABLE collections ADD COLUMN retired_at timestamptz;
COMMENT ON COLUMN collections.retired_at IS
    'When the collection was retired (its items are invisible to every decision); NULL means live.';
