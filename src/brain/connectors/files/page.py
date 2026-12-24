"""What one ``changes`` call found so far, and when it ends (``docs/work/M04-8.md`` decision 2).

A group of files (``groups``, ``docs/work/M04-25.md`` decision 5) works on a :meth:`Page.copy` and
the page takes it over only when the group counts, so a group done again leaves nothing behind.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from brain.core.connector_api import Change


@dataclass(frozen=True)
class Budget:
    page_size: int
    visits: int
    hashed: int


@dataclass
class Page:
    """What one call found so far (the walk phase; the sweep of an incomplete pass)."""

    since: int | None
    found: list[Change] = field(default_factory=list)
    reported: dict[str, Change] = field(default_factory=dict)  # this page's last change per id
    visited: int = 0
    hashed: int = 0
    incomplete: bool = False
    partial: bool = False  # of this call's walk; no group's attempt sets or takes it

    def copy(self) -> Page:
        return replace(self, found=list(self.found), reported=dict(self.reported))

    def take(self, tried: Page) -> None:
        self.found, self.reported = tried.found, tried.reported
        self.visited, self.hashed = tried.visited, tried.hashed
        self.incomplete = tried.incomplete
