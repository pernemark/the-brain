"""One block of an answer of Tika, as ``tika_blocks_calc`` collects them (M07-4 decision 6; pure:
no I/O)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Block:
    """One block, with where it was. ``text`` is ``None`` for one over ``MAX_ELEMENT_CHARS``.
    ``master``: what Tika repeats on a slide (its master's text, header or footer)."""

    text: str | None
    level: int | None
    rows: tuple[tuple[str, ...], ...] | None
    page: int | None
    pages_seen: int
    slide: int | None
    slides_seen: int
    notes: bool
    master: bool
