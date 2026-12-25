-- 0028_extraction_parts: a large stored result, a second time in parts (M07-13; spec D4, D6, D13).
--
--   * extraction_parts: one row per part of a record's set: its kind, its position among those of
--     its kind, the format of the set and the hash of its blob. The rows of a record are written in
--     one transaction after all of their blobs. They go with their record, and `part_hash` keeps the
--     blob from the purge as long as they are there.
--   No column holds text or an anchor. Nothing here decides who may see content.

CREATE TABLE extraction_parts (
    extraction_id uuid NOT NULL,
    kind text NOT NULL,
    position integer NOT NULL,
    format smallint NOT NULL,
    part_hash text NOT NULL,
    CONSTRAINT extraction_parts_pkey PRIMARY KEY (extraction_id, kind, position),
    CONSTRAINT extraction_parts_extraction_fk FOREIGN KEY (extraction_id)
        REFERENCES extractions (id) ON DELETE CASCADE,
    CONSTRAINT extraction_parts_kind_check CHECK (kind IN ('text', 'elements', 'failures')),
    CONSTRAINT extraction_parts_position_check CHECK (position >= 0),
    CONSTRAINT extraction_parts_format_check CHECK (format >= 1),
    CONSTRAINT extraction_parts_part_hash_hex CHECK (part_hash ~ '^[0-9a-f]{64}$')
);
CREATE INDEX extraction_parts_part_hash_idx ON extraction_parts (part_hash);
COMMENT ON TABLE extraction_parts IS
    'The blobs that hold a large extraction result in parts, made again from the result alone.';
COMMENT ON COLUMN extraction_parts.part_hash IS
    'The blob of the part. The purge counts it as a reference to that blob.';
