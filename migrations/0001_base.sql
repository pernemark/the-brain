-- 0001_base: the first migration. The catalog tables arrive with M02-1.
-- `schema_migrations` itself is created by the runner (brain.core.migrate), under its lock.
CREATE TABLE brain_instance (
    id boolean PRIMARY KEY DEFAULT true CHECK (id),
    created_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO brain_instance DEFAULT VALUES;
COMMENT ON TABLE brain_instance IS 'Singleton row: one per database, written by migration 0001.';
