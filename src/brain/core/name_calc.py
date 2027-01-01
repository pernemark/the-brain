"""The name an item without text shows, and what a write will make of it (pure; no I/O;
``docs/work/M12-118.md``).

The name is the path, title and link, with the source revision they were written at. It is content:
no field is in a ``repr``. :func:`after_write` mirrors ``catalog.assets`` and ``catalog.links``
and only saves or shapes a question: what is recorded is compared, under the asset's lock, with
what is stored then. Nothing here decides who may see content.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.core.item_reads import FETCHED


@dataclass(frozen=True)
class Name:
    path: str = field(repr=False)
    title: str | None = field(repr=False)
    link: str | None = field(repr=False)
    revision: str | None = field(repr=False)

    def given_as(self, revision: str, path: str, title: str, link: str) -> bool:
        """Whether a source that names an item so gives this name: the same revision and path, and
        the same title and link where one is shown."""
        return (
            (revision, path) == (self.revision, self.path)
            and (self.title is None or title == self.title)
            and (self.link is None or link == self.link)
        )


@dataclass(frozen=True)
class Stored:
    """The name an asset has, and the crawl status of its current revision (None: none)."""

    name: Name
    status: str | None
    live: bool = True

    @property
    def holds_text(self) -> bool:
        return self.status == FETCHED


def after_write(
    old: Stored | None,
    path: str,
    title: str | None,
    revision: str | None,
    status: str | None,
    link: str | None = None,
) -> Stored:
    """The item after a write without text. ``title`` None and ``revision`` None keep what is
    stored, ``status`` is what was observed of ``revision``, and ``link`` is the one a listing
    gives. A write that changes the path or the revision keeps no old title or link, except where
    the item keeps a text (decision 8)."""
    held = None if old is None else old.name
    now_revision = revision if revision is not None or held is None else held.revision
    now_status = None if old is None else old.status
    if revision is not None and not (held and held.revision == revision and now_status == FETCHED):
        now_status = status
    moved = (
        held is not None
        and now_status != FETCHED
        and (held.path != path or held.revision != now_revision)
    )
    kept = None if moved else held
    if title is None and kept is not None:
        title = kept.title
    if link is None and kept is not None:
        link = kept.link
    return Stored(Name(path, title or None, link, now_revision), now_status)
