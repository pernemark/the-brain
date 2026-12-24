"""Where PostgreSQL 16 keeps its access lists: every catalog with a column of the type ``aclitem[]``
(``docs/work/M12-36.md`` decision 5). ``pg_init_privs`` has one too, which is no list in force. The
command asks the server for its own list, and one that is not here is a finding. Pure data.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class Catalog:
    """One catalog of objects ``o`` with an access list. ``kind`` is the argument of
    ``acldefault``; ``schema``, ``owner`` and ``name`` are expressions."""

    table: str
    column: str
    kind: str
    owner: str
    name: str
    schema: str = "NULL::pg_catalog.oid"
    object_id: str = "o.oid"
    sub_id: str = "0"
    part: str = "NULL"  # a column's name
    more: str = ""  # further tables
    object_class: str = ""  # the catalog that an object's address names, when not ``table``


CATALOGS: Final = (
    Catalog(
        "pg_class",
        "relacl",
        "CASE o.relkind WHEN 'S' THEN 's' ELSE 'r' END",
        "o.relowner",
        "o.relname",
        "o.relnamespace",
    ),
    Catalog(
        "pg_attribute",
        "attacl",
        "'c'",
        "c.relowner",
        "c.relname",
        "c.relnamespace",
        object_id="o.attrelid",
        sub_id="o.attnum",
        part="o.attname",
        # The list of a dropped column stays: it gives nothing, and no statement can change it.
        more="JOIN pg_catalog.pg_class c ON c.oid = o.attrelid AND NOT o.attisdropped",
        object_class="pg_class",
    ),
    Catalog(
        "pg_proc",
        "proacl",
        "'f'",
        "o.proowner",
        "o.proname || '(' || pg_catalog.oidvectortypes(o.proargtypes) || ')'",
        "o.pronamespace",
    ),
    Catalog("pg_namespace", "nspacl", "'n'", "o.nspowner", "o.nspname", "o.oid"),
    Catalog("pg_type", "typacl", "'T'", "o.typowner", "o.typname", "o.typnamespace"),
    Catalog("pg_language", "lanacl", "'l'", "o.lanowner", "o.lanname"),
    Catalog(
        "pg_largeobject_metadata",
        "lomacl",
        "'L'",
        "o.lomowner",
        "o.oid::text",
        object_class="pg_largeobject",
    ),
    Catalog("pg_database", "datacl", "'d'", "o.datdba", "o.datname"),
    Catalog("pg_tablespace", "spcacl", "'t'", "o.spcowner", "o.spcname"),
    Catalog("pg_foreign_data_wrapper", "fdwacl", "'F'", "o.fdwowner", "o.fdwname"),
    Catalog("pg_foreign_server", "srvacl", "'S'", "o.srvowner", "o.srvname"),
    Catalog("pg_parameter_acl", "paracl", "'p'", "10", "o.parname"),
    # Rights that objects made later will have. A row for all schemas stands in place of the
    # built-in default; one for a schema adds to it, so its ``kind`` has no default.
    Catalog(
        "pg_default_acl",
        "defaclacl",
        "CASE WHEN o.defaclnamespace = 0 "
        "THEN CASE o.defaclobjtype WHEN 'S' THEN 's' ELSE o.defaclobjtype END ELSE 'c' END",
        "o.defaclrole",
        "o.oid::text",
        "o.defaclnamespace",
    ),
)
