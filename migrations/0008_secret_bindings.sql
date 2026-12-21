-- 0008_secret_bindings: the operator's per-source secret allow-list (M12-7, spec D5, D7).
--
--   * source_secret_bindings: per source, the secret names the operator bound to it and the
--     SHA-256 of the source's configuration they were bound for. Names only, never values.
--   * Keyed by the source id and deleted with its source, so a source recreated under the same
--     name starts unbound.
--   * No rows are added: every existing source reads no secret until the operator binds it.

-- Every element is a secret name (brain.core.secret_refs.is_secret_name): ASCII letters, digits,
-- '_', '.' and '-', starting with a letter or digit, at most 128 characters, no '..'. A NULL
-- element is left to its own check.
CREATE FUNCTION secret_names_are_names(names text[]) RETURNS boolean
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    RETURN coalesce(
        (SELECT bool_and(name ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$' AND strpos(name, '..') = 0)
         FROM unnest(names) AS name),
        true
    );

CREATE FUNCTION secret_names_are_distinct(names text[]) RETURNS boolean
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    RETURN (SELECT count(DISTINCT name) = count(name) FROM unnest(names) AS name);

CREATE TABLE source_secret_bindings (
    source_id uuid PRIMARY KEY REFERENCES sources (id) ON DELETE CASCADE,
    config_digest text NOT NULL,
    secret_names text[] NOT NULL,
    bound_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT source_secret_bindings_digest_check CHECK (config_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT source_secret_bindings_count_check
        CHECK (array_ndims(secret_names) = 1 AND cardinality(secret_names) BETWEEN 1 AND 64),
    CONSTRAINT source_secret_bindings_no_null_check
        CHECK (array_position(secret_names, NULL) IS NULL),
    CONSTRAINT source_secret_bindings_names_check CHECK (secret_names_are_names(secret_names)),
    CONSTRAINT source_secret_bindings_distinct_check
        CHECK (secret_names_are_distinct(secret_names))
);
COMMENT ON TABLE source_secret_bindings IS
    'The secret names the operator bound to each source and the SHA-256 of the configuration they '
    'were bound for (M12-7). Names only, never values. Written only by the operator path '
    '(brain.core.catalog.secret_bindings bind and unbind); the engine reads it at job start.';
COMMENT ON COLUMN source_secret_bindings.config_digest IS
    'SHA-256 (lower-case hex) of the canonical JSON of the source''s connector type and config at '
    'bind time. A binding whose digest differs from the current configuration''s is void.';
