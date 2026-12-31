-- 0035_link_history: the history a source says its collection is in, and the one each stored link was
-- captured under (M12-106 decision 10).
--
--   * `collections.history` is what the last run named; `history_listed` the one at the last
--     reconcile that ended whole. `asset_revisions.link_history` is stored and compared with
--     `asset_revisions.canonical_url`.
--   * All three are nullable without a default: a row from before says nothing, which is what a
--     source that names no history says.

ALTER TABLE collections ADD COLUMN history text, ADD COLUMN history_listed text;
ALTER TABLE asset_revisions ADD COLUMN link_history text;
