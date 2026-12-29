-- 0033_service_identity_row_tokens: a random value in each row of what a reading identity holds
-- (M12-85).
--
--   * The `digest` of a reading identity, which a change that was made up from a reading sends back,
--     is worked out from these values and not from what is held: a client is given it, and must
--     learn no principal from it, however many it guesses.
--   * A row that is written has a new value, so a set that is written again gives a new digest,
--     whoever writes it. A role may insert the other columns of a row alone, so none chooses it, and
--     none needs a new right to write a set. No function here runs as its owner.
--   * No role updates these rows. The owner can, and the value is renewed then too.

ALTER TABLE service_identity_principals ADD COLUMN token uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE service_identity_sources ADD COLUMN token uuid NOT NULL DEFAULT gen_random_uuid();
COMMENT ON COLUMN service_identity_principals.token IS 'Random, new with the row (M12-85).';
COMMENT ON COLUMN service_identity_sources.token IS 'Random, new with the row (M12-85).';

CREATE FUNCTION service_identity_rows_new_token() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    NEW.token := gen_random_uuid();
    RETURN NEW;
END;
$$;
CREATE TRIGGER service_identity_principals_token BEFORE UPDATE ON service_identity_principals
    FOR EACH ROW EXECUTE FUNCTION service_identity_rows_new_token();
CREATE TRIGGER service_identity_sources_token BEFORE UPDATE ON service_identity_sources
    FOR EACH ROW EXECUTE FUNCTION service_identity_rows_new_token();
