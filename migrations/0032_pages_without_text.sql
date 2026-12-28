-- 0032_pages_without_text: how many pages of a document gave no text (M07-15; spec D4, D9).
--
--   * NULL: not counted, for a record that is older, failed or of another layout.
--   * A number only; it holds no text and decides nothing about who may see content.

ALTER TABLE extractions ADD COLUMN pages_without_text integer;
ALTER TABLE extractions ADD CONSTRAINT extractions_pages_without_text_check
    CHECK (pages_without_text >= 0);
COMMENT ON COLUMN extractions.pages_without_text IS
    'Pages of the document from which no text was read; NULL where they are not counted.';
