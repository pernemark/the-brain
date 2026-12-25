"""What the server says about the rights of the six database roles, their users and ``PUBLIC``
(``docs/work/M12-36.md`` decision 5): reads of the system catalogs, no decision
(``database_access_policy`` decides). Needs no table's rights: any role may read these catalogs.

Each read is a coroutine over a :class:`Reader`, so that the command, which has a blocking
connection, and the console, which has an asynchronous one, run the same code
(``docs/work/M13-20.md`` decision 7). :func:`blocking` runs one for the command.

An access list is a catalog column of the type ``aclitem[]``. :data:`CATALOGS` names every one that
PostgreSQL 16 has; :func:`acl_columns` asks the server for its own list, so that one added by a
later server is not passed over.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager
from typing import Any, Final, Protocol

import psycopg
from psycopg import sql

from brain.operations.database_access_policy import ATTRIBUTES, LOGIN, Entry, Membership, Subject
from brain.operations.database_acl_catalogs import CATALOGS
from brain.operations.database_grants_policy import Role

Conn = psycopg.Connection[Any]
Statement = bytes | sql.Composed
Values = Sequence[Any] | dict[str, Any] | None
Rows = list[tuple[Any, ...]]
PUBLIC: Final = 0  # the grantee of an access list's entry for everybody
FIRST_OWN_OBJECT: Final = 16384  # FirstNormalObjectId: what came with the server is below
# Compared with, and no list in force.
AS_INSTALLED: Final = "pg_init_privs.initprivs"

_ENTRIES: Final = """
SELECT {object_class}::pg_catalog.regclass::oid::bigint, {object_id}::bigint, {sub_id}::int,
       n.nspname::text, ({name})::text, ({part})::text, ({kind})::text,
       g.grantee::bigint, g.privilege_type, g.is_grantable, {object_id}::bigint < {first_own},
       EXISTS (
           SELECT FROM pg_catalog.aclexplode(coalesce(
               (SELECT i.initprivs FROM pg_catalog.pg_init_privs i
                 WHERE i.objoid = {object_id} AND i.objsubid = {sub_id} AND i.privtype = 'i'
                   AND i.classoid = {object_class}::pg_catalog.regclass),
               pg_catalog.acldefault(({kind})::"char", {owner}))) d
            WHERE d.grantee = g.grantee AND d.privilege_type = g.privilege_type)
  FROM pg_catalog.{table} o {more}
  LEFT JOIN pg_catalog.pg_namespace n ON n.oid = {schema}
 CROSS JOIN LATERAL pg_catalog.aclexplode(
       coalesce(o.{column}, pg_catalog.acldefault(({kind})::"char", {owner}))) g
 WHERE g.grantee::bigint = ANY(%s)
 ORDER BY 2, 3, 8, 9
"""
_ACL_COLUMNS: Final = """
SELECT c.relname || '.' || a.attname
  FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
 WHERE a.atttypid = 'pg_catalog.aclitem[]'::pg_catalog.regtype AND NOT a.attisdropped
   AND c.relkind = 'r' AND c.relnamespace = 'pg_catalog'::pg_catalog.regnamespace
 ORDER BY 1
"""
_SUBJECTS: Final = """
WITH RECURSIVE subjects (id) AS (
    SELECT oid FROM pg_catalog.pg_roles WHERE rolname = ANY(%s)
    UNION
    SELECT m.member FROM pg_catalog.pg_auth_members m JOIN subjects s ON s.id = m.roleid
     WHERE m.inherit_option OR m.set_option
)
SELECT r.oid::bigint, r.rolname::text, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls,
       r.rolreplication, r.rolcanlogin
  FROM subjects s JOIN pg_catalog.pg_roles r ON r.oid = s.id ORDER BY 2
"""
_MEMBERSHIPS: Final = """
SELECT DISTINCT pg_catalog.pg_get_userbyid(member)::text, pg_catalog.pg_get_userbyid(roleid)::text,
       admin_option
  FROM pg_catalog.pg_auth_members WHERE member::bigint = ANY(%s) ORDER BY 1, 2, 3
"""
_OWNED: Final = """
SELECT DISTINCT pg_catalog.pg_get_userbyid(d.refobjid)::text, d.dbid = 0,
       (pg_catalog.pg_identify_object(d.classid, d.objid, d.objsubid)).*
  FROM pg_catalog.pg_shdepend d
 WHERE d.deptype = 'o' AND d.refclassid = 'pg_catalog.pg_authid'::pg_catalog.regclass
   AND d.refobjid::bigint = ANY(%s)
   AND (d.dbid = 0
        OR d.dbid = (SELECT oid FROM pg_catalog.pg_database
                      WHERE datname = pg_catalog.current_database()))
 ORDER BY 1, 3, 6
"""
# Indexes, TOAST tables and composite types have no access list of their own.
_OBJECTS: Final = """
SELECT CASE relkind WHEN 'S' THEN 'sequence' ELSE 'table' END, relname::text
  FROM pg_catalog.pg_class
  JOIN pg_catalog.pg_namespace n ON n.oid = relnamespace
 WHERE nspname = %(schema)s AND relkind NOT IN ('i', 'I', 't', 'c')
UNION ALL
SELECT 'function', proname || '(' || pg_catalog.oidvectortypes(proargtypes) || ')'
  FROM pg_catalog.pg_proc
  JOIN pg_catalog.pg_namespace n ON n.oid = pronamespace
 WHERE nspname = %(schema)s
"""
_TYPES: Final = """
SELECT DISTINCT t.typname::text
  FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
 CROSS JOIN LATERAL pg_catalog.aclexplode(t.typacl) g
  JOIN pg_catalog.pg_roles r ON r.oid = g.grantee
 WHERE n.nspname = %s AND r.rolname = ANY(%s)
"""
# Not PUBLIC's rights that are the built-in default of a list for all schemas.
_OWN_DEFAULTS: Final = """
SELECT DISTINCT d.defaclobjtype::text, n.nspname::text, r.rolname::text
  FROM pg_catalog.pg_default_acl d
  LEFT JOIN pg_catalog.pg_namespace n ON n.oid = d.defaclnamespace
 CROSS JOIN LATERAL pg_catalog.aclexplode(d.defaclacl) g
  LEFT JOIN pg_catalog.pg_roles r ON r.oid = g.grantee
 WHERE d.defaclrole = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user)
   AND (r.rolname = ANY(%s)
        OR g.grantee = 0 AND NOT (d.defaclnamespace = 0 AND d.defaclobjtype IN ('f', 'T')))
"""


class Reader(Protocol):
    """A connection of either kind."""

    @property
    def server_version(self) -> int: ...

    async def rows(self, statement: Statement, values: Values = None) -> Rows:
        """Run the statement; its rows, none when it has no result."""
        ...


class _Blocking:
    """A :class:`Reader` that never waits: each statement has ended when the call returns."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    @property
    def server_version(self) -> int:
        return self._conn.info.server_version

    async def rows(self, statement: Statement, values: Values = None) -> Rows:
        cursor = self._conn.execute(statement, values)
        return [] if cursor.description is None else cursor.fetchall()


def blocking[T](conn: Conn, work: Callable[[Reader], Coroutine[Any, Any, T]]) -> T:
    """The value of ``work`` over a blocking connection. Nothing in it waits, so it ends at its
    first step and needs no event loop, and none that runs is in its way."""
    running = work(_Blocking(conn))
    try:
        running.send(None)
    except StopIteration as ended:
        value: T = ended.value
        return value
    running.close()
    raise RuntimeError("a read over a blocking connection waited")


@asynccontextmanager
async def system_names(on: Reader) -> AsyncIterator[str]:
    """The platform's schema, which is where a name without one is looked up first; meanwhile such a
    name means the system's own object, so nothing that somebody put in the schema is called.
    To be used in a transaction."""
    ((schema, path),) = await on.rows(
        b"SELECT pg_catalog.current_schema()::pg_catalog.text,"
        b" pg_catalog.current_setting('search_path')"
    )
    set_path = b"SELECT pg_catalog.set_config('search_path', %s, true)"
    await on.rows(set_path, ("pg_catalog, pg_temp",))
    yield str(schema or "")
    await on.rows(set_path, (path,))


async def database(on: Reader) -> str:
    ((name,),) = await on.rows(b"SELECT pg_catalog.current_database()")
    return str(name)


async def objects(on: Reader, schema: str) -> dict[str, list[str]]:
    """The names of the schema's tables (views included), sequences and functions, by kind."""
    found: dict[str, list[str]] = {}
    for kind, name in await on.rows(_OBJECTS.encode(), {"schema": schema}):
        found.setdefault(kind, []).append(name)
    return found


async def subjects(on: Reader, roles: dict[str, Role]) -> dict[int, Subject]:
    """The roles of ``roles`` that exist, and their users, by object id."""
    names = (*ATTRIBUTES, LOGIN)
    return {
        row[0]: Subject(
            row[1],
            roles.get(row[1]),
            frozenset(name for name, held in zip(names, row[2:], strict=True) if held),
        )
        for row in await on.rows(_SUBJECTS.encode(), (list(roles),))
    }


async def memberships(on: Reader, ids: Sequence[int]) -> list[Membership]:
    """What each of ``ids`` is a member of, whatever the membership allows."""
    return [Membership(*row) for row in await on.rows(_MEMBERSHIPS.encode(), (list(ids),))]


async def owned(on: Reader, ids: Sequence[int]) -> list[tuple[str, str]]:
    """What each of ``ids`` owns, in this database and in the whole cluster."""
    return [(row[0], f"{row[2]} {row[5]}") for row in await on.rows(_OWNED.encode(), (list(ids),))]


async def types_granted(on: Reader, schema: str, roles: Sequence[str]) -> list[str]:
    """The types of the schema on which one of ``roles`` has a right."""
    return [row[0] for row in await on.rows(_TYPES.encode(), (schema, list(roles)))]


async def own_defaults(
    on: Reader, roles: Sequence[str]
) -> list[tuple[str, str | None, str | None]]:
    """The running role's default privileges for one of ``roles`` or ``PUBLIC`` (None): the kind of
    object, the schema, or None for all, and the grantee."""
    return [
        (row[0], row[1], row[2]) for row in await on.rows(_OWN_DEFAULTS.encode(), (list(roles),))
    ]


async def unknown_acl_columns(on: Reader) -> list[str]:
    """Every catalog column of this server that holds an access list and is not in
    :data:`CATALOGS`, without :data:`AS_INSTALLED`."""
    known = {f"{each.table}.{each.column}" for each in CATALOGS} | {AS_INSTALLED}
    return [row[0] for row in await on.rows(_ACL_COLUMNS.encode()) if row[0] not in known]


async def entries(on: Reader, named: dict[int, Subject]) -> list[Entry]:
    """Every right that a list of :data:`CATALOGS` gives ``PUBLIC`` or a subject. An empty list
    is read as the built-in default, which gives ``PUBLIC`` rights on some kinds of object."""
    found = []
    for catalog in CATALOGS:
        query = _ENTRIES.format(
            object_class=f"'pg_catalog.{catalog.object_class or catalog.table}'",
            table=catalog.table,
            column=catalog.column,
            kind=catalog.kind,
            owner=catalog.owner,
            name=catalog.name,
            schema=catalog.schema,
            object_id=catalog.object_id,
            sub_id=catalog.sub_id,
            part=catalog.part,
            more=catalog.more,
            first_own=FIRST_OWN_OBJECT,
        )
        for row in await on.rows(query.encode(), ([PUBLIC, *named],)):
            found.append(
                Entry(
                    catalog=catalog.table,
                    address=(row[0], row[1], row[2]),
                    schema=row[3],
                    name=row[4],
                    column=row[5],
                    kind=row[6],
                    grantee=None if row[7] == PUBLIC else named[row[7]].name,
                    privilege=row[8],
                    grant_option=row[9],
                    server_made=row[10],
                    as_installed=row[11],
                )
            )
    return found


async def described(on: Reader, address: tuple[int, int, int]) -> str:
    """The object as the server names it: its type, and its name with its schema."""
    ((kind, identity),) = await on.rows(  # one row, of nulls when there is no such object
        b"SELECT type, identity FROM pg_catalog.pg_identify_object(%s::oid, %s::oid, %s)", address
    )
    return f"{kind} {identity}"
