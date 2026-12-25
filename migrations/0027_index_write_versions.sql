-- 0027_index_write_versions: a late write to the search index is refused (M12-75; spec D5, D6, D13).
--
--   * search_index_writes_seq: the version that every write to a document of the index carries. It is
--     taken on the session that holds the index locks, so whoever holds them next has a higher one.
--     The steps of 2^20 leave room for the partial updates, which add one each, and the start is
--     above the version of every document written before. CACHE 1: with a larger cache the next
--     holder could get the lower number.
--   * search_index_entries.compared: whether the documents are known to be what the entry says. False
--     for every row of today; the next index job compares them once.

CREATE SEQUENCE search_index_writes_seq AS bigint
    INCREMENT BY 1048576 START WITH 1048576 NO CYCLE CACHE 1;
COMMENT ON SEQUENCE search_index_writes_seq IS
    'The versions of the documents in the search index, one for each bulk call.';

ALTER TABLE search_index_entries ADD COLUMN compared boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN search_index_entries.compared IS
    'Whether the documents were written or compared since writes carry a version.';
