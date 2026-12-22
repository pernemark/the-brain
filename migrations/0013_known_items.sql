-- 0013_known_items: the index behind a connector's known-items view (M04-15, spec D8, D13).
--
-- The view pages a source's live assets in code-point order of external_id (COLLATE "C"), which no
-- other index gives: the unique (source_id, external_id) index uses the database collation. The
-- order of an asset's changes already exists (asset_changes_asset_seq_idx, 0006). No column is added.

CREATE INDEX assets_source_live_external_idx ON assets (source_id, external_id COLLATE "C")
    WHERE deleted_at IS NULL;
