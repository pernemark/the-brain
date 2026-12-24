"""M05-21 criteria 6 and 12 at the connector: a rate limit met at any request of any call leaves the
guard as the contract's ``RateLimited`` with the seconds to wait, and nothing else about the source.
Synthetic organisation (``org_fake``), real mirror store over its local transport."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.connectors.github import connector as github
from brain.connectors.github import git_path_policy as paths
from brain.core.connector_api import (
    Checkpoint,
    ConnectorError,
    ItemGone,
    ItemRef,
    RateLimited,
    Registry,
    Source,
)
from brain.core.connector_registry import CheckedConnector
from tests.connectors.github.app_support import (
    KeyReads,
    captured_logs,
    error_texts,
    sync_app_config,
)
from tests.connectors.github.git_support import git  # noqa: F401
from tests.connectors.github.kit_scenario import LONG_ID, source, token_settings
from tests.connectors.github.org_fake import (
    ALPHA,
    BETA,
    EPSILON,
    ORG,
    GitHubModel,
    OrgTransport,
)
from tests.connectors.github.org_git import build
from tests.connectors.github.rest_support import TOKEN, Reads
from tests.connectors.github.sync_support import with_known

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("git")]

ITEM = f"repo/{ALPHA}"
FORMS = {
    "repo": ITEM,
    "file": paths.file_id(ALPHA, b"README.md"),
    "digest": LONG_ID,
    "commit": f"{ITEM}/commit/",  # and the head
    "issue": f"{ITEM}/issue/1",
    "pull": f"{ITEM}/pull/2",
    "tree": f"repo/{EPSILON}/tree",
}
# every wait that ``raised_at`` allows, 3599 to 3602, is in this id (M12-45)
HOLDS_THE_WAITS = UUID("35993600-3601-4602-8000-000000003602")
Call = Callable[[CheckedConnector], Awaitable[Any]]


@dataclass
class Limited:
    """The synthetic organisation behind a limit that starts at the ``at``-th request."""

    transport: OrgTransport
    source: Source
    asked: int = 0
    at: int | None = None

    def meets(self, _url: str) -> bool:
        self.asked += 1
        return self.at is not None and self.asked > self.at

    def start(self, at: int | None) -> None:
        self.asked, self.at = 0, at
        self.transport.limited = self.meets

    def connector(self) -> CheckedConnector:
        registry = Registry()
        registry.register("github", github.factory)
        return registry.get("github")()


@pytest.fixture
def source_id() -> UUID | None:
    """The id of the source; a random one unless a test names it."""
    return None


@pytest.fixture(params=[False, True], ids=["token", "app"])
async def made(request: pytest.FixtureRequest, tmp_path: Path, source_id: UUID | None) -> Limited:
    model = GitHubModel()
    model.repos = {n: model.repos[n] for n in (ALPHA, BETA, EPSILON)}
    remotes = await build(model, tmp_path / "remotes")
    root = tmp_path / "mirrors"
    root.mkdir()
    transport = OrgTransport(model)
    settings: Any = token_settings()
    if request.param:
        settings = sync_app_config(settings)
    reads = KeyReads().reader() if request.param else Reads().reader()
    built = with_known(source(transport, remotes, root, settings, reads, source_id))
    FORMS["commit"] = f"{ITEM}/commit/{remotes.heads[ALPHA]}"
    return Limited(transport, built)


def without_ids(log: str, source_id: UUID) -> str:
    """The records of ``log`` without what may hold any digits by chance: the time of the record,
    and ``source_id`` where it is exactly the source's id."""
    records = [json.loads(line) for line in log.splitlines()]
    for record in records:
        del record["ts"]
        if "source_id" in record:
            assert record.pop("source_id") == str(source_id)
    return json.dumps(records)


async def raised_at(made: Limited, connector: CheckedConnector, call: Call, at: int) -> None:
    """``call`` meets the limit at its request number ``at`` (from 0), and at every later one."""
    made.start(at)
    with captured_logs() as logs, pytest.raises(ConnectorError) as raised:
        await call(connector)
    error = raised.value
    assert type(error) is RateLimited, at
    assert error.retry_after is not None
    assert 3599 <= error.retry_after <= 3602  # the reset, and the client's own second
    assert made.asked == at + 1  # nothing is asked after it
    assert (error.__cause__, error.__context__) == (None, None)
    secrets = [TOKEN, ORG, "api.github.com", "https://", *made.transport.model.minted]
    for text in (*error_texts(error), logs.getvalue()):
        assert not [secret for secret in secrets if secret in text]
    reset = str(error.retry_after)
    for text in (*error_texts(error), without_ids(logs.getvalue(), made.source.id)):
        assert reset not in text
    assert '"rate_limited"' in logs.getvalue()  # the reason of the one record is as before


async def each_request(made: Limited, call: Call) -> int:
    """The limit at each request of ``call`` by a connector of its own; how many there are."""
    made.start(None)
    with suppress(ItemGone):  # what is listed and not served
        await call(made.connector())
    count = made.asked
    for at in range(count):
        await raised_at(made, made.connector(), call, at)
    return count


@pytest.mark.parametrize("form", list(FORMS))
@pytest.mark.parametrize("method", ["fetch", "permissions"])
async def test_every_request_of_an_item(made: Limited, method: str, form: str) -> None:
    made.start(None)
    listed = await made.connector().discover(made.source)  # fills the mirrors
    refs = {item.ref.external_id: item.ref for item in listed.discovery.items}
    ref: ItemRef = refs[FORMS[form]]

    def call(connector: CheckedConnector) -> Awaitable[Any]:
        return getattr(connector, method)(made.source, ref)  # type: ignore[no-any-return]

    count = await each_request(made, call)
    # what an item does not serve (a digest, a tree) needs no request, or only the token's
    assert count > 0 or method == "fetch"
    if form not in ("digest", "tree"):
        assert count >= (1 if method == "fetch" else 6)  # two pages of teams, of the organisation


async def test_every_request_of_discover(made: Limited) -> None:
    assert await each_request(made, lambda connector: connector.discover(made.source)) >= 10


@pytest.mark.parametrize("source_id", [HOLDS_THE_WAITS])
async def test_an_id_that_holds_the_wait(made: Limited) -> None:
    """The source's own id in a record is not read as the retry time."""
    assert made.source.id == HOLDS_THE_WAITS
    assert await each_request(made, lambda connector: connector.discover(made.source)) >= 10


async def test_every_request_of_changes(made: Limited) -> None:
    """Over a whole pass by one connector, which keeps the inventory between its batches. What it
    keeps is dropped at the limit: the next call reads the organisation again."""
    starts: list[tuple[Checkpoint | None, int]] = []
    connector = made.connector()
    checkpoint: Checkpoint | None = None
    while True:
        made.start(None)
        batch = await connector.changes(made.source, checkpoint)
        starts.append((checkpoint, made.asked))
        checkpoint = batch.next_checkpoint
        if batch.complete:
            break
    assert len(starts) > 2
    assert sum(count for _, count in starts) >= 10
    again = 0
    for number, (_, count) in enumerate(starts):
        for at in range(count):
            fresh = made.connector()
            made.start(None)
            for before, _count in starts[:number]:
                await fresh.changes(made.source, before)
            start = starts[number][0]
            await raised_at(made, fresh, lambda c, s=start: c.changes(made.source, s), at)  # type: ignore[misc]
            made.start(None)
            sent = len(made.transport.sent)
            await fresh.changes(made.source, start)
            gets = [hop.url for hop in made.transport.sent[sent:] if hop.method == "GET"]
            assert gets[0].endswith(f"/orgs/{ORG}")
            again += 1
    assert again == sum(count for _, count in starts)
