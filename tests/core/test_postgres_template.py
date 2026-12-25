"""The migrated template that ``temporary_database`` copies (M12-58). Synthetic data only."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, ClassVar

import psycopg
import pytest
from psycopg import sql

from brain.core.migrate import upgrade
from brain.testing import postgres, services
from brain.testing.postgres import (
    MIGRATIONS,
    database_name,
    temporary_database,
    with_database,
    with_port,
    with_user,
)

_USER_SCHEMAS = "n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
_OF_SCHEMA = f"JOIN pg_namespace n ON n.oid = {{}} WHERE {_USER_SCHEMAS}"

# Everything a migration can leave in a database, by name and definition, never by oid.
_CATALOGS = {
    # A copy does not take what is set on the database itself: these two rows must stay equal.
    "database": "SELECT pg_get_userbyid(datdba), encoding, datcollate, datctype, datacl::text, "
    "datconnlimit, datallowconn, datistemplate, shobj_description(oid, 'pg_database') "
    "FROM pg_database WHERE datname = current_database()",
    "database settings": "SELECT setrole::regrole::text, setconfig::text FROM pg_db_role_setting "
    "WHERE setdatabase = (SELECT oid FROM pg_database WHERE datname = current_database())",
    "schemas": "SELECT nspname, pg_get_userbyid(nspowner), nspacl::text, "
    "obj_description(oid, 'pg_namespace') FROM pg_namespace n WHERE " + _USER_SCHEMAS,
    "relations": "SELECT n.nspname, c.relname, c.relkind::text, pg_get_userbyid(c.relowner), "
    "c.relacl::text, c.reloptions::text, c.relpersistence::text, c.relrowsecurity, "
    "c.relforcerowsecurity, c.relreplident::text, pg_get_partkeydef(c.oid), "
    "CASE WHEN c.relkind IN ('v', 'm') THEN pg_get_viewdef(c.oid) END "
    "FROM pg_class c " + _OF_SCHEMA.format("c.relnamespace"),
    "columns": "SELECT n.nspname, c.relname, a.attname, a.attnum, "
    "format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attidentity::text, "
    "a.attgenerated::text, pg_get_expr(d.adbin, d.adrelid), a.attcollation::regcollation::text, "
    "a.attstorage::text, "
    # The server of the pinned image notes a number of its own on a column, new in each database.
    "(SELECT string_agg(o, ',' ORDER BY o) FROM unnest(a.attoptions) o "
    "WHERE o NOT LIKE 'pg_attver=%'), a.attacl::text "
    "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
    "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
    + _OF_SCHEMA.format("c.relnamespace")
    + " AND a.attnum > 0",
    "constraints": "SELECT n.nspname, c.conrelid::regclass::text, c.conname, "
    "pg_get_constraintdef(c.oid), c.convalidated FROM pg_constraint c "
    + _OF_SCHEMA.format("c.connamespace"),
    "indexes": "SELECT pg_get_indexdef(i.indexrelid), i.indisvalid, i.indisclustered "
    "FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
    + _OF_SCHEMA.format("c.relnamespace"),
    "functions": "SELECT n.nspname, p.proname, pg_get_functiondef(p.oid), "
    "pg_get_userbyid(p.proowner), p.proacl::text FROM pg_proc p "
    + _OF_SCHEMA.format("p.pronamespace"),
    "triggers": "SELECT pg_get_triggerdef(t.oid), t.tgenabled::text FROM pg_trigger t "
    "JOIN pg_class c ON c.oid = t.tgrelid "
    + _OF_SCHEMA.format("c.relnamespace")
    + " AND NOT t.tgisinternal",
    "sequences": "SELECT n.nspname, c.relname, s.seqtypid::regtype::text, s.seqstart, "
    "s.seqincrement, s.seqmax, s.seqmin, s.seqcache, s.seqcycle, "
    "pg_sequence_last_value(c.oid) FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid "
    + _OF_SCHEMA.format("c.relnamespace"),
    "types": "SELECT n.nspname, t.typname, t.typtype::text, pg_get_userbyid(t.typowner), "
    "t.typacl::text, (SELECT string_agg(enumlabel, ',' ORDER BY enumsortorder) FROM pg_enum "
    "WHERE enumtypid = t.oid) FROM pg_type t " + _OF_SCHEMA.format("t.typnamespace"),
    "default privileges": "SELECT pg_get_userbyid(defaclrole), "
    "defaclnamespace::regnamespace::text, defaclobjtype::text, defaclacl::text FROM pg_default_acl",
    "policies": "SELECT p.*::text FROM pg_policies p",
    "rules": "SELECT r.*::text FROM pg_rules r WHERE r.schemaname !~ '^pg_'",
    "extensions": "SELECT extname, extversion, pg_get_userbyid(extowner) FROM pg_extension",
    "comments": "SELECT (pg_identify_object(classoid, objoid, objsubid)).identity, description "
    "FROM pg_description WHERE objoid >= 16384",
}


def _snapshot(url: str) -> dict[str, list[str]]:
    """The catalogs and rows of a database, without the times the migrations ran at."""
    with psycopg.connect(url) as conn:
        found = {
            name: sorted(repr(row) for row in conn.execute(query.encode()))
            for name, query in _CATALOGS.items()
        }
        tables = conn.execute(
            "SELECT n.nspname, c.relname FROM pg_class c "
            + _OF_SCHEMA.format("c.relnamespace")
            + " AND c.relkind IN ('r', 'p')"
        ).fetchall()
        timeless = sql.SQL("SELECT (to_jsonb(t) - 'applied_at' - 'created_at')::text FROM {} t")
        for schema, table in tables:
            rows = conn.execute(timeless.format(sql.Identifier(schema, table)))
            found[f"rows of {schema}.{table}"] = sorted(str(row) for (row,) in rows)
    return found


def _upgraded_and_copied(base: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    with temporary_database(base, migrate=False) as url:
        upgrade(postgres.MIGRATIONS, url)
        upgraded = _snapshot(url)
    with temporary_database(base) as url:
        copied = _snapshot(url)
    return upgraded, copied


def _databases(base: str) -> set[str]:
    with psycopg.connect(base) as conn:
        return {str(name) for (name,) in conn.execute("SELECT datname FROM pg_database")}


def _templates() -> list[str]:
    return [name for _, _, name in postgres._templates.values()]


@pytest.fixture
def own_templates(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No template yet, as in a new process; those the test makes are dropped after it."""
    monkeypatch.setattr(postgres, "_templates", {})
    yield
    postgres.drop_templates()


@pytest.fixture
def own_migrations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own_templates: None) -> Path:
    """A copy of ``migrations/`` that the test adds to."""
    copy = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS, copy)
    monkeypatch.setattr(postgres, "MIGRATIONS", copy)
    return copy


def _next_migration(directory: Path, name: str) -> Path:
    return directory / f"{len(list(directory.glob('*.sql'))) + 1:04d}_{name}.sql"


def test_a_copy_is_what_the_migrations_make() -> None:
    upgraded, copied = _upgraded_and_copied(services.database_url())
    assert copied == upgraded
    assert len(copied["rows of public.schema_migrations"]) == len(list(MIGRATIONS.glob("*.sql")))
    for part in ("columns", "constraints", "indexes", "functions", "sequences", "comments"):
        assert copied[part], part


@pytest.mark.parametrize(
    ("statement", "part"),
    [
        ("ALTER DATABASE %I SET work_mem = ''5MB''", "database settings"),
        ("REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC", "database"),
    ],
)
def test_what_a_migration_sets_on_the_database_itself_is_seen(
    own_migrations: Path, statement: str, part: str
) -> None:
    """A copy does not take it: the comparison above turns red when a migration sets one."""
    _next_migration(own_migrations, "on_the_database").write_text(
        f"DO $$ BEGIN EXECUTE format('{statement}', current_database()); END $$;\n"
    )
    upgraded, copied = _upgraded_and_copied(services.database_url())
    assert upgraded[part] != copied[part]


def test_other_migrations_get_a_template_of_their_own(
    own_templates: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    base = services.database_url()
    with temporary_database(base):
        pass  # the template of ``migrations/``
    others = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS, others)
    _next_migration(others, "added").write_text("CREATE TABLE made_by_the_added (x int);\n")
    monkeypatch.setattr(postgres, "MIGRATIONS", others)
    with temporary_database(base) as url, psycopg.connect(url) as conn:
        found = conn.execute("SELECT to_regclass('made_by_the_added') IS NOT NULL").fetchone()
        assert found == (True,)


def test_what_is_made_in_one_database_is_not_in_the_next() -> None:
    base = services.database_url()
    with temporary_database(base) as first, psycopg.connect(first) as conn:
        conn.execute("CREATE TABLE made_by_the_first (x int)")
        conn.execute("UPDATE brain_instance SET created_at = 'epoch'")
    with temporary_database(base) as second, psycopg.connect(second) as conn:
        assert database_name(second) not in _templates()
        assert conn.execute("SELECT to_regclass('made_by_the_first')").fetchone() == (None,)
        kept = conn.execute("SELECT count(*) FROM brain_instance WHERE created_at = 'epoch'")
        assert kept.fetchone() == (0,)


def test_the_template_takes_no_connection() -> None:
    base = services.database_url()
    with temporary_database(base):
        (name, *_) = _templates()
        with pytest.raises(psycopg.OperationalError, match="not currently accepting"):
            psycopg.connect(with_database(base, name)).close()


def test_two_threads_that_call_first_make_one_template(
    own_templates: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[str] = []

    def slow(directory: Path, conninfo: str) -> list[str]:
        runs.append(conninfo)
        time.sleep(0.5)  # the other thread arrives meanwhile
        return upgrade(directory, conninfo)

    monkeypatch.setattr(postgres, "upgrade", slow)
    base = services.database_url()
    both = threading.Barrier(2, timeout=60)

    def one() -> tuple[str, Any]:
        both.wait()
        with temporary_database(base) as url:
            both.wait()  # both exist at once
            with psycopg.connect(url) as conn:
                count = conn.execute("SELECT count(*) FROM brain_instance").fetchone()
            return database_name(url), count

    with ThreadPoolExecutor(2) as pool:
        first, second = [pool.submit(one) for _ in range(2)]
        results = first.result(), second.result()
    assert results[0][0] != results[1][0]
    assert [count for _, count in results] == [(1,), (1,)]
    assert len(runs) == 1
    assert len(_templates()) == 1


def test_each_user_has_a_template_of_their_own(own_templates: None) -> None:
    base = services.database_url()
    user, password = f"t{secrets.token_hex(6)}", secrets.token_hex(16)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN CREATEDB PASSWORD {}").format(
                sql.Identifier(user), sql.Literal(password)
            )
        )
        try:
            own = with_user(base, user, password)
            with temporary_database(base), temporary_database(own) as url:
                assert len(set(_templates())) == 2
                with psycopg.connect(url) as conn:
                    owners = conn.execute(
                        "SELECT pg_get_userbyid(datdba) FROM pg_database "
                        "WHERE datname = current_database() UNION "
                        "SELECT pg_get_userbyid(relowner) FROM pg_class "
                        "WHERE relnamespace = 'public'::regnamespace"
                    ).fetchall()
                assert owners == [(user,)]
                upgraded, copied = _upgraded_and_copied(own)
                assert copied == upgraded
        finally:
            postgres.drop_templates()  # the role owns one until now
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(user)))


class _Drops(psycopg.Connection[Any]):
    """An administrator's connection that notes each ``DROP DATABASE``, the name left out, and what
    became of it; what is in ``then`` is called when the server refuses one."""

    said: ClassVar[list[tuple[str, bool]]]
    then: ClassVar[list[Callable[[], None]]]

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        text = query if isinstance(query, str) else query.as_string(self)
        dropping = text.startswith("DROP DATABASE")
        words = " ".join(word for word in text.split() if not word.startswith('"'))
        try:
            done = super().execute(query, *args, **kwargs)
        except psycopg.errors.InsufficientPrivilege:
            self.said.append((words, False))
            for call in self.then:
                call()
            raise
        if dropping:
            self.said.append((words, True))
        return done


@pytest.fixture
def drops(monkeypatch: pytest.MonkeyPatch) -> type[_Drops]:
    monkeypatch.setattr(_Drops, "said", [], raising=False)
    monkeypatch.setattr(_Drops, "then", [], raising=False)
    monkeypatch.setattr(
        postgres, "_admin", lambda url: _Drops.connect(url, autocommit=True, connect_timeout=5)
    )
    return _Drops


PLAIN, FORCED = "DROP DATABASE IF EXISTS", "DROP DATABASE IF EXISTS WITH (FORCE)"


def test_a_template_is_dropped_without_force(own_templates: None, drops: type[_Drops]) -> None:
    """The server refuses ``FORCE`` to a login that is no superuser while an autovacuum worker is
    in the template, and it visits a database that takes no connection too. Without ``FORCE`` it
    ends the worker itself. (With a real worker: by hand, the pull request of M12-91.)"""
    base = services.database_url()
    with temporary_database(base):
        (name,) = _templates()
    assert drops.said == [(FORCED, True)]
    postgres.drop_templates()
    assert drops.said == [(FORCED, True), (PLAIN, True)]
    assert name not in _databases(base)


def test_a_database_is_dropped_when_force_is_refused(
    own_templates: None, drops: type[_Drops]
) -> None:
    """A session of a superuser stands for the worker: the server refuses ``FORCE`` in the same
    way. It leaves then, as the worker does when the server ends it."""
    base = services.database_url()
    user, password = f"t{secrets.token_hex(6)}", secrets.token_hex(16)
    with psycopg.connect(base, autocommit=True) as admin:
        login = sql.SQL("CREATE ROLE {} LOGIN CREATEDB PASSWORD {}")
        admin.execute(login.format(sql.Identifier(user), sql.Literal(password)))
        try:
            own = with_user(base, user, password)
            with temporary_database(own, migrate=False) as url:
                name = database_name(url)
                inside = psycopg.connect(with_database(base, name))
                drops.then.append(inside.close)
            assert drops.said == [(FORCED, False), (PLAIN, True)]
            assert name not in _databases(base)
        finally:
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(user)))


def test_a_template_is_for_one_server_and_user() -> None:
    base = "postgresql://a:secret@127.0.0.1:5432/first"
    key = postgres._template_key
    assert key(with_database(base, "second")) == key(base)
    others = [
        with_port(base, 5433),
        with_user(base, "b", "secret"),
        "postgresql://a:secret@127.0.0.2:5432/first",
    ]
    assert len({key(url) for url in [base, *others]}) == 4


def test_a_failing_migration_leaves_no_template(
    own_migrations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[str] = []

    def recorded(directory: Path, conninfo: str) -> list[str]:
        made.append(database_name(conninfo))
        return upgrade(directory, conninfo)

    monkeypatch.setattr(postgres, "upgrade", recorded)
    base = services.database_url()
    broken = _next_migration(own_migrations, "broken")
    broken.write_text("SELECT no_such_function();\n")
    with pytest.raises(psycopg.errors.UndefinedFunction), temporary_database(base):
        pytest.fail("a database was given")
    assert len(made) == 1
    assert made[0] not in _databases(base)
    assert _templates() == []
    broken.write_text("SELECT 1;\n")
    with temporary_database(base):
        assert _templates() == made[1:]


def test_a_drop_that_raises_ends_neither_the_other_drops_nor_the_entry(
    own_templates: None, capsys: pytest.CaptureFixture[str]
) -> None:
    base = services.database_url()
    unreachable = "brain_test_tmpl_on_no_server"
    # First in the order of the drops: no server listens on port 1.
    postgres._templates[("unreachable",)] = (os.getpid(), with_port(base, 1), unreachable)
    with temporary_database(base):
        (_, name) = _templates()
    postgres.drop_templates()
    assert name not in _databases(base)
    assert _templates() == []
    assert capsys.readouterr().err == f"could not drop the template database {unreachable}\n"


_CHILD = """
import json
from brain.testing import postgres, services
from brain.testing.postgres import database_name, temporary_database

base = services.database_url()
with temporary_database(base) as one, temporary_database(base, migrate=False) as two:
    names = [database_name(one), database_name(two)]
templates = [name for _, _, name in postgres._templates.values()]
print(json.dumps({"databases": names, "templates": templates}))
"""


def test_a_process_that_ends_leaves_no_database() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _CHILD], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    made = json.loads(done.stdout)
    assert len(made["templates"]) == 1
    assert made["templates"][0].startswith("brain_test_tmpl_")
    left = _databases(services.database_url())
    assert left.isdisjoint([*made["databases"], *made["templates"]])
    assert done.stderr == ""


def test_a_forked_child_leaves_its_parents_template(
    own_templates: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = services.database_url()
    with temporary_database(base):
        (name,) = _templates()
    kept = dict(postgres._templates)
    with monkeypatch.context() as child:
        child.setattr(os, "getpid", lambda: -1)
        postgres.drop_templates()
    assert name in _databases(base)
    postgres._templates.update(kept)  # the parent's again: the fixture drops it
