"""``python -m brain.operations.retire``: untrusted text, the module rules and the entry point
(M12-5 criteria 7, 9 and 10). Synthetic data only; real PostgreSQL."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.core.catalog import sources
from brain.operations.retire_calc import ESCAPED_RANGES, as_json, escape, table
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.operations.retire_support import run

REPO = Path(__file__).resolve().parents[2]
MODULES = sorted((REPO / "src" / "brain" / "operations").glob("retire*.py"))

ESCAPED = [
    *range(0x00, 0x20),
    *range(0x7F, 0xA0),
    0x061C,
    *range(0x200B, 0x2010),
    *range(0x2028, 0x202F),
    0x2060,
    *range(0x2066, 0x206A),
    0xFEFF,
]
# The neighbours of every range, and ordinary text beyond ASCII.
PLAIN = [
    0x20,
    0x7E,
    0xA0,
    0x061B,
    0x061D,
    0x200A,
    0x2010,
    0x2027,
    0x202F,
    0x205F,
    0x2061,
    0x2065,
    0x206A,
    0xFEFE,
    0xFF00,
    *map(ord, "K\u00e9\u00fc\u4e2d\U0001f600 '\":"),
]


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


def test_every_range_is_escaped_and_nothing_else() -> None:
    covered = [n for low, high in ESCAPED_RANGES for n in range(low, high + 1)]
    assert covered == ESCAPED
    for code in ESCAPED:
        shown = escape(chr(code))
        assert shown == (f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}")
        assert shown.isascii()
        assert shown.isprintable()
    for code in PLAIN:
        assert escape(chr(code)) == chr(code), hex(code)
    assert escape("a\\b") == "a\\\\b"
    assert escape("\\x1b") != escape("\x1b")


def test_table_and_json() -> None:
    rows = [{"name": "a\tstate: live\nnext: x", "since": None, "changed": True}]
    assert table(rows, "\r") == [
        "name: a\\x09state: live\\x0anext: x\tsince: -\tchanged: true",
        "next: \\x0d",
    ]
    text = as_json({"name": "\x1b\x7f\u2028\u202e"})
    assert text.isascii()
    assert "\x7f" not in text
    assert json.loads(text) == {"name": "\x1b\x7f\u2028\u202e"}


HOSTILE = (
    "\x1b[2J",
    "\x1b]0;title\x07",
    "a\rb",
    "a\nstate: retired",
    "u\u2028s",
    "z\u200bw",
    "r\u202el",
    "i\u2066i",
    "back\\slash",
    "d\x7fc\x9b",
)


@pytest.mark.anyio
async def test_untrusted_catalog_text(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        made = await sources.upsert(conn, name="hostile", connector_type="fake")
        for value in HOSTILE:
            await sources.upsert_collection(conn, made.id, f"id-{value}", f"name-{value}")

    forbidden = {chr(n) for n in ESCAPED} - {"\n", "\t"}
    code, out, _ = await run(capsys, url, "list", "hostile")
    assert code == 0
    assert not forbidden & set(out)
    rows = out.removesuffix("\n").split("\n")
    assert len(rows) == len(HOSTILE)
    assert all(row.count("\t") == 3 for row in rows)

    for value in HOSTILE:
        code, out, _ = await run(capsys, url, "show", "hostile", f"id-{value}")
        assert code == 0
        assert not (forbidden | {"\t"}) & set(out)
        assert len(out.removesuffix("\n").split("\n")) == 6
        code, out, _ = await run(capsys, url, "show", "hostile", f"id-{value}", "--json")
        found = json.loads(out)
        assert (found["external_id"], found["name"]) == (f"id-{value}", f"name-{value}")
        assert not (forbidden | {"\t"}) & set(out)

    code, out, _ = await run(capsys, url, "list", "hostile", "--json")
    listed = json.loads(out)
    assert listed["next"] is None
    assert {row["name"] for row in listed["collections"]} == {f"name-{v}" for v in HOSTILE}

    # What the operator typed comes back escaped too.
    code, _, err = await run(capsys, url, "list", "hostile", "--x\x1b[2J\u202e")
    assert code == 2
    assert "\x1b" not in err
    assert "\u202e" not in err
    assert "\\x1b[2J\\u202e" in err


_STATEMENT = re.compile(r"\b(SELECT|UPDATE|INSERT|DELETE)\b")
_NAMES = ("retired_at", "assets", "coverage")


def problems(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str | bytes):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            found += _STATEMENT.findall(text)
            found += [name for name in _NAMES if name in text.lower()]
    return found


def test_no_query_and_no_counts_in_the_new_modules() -> None:
    assert [path.name for path in MODULES] == [
        "retire.py",
        "retire_calc.py",
        "retire_commands.py",
    ]
    for path in MODULES:
        text = path.read_text(encoding="utf-8")
        assert problems(text) == [], path.name
        assert len(text.splitlines()) < 300


@pytest.mark.parametrize(
    "literal", ["SELECT 1", "UPDATE x", "INSERT", "DELETE", "Retired_At", "Assets", "COVERAGE"]
)
def test_the_rule_fails_on_a_synthetic_module(literal: str) -> None:
    assert problems(f"Q = {literal!r}\n")


def _entry(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "brain.operations.retire", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.anyio
async def test_entry_point(url: str, tmp_path: Path) -> None:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        made = await sources.upsert(conn, name="entry", connector_type="fake")
        await sources.upsert_collection(conn, made.id, "c1", "First")
    parts = conninfo_to_dict(url)
    (tmp_path / "database_password").write_text(str(parts["password"]))
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(REPO / "src"),
        "BRAIN_SECRETS_DIR": str(tmp_path),
        "BRAIN_DATABASE_HOST": str(parts["host"]),
        "BRAIN_DATABASE_PORT": str(parts["port"]),
        "BRAIN_DATABASE_NAME": str(parts["dbname"]),
        "BRAIN_DATABASE_USER": str(parts["user"]),
    }

    help_ = _entry(env, "--help")
    assert help_.returncode == 0
    assert all(name in help_.stdout for name in ("list", "show", "retire", "reinstate"))

    done = _entry(env, "retire", "entry", "c1", "--json")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["changed"] is True  # stdout holds the result alone
    assert json.loads(done.stderr)["msg"] == "collection retired"
    done = _entry(env, "reinstate", "entry", "c1")
    assert done.returncode == 0
    assert done.stdout.splitlines()[:2] == ["state: live", "changed: true"]
    # what an operator has to know of items that changed meanwhile (docs/work/M12-96.md decision 4)
    assert "stay hidden until their next change or a reconcile" in done.stdout
    assert "reconcile_schedule" in done.stdout
    assert _entry(env, "retire", "entry", "c2").returncode == 3
    assert _entry(env, "retire").returncode == 2

    (tmp_path / "database_password").write_text("wrong-LEAK-CANARY")
    failed = _entry(env, "retire", "entry", "c1")
    assert (failed.returncode, failed.stdout) == (1, "")
    assert "retire: the command failed" in failed.stderr
    assert "Traceback" not in failed.stderr
    assert "LEAK-CANARY" not in failed.stderr
