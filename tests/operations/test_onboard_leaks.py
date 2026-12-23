"""Nothing of a source leaves the onboarding command but what the operator needs (M12-8 criterion
8). Every subcommand, every kind of refusal and every kind of dry run, at ``DEBUG``:

- a secret's value and anything a connector returned or raised is nowhere;
- a secret's name is on stdout of ``check``, ``add``, ``update``, ``show`` and ``bind`` only;
- the digest is on stdout of ``add``, ``update`` and ``show`` only.

Synthetic canaries only."""

from __future__ import annotations

import asyncio
import logging
import secrets
import traceback
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from brain.core.catalog import sources
from brain.core.connector_api import (
    Change,
    ChangeBatch,
    Checkpoint,
    ConnectorError,
    ContractViolation,
    DiscoveredCollection,
    DiscoveredItem,
    Discovery,
    FetchedItem,
    FetchRefused,
    ItemDenied,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Source,
)
from brain.core.log import JsonFormatter
from brain.worker import onboard as entry
from tests.core.test_source_secret_leaks import every_error
from tests.operations.onboard_support import EMBED, Desk, Outcome, bound

pytestmark = pytest.mark.anyio

SECRET = f"LEAK-CANARY-SECRET-{secrets.token_hex(8)}"
CONTENT = f"LEAK-CANARY-CONTENT-{secrets.token_hex(8)}"
NAMES = tuple(f"canary_{secrets.token_hex(6)}" for _ in range(2))
SOURCE_NAME = "canary-source"
NAMES_SHOWN = {"check", "add", "update", "show", "bind"}
DIGEST_SHOWN = {"add", "update", "show"}
CONFIG = {"credential_ref": NAMES[0], "sites": [{"key_ref": NAMES[1]}]}


class Talker:
    """A connector that puts the content canary everywhere it can."""

    def __init__(self, connector_type: str) -> None:
        self.connector_type = connector_type
        self.principal_namespaces = frozenset({connector_type})
        self.revealed: list[str] = []
        self.fail: dict[str, BaseException] = {}
        self.wait = False

    async def _step(self, call: str, source: Source) -> None:
        self.revealed.append(source.secret("credential_ref").reveal())
        if self.wait:
            await asyncio.Event().wait()
        if call in self.fail:
            raise self.fail[call]

    async def discover(self, source: Source) -> Discovery:
        await self._step("discover", source)
        ref = ItemRef(CONTENT, f"docs/{CONTENT}", CONTENT)
        return Discovery(
            [DiscoveredCollection(CONTENT, CONTENT), DiscoveredCollection("c", f"{CONTENT}\x00")],
            [
                DiscoveredItem(ref, CONTENT, "available"),
                DiscoveredItem(ItemRef("s", "s", "1"), None, "skipped", CONTENT),
            ],
        )

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        await self._step("page", source)
        change = Change("added", CONTENT, CONTENT, f"docs/{CONTENT}", CONTENT, CONTENT, CONTENT)
        bad = Change("added", "bad", "bad", "bad", "1", f"{CONTENT}\x00")
        return ChangeBatch([change, bad], Checkpoint(CONTENT), True)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        await self._step("permissions", source)
        principal = f"{self.connector_type}:group/{CONTENT}"
        return PermissionEvidence([principal], datetime(2026, 1, 1, tzinfo=UTC))

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        await self._step("fetch", source)
        return FetchedItem(
            ref=item_ref,
            source_revision=CONTENT,
            content=CONTENT.encode(),
            media_type="text/plain",
            title=CONTENT,
            path=f"docs/{CONTENT}",
            canonical_url=f"https://example.invalid/{CONTENT}",
            owner=CONTENT,
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        )


class Watch:
    """Runs commands and keeps everything they said, by where it was said."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.records: list[logging.LogRecord] = []
        self.errors: list[BaseException] = []
        self.said: list[tuple[str, Outcome]] = []
        self.digests: set[str] = set()

    async def run(self, code: int, *argv: str) -> Outcome:
        for extra in ((), ("--json",)):
            found = await self.desk.run(*argv, *extra)
            assert found.code == code, (argv, found.code, found.out, found.err)
            self.said.append((argv[0], found))
        return found

    async def note(self) -> None:
        if await self.desk.rows("SELECT 1 FROM sources WHERE name = %s", SOURCE_NAME):
            self.digests.add(await self.desk.digest(SOURCE_NAME))

    def logged(self) -> list[str]:
        texts = [JsonFormatter().format(record) + repr(vars(record)) for record in self.records]
        for record in self.records:
            if record.exc_info:
                texts.append("".join(traceback.format_exception(record.exc_info[1])))
        return texts

    def raised(self) -> list[str]:
        texts: list[str] = []
        for error in self.errors:
            for one in every_error(error):
                texts += [str(one), repr(one), repr(one.args)]
        return texts

    def check(self) -> None:
        assert self.records
        everywhere = self.logged() + self.raised()
        for _, found in self.said:
            everywhere += [found.out, found.err]
        for text in everywhere:
            assert SECRET not in text
            assert CONTENT not in text
        quiet = self.logged() + [found.err for _, found in self.said]
        quiet += [found.out for command, found in self.said if command not in NAMES_SHOWN]
        for text in quiet:
            assert not [name for name in NAMES if name in text]
        assert self.digests
        silent = self.logged() + self.raised() + [found.err for _, found in self.said]
        silent += [found.out for command, found in self.said if command not in DIGEST_SHOWN]
        for text in silent:
            assert not [digest for digest in self.digests if digest in text]
        assert not [text for text in self.logged() if SOURCE_NAME in text]


@pytest.fixture
def watch(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Iterator[Watch]:
    desk.setting("log_level", "DEBUG")
    watch = Watch(desk)

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            watch.records.append(record)

    def keeping(run: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def call(*args: Any) -> Any:
            try:
                return await run(*args)
            except BaseException as error:
                watch.errors.append(error)
                raise

        return call

    monkeypatch.setattr(entry, "COMMANDS", {k: keeping(v) for k, v in entry.COMMANDS.items()})
    handler = Keep(logging.DEBUG)
    logging.getLogger().addHandler(handler)
    for name in NAMES:
        desk.secret(name, SECRET)
    yield watch
    logging.getLogger().removeHandler(handler)


@pytest.fixture
def talker(desk: Desk) -> Talker:
    """In place of the desk's own connector, under the same type."""
    talker = Talker(desk.type)
    desk.connector = talker  # type: ignore[assignment]
    return talker


async def bound_source(watch: Watch) -> str:
    desk = watch.desk
    digest = str((await desk.ok("add", desk.file(SOURCE_NAME, CONFIG)))["digest"])
    await watch.note()
    await watch.run(0, "bind", SOURCE_NAME, "--digest", digest, *bound(*NAMES))
    return digest


async def test_every_subcommand_that_works(watch: Watch, talker: Talker) -> None:
    desk = watch.desk
    file = desk.file(SOURCE_NAME, CONFIG)
    await watch.run(0, "check", file)
    digest = await bound_source(watch)
    await watch.run(0, "show", SOURCE_NAME)
    ran = await watch.run(0, "dry-run", SOURCE_NAME)
    assert ran.json["outcomes"] == {"evidence": 1}
    assert ran.json["refused"] == {"name": 1, "title": 1}
    assert set(talker.revealed) == {SECRET}  # the canary was really in the connector's hands
    await watch.run(0, "enable", SOURCE_NAME)
    await watch.run(0, "update", SOURCE_NAME, desk.file(SOURCE_NAME, {**CONFIG, "a": 1}))
    await watch.note()
    await watch.run(0, "unbind", SOURCE_NAME)
    assert len(watch.digests) == 2
    assert digest in watch.digests
    messages = {record.getMessage() for record in watch.records}
    assert messages >= {
        "source added",
        "source updated",
        "source bound",
        "source unbound",
        "source enabled",
        "dry run finished",
    }
    bindings = [vars(r)["fields"] for r in watch.records if r.getMessage() == "source bound"]
    source_id = str((await desk.source(SOURCE_NAME)).id)
    wanted = {"source_id": source_id, "connector_type": desk.type, "bound": 2}
    assert bindings == [wanted, wanted]
    watch.check()


async def test_every_refusal(watch: Watch) -> None:
    desk = watch.desk
    digest = await bound_source(watch)
    await watch.run(3, "add", desk.file(SOURCE_NAME, CONFIG))
    for config in ({**CONFIG, "password": SECRET}, {**CONFIG, "a_ref": f"{SECRET} "}):
        for argv in (["check"], ["add"], ["update", SOURCE_NAME]):
            await watch.run(3, *argv, desk.file(SOURCE_NAME, config))
    await watch.run(3, "check", desk.file(SOURCE_NAME, CONFIG, connector_type="nobody"))
    await watch.run(3, "check", desk.file(SOURCE_NAME, CONFIG, schedule=SECRET))
    await watch.run(3, "check", desk.raw(f'name = "{SECRET}'.encode()))
    await watch.run(3, "check", desk.raw(f'name = "{SECRET}"\nx = 1'.encode()))
    for command in ("show", "unbind", "enable", "dry-run"):
        await watch.run(3, command, "missing")
    for names in ([NAMES[0], NAMES[0]], ["database_password"], [f"{SECRET} "], [], ["other_name"]):
        await watch.run(3, "bind", SOURCE_NAME, "--digest", digest, *bound(*names))
    await watch.run(3, "bind", SOURCE_NAME, "--digest", "0" * 64, *bound(NAMES[0]))
    desk.setting("embeddings_credential_ref", NAMES[0])
    await watch.run(3, "check", desk.file(SOURCE_NAME, CONFIG))
    await watch.run(3, "bind", SOURCE_NAME, "--digest", digest, *bound(NAMES[0]))
    await watch.run(3, "enable", SOURCE_NAME)
    desk.setting("embeddings_credential_ref", EMBED)
    await watch.run(0, "unbind", SOURCE_NAME)
    await watch.run(3, "enable", SOURCE_NAME)
    watch.check()


ERRORS: tuple[BaseException, ...] = (
    ConnectorError(CONTENT),
    ContractViolation(CONTENT),
    ItemDenied(CONTENT),
    PermissionUnknown(CONTENT),
    FetchRefused("host"),
    RuntimeError(CONTENT, SECRET),
)


@pytest.mark.parametrize("call", ["discover", "page", "permissions", "fetch"])
async def test_every_failing_dry_run(watch: Watch, talker: Talker, call: str) -> None:
    await bound_source(watch)
    for error in ERRORS:
        talker.fail = {call: error}
        await watch.run(4, "dry-run", SOURCE_NAME)
    watch.check()


async def test_a_dry_run_that_reads_no_secret_or_takes_too_long(
    watch: Watch, talker: Talker
) -> None:
    await bound_source(watch)
    talker.wait = True
    await watch.run(4, "dry-run", SOURCE_NAME, "--timeout", "1")
    talker.wait = False
    await watch.run(0, "unbind", SOURCE_NAME)
    await watch.run(4, "dry-run", SOURCE_NAME)
    watch.check()


async def test_usage_errors_and_failures(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    await bound_source(watch)
    for argv in (
        ["bind", SOURCE_NAME, "--secret", NAMES[0]],
        ["bind", SOURCE_NAME, "--digest", "x", NAMES[0]],
        ["dry-run", SOURCE_NAME, "--timeout", NAMES[0]],
        ["dry-run", SOURCE_NAME, "--sample", "21"],
        ["show", SOURCE_NAME, f"--{NAMES[0]}"],
        [],
    ):
        found = await watch.desk.run(*argv)
        assert (found.code, found.out) == (2, "")
        watch.said.append(("usage", found))

    async def broken(*_: object) -> None:
        raise RuntimeError(NAMES[0])

    monkeypatch.setattr(sources, "get_by_name", broken)
    found = await watch.run(1, "show", SOURCE_NAME)
    assert found.err.endswith(f"{entry.FAILED_TEXT}\n")
    assert "Traceback" not in found.err
    watch.check()
