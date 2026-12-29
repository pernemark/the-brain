-- 0034_function_search_path: the trigger functions of 0029 and 0033 name `pg_temp` in their search
-- path (M13-24).
--
--   * A path without `pg_temp` searches it first for relations and types. A type made there with the
--     name of one that a function uses took its place: with `pg_temp.text AS varchar(1)`,
--     operator_requests_guard compared the first character of the steps alone, and what a request asks
--     for could be changed. With `pg_temp` named last, the types of pg_catalog are found first.
--   * The bodies do not change.

ALTER FUNCTION sources_refuse_unconfirmed() SET search_path = pg_catalog, pg_temp;
ALTER FUNCTION operator_requests_guard() SET search_path = pg_catalog, pg_temp;
ALTER FUNCTION service_identity_rows_new_token() SET search_path = pg_catalog, pg_temp;
