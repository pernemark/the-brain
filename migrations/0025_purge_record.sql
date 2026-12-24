-- 0025_purge_record: the last purge, for the operator metrics (M12-24; spec D9, D13).
--
-- At most one row: the key is fixed, and a new run replaces the row. Times and counts only, so that
-- no source, item or error text can reach what the operator app shows. The purge command alone
-- writes it; a scrape reads it in place of counting what is due.

CREATE TABLE purge_record (
    id              boolean     PRIMARY KEY DEFAULT true
                                CONSTRAINT purge_record_one_row CHECK (id),
    started_at      timestamptz NOT NULL,
    finished_at     timestamptz NOT NULL,
    last_success_at timestamptz
                    CONSTRAINT purge_record_success_order CHECK (last_success_at <= finished_at),
    failed_steps    bigint      NOT NULL CHECK (failed_steps >= 0),
    due_deleted     bigint      NOT NULL CHECK (due_deleted >= 0),
    due_retired     bigint      NOT NULL CHECK (due_retired >= 0),
    due_removed     bigint      NOT NULL CHECK (due_removed >= 0),
    left_deleted    bigint      NOT NULL CHECK (left_deleted >= 0),
    left_retired    bigint      NOT NULL CHECK (left_retired >= 0),
    left_removed    bigint      NOT NULL CHECK (left_removed >= 0)
);

COMMENT ON TABLE purge_record IS
    'The last purge run: its times, how many steps failed, and the items due at its start and left '
    'at its end. At most one row; times and counts only.';
