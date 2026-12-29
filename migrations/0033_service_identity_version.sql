-- 0033_service_identity_version: an opaque value for what a reading identity holds (M12-85).
--
--   * service_identities.version: 64 random hex digits, new after every change of the row or of its
--     two sets, whoever writes it. A change that was made up from an older reading is refused by it.
--     It is random and not worked out from what is held, so a client that is given it learns no
--     principal from it, however many it guesses.
--   * No role writes it: both triggers overwrite what a statement says, and the one for the sets
--     runs as the owner of the table, so no role needs a right on the column to change a set.

ALTER TABLE service_identities
    ADD COLUMN version text NOT NULL
        DEFAULT replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '')
        CONSTRAINT service_identities_version_check CHECK (version ~ '^[0-9a-f]{64}$');
COMMENT ON COLUMN service_identities.version IS
    'Random, new after every change of the identity or of what it holds (M12-85).';

CREATE FUNCTION service_identities_new_version() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    NEW.version := replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
    RETURN NEW;
END;
$$;
CREATE TRIGGER service_identities_version BEFORE INSERT OR UPDATE ON service_identities
    FOR EACH ROW EXECUTE FUNCTION service_identities_new_version();

-- The update changes nothing by itself: the trigger above gives the row its new value. The table is
-- named with the schema of the set that was written, never by a search path of the writer.
CREATE FUNCTION service_identities_touch() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        EXECUTE format('UPDATE %I.service_identities SET name = name', TG_TABLE_SCHEMA);
        RETURN NULL;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        EXECUTE format('UPDATE %I.service_identities SET name = name WHERE name = $1',
                       TG_TABLE_SCHEMA) USING OLD.name;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        EXECUTE format('UPDATE %I.service_identities SET name = name WHERE name = $1',
                       TG_TABLE_SCHEMA) USING NEW.name;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER service_identity_principals_version
    AFTER INSERT OR UPDATE OR DELETE ON service_identity_principals
    FOR EACH ROW EXECUTE FUNCTION service_identities_touch();
CREATE TRIGGER service_identity_principals_version_truncate
    AFTER TRUNCATE ON service_identity_principals
    FOR EACH STATEMENT EXECUTE FUNCTION service_identities_touch();
CREATE TRIGGER service_identity_sources_version
    AFTER INSERT OR UPDATE OR DELETE ON service_identity_sources
    FOR EACH ROW EXECUTE FUNCTION service_identities_touch();
CREATE TRIGGER service_identity_sources_version_truncate
    AFTER TRUNCATE ON service_identity_sources
    FOR EACH STATEMENT EXECUTE FUNCTION service_identities_touch();
