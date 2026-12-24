"""One item that ``alice`` may see and ``carl`` may not, beside the visible part of the world: what
the tests of a change between, during and after requests hide and show again. SYNTHETIC DATA ONLY.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from brain.core import service_identities
from tests.api.leak.surface import Question, Run, read, related, search
from tests.api.leak.world import SERVICE, ApiLeakWorld, App, Hidden, people
from tests.search.leak import world as lower
from tests.search.leak.canaries import WORD, canary
from tests.search.support import ALICE, BOB

EXTRA = "github:team/extra"
AGE = timedelta(hours=2)
EVERYONE, SERVED = Run("alice"), Run(SERVICE, kind="service")


def groups(app: App, *alice: str) -> None:
    """The groups that ``alice`` is told to hold from now on."""
    app.reads.configure(mapping_provider=people(alice=list(alice), carl=[ALICE]))


@dataclass
class Target:
    """The item, and the questions that show it: in a list, around another item, and itself."""

    leak: ApiLeakWorld
    item: Hidden

    @property
    def asset(self) -> UUID:
        return self.item.asset

    @property
    def questions(self) -> list[Question]:
        return questions(self.leak, self.asset)

    async def sql(self, text: str, *params: object) -> None:
        await self.leak.both.world.execute(text, *params)

    async def show(self) -> None:
        """New evidence that grants it, read :data:`AGE` ago."""
        await lower.evidence(self.leak.both, [self.asset], EXTRA, age=AGE)

    async def revoke(self) -> None:
        await lower.evidence(self.leak.both, [self.asset], BOB)


def questions(leak: ApiLeakWorld, asset: UUID) -> list[Question]:
    return [
        search(WORD, limit="50"),
        search(WORD, limit="3"),
        related(leak.visible[0], depth="3", limit="200"),
        read(leak.visible[0]),
        read(asset),
        read(asset, revision="old"),
        related(asset),
    ]


async def add_target(leak: ApiLeakWorld) -> Target:
    """The item: in both indexes, the best match, in a collection, with relationships to the
    visible part, in a source that holds nothing else."""
    marks = {role: canary(role) for role in ("title", "path", "body", "link")}
    asset, shard = await leak.files.add(
        leak.disabled,
        201,
        f"{WORD} {marks['title']}",
        f"{marks['path']}/{WORD}",
        f"{WORD} {WORD} {WORD} {marks['body']}",
        f"https://example.test/{marks['link']}",
    )
    await lower.collect(leak.both, leak.disabled, [asset])
    made = Hidden(
        lower.Item("target", leak.disabled, asset, marks, shard), "lines=1", list(marks.values())
    )
    leak.hidden.append(made)
    target = Target(leak, made)
    await target.show()
    await leak.files.index()
    await leak.record_links(resolved=True)
    async with leak.both.world.connect() as conn:
        await service_identities.set_principals(conn, SERVICE, [ALICE, EXTRA])
    return target


Act = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class Change:
    """A change of the catalog that hides the target, and the one that shows it again."""

    hide: str
    show: str


ITEM = "WHERE id = %s"
SOURCE = "WHERE id = (SELECT source_id FROM assets WHERE id = %s)"
COLLECTION = "WHERE id = (SELECT collection_id FROM assets WHERE id = %s)"
CHANGES: dict[str, Change] = {
    "deleted": Change(
        f"UPDATE assets SET deleted_at = now() {ITEM}",
        f"UPDATE assets SET deleted_at = NULL {ITEM}",
    ),
    "retired": Change(
        f"UPDATE collections SET retired_at = now() {COLLECTION}",
        f"UPDATE collections SET retired_at = NULL {COLLECTION}",
    ),
    "disabled": Change(
        f"UPDATE sources SET enabled = false {SOURCE}",
        f"UPDATE sources SET enabled = true {SOURCE}",
    ),
}
