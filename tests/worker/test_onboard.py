"""``python -m brain.worker.onboard`` as a process (M12-8 criteria 9 and 10), and what its module
may import. Real PostgreSQL; synthetic data only."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from brain.operations import onboard_commands
from tests.operations.credential_samples import TOKENS
from tests.worker.support import database_fields, password_of
from tests.worker.test_package import WORKER, imported_modules, under

REPO = Path(__file__).resolve().parents[2]
SUBCOMMANDS = ("check", "add", "update", "show", "bind", "unbind", "dry-run", "enable", "disable")
TYPE = "synthetic"
BARRED = (
    "brain.core.catalog",
    "brain.api",
    "brain.permissions",
    "brain.testing",
    "brain.core.secret_refs",
    "brain.core.engine_source",
)


def process(module: str, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    kept = {key: value for key, value in os.environ.items() if not key.startswith("BRAIN_")}
    return subprocess.run(
        [sys.executable, "-m", module, *argv],
        cwd=REPO,
        env={**kept, **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_help_lists_the_subcommands() -> None:
    found = process("brain.worker.onboard", "--help")
    assert found.returncode == 0
    for name in SUBCOMMANDS:
        assert f"\n    {name} " in found.stdout


def test_the_real_connectors_are_registered(own_database_url: str, tmp_path: Path) -> None:
    fields = database_fields(own_database_url, tmp_path / "secrets")
    env = {f"BRAIN_{key.upper()}": str(value) for key, value in fields.items()}
    file = tmp_path / "source.toml"
    for connector_type in ("web", "files", "github", "confluence", "jira"):
        file.write_text(f'name = "a"\nconnector_type = "{connector_type}"\n[config]\n')
        assert process("brain.worker.onboard", "check", str(file), **env).returncode == 0
    file.write_text(f'name = "a"\nconnector_type = "{TYPE}"\n[config]\n')
    assert process("brain.worker.onboard", "check", str(file), **env).returncode == 3


def test_every_subcommand_and_exit_code(own_database_url: str, tmp_path: Path) -> None:
    fields = database_fields(own_database_url, tmp_path / "secrets")
    env = {f"BRAIN_{key.upper()}": str(value) for key, value in fields.items()}
    file = tmp_path / "source.toml"
    file.write_text(f'name = "wiki"\nconnector_type = "{TYPE}"\nconfig = {{a_ref = "x"}}\n')
    said: list[str] = []

    def run(code: int, *argv: str, **more: str) -> subprocess.CompletedProcess[str]:
        found = process("tests.worker.onboard_launcher", TYPE, *argv, **{**env, **more})
        assert found.returncode == code, (argv, found.stdout, found.stderr)
        assert "Traceback" not in found.stderr
        said.extend((found.stdout, found.stderr))
        return found

    run(0, "check", str(file))
    added = run(0, "add", str(file))
    assert "\nenabled: false\n" in added.stdout
    digest = json.loads(run(0, "show", "wiki", "--json").stdout)["digest"]
    assert f"\ndigest: {digest}\n" in added.stdout
    assert run(3, "enable", "wiki").stdout.startswith("refused: the binding ")
    run(0, "bind", "wiki", "--digest", digest, "--secret", "x")
    dry = run(0, "dry-run", "wiki")
    assert "passed: true\n" in dry.stdout
    assert "outcomes: evidence-public=1\n" in dry.stdout
    run(0, "enable", "wiki")
    updated = run(0, "update", "wiki", str(file))
    assert "\nenabled: true\n" in updated.stdout
    run(0, "unbind", "wiki")
    assert run(0, "disable", "wiki").stdout.endswith("\nenabled: false\nchanged: true\n")
    # Every stdout is the result alone; the log is JSON on stderr.
    assert '"msg": "source updated"' in updated.stderr
    assert '"msg"' not in "".join(said[::2])
    # A failure of the dry run, usage, settings and anything else.
    run(4, "dry-run", "wiki", BRAIN_MAX_ITEM_BYTES="1")
    assert run(2, "show").stdout == ""
    assert "BRAIN" not in run(1, "show", "wiki", BRAIN_DATABASE_PORT="canary").stdout
    lost = run(1, "show", "wiki", BRAIN_DATABASE_NAME="missing")
    assert lost.stdout == ""
    assert lost.stderr.endswith("onboard: the command failed\n")
    password = password_of(own_database_url)
    assert password
    assert not [text for text in said if password in text or "canary" in text]


def test_a_pasted_credential_is_refused_and_not_repeated(
    own_database_url: str, tmp_path: Path
) -> None:
    fields = database_fields(own_database_url, tmp_path / "secrets")
    env = {f"BRAIN_{key.upper()}": str(value) for key, value in fields.items()}
    env["BRAIN_LOG_LEVEL"] = "DEBUG"

    def run(name: str, held: str, *argv: str) -> subprocess.CompletedProcess[str]:
        file = tmp_path / "source.toml"
        config = f'config = {{a_ref = "{held}"}}'
        file.write_text(f'name = "{name}"\nconnector_type = "{TYPE}"\n{config}\n')
        return process("tests.worker.onboard_launcher", TYPE, *argv, str(file), **env)

    assert run("wiki", "team_wiki_token", "add").returncode == 0
    for kind in ("hex", "prefix and _"):
        for name, *argv in (("other", "check"), ("other", "add"), ("wiki", "update", "wiki")):
            found = run(name, TOKENS[kind], *argv)
            assert found.returncode == 3, (argv[0], kind)
            assert "`config.a_ref` looks like a credential" in found.stdout, (argv[0], kind)
            for said in (found.stdout, found.stderr):
                assert TOKENS[kind][:8] not in said, (argv[0], kind)
    # The refused `add` left no source of its name.
    assert run("other", "team_wiki_token", "add").returncode == 0


def test_the_entry_point_is_thin() -> None:
    path = WORKER / "onboard.py"
    imported = imported_modules(path)
    assert not [name for name in imported if any(under(name, barred) for barred in BARRED)]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    commands = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == "COMMANDS"
    )
    assert isinstance(commands, ast.Dict)
    called: dict[str, str] = {}
    for key, value in zip(commands.keys, commands.values, strict=True):
        assert isinstance(key, ast.Constant)
        assert isinstance(value, ast.Lambda)
        calls = [node for node in ast.walk(value.body) if isinstance(node, ast.Call)]
        assert len(calls) == 1, key.value
        called[str(key.value)] = ast.unparse(calls[0].func)
    assert called == {name: f"onboard_commands.{name.replace('-', '_')}" for name in SUBCOMMANDS}
    for name in called.values():
        assert callable(getattr(onboard_commands, name.partition(".")[2]))


@pytest.mark.parametrize("name", ["registry.py", "connectors.py"])
def test_the_shared_registrations_know_nothing_of_it(name: str) -> None:
    assert "onboard" not in (WORKER / name).read_text(encoding="utf-8")
