"""Large documents and their stored parts for the tests of ``read`` (M10-15): made by the real
``extract`` job, and what a request sends to the database and asks of the store. Synthetic."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.api.run_identity import ConnectionFactory
from brain.extraction import Document, Element, PageAnchor, PartFailure, encode
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.records import Blobs
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.text_calc import element_text
from tests.api.item_support import FAKE, Item, ItemWorld
from tests.api.read_support import query_text
from tests.extraction.job_support import Adapter

MIB = 1024 * 1024
# The bounds as numbers: a constant that is changed alone is red.
PARTS_OVER = 1 * MIB
WHOLE_UP_TO = 2 * MIB
MIDDLE = 3 * MIB // 2
TEXT_PART = 100_000
LIMIT = 100_000  # characters, the most that one read gives
EXTRACTION_TABLES = (
    "revision_extractions",
    "extraction_parts",
    "extractions",
    "content_objects",
)


class Given(Adapter):
    """Finds the document it was given for each content."""

    def __init__(self, documents: dict[bytes, Document]) -> None:
        super().__init__(essences=(FAKE,))
        self.documents = documents

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        return self.documents[request.content]


def result_size(document: Document) -> int:
    """The stored size of the result that :class:`Given` makes."""
    return len(encode(ExtractionResult("0" * 64, FAKE, "fake", "1", document)))


def pages(size: int, mark: str = "word", failures: int = 0) -> Document:
    """A document of numbered pages whose stored result has exactly ``size`` bytes. No two places
    of its text are alike; ``mark`` stands all through it, and it begins and ends with a character
    that is not ASCII. The last ``failures`` pages could not be read."""

    def of(texts: list[str]) -> Document:
        found = (Element("text", PageAnchor(n, n), None, t) for n, t in enumerate(texts, 1))
        lost = (PageAnchor(len(texts) + n, len(texts) + n) for n in range(1, failures + 1))
        return Document("paged", tuple(found), tuple(PartFailure(at, "unreadable") for at in lost))

    def page(number: int) -> str:
        return " ".join(f"{mark}{number}x{n}" for n in range(400))

    texts = ["\U0001f333", "\u00e9"]
    about = result_size(of(texts))
    while about < size - 25_000:
        texts.insert(-1, page(len(texts)))
        about += len(texts[-2]) + 90  # at most what the stored form has around it
    while (room := size - result_size(of(texts))) > 12_000:
        texts.insert(-1, page(len(texts)))
    texts[1] += "x" * room
    made = of(texts)
    assert result_size(made) == size
    return made


def text_of(document: Document) -> str:
    return "\n\n".join(element_text(element) for element in document.elements)


async def large(
    w: ItemWorld, document: Document, *, content: bytes | None = None, **more: Any
) -> Item:
    """An item whose extraction finds ``document``, through the real job: its parts are made too."""
    content = content or uuid4().hex.encode()
    item = await w.item(more.pop("name", uuid4().hex), content, FAKE, **more)
    await w.extract(item.source, Given({content: document}))
    return item


async def result_hash(w: ItemWorld, item: Item) -> str:
    rows = await w.extraction.rows(
        "SELECT e.result_hash FROM revision_extractions l JOIN extractions e "
        "ON e.id = l.extraction_id WHERE l.revision_id = %s",
        item.revision_id,
    )
    return str(rows[0][0])


async def parts(w: ItemWorld, item: Item) -> dict[str, list[str]]:
    """The hashes of the item's parts, by kind and position."""
    rows = await w.extraction.rows(
        "SELECT p.kind, p.part_hash FROM extraction_parts p JOIN revision_extractions l "
        "ON l.extraction_id = p.extraction_id WHERE l.revision_id = %s ORDER BY 1, p.position",
        item.revision_id,
    )
    return {kind: [h for k, h in rows if k == kind] for kind in ("text", "elements", "failures")}


_OF = "WHERE extraction_id = (SELECT extraction_id FROM revision_extractions WHERE revision_id=%s)"


async def forget(w: ItemWorld, item: Item) -> None:
    """The remedy of the operator, and the state of every result before the parts were made."""
    await w.execute(f"DELETE FROM extraction_parts {_OF}", item.revision_id)


async def other_format(w: ItemWorld, item: Item) -> None:
    await w.execute(f"UPDATE extraction_parts SET format = 2 {_OF}", item.revision_id)


async def remake(w: ItemWorld, source: UUID | None = None) -> None:
    """The next run of the source: nothing is extracted, the missing sets are made."""
    await w.extract(source, Given({}))


@dataclass
class Sent:
    """The statements of the requests, as (text, parameters), in their order."""

    statements: list[tuple[str, str]] = field(default_factory=list)

    def tables(self) -> set[str]:
        """The extraction tables that they name."""
        found = " ".join(text for text, _ in self.statements)
        return {table for table in EXTRACTION_TABLES if table in found}

    def of(self, *ids: UUID) -> list[tuple[str, str]]:
        """All of them, with the given ids left out: what two items' requests can be compared by."""
        made = self.statements
        for one in ids:
            made = [(text, params.replace(str(one), "<id>")) for text, params in made]
        return made

    def clear(self) -> None:
        self.statements.clear()


Act = Callable[[], Awaitable[None]]


def recorded(url: str, before: Callable[[str], Awaitable[None]] | None = None) -> tuple[Any, Sent]:
    """Connections to ``url`` that note every statement; ``before`` is awaited before each."""
    sent = Sent()

    class Cursor(psycopg.AsyncCursor[Any]):
        async def execute(self, query: Any, params: Any = None, **kwargs: Any) -> Any:
            text = query_text(query).decode()
            if before is not None:
                await before(text)
            sent.statements.append((text, repr(params)))
            return await super().execute(query, params, **kwargs)

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(
            url, autocommit=True, cursor_factory=Cursor
        ) as conn:
            yield conn

    factory: ConnectionFactory = connect
    return factory, sent


def record(w: ItemWorld) -> Sent:
    """Note the statements of every request from now on."""
    connect, sent = recorded(w.extraction.connect.url)
    w.factory.inner = connect
    return sent


class Acting:
    """A store that awaits ``act`` before it answers the ``at``-th request, once."""

    def __init__(self, inner: Blobs, at: int, act: Act) -> None:
        self.inner, self.at, self.act = inner, at, act

    async def get(self, key: str, /) -> bytes:
        self.at -= 1
        if self.at == 0:
            await self.act()
        return await self.inner.get(key)
