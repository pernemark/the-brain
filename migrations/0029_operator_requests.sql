-- 0029_operator_requests: requests that wait for a person's confirmation (M13-16; spec D5, D11).
--
--   * operator_requests: one row per request of an operator: what was asked, who confirmed it and
--     how it ended. The database holds the rules itself, for the owner of the table too, so neither
--     a mistake in the code nor a process that may change `state` alone gets a request under way
--     that nobody confirmed, or a finished one a second time (operator_requests_guard).
--   * sources.unconfirmed: no person has written or confirmed the settings of the source. False for
--     every source there is. It can only go away.
--   Steps hold names of secrets, never values. A row is kept for good.
--   A restore: a whole dump makes the triggers after the data. Data alone, into a schema that is
--   there, is refused, since a row that is inserted has to be new.

-- `sources` first: this has the strongest lock on it, and the foreign key below a weaker one. The
-- other way round it could wait for a transaction that waits for it.
ALTER TABLE sources ADD COLUMN unconfirmed boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN sources.unconfirmed IS
    'No person has written or confirmed the settings of the source (M13-16). It goes with the first '
    'act of a person and never comes back. It has nothing to do with '
    'brain.core.reconcile_calc.unconfirmed, content that a reconcile has not confirmed.';

-- Both functions look names up in pg_catalog alone, so nobody can put another clock before theirs.
-- (The BEGIN of a function opens a PL/pgSQL block, not a transaction: the runner supplies that.)
CREATE FUNCTION sources_refuse_unconfirmed() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'the settings of a source do not become unconfirmed again'
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;
CREATE TRIGGER sources_unconfirmed_guard BEFORE UPDATE ON sources
    FOR EACH ROW WHEN (NEW.unconfirmed AND NOT OLD.unconfirmed)
    EXECUTE FUNCTION sources_refuse_unconfirmed();

CREATE TABLE operator_requests (
    number bigint GENERATED ALWAYS AS IDENTITY,
    channel text NOT NULL,
    asked_by text NOT NULL,
    asked_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    steps jsonb NOT NULL,
    source_id uuid,
    settings_digest text,
    needs_person boolean NOT NULL,
    performer text NOT NULL,
    state text NOT NULL,
    decided_by text,
    decided_at timestamptz,
    started_at timestamptz,
    lease_until timestamptz,
    finished_at timestamptz,
    result jsonb,
    failed_code text,
    CONSTRAINT operator_requests_pkey PRIMARY KEY (number),
    CONSTRAINT operator_requests_source_fk FOREIGN KEY (source_id) REFERENCES sources (id),
    CONSTRAINT operator_requests_channel_check CHECK (channel IN ('console', 'mcp')),
    CONSTRAINT operator_requests_performer_check
        CHECK (performer IN ('console', 'worker', 'runner')),
    CONSTRAINT operator_requests_state_check CHECK (state IN
        ('waiting', 'queued', 'running', 'done', 'failed', 'rejected', 'withdrawn')),
    -- The names of service identities, so that two spellings of one never look like two people.
    CONSTRAINT operator_requests_names_check CHECK (
        asked_by ~ '^[a-z][a-z0-9-]{0,31}$'
        AND (decided_by IS NULL OR decided_by ~ '^[a-z][a-z0-9-]{0,31}$')),
    CONSTRAINT operator_requests_times_check CHECK (
        expires_at > asked_at AND expires_at - asked_at <= interval '24 hours'),
    -- CASE: the length of something that is no array is an error of its own.
    CONSTRAINT operator_requests_steps_check CHECK (
        CASE WHEN jsonb_typeof(steps) = 'array' THEN jsonb_array_length(steps) BETWEEN 1 AND 4
        ELSE false END),
    CONSTRAINT operator_requests_steps_size_check CHECK (octet_length(steps::text) <= 262144),
    CONSTRAINT operator_requests_digest_check CHECK (
        settings_digest IS NULL OR settings_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT operator_requests_digest_has_source_check CHECK (
        settings_digest IS NULL OR source_id IS NOT NULL),
    -- `remove`: the settings may be unreadable. `reindex`: it does not look at them. A step without
    -- an action gives NULL, which a check would let through.
    CONSTRAINT operator_requests_source_has_digest_check CHECK (
        source_id IS NULL OR settings_digest IS NOT NULL
        OR (steps -> 1 IS NULL
            AND coalesce(steps -> 0 ->> 'action' IN ('remove', 'reindex'), false))),
    -- Which columns a state has.
    CONSTRAINT operator_requests_decided_check CHECK (
        (decided_by IS NULL) = (decided_at IS NULL)),
    CONSTRAINT operator_requests_started_check CHECK (
        (started_at IS NOT NULL) = (state IN ('running', 'done', 'failed'))
        AND (started_at IS NULL) = (lease_until IS NULL)),
    CONSTRAINT operator_requests_finished_check CHECK (
        (finished_at IS NOT NULL) = (state IN ('done', 'failed'))
        AND (result IS NULL OR finished_at IS NOT NULL)),
    CONSTRAINT operator_requests_failed_code_check CHECK (
        (failed_code IS NOT NULL) = (state = 'failed')
        AND (failed_code IS NULL OR failed_code ~ '^[a-z_]{1,64}$')),
    CONSTRAINT operator_requests_result_check CHECK (
        result IS NULL
        OR (jsonb_typeof(result) = 'object' AND octet_length(result::text) <= 65536))
);
CREATE INDEX operator_requests_state_idx ON operator_requests (state, number);
CREATE INDEX operator_requests_asked_at_idx ON operator_requests (asked_at);
COMMENT ON TABLE operator_requests IS
    'What an operator asked for, who confirmed it and how it ended. Written only by '
    'brain.core.operator_requests. A row is never deleted, and what was asked never changes.';
COMMENT ON COLUMN operator_requests.steps IS
    'One to four steps with their arguments, of the shapes of brain.core.operator_request_policy. '
    'Names of secrets, never values.';
COMMENT ON COLUMN operator_requests.settings_digest IS
    'The digest of the settings of the source that the request is bound to. NULL without a source, '
    'and where the settings could not be read (remove) or are not looked at (reindex).';
COMMENT ON COLUMN operator_requests.lease_until IS
    'Until when the performer has a running request, unless it extends that. Later it is lost: '
    'nobody takes it again.';

CREATE FUNCTION operator_requests_guard() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state IS DISTINCT FROM
                (CASE WHEN NEW.needs_person THEN 'waiting' ELSE 'queued' END)
            OR num_nonnulls(NEW.decided_by, NEW.decided_at, NEW.started_at, NEW.lease_until,
                NEW.finished_at, NEW.result, NEW.failed_code) > 0
        THEN
            RAISE EXCEPTION 'a new operator request has no decision and no work yet'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF NEW.asked_at > clock_timestamp() THEN
            RAISE EXCEPTION 'an operator request is not asked for in the future'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.state IN ('done', 'failed', 'rejected', 'withdrawn') THEN
        RAISE EXCEPTION 'a finished operator request does not change any more'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- The steps as text: 1 and 1.0 are equal as jsonb.
    IF (NEW.number, NEW.channel, NEW.asked_by, NEW.asked_at, NEW.expires_at, NEW.steps::text,
            NEW.source_id, NEW.settings_digest, NEW.needs_person, NEW.performer)
        IS DISTINCT FROM
        (OLD.number, OLD.channel, OLD.asked_by, OLD.asked_at, OLD.expires_at, OLD.steps::text,
            OLD.source_id, OLD.settings_digest, OLD.needs_person, OLD.performer)
    THEN
        RAISE EXCEPTION 'what an operator request asks for does not change'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.state IS DISTINCT FROM OLD.state
        AND ((OLD.state, NEW.state) IN (
            ('waiting', 'queued'), ('waiting', 'rejected'), ('waiting', 'withdrawn'),
            ('queued', 'running'), ('running', 'done'), ('running', 'failed'))) IS NOT TRUE
    THEN
        RAISE EXCEPTION 'an operator request does not go from this state to that one'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.state = 'waiting' AND NEW.state IN ('queued', 'rejected') THEN
        -- A decision in the future would never be too old.
        IF NEW.decided_by IS NULL OR NEW.decided_at > clock_timestamp() THEN
            RAISE EXCEPTION 'an operator request is decided by somebody, and not in the future'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF NEW.state = 'queued' AND NEW.decided_by = OLD.asked_by THEN
            RAISE EXCEPTION 'an operator request is not confirmed by whoever asked for it'
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        -- With a name: brain.core.operator_requests.confirm takes this one refusal as a no.
        IF NEW.state = 'queued' AND clock_timestamp() >= OLD.expires_at THEN
            RAISE EXCEPTION 'an operator request is confirmed in time'
                USING ERRCODE = 'integrity_constraint_violation',
                    CONSTRAINT = 'operator_requests_in_time';
        END IF;
    ELSIF (NEW.decided_by, NEW.decided_at) IS DISTINCT FROM (OLD.decided_by, OLD.decided_at) THEN
        RAISE EXCEPTION 'the decision about an operator request does not change'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER operator_requests_guard BEFORE INSERT OR UPDATE ON operator_requests
    FOR EACH ROW EXECUTE FUNCTION operator_requests_guard();
