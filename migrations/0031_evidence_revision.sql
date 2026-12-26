-- 0031_evidence_revision: which text a permission evidence row was recorded for (M10-17; spec D5,
-- D13, amendment of 2026-12-26 "an older revision is read by those who could read it").
--
--   * revision_id: the fetched revision that was the item's current one when the row became the
--     current evidence, if the item was not deleted. Set by the statement that inserts the row
--     (brain.core.catalog.evidence), never afterwards: the rows stay append-only (0006). Null says
--     nothing about any text, and the rows recorded before this migration have it.
--   * The foreign key has no delete action: ON DELETE SET NULL would be an update, which the
--     append-only trigger refuses. It is checked at the commit, because a purge deletes the
--     revisions of an item before its evidence, in one transaction.

ALTER TABLE permission_evidence
    ADD COLUMN revision_id uuid,
    ADD CONSTRAINT permission_evidence_revision_fk FOREIGN KEY (asset_id, revision_id)
        REFERENCES asset_revisions (asset_id, id) DEFERRABLE INITIALLY DEFERRED;
COMMENT ON COLUMN permission_evidence.revision_id IS
    'The fetched revision that was current when this row became the current evidence of an item '
    'that was not deleted, or null. An older revision is read only by those whom its last known '
    'row names (brain.permissions.revision_facts).';
