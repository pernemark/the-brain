-- 0036_removed_revisions: an earlier revision whose stored copy an operator removed (M12-111;
-- spec D1, D13).
--
--   * `removed` is a new `crawl_status`. The row keeps its id, its item and its source revision,
--     and loses the media type, the owner and the link. Every reader of content asks for
--     `fetched`.
--   * The content hash stays until the stored bytes are gone or another row names them; then it
--     is cleared. A `removed` row is no reference to a blob.
--   * A `removed` row has a reason, so the rule of 0006 holds unchanged.

ALTER TABLE asset_revisions
    DROP CONSTRAINT asset_revisions_crawl_status_check,
    ADD CONSTRAINT asset_revisions_crawl_status_check
        CHECK (crawl_status IN ('fetched', 'failed', 'denied', 'skipped', 'removed')),
    DROP CONSTRAINT asset_revisions_hash_iff_fetched,
    ADD CONSTRAINT asset_revisions_hash_iff_fetched
        CHECK (crawl_status = 'removed' OR (crawl_status = 'fetched') = (content_hash IS NOT NULL)),
    ADD CONSTRAINT asset_revisions_removed_is_emptied
        CHECK (crawl_status <> 'removed'
               OR (media_type IS NULL AND owner IS NULL AND canonical_url IS NULL));
