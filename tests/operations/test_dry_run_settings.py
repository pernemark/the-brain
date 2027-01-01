"""A dry run says that the connector refuses the settings, and which one (``docs/work/M12-125.md``
criteria 1 to 5 and 7), through the command, the console, a request and MCP. Real PostgreSQL, the
registered connectors and temporary folders; synthetic data only."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from brain.core import connector_api, connector_registry, engine_source
from brain.core.connector_api import SettingsRefused, Source
from brain.testing.fake_fetch import FakeResolver, ReplayTransport, replay_fetcher
from brain.worker.composition import register_connectors
from brain.worker.connectors import CONNECTORS
from tests.core.test_connector_settings import CASES
from tests.operations.console_write_support import Bench
from tests.operations.onboard_support import Desk
from tests.operations.request_tool_support import requests
from tests.operations.test_dry_run import dry
from tests.operations.test_request_performer import confirmed

pytestmark = pytest.mark.anyio

CANARY = "canary7f3asecret"
TYPES = sorted(name for name, _ in CONNECTORS)


@pytest.fixture
def real_types(monkeypatch: pytest.MonkeyPatch) -> None:
    """The connector types of the platform, in the process's registry for this test only."""
    registry = connector_registry._DEFAULT
    monkeypatch.setattr(registry, "_entries", dict[str, Any]())
    monkeypatch.setattr(registry, "_owners", dict[str, str]())
    register_connectors(CONNECTORS)


@pytest.fixture
def ways_out(monkeypatch: pytest.MonkeyPatch) -> tuple[ReplayTransport, FakeResolver]:
    """What every fetcher of the run asks: a transport and a resolver that record and answer
    nothing."""
    transport, resolver = ReplayTransport([]), FakeResolver({})

    def factory(_: object, source_id: Any) -> Any:
        return replay_fetcher(transport, source_id=source_id, answers=resolver)

    monkeypatch.setattr(engine_source, "fetcher_factory", factory)
    return transport, resolver


def refused_of(kind: str) -> tuple[dict[str, Any], str]:
    """A configuration of ``kind`` with one wrong setting that it has."""
    return next(
        (config, setting)
        for each, config, setting in CASES
        if each == kind and setting is not None and setting in config
    )


async def add_of(desk: Desk, kind: str, config: object) -> None:
    await desk.ok("add", desk.file("wiki", config, connector_type=kind))


def local_roots(desk: Desk, *roots: Path) -> None:
    desk.setting("local_roots", json.dumps([str(root) for root in roots]))


def files_config(root: Path, **changed: object) -> dict[str, Any]:
    base = {"backend": "local", "root": str(root), "base_url": "https://files.example.test/"}
    return {**base, "principal_host": "files.example.test", **changed}


# --- criteria 1 to 3: the command ----------------------------------------------------------------


async def test_the_scene_of_the_issue(desk: Desk, real_types: None, tmp_path: Path) -> None:
    root = tmp_path.resolve() / "share"
    root.mkdir()
    (root / "a.txt").write_bytes(b"synthetic")
    (root / "a.txt").chmod(0o644)
    local_roots(desk, root)
    wrong = files_config(root, base_url="https://files.example.test")
    await add_of(desk, "files", wrong)
    found, report = await dry(desk)
    assert found.code == 4
    assert (report["failed_call"], report["failed_code"]) == ("discover", "settings-refused")
    assert report["failed_setting"] == "base_url"
    assert "failed_setting: base_url" in (await desk.run("dry-run", "wiki")).out.splitlines()
    await desk.ok("update", "wiki", desk.file("wiki", files_config(root), connector_type="files"))
    found, report = await dry(desk)
    assert found.code == 0, report
    assert (report["passed"], report["failed_setting"], report["sampled"]) == (True, None, 1)


@pytest.mark.parametrize("kind", TYPES)
async def test_every_registered_type_before_any_request(
    desk: Desk, real_types: None, ways_out: tuple[ReplayTransport, FakeResolver], kind: str
) -> None:
    config, setting = refused_of(kind)
    await add_of(desk, kind, config)
    _, report = await dry(desk)
    assert (report["failed_call"], report["failed_code"]) == ("discover", "settings-refused")
    assert report["failed_setting"] == setting
    transport, resolver = ways_out
    assert (transport.asked, resolver.calls) == ([], [])


async def test_a_folder_that_the_operator_does_not_allow(
    desk: Desk, real_types: None, tmp_path: Path
) -> None:
    root = tmp_path.resolve() / "not-listed-share"
    root.mkdir()
    local_roots(desk, tmp_path.resolve() / "other")
    await add_of(desk, "files", files_config(root))
    found, report = await dry(desk)
    assert (report["failed_call"], report["failed_code"]) == ("discover", "root-refused")
    assert report["failed_setting"] is None
    lines = await desk.run("dry-run", "wiki")
    assert "failed_setting: -" in lines.out.splitlines()
    for text in (found.out, lines.out, lines.err):
        assert "not-listed-share" not in text


# --- criteria 4 and 7: the name, and no value ----------------------------------------------------


def _marked(value: object) -> object:
    """``value`` with the canary in every text of it. The names of credentials stay: ``add``
    refuses one that looks like a credential."""
    if isinstance(value, dict):
        return {key: each if key.endswith("_ref") else _marked(each) for key, each in value.items()}
    if isinstance(value, list):
        return [_marked(each) for each in value]
    return f"{value}{CANARY}" if isinstance(value, str) else value


@pytest.mark.parametrize("kind", TYPES)
async def test_no_value_of_the_settings_is_shown(
    desk: Desk,
    real_types: None,
    ways_out: tuple[ReplayTransport, FakeResolver],
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    config, _ = refused_of(kind)
    caplog.set_level(logging.DEBUG)
    await add_of(desk, kind, _marked(config))
    for form in ((), ("--json",)):
        found = await desk.run("dry-run", "wiki", *form)
        assert found.code == 4, (found.out, found.err)
        assert "settings-refused" in found.out
        assert CANARY not in found.out + found.err
    assert CANARY not in caplog.text
    assert all(CANARY not in str(getattr(each, "fields", "")) for each in caplog.records)


def refusing(setting: str, later: str | None = None) -> Any:
    """A hook that refuses with ``setting``; ``later`` is put on the error past its check."""

    async def hook(_: Source) -> None:
        error = SettingsRefused(f"fixed {CANARY}", setting)
        if later is not None:
            error.setting = later
        raise error

    return hook


@pytest.mark.parametrize(
    ("hook", "shown"),
    [
        (refusing("url"), "url"),
        (refusing("projects"), None),  # not a key: a missing setting
        (refusing("url", later="Bad.Key"), None),  # a key, of another form
        (refusing(CANARY), None),
    ],
)
async def test_the_name_is_a_key_of_the_settings(
    desk: Desk, caplog: pytest.LogCaptureFixture, hook: Any, shown: str | None
) -> None:
    await desk.ready("wiki", {"url": CANARY, "Bad.Key": CANARY})
    desk.connector.hook = hook
    caplog.set_level(logging.DEBUG)
    found, report = await dry(desk)
    assert (report["failed_code"], report["failed_setting"]) == ("settings-refused", shown)
    assert CANARY not in found.out + found.err + caplog.text


async def test_a_sampled_item(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.add_item("a")
    await desk.ready("wiki", {"url": "https://wiki.example.test"})

    async def refused(*_: object) -> Any:
        raise connector_api.PermissionSettingsRefused("fixed", "url")

    monkeypatch.setattr(desk.connector, "permissions", refused)
    _, report = await dry(desk)
    assert report["outcomes"] == {"settings-refused": 1}
    assert (report["failed_code"], report["failed_setting"]) == (None, None)


# --- criterion 5: the console, a request and MCP -------------------------------------------------


async def test_the_console_a_request_and_mcp_say_the_same(bench: Bench) -> None:
    source = await bench.add("wiki", {"url": CANARY})
    bench.connector.hook = refusing("url")
    console = (await bench.post(source, "test"))["report"]
    by_a_person = await confirmed(bench, source)
    async with requests(bench) as rig:
        confirmed_report = (await rig.ended(by_a_person))["result"]["steps"][0]["report"]
        asked = await rig.ask(source)
        over_mcp = (await rig.ended(asked))["result"]["steps"][0]["report"]
    assert (console["failed_code"], console["failed_setting"]) == ("settings-refused", "url")
    assert console == confirmed_report == over_mcp
    assert CANARY not in json.dumps([console, over_mcp])
