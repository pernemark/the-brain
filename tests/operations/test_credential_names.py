"""A credential pasted as the name of a secret is refused at every way in, and leaves no trace
(M12-40 criteria 3 to 6). Real PostgreSQL; synthetic tokens only.

A failing assertion names the kind of a token, never the token."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.log import JsonFormatter
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations import onboard
from brain.operations.onboard_definition import Definition
from brain.operations.onboard_source import INVALID, Refused
from tests.core.test_source_secret_leaks import every_error
from tests.operations.console_support import configure
from tests.operations.console_write_support import ENTERED, Bench
from tests.operations.credential_samples import FIELD_TOKEN, TOKENS, WORDS_64
from tests.operations.onboard_support import Desk
from tests.operations.support import AConn
from tests.operations.test_leaks import Capture, held_texts, response_text

pytestmark = pytest.mark.anyio

Config = dict[str, Any]
# Where a token can stand, and the key path the refusal names.
PLACES: dict[str, tuple[Callable[[str], Config], str]] = {
    "at the top": (lambda name: {"token_ref": name}, "config.token_ref"),
    "in a list of objects": (
        lambda name: {"sites": [{"key": "a"}, {"token_ref": name}]},
        "config.sites[1].token_ref",
    ),
    "under two keys": (
        lambda name: {"deep": {"key_ref": name}, "token_ref": name},
        "config.deep.key_ref",
    ),
    "beside a good name": (
        lambda name: {"key_ref": "team_wiki_token", "token_ref": name},
        "config.token_ref",
    ),
}


def pasted(field: str | None = None) -> Iterator[tuple[str, Config, str]]:
    """Every kind of token at every place, and ``field``, the name of a pasted field."""
    for kind, token in TOKENS.items():
        for place, (made, where) in PLACES.items():
            yield f"{kind} {place}", made(token), where
    if field is not None:
        for place, (made, where) in PLACES.items():
            yield f"a field {place}", made(field), where


def traces(texts: list[str]) -> list[str]:
    """The kinds of the tokens of which ``texts`` hold the whole or the first 8 characters."""
    marks = {**TOKENS, "field": FIELD_TOKEN}
    return [kind for kind, token in marks.items() if any(token[:8] in text for text in texts)]


def is_the_refusal(text: str, where: str) -> bool:
    return (
        f"`{where}`" in text
        and "looks like a credential" in text
        and "the settings were not saved" in text
        and "rotate the credential at its source" in text
        and "stored" not in text
    )


@pytest.fixture
def capture() -> Iterator[Capture]:
    handler = Capture()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


# --- the console (criteria 3 and 4) ---------------------------------------------------------------


@pytest.fixture
async def silent(bench: Bench, capture: Capture) -> AsyncIterator[list[str]]:
    """The texts of a test's answers; at its end nothing holds a token."""
    said: list[str] = []
    yield said
    assert said
    assert any("console write refused" in text for text in capture.texts)  # the control
    stored = [text for rows in (await bench.everything()).values() for text in rows]
    for texts in (said, capture.texts, held_texts(bench.console.app), stored):
        assert traces(texts) == []


async def refused(bench: Bench, said: list[str], what: tuple[str, str, Any], where: str) -> bool:
    """True when the request got exactly the refusal and changed no row of any table."""
    before = await bench.everything()
    response = await bench.send(*what)
    said.append(response_text(response))
    unchanged = await bench.everything() == before
    error = response.json().get("error", {})
    return (
        unchanged
        and response.status_code == 422
        and (error["code"], error["field"]) == (INVALID, "settings")
        and is_the_refusal(error["message"], where)
    )


async def test_the_console_adds_no_source_with_a_pasted_credential(
    bench: Bench, silent: list[str]
) -> None:
    for kind, config, where in pasted(f"console:{FIELD_TOKEN}"):
        body = bench.definition("wiki", config)
        assert await refused(bench, silent, ("POST", "", body), where), kind
    assert await bench.rows("SELECT 1 FROM sources") == []


async def test_the_console_saves_no_pasted_credential(bench: Bench, silent: list[str]) -> None:
    source = await bench.ready(on=True)
    path = f"/{source['id']}"
    for kind, config, where in pasted(f"console:{FIELD_TOKEN}"):
        body = bench.edit(source, config)
        assert await refused(bench, silent, ("PUT", path, body), where), kind
    after = await bench.detail(source)
    assert after == source
    assert after["credential_state"] == "ready"


# --- the command (criteria 3 and 4) ---------------------------------------------------------------


async def test_the_command_takes_no_pasted_credential(desk: Desk, capture: Capture) -> None:
    desk.setting("log_level", "DEBUG")
    desk.secret("good_name", "synthetic-value")
    await desk.ready("wiki", {"token_ref": "good_name"})
    own = source_secret_name((await desk.source()).id, FIELD_TOKEN)
    before = await desk.everything()
    said: list[str] = []
    cases = [
        (["check"], "new", None),
        (["add"], "new", None),
        (["check"], "wiki", own),
        (["update", "wiki"], "wiki", own),
    ]
    for number, (command, name, field) in enumerate(cases):
        for kind, config, where in pasted(field):
            form = ["--json"] if number % 2 else []
            found = await desk.run(*command, desk.file(name, config), *form)
            said += [found.out, found.err]
            assert found.code == 3, (command[0], kind)
            text = found.json["refused"] if form else found.out
            assert is_the_refusal(text, where), (command[0], kind)
    assert await desk.everything() == before
    assert any('"code": "invalid"' in text for text in said)  # the control: the log is in it
    stored = [text for rows in before.values() for text in rows]
    for texts in (said, capture.texts, stored):
        assert traces(texts) == []


async def test_the_refusal_chains_nothing_that_holds_the_value(desk: Desk) -> None:
    added = await desk.ok("add", desk.file("wiki", {"token_ref": "good_name"}))
    assert added["enabled"] is False
    async with await psycopg.AsyncConnection.connect(desk.url, autocommit=True) as connection:
        for kind, token in TOKENS.items():
            for name, act in (
                ("new", onboard.check),
                ("new", lambda conn, *given: onboard.add(conn, *given, person=True)),
                ("wiki", lambda conn, *given: onboard.update(conn, "wiki", *given, person=True)),
            ):
                wanted = Definition(name, desk.type, {"token_ref": token}, None, None)
                with pytest.raises(Refused) as caught:
                    await act(connection, wanted, desk.settings, [desk.type])
                chained = every_error(caught.value)
                texts = [part for one in chained for part in (str(one), repr(one), repr(one.args))]
                assert traces(texts) == [], kind


# --- names that work as before (criterion 5) ------------------------------------------------------


@pytest.mark.parametrize(
    "field", ["token", "key", "private_key", "api_token", "a", "odd_9", "other", WORDS_64]
)
async def test_a_console_field_is_added_edited_approved_and_switched_on(
    bench: Bench, field: str
) -> None:
    config = {"token_ref": f"console:{field}", "sites": [{"placed_ref": "team_wiki_token"}]}
    source = await bench.add("wiki", config)
    source = await bench.edited(source, {**config, "a": 1})
    source = await bench.approve(await bench.store(source, field=field))
    source = (await bench.post(source, "enable"))["source"]
    assert (source["state"], source["credential_state"]) == ("on", "ready")
    assert source["settings"] == {**config, "a": 1}


# --- one that is stored already (criterion 6) -----------------------------------------------------


@pytest.mark.parametrize("own", [False, True], ids=["a name", "a field"])
async def test_a_stored_one_is_replaced_at_the_next_edit(
    bench: Bench, aconn: AConn, own: bool
) -> None:
    source = await bench.add("wiki", ENTERED)
    source_id = UUID(source["id"])
    name = source_secret_name(source_id, FIELD_TOKEN) if own else TOKENS["prefix and _"]
    shown = f"console:{FIELD_TOKEN}" if own else name
    await configure(aconn, source_id, {"token_ref": name})
    source = await bench.detail(source)
    assert source["settings"] == {"token_ref": shown}  # it can be read
    if own:
        source = await bench.store(source, field=FIELD_TOKEN)
    source = await bench.approve(source)
    source = (await bench.post(source, "enable"))["source"]
    assert source["state"] == "on"
    kept = bench.edit(source, source["settings"], schedule="0 3 * * *")
    said: list[str] = []
    assert await refused(bench, said, ("PUT", f"/{source_id}", kept), "config.token_ref")
    assert traces(said) == []
    source = (await bench.post(source, "disable"))["source"]
    source = (await bench.post(source, "enable"))["source"]
    source = await bench.edited(source, ENTERED)
    assert source["settings"] == ENTERED
    await configure(aconn, source_id, {"token_ref": name})
    assert (await bench.ok("DELETE", f"/{source_id}"))["source"]["state"] == "removed"


async def test_the_command_replaces_a_stored_one(desk: Desk) -> None:
    token = TOKENS["mixed 36"]
    await desk.insert_source("wiki", {"token_ref": token})
    shown = await desk.ok("show", "wiki")
    assert shown["references"] != []
    kept = desk.file("wiki", {"token_ref": token, "a": 1})
    text = await desk.refused("update", "wiki", kept)
    assert is_the_refusal(text, "config.token_ref")
    assert traces([text]) == []
    await desk.ok("bind", "wiki", "--digest", str(shown["digest"]), "--secret", token)
    await desk.ok("enable", "wiki")
    await desk.ok("update", "wiki", desk.file("wiki", {"token_ref": "team_wiki_token"}))
    assert (await desk.source()).config == {"token_ref": "team_wiki_token"}
