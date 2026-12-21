-- 0004_content_objects: the ledger of blobs in the content store (M02-3, spec D1, D6).
--
-- The content store (S3 API) holds the bytes, addressed by their SHA-256 (`sha256/<aa>/<hash>`);
-- a blob never changes because its key is its hash. This table records each blob once: its size and
-- the media type of the first put. It is written by brain.core.content_store implementations in the
-- same call as the put (`ON CONFLICT DO NOTHING`), so a second put of the same bytes adds no row.
-- Nothing here decides who may see content (ADR 0003): a blob has no permissions of its own.

CREATE TABLE content_objects (
    content_hash char(64) PRIMARY KEY,
    size bigint NOT NULL,
    media_type text NOT NULL,
    stored_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT content_objects_hash_hex CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT content_objects_size_check CHECK (size >= 0),
    CONSTRAINT content_objects_media_type_not_blank CHECK (btrim(media_type) <> '')
);
COMMENT ON TABLE content_objects IS
    'One row per blob in the content store, keyed by lower-case hex SHA-256 of its bytes.';
COMMENT ON COLUMN content_objects.media_type IS 'The media type given with the first put of the bytes.';
