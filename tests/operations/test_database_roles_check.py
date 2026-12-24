"""No way up (M12-36 criterion 6): each state that gives a role, a user of one or everybody a right
that the policy does not name is found by ``check``, and refused by ``apply``.

A state is made in a transaction that is never committed, on objects of the run's own, and the
commands' own functions run on that connection, so another run on the server does not see it. They
run as the owner of the tables, who is no superuser; the state is made by one. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace

import psycopg
import pytest
from psycopg import sql

from brain.core.migrate import upgrade
from brain.operations import database_access_policy as access
from brain.operations import database_role_reads as reads
from brain.operations import database_roles
from brain.operations.database_acl_catalogs import CATALOGS, Catalog
from brain.operations.database_grants_policy import EVERY, NAMES, TABLES, Role
from brain.operations.database_rights_policy import rights
from brain.testing import services
from brain.testing.postgres import (
    MIGRATIONS,
    database_name,
    temporary_database,
    with_search_path,
    with_user,
)
from tests.operations.database_role_support import (
    Conn,
    RoleSet,
    acl,
    execute,
    owned_database,
    role_set,
)

WHO = ("role", "user")
EVERYBODY = ("PUBLIC", *WHO)


@dataclass(frozen=True)
class Site:
    """The run's own objects. ``tablespace`` and ``database`` cannot be made in a transaction."""

    roles: RoleSet
    url: str
    owner: str
    outside: str
    tablespace: str
    database: str

    def names(self, who: str = "role") -> dict[str, sql.Composable]:
        grantee = {
            "PUBLIC": sql.SQL("PUBLIC"),
            "role": sql.Identifier(self.roles.role(Role.API)),
            "user": sql.Identifier(self.roles.user(Role.API)),
        }[who]
        return {
            "who": grantee,
            "api": sql.Identifier(self.roles.role(Role.API)),
            "user": sql.Identifier(self.roles.user(Role.API)),
            "worker": sql.Identifier(self.roles.role(Role.WORKER)),
            "outside": sql.Identifier(self.outside),
            "owner": sql.Identifier(self.owner),
            "tablespace": sql.Identifier(self.tablespace),
            "database": sql.Identifier(self.database),
            "this": sql.Identifier(database_name(self.url)),
            "parameter": sql.Identifier(self.roles.prefix, "setting"),
        }

    def do(self, conn: Conn, *statements: str, who: str = "role") -> None:
        for statement in statements:
            conn.execute(sql.SQL(statement).format(**self.names(who)))

    @contextmanager
    def state(self, *statements: str, who: str = "role") -> Iterator[Conn]:
        """A connection as the owner, after ``statements`` of a superuser; all rolled back."""
        with psycopg.connect(self.url) as conn:
            self.do(conn, *statements, who=who)
            execute(conn, "SET LOCAL ROLE {}", self.owner)
            yield conn
            conn.rollback()

    def found(self, *statements: str, who: str = "role", clean: bool = False) -> list[str]:
        """What ``check`` finds in the state; ``apply`` finds the same and leaves it as it was,
        or with ``clean`` finds nothing."""
        with self.state(*statements, who=who) as conn:
            found = database_roles.check(conn, self.roles.prefix)
            before = acl(conn)
            with conn.transaction():
                refused = database_roles.apply(conn, self.roles.prefix)
                raise psycopg.Rollback
            assert acl(conn) == before
        assert refused == ([] if clean else found)
        return found


@pytest.fixture(scope="module")
def site() -> Iterator[Site]:
    with role_set() as roles, owned_database(roles) as (url, owner):
        names = {n: f"{roles.prefix}_{n}" for n in ("outside", "space", "other")}
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute("SET allow_in_place_tablespaces = on")
            execute(admin, "CREATE ROLE {}", names["outside"])
            execute(admin, "CREATE TABLESPACE {} LOCATION ''", names["space"])
            execute(admin, "CREATE DATABASE {}", names["other"])
            made = Site(roles, url, owner, names["outside"], names["space"], names["other"])
            try:
                own = with_user(url, owner, roles.password)
                assert database_roles.execute("apply", roles.prefix, conninfo=own) == []
                yield made
            finally:
                execute(admin, "DROP DATABASE {}", names["other"])
                execute(admin, "DROP TABLESPACE {}", names["space"])


# --- memberships ----------------------------------------------------------------------------------

LIMITS = ("", " WITH INHERIT FALSE", " WITH INHERIT FALSE, SET FALSE", " WITH ADMIN OPTION")


@pytest.mark.parametrize("limit", LIMITS)
@pytest.mark.parametrize("group", ["worker", "outside", "pg_read_all_data"])
def test_one_of_the_six_in_another_role(site: Site, group: str, limit: str) -> None:
    shown = {"worker": site.roles.role(Role.WORKER), "outside": site.outside}.get(group, group)
    named = "{" + group + "}" if group != "pg_read_all_data" else group
    (finding,) = site.found(f"GRANT {named} TO {{api}}{limit}")[:1]
    admin = " with admin option" if "ADMIN" in limit else ""
    assert finding == f"{site.roles.role(Role.API)} is a member of {shown}{admin}"


@pytest.mark.parametrize("limit", LIMITS[:3])
def test_a_user_in_a_second_role(site: Site, limit: str) -> None:
    user = site.roles.user(Role.API)
    assert site.found(f"GRANT {{worker}} TO {{user}}{limit}") == [
        f"{user} is a member of {site.roles.role(Role.API)}",
        f"{user} is a member of {site.roles.role(Role.WORKER)}",
    ]
    assert site.found(f"GRANT {{outside}} TO {{user}}{limit}") == [
        f"{user} is a member of {site.outside}"
    ]


def test_a_user_with_the_admin_option_on_its_role(site: Site) -> None:
    user, role = site.roles.user(Role.API), site.roles.role(Role.API)
    assert site.found("GRANT {api} TO {user} WITH ADMIN OPTION") == [
        f"{user} is a member of {role} with admin option"
    ]


@pytest.mark.parametrize("limit", LIMITS[:2])
def test_a_member_of_a_user(site: Site, limit: str) -> None:
    assert site.found(f"GRANT {{user}} TO {{outside}}{limit}") == [
        f"{site.outside} is a member of {site.roles.user(Role.API)}"
    ]


def test_an_admin_option_with_no_use_of_the_role_makes_no_user(site: Site) -> None:
    """As the creator of the roles has it: who may give them away is not covered, and is no user."""
    assert site.found("GRANT {api} TO {outside} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE") == []


# --- attributes -----------------------------------------------------------------------------------


@pytest.mark.parametrize("who", WHO)
@pytest.mark.parametrize("attribute", access.ATTRIBUTES)
def test_an_attribute(site: Site, who: str, attribute: str) -> None:
    name = site.roles.role(Role.API) if who == "role" else site.roles.user(Role.API)
    assert site.found(f"ALTER ROLE {{who}} {attribute}", who=who) == [
        f"{name} has the attribute {attribute}"
    ]


def test_login_is_for_users(site: Site) -> None:
    assert site.found("ALTER ROLE {api} LOGIN") == [
        f"{site.roles.role(Role.API)} has the attribute LOGIN"
    ]


# --- ownership ------------------------------------------------------------------------------------

OTHER = "CREATE SCHEMA elsewhere"
OWNED = {
    "table elsewhere.t": (
        OTHER,
        "CREATE TABLE elsewhere.t ()",
        "ALTER TABLE elsewhere.t OWNER TO {who}",
    ),
    "function elsewhere.f()": (
        OTHER,
        "CREATE FUNCTION elsewhere.f() RETURNS int LANGUAGE sql RETURN 1",
        "REVOKE ALL ON FUNCTION elsewhere.f() FROM PUBLIC",
        "ALTER FUNCTION elsewhere.f() OWNER TO {who}",
    ),
    "schema elsewhere": (OTHER, "ALTER SCHEMA elsewhere OWNER TO {who}"),
    "tablespace ": ("ALTER TABLESPACE {tablespace} OWNER TO {who}",),
    "database ": ("ALTER DATABASE {database} OWNER TO {who}",),
    "large object ": ("SELECT lo_create(4242)", "ALTER LARGE OBJECT 4242 OWNER TO {who}"),
    "table pg_temp.t": ("CREATE TEMPORARY TABLE t ()", "ALTER TABLE t OWNER TO {who}"),
}


@pytest.mark.parametrize("who", WHO)
@pytest.mark.parametrize("what", OWNED)
def test_an_object_of_a_role_or_a_user(site: Site, who: str, what: str) -> None:
    name = site.roles.role(Role.API) if who == "role" else site.roles.user(Role.API)
    found = site.found(*OWNED[what], who=who)
    assert any(each.startswith(f"{name} owns {what}") for each in found), found


# --- access lists ---------------------------------------------------------------------------------

LANGUAGE = "CREATE TRUSTED LANGUAGE spoken HANDLER plpgsql_call_handler"
NO_PUBLIC_LANGUAGE = "REVOKE ALL ON LANGUAGE spoken FROM PUBLIC"
FUNCTION = "CREATE FUNCTION elsewhere.f() RETURNS int LANGUAGE sql RETURN 1"
WRAPPER = "CREATE FOREIGN DATA WRAPPER wrapped"
# The end of the finding, and the statements that make the state.
LISTED = {
    "SELECT on table pg_catalog.pg_authid": ("GRANT SELECT ON pg_authid TO {who}",),
    "SELECT on table column pg_catalog.pg_authid.rolpassword": (
        "GRANT SELECT (rolpassword) ON pg_authid TO {who}",
    ),
    "EXECUTE on function pg_catalog.pg_read_file(pg_catalog.text)": (
        "GRANT EXECUTE ON FUNCTION pg_read_file(text) TO {who}",
    ),
    "SELECT on table elsewhere.t": (
        OTHER,
        "CREATE TABLE elsewhere.t ()",
        "GRANT SELECT ON elsewhere.t TO {who}",
    ),
    "EXECUTE on function elsewhere.f()": (
        OTHER,
        FUNCTION,
        "REVOKE ALL ON FUNCTION elsewhere.f() FROM PUBLIC",
        "GRANT EXECUTE ON FUNCTION elsewhere.f() TO {who}",
    ),
    "USAGE on schema elsewhere": (OTHER, "GRANT USAGE ON SCHEMA elsewhere TO {who}"),
    "CREATE on schema elsewhere": (OTHER, "GRANT CREATE ON SCHEMA elsewhere TO {who}"),
    "CREATE on schema pg_catalog": ("GRANT CREATE ON SCHEMA pg_catalog TO {who}",),
    "USAGE on sequence elsewhere.s": (
        OTHER,
        "CREATE SEQUENCE elsewhere.s",
        "GRANT USAGE ON SEQUENCE elsewhere.s TO {who}",
    ),
    "SELECT on view information_schema._pg_user_mappings": (
        "GRANT SELECT ON information_schema._pg_user_mappings TO {who}",
    ),
    "UPDATE on table information_schema.sql_features": (
        "GRANT UPDATE ON information_schema.sql_features TO {who}",
    ),
    "USAGE on language spoken": (
        LANGUAGE,
        NO_PUBLIC_LANGUAGE,
        "GRANT USAGE ON LANGUAGE spoken TO {who}",
    ),
    "SELECT on large object 4242": (
        "SELECT lo_create(4242)",
        "GRANT SELECT ON LARGE OBJECT 4242 TO {who}",
    ),
    "SET on parameter ACL": ("GRANT SET ON PARAMETER {parameter} TO {who}",),
    "USAGE on foreign-data wrapper wrapped": (
        WRAPPER,
        "GRANT USAGE ON FOREIGN DATA WRAPPER wrapped TO {who}",
    ),
    "USAGE on server served": (
        WRAPPER,
        "CREATE SERVER served FOREIGN DATA WRAPPER wrapped",
        "GRANT USAGE ON FOREIGN SERVER served TO {who}",
    ),
    "CREATE on tablespace": ("GRANT CREATE ON TABLESPACE {tablespace} TO {who}",),
    "CREATE on database {this}": ("GRANT CREATE ON DATABASE {this} TO {who}",),
    "CREATE on database {database}": ("GRANT CREATE ON DATABASE {database} TO {who}",),
    "SELECT on default acl": (
        "ALTER DEFAULT PRIVILEGES FOR ROLE {outside} GRANT SELECT ON TABLES TO {who}",
    ),
    "EXECUTE on default acl": (
        "ALTER DEFAULT PRIVILEGES FOR ROLE {outside} IN SCHEMA public"
        " GRANT EXECUTE ON FUNCTIONS TO {who}",
    ),
}
# For a role and a user alone: PUBLIC has it, or cannot have it.
NAMED = {
    "USAGE on type elsewhere.kind": (
        OTHER,
        "CREATE TYPE elsewhere.kind AS ENUM ()",
        "GRANT USAGE ON TYPE elsewhere.kind TO {who}",
    ),
    "CONNECT on database {database}": ("GRANT CONNECT ON DATABASE {database} TO {who}",),
    "USAGE on schema pg_catalog": ("GRANT USAGE ON SCHEMA pg_catalog TO {who}",),
    "CONNECT with grant option on database {this}": (
        "GRANT CONNECT ON DATABASE {this} TO {who} WITH GRANT OPTION",
    ),
}
STATES = [(what, who, made) for what, made in LISTED.items() for who in EVERYBODY]
STATES += [(what, who, made) for what, made in NAMED.items() for who in WHO]


@pytest.mark.parametrize(
    ("what", "who", "made"), STATES, ids=[f"{what}-{who}" for what, who, _ in STATES]
)
def test_a_right_outside_the_policy(site: Site, what: str, who: str, made: tuple[str, ...]) -> None:
    names = {"PUBLIC": "PUBLIC", "role": site.roles.role(Role.API)}
    grantee = names.get(who, site.roles.user(Role.API))
    shown = what.format(this=database_name(site.url), database=site.database)
    found = site.found(*made, who=who)
    assert found
    assert all(each.startswith(f"{grantee} has {shown}") for each in found), found


@pytest.mark.parametrize("privilege", ["SELECT", "SELECT (config)", "TRUNCATE", "TRIGGER"])
def test_a_users_own_right_on_a_table_of_the_platform(site: Site, privilege: str) -> None:
    """``apply`` takes from the six and from ``PUBLIC``; a user's own grant it refuses."""
    (found,) = site.found(f"GRANT {privilege} ON sources TO {{user}}")
    assert found.startswith(f"{site.roles.user(Role.API)} has {privilege.split()[0]} on table")


def test_what_nobody_was_named_for_is_open_to_everybody_by_default(site: Site) -> None:
    """An empty list is no closed one: nothing here holds a grant."""
    assert site.found(OTHER, FUNCTION, LANGUAGE) == [
        "PUBLIC has EXECUTE on function elsewhere.f()",
        "PUBLIC has USAGE on language spoken",
    ]


def test_create_on_the_schema_given_by_somebody_else(site: Site) -> None:
    """The owner's ``REVOKE`` takes back its own grants."""
    made = (
        "GRANT ALL ON SCHEMA public TO {outside} WITH GRANT OPTION",
        "SET LOCAL ROLE {outside}",
        "GRANT CREATE ON SCHEMA public TO PUBLIC",
        "RESET ROLE",
    )
    assert site.found(*made) == ["PUBLIC has CREATE on schema public"]


def test_create_on_public_when_the_platform_is_elsewhere() -> None:
    with role_set() as roles, temporary_database(services.database_url(), migrate=False) as base:
        url = with_search_path(base, "platform")
        with psycopg.connect(base, autocommit=True) as admin:
            admin.execute("CREATE SCHEMA platform")
            upgrade(MIGRATIONS, url)
            assert database_roles.execute("apply", roles.prefix, conninfo=url) == []
            assert database_roles.execute("check", roles.prefix, conninfo=url) == []
            admin.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
        for command in ("apply", "check"):
            found = database_roles.execute(command, roles.prefix, conninfo=url)
            assert found == ["PUBLIC has CREATE on schema public"]


# --- the lists of access lists --------------------------------------------------------------------


@pytest.mark.parametrize("left_out", CATALOGS, ids=lambda each: each.table)
def test_a_catalog_that_the_command_does_not_know(
    site: Site, monkeypatch: pytest.MonkeyPatch, left_out: Catalog
) -> None:
    kept = tuple(each for each in CATALOGS if each is not left_out)
    monkeypatch.setattr(reads, "CATALOGS", kept)
    found = site.found()
    name = f"{left_out.table}.{left_out.column}"
    assert f"the access lists of {name} are not known to this command" in found


def test_the_command_knows_every_list_of_the_server(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    with site.state() as conn:
        assert reads.unknown_acl_columns(conn) == []
        monkeypatch.setattr(reads, "CATALOGS", ())
        assert reads.unknown_acl_columns(conn) == sorted(
            f"{each.table}.{each.column}" for each in CATALOGS
        )


# --- no finding -----------------------------------------------------------------------------------


def test_what_a_deployment_may_do(site: Site) -> None:
    assert site.found() == []
    closed = "REVOKE CONNECT, TEMPORARY ON DATABASE {this} FROM PUBLIC"
    assert site.found(closed, "GRANT CONNECT ON DATABASE {this} TO {api}") == []
    assert site.found(closed, "GRANT CONNECT ON DATABASE {this} TO {user}") == []


def test_apply_takes_back_what_is_its_own_to_give(site: Site) -> None:
    """Found by ``check``, repaired by ``apply``: a right of one of the six on the schema."""
    for made in (
        "GRANT USAGE ON TYPE public.sources TO {api}",
        "GRANT DELETE ON sources TO {api}",
        "GRANT DELETE ON jobs TO {worker} WITH GRANT OPTION",
        "GRANT UPDATE (enabled) ON sources TO {api}",
        "ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA public"
        " GRANT SELECT ON TABLES TO {api}",
    ):
        assert len(site.found(made, clean=True)) == 1


def test_a_role_without_login_that_uses_a_role_is_a_user(site: Site) -> None:
    assert site.found("GRANT {api} TO {outside}") == []
    (found,) = site.found("GRANT {api} TO {outside}", "GRANT SELECT ON jobs TO {outside}")
    assert found == f"{site.outside} has SELECT on table public.jobs"


# --- a second opinion -----------------------------------------------------------------------------

_HELD = """
SELECT 'table', c.relname::text, NULL, p FROM pg_class c,
       unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER']) p
 WHERE (c.oid >= 16384 OR c.relnamespace = 'public'::regnamespace)
   AND c.relkind NOT IN ('S', 'i', 'I', 't', 'c') AND has_table_privilege(%(role)s, c.oid, p)
UNION ALL
SELECT 'table', c.relname, a.attname, p FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid,
       unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p
 WHERE c.oid >= 16384 AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'v')
   AND has_column_privilege(%(role)s, c.oid, a.attnum, p)
   AND NOT has_table_privilege(%(role)s, c.oid, p)
UNION ALL
SELECT 'sequence', c.relname, NULL, p FROM pg_class c, unnest(ARRAY['USAGE','SELECT','UPDATE']) p
 WHERE c.oid >= 16384 AND c.relkind = 'S' AND has_sequence_privilege(%(role)s, c.oid, p)
UNION ALL
SELECT 'function', o.proname || '(' || oidvectortypes(o.proargtypes) || ')', NULL, 'EXECUTE'
  FROM pg_proc o WHERE o.oid >= 16384 AND has_function_privilege(%(role)s, o.oid, 'EXECUTE')
UNION ALL
SELECT 'schema', CASE n.nspname WHEN 'public' THEN '' ELSE n.nspname END, NULL, p
  FROM pg_namespace n, unnest(ARRAY['USAGE','CREATE']) p
 WHERE (n.oid >= 16384 OR n.nspname = 'public') AND has_schema_privilege(%(role)s, n.oid, p)
UNION ALL
SELECT 'database', datname, NULL, 'CREATE' FROM pg_database
 WHERE has_database_privilege(%(role)s, oid, 'CREATE')
UNION ALL
SELECT 'tablespace', spcname, NULL, 'CREATE' FROM pg_tablespace
 WHERE has_tablespace_privilege(%(role)s, oid, 'CREATE')
UNION ALL
SELECT 'language', lanname, NULL, 'USAGE' FROM pg_language
 WHERE oid >= 16384 AND has_language_privilege(%(role)s, oid, 'USAGE')
UNION ALL
SELECT 'wrapper', fdwname, NULL, 'USAGE' FROM pg_foreign_data_wrapper
 WHERE has_foreign_data_wrapper_privilege(%(role)s, oid, 'USAGE')
UNION ALL
SELECT 'server', srvname, NULL, 'USAGE' FROM pg_foreign_server
 WHERE has_server_privilege(%(role)s, oid, 'USAGE')
"""


def second_opinion(conn: Conn, roles: RoleSet) -> None:
    """The server's own answer for each role and its user, without the command's queries."""
    for role in Role:
        named = {(r.kind, r.name, r.column, r.privilege) for r in rights(role)}
        for name in (roles.role(role), roles.user(role)):
            assert set(conn.execute(_HELD.encode(), {"role": name}).fetchall()) == named, name


def test_the_server_agrees_with_the_policy(site: Site) -> None:
    with site.state() as conn:
        second_opinion(conn, site.roles)
    with site.state("GRANT SELECT ON jobs TO {api}") as conn, pytest.raises(AssertionError):
        second_opinion(conn, site.roles)


@pytest.mark.parametrize("role", Role)
def test_a_user_cannot_get_further(site: Site, role: Role) -> None:
    held = [table for table, by in TABLES.items() if EVERY in by.get(role, {}).values()]
    given = f"GRANT SELECT ON {held[0] if held else 'assets'} TO PUBLIC"
    other = Role.PURGE if role is not Role.PURGE else Role.API
    statements: list[sql.SQL | sql.Composed] = [
        sql.SQL("SET ROLE {}").format(sql.Identifier(site.roles.role(other))),
        sql.SQL("SET ROLE {}").format(sql.Identifier(site.owner)),
        sql.SQL("ALTER TABLE assets ADD COLUMN more int"),
        sql.SQL("ALTER TABLE assets DISABLE TRIGGER ALL"),
        sql.SQL("DROP TABLE assets"),
        sql.SQL("TRUNCATE jobs"),
        sql.SQL("CREATE TABLE planted ()"),
        sql.SQL("CREATE SCHEMA planted"),
        sql.SQL("CREATE FUNCTION planted() RETURNS int LANGUAGE sql RETURN 1"),
    ]
    with psycopg.connect(site.roles.url(site.url, role), autocommit=True) as conn:
        for statement in statements:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)
        with conn.transaction(force_rollback=True):
            try:
                conn.execute(given.encode())  # with some right on the table: a warning, no grant
            except psycopg.errors.InsufficientPrivilege:
                raise psycopg.Rollback from None
            row = conn.execute(
                "SELECT count(*) FROM pg_class c, aclexplode(c.relacl) g WHERE g.grantee = 0"
                " AND c.relnamespace = 'public'::regnamespace"
            ).fetchone()
            assert row == (0,)


def test_no_function_runs_as_its_owner(site: Site) -> None:
    with site.state() as conn:
        rows = conn.execute(
            "SELECT proname, prosecdef FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
        ).fetchall()
    assert len(rows) == len(NAMES["function"])
    assert not any(row[1] for row in rows)


# --- the rules on their own -----------------------------------------------------------------------


def test_nothing_is_expected_beyond_the_table() -> None:
    """Each line of decision 5's table, and its neighbours, which no server has by itself."""
    subjects = {
        "r": access.Subject("r", Role.API, frozenset()),
        "u": access.Subject("u", None, frozenset()),
    }

    def expected(entry: access.Entry) -> bool:
        return access.is_expected(entry, schema="public", database="d", subjects=subjects)

    function = access.Entry(
        *("pg_proc", (1, 2, 0), "pg_catalog", "f()", None, "f", None, "EXECUTE"),
        grant_option=False,
        server_made=True,
        as_installed=True,
    )
    assert expected(function)
    assert not expected(replace(function, as_installed=False))
    assert not expected(replace(function, server_made=False))
    assert not expected(replace(function, grantee="r"))
    assert not expected(replace(function, schema="public"))
    own = replace(function, catalog="pg_class", schema="public", name="sources", column="id")
    own = replace(own, kind="r", grantee="r", privilege="SELECT", server_made=False)
    assert expected(own)
    assert not expected(replace(own, grant_option=True))
    assert not expected(replace(own, column="config"))
    assert not expected(replace(own, privilege="UPDATE"))
    assert not any(expected(replace(own, grantee=other)) for other in (None, "u"))
    schema = replace(function, catalog="pg_namespace", name="s", schema="s", privilege="USAGE")
    assert expected(schema)
    assert not expected(replace(schema, privilege="CREATE"))
    view = replace(
        *(function,),
        catalog="pg_class",
        schema="information_schema",
        name="tables",
        privilege="SELECT",
        as_installed=False,
    )
    assert expected(view)
    assert not expected(replace(view, privilege="INSERT"))
    assert not expected(replace(view, server_made=False))
    assert not expected(replace(view, catalog="pg_attribute"))
    assert not any(expected(replace(view, name=name)) for name in access.NOT_OPEN)
    opened = replace(view, catalog="pg_namespace", name="information_schema", privilege="USAGE")
    assert expected(opened)
    assert not expected(replace(opened, privilege="CREATE"))
    assert not expected(replace(opened, privilege="OTHER"))
    kind = replace(function, catalog="pg_type", privilege="USAGE", server_made=False)
    assert expected(kind)
    assert not expected(replace(kind, grantee="u"))
    assert not expected(replace(kind, privilege="OTHER"))
    default = replace(function, catalog="pg_default_acl", schema=None)
    assert expected(default)
    assert not expected(replace(default, as_installed=False))
    assert not expected(replace(default, grantee="r"))
    base = replace(function, catalog="pg_database", schema=None, name="d", privilege="CONNECT")
    for right in ("CONNECT", "TEMPORARY"):
        for grantee in (None, "r", "u"):
            entry = replace(base, privilege=right, grantee=grantee)
            assert expected(entry)
            assert expected(replace(entry, name="other")) == (grantee is None)
            assert not expected(replace(entry, grant_option=True))
    assert not expected(replace(base, privilege="CREATE"))
