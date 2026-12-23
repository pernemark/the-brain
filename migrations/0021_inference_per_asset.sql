-- 0021_inference_per_asset: one inference row per asset (M09-13).
--
--   * The infer job now deletes an asset's rows of other revisions when it writes one, so it needs
--     to find them by asset.
--   * No row is deleted or changed here. Method version 2 makes every current revision pending
--     once, and each write drops the asset's old rows.

CREATE INDEX relationship_inferences_asset_idx ON relationship_inferences (asset_id);
COMMENT ON TABLE relationship_inferences IS
    'The inputs a current revision was last inferred from, one row per asset. extraction_id is '
    'compared, never joined.';
