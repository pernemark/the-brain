-- 0026_content_ledger_order: what the bucket check reads (M12-38; spec D13).
--
--   * An index on the hash in byte order. The check reads the ledger in pages `COLLATE "C"`, to merge
--     it with a listing of the bucket, and the primary key has the database's collation: without
--     this index each page reads and sorts what is left of the table.

CREATE INDEX content_objects_hash_c_idx ON content_objects (content_hash COLLATE "C");
