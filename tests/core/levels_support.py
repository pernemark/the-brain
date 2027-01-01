"""A source that grants access at several levels, each read by a request of its own
(``docs/work/M12-104.md``). SYNTHETIC FIXTURES.

Somebody has an item only if every level lets him in. :class:`Layered` reads the levels one after
the other, with the hook ``level`` between two, so a change there gives a read of rights that were
never true together. ``levels`` holds them by item, as principals; ``public`` is everybody.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from brain.core.connector_api import (
    ConnectorError,
    ItemRef,
    ItemTooLarge,
    PermissionEvidence,
    SeenItem,
    Source,
)
from tests.core.confirm_support import Calling, Callless, Grouping
from tests.core.engine_support import Rig


def in_all(levels: Collection[Collection[str]]) -> set[str]:
    """Those whom every level lets in."""
    closed = [set(level) for level in levels if "public" not in level]
    if not closed:
        return {"public"}
    return set.intersection(*closed)


class Levelled:
    """Mixed into a kind of the scripted fake."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.levels: dict[str, list[set[str]]] = {}
        self.sampled: list[tuple[str, int]] = []  # (item, level), as each level is read

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        ext = item_ref.external_id
        found: PermissionEvidence = await super().permissions(source, item_ref)  # type: ignore[misc]
        if ext not in self.levels:
            return found
        seen = []
        for number in range(len(self.levels[ext])):
            if number:
                await self._hook("level", ext)  # type: ignore[attr-defined]
            seen.append(set(self.levels[ext][number]))
            self.sampled.append((ext, number))
        names = frozenset(in_all(seen))
        if found.at_one_moment:
            return PermissionEvidence(names, found.read_at, at_one_moment=True)
        return PermissionEvidence(names, found.read_at)  # says nothing of one moment


class Layered(Levelled, Calling):
    pass


class LayeredCallless(Levelled, Callless):
    pass


class LayeredGroups(Levelled, Grouping):
    pass


KINDS = [Layered, LayeredCallless, LayeredGroups]


def principals(rig: Rig, names: str | list[str]) -> set[str]:
    """``"gh"`` is the groups ``g`` and ``h``, as is ``["g", "h"]``; ``*`` is everybody."""
    return {"public"} if names == "*" else {rig.principal(name) for name in names}


def levels_of(rig: Rig) -> dict[str, list[set[str]]]:
    connector: Any = rig.connector
    found: dict[str, list[set[str]]] = connector.levels
    return found


def publish(rig: Rig, ext: str) -> None:
    """The backend's own rights follow the levels, with an event."""
    rig.backend.set_permissions(ext, sorted(in_all(levels_of(rig)[ext])))


def set_levels(rig: Rig, ext: str, *levels: str | list[str]) -> None:
    levels_of(rig)[ext] = [principals(rig, names) for names in levels]
    publish(rig, ext)


def set_level(rig: Rig, ext: str, number: int, names: str | list[str]) -> None:
    levels_of(rig)[ext][number] = principals(rig, names)
    publish(rig, ext)


def add(rig: Rig, ext: str, *levels: str, content: bytes = b"one") -> None:
    rig.add(ext, content)
    set_levels(rig, ext, *levels)


class _Refusals(dict[str, Exception]):
    """``fail_fetch`` whose ``ItemTooLarge`` says under which name the source has the item now, as
    a connector without ``still_gives`` must for a read of it to count (M12-118)."""

    def __init__(self, connector: Any, held: dict[str, Exception]) -> None:
        super().__init__(held)
        self.connector = connector

    def __getitem__(self, ext: str) -> Exception:
        held = super().__getitem__(ext)
        item = self.connector.backend.items.get(ext)
        if item is None or not isinstance(held, ItemTooLarge):
            return held
        title = item.title or item.path.rsplit("/", 1)[-1]
        title = getattr(self.connector, "titles", {}).get(ext, title)
        link = getattr(self.connector, "links", {}).get(ext, self.connector.backend.link_of(ext))
        seen = SeenItem(ext, item.path, item.revision, title, link)
        return ItemTooLarge("synthetic", seen=seen)


def refuse(rig: Rig, ext: str, error: type[ConnectorError]) -> None:
    """``fetch`` of ``ext`` fails with ``error`` from here on."""
    if not isinstance(rig.connector.fail_fetch, _Refusals):
        rig.connector.fail_fetch = _Refusals(rig.connector, rig.connector.fail_fetch)
    rig.connector.fail_fetch[ext] = error("synthetic")


def answers(rig: Rig, error: type[ConnectorError]) -> bool:
    """Whether a read of an item that fails so can count: without ``still_gives`` only a refused
    size names anything (M12-118)."""
    return error is ItemTooLarge or hasattr(rig.connector, "still_gives")
