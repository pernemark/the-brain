"""The oracle of the leak suite of the read API (M10-6 decision 2): whole answers are compared,
status, headers and body bytes, and the log lines of the platform with them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from tests.api.leak.marks import Mark, named
from tests.api.leak.surface import Answer, Question, Run, Surface
from tests.api.read_support import NOT_FOUND_BODY

ASKED = "<the item asked for>"
NO_STORE = (b"cache-control", b"no-store")
FORBIDDEN_HEADERS = {b"etag", b"last-modified", b"age", b"expires", b"vary"}


class Log(logging.Handler):
    """Every record of every logger, at ``DEBUG``."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        # The client of these tests logs the address it asks: that is the caller, not the platform.
        if not (record.name == "httpx" and "http://test/" in record.getMessage()):
            self.records.append(record)

    def take(self) -> list[logging.LogRecord]:
        taken, self.records = self.records, []
        return taken


@contextmanager
def every_log() -> Iterator[Log]:
    """Levels are set on each logger by name, so that nothing a test before this one configured
    can quiet a logger here (the order of the test directories does not matter)."""
    found = [logging.getLogger(name) for name in list(logging.root.manager.loggerDict)]
    levels = {logger: logger.level for logger in [logging.root, *found]}
    kept = Log()
    for logger in levels:
        logger.setLevel(logging.DEBUG)
    logging.root.addHandler(kept)
    try:
        yield kept
    finally:
        logging.root.removeHandler(kept)
        for logger, level in levels.items():
            logger.setLevel(level)


def _everything(record: logging.LogRecord) -> str:
    return f"{record.getMessage()} {record.args!r} {record.__dict__!r}"


def all_logged(records: Sequence[logging.LogRecord], questions: Sequence[Question]) -> str:
    """All that ``records`` hold, without the ids that the questions name themselves."""
    text = "\n".join(map(_everything, records))
    for question in questions:
        if question.item is not None:
            text = text.replace(str(question.item), ASKED)
    return text


def _line(record: logging.LogRecord, own: str) -> tuple[str, str, str, str]:
    """What the platform's log says, without how long it took and the id asked for."""
    fields: dict[str, Any] = dict(getattr(record, "fields", None) or {})
    fields.pop("duration_ms", None)
    if record.exc_info:
        fields["exception"] = repr(record.exc_info[1])
    return record.name, record.levelname, record.getMessage(), repr(fields).replace(own, ASKED)


@dataclass(frozen=True)
class Seen:
    """An answer, and the log lines of ``brain`` it left."""

    answer: Answer
    lines: tuple[tuple[str, str, str, str], ...]


class Watch:
    """Asks a surface, and checks what holds for every answer: ``no-store``, no validator, no
    freshness, and with ``marks`` that nothing of the hidden part is in the answer or a log
    record in any form. The id a question names itself is the caller's own, not a leak."""

    def __init__(self, surface: Surface, log: Log) -> None:
        self.surface = surface
        self.log = log
        self.marks: Mapping[Mark, str] = {}

    async def ask(self, run: Run, question: Question, case: str = "") -> Seen:
        self.log.take()
        answer = await self.surface.ask(run, question)
        records = self.log.take()
        case = f"{case or run}, {question}"
        names = [name.lower() for name, _ in answer.headers]
        assert [value for name, value in answer.headers if name.lower() == NO_STORE[0]] == [
            NO_STORE[1]
        ], case
        assert FORBIDDEN_HEADERS.isdisjoint(names), case
        logged = all_logged(records, [question])
        assert "fresh_until" not in answer.text + logged, case
        own = ASKED if question.item is None else str(question.item)
        assert named(answer.text, self.marks) == [], case
        assert named(logged, self.marks) == [], case
        return Seen(answer, tuple(_line(r, own) for r in records if r.name.startswith("brain")))

    async def all(self, run: Run, questions: Sequence[Question], case: str = "") -> list[Seen]:
        return [await self.ask(run, question, case) for question in questions]


def alike(before: Sequence[Seen], after: Sequence[Seen], questions: Sequence[Question]) -> None:
    """Each pair is one and the same: status, headers, body, and what the platform logged."""
    assert len(before) == len(after) == len(questions)
    for first, second, question in zip(before, after, questions, strict=True):
        assert second.answer.body == first.answer.body, question
        assert second == first, question


def missing(seen: Seen) -> bool:
    """The one answer for an item that does not exist."""
    return (seen.answer.status, seen.answer.body) == (404, NOT_FOUND_BODY)
