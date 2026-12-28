"""The extract job over the service's client (M07-16 criterion 6): away is not a failure of a file,
and a file that always ends the service does not hold up its source.

PostgreSQL and the fake content store; the service is a listener of the test's own.
"""

from __future__ import annotations

import asyncio

import pytest

from brain.extraction import docling_wire as wire
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.office_client import OfficeServiceExtractor
from tests.extraction.job_support import World
from tests.extraction.office_support import answers, closed_port, raw_server

pytestmark = pytest.mark.anyio

DOCUMENT = (
    b'{"layout":"lines","elements":[{"kind":"text","anchor":"lines=1","section":null,'
    b'"level":null,"text":"x","rows":null}],"failures":[]}'
)
FATAL = b"PK-ends-the-service"


async def ends_on_one_file(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    head = await reader.readuntil(b"\r\n\r\n")
    if head.startswith(b"GET "):
        writer.write(answers("200 OK"))
        return
    length = int(head.lower().split(b"content-length:")[1].split(b"\r\n")[0])
    if await reader.readexactly(length) != FATAL:
        writer.write(answers("200 OK", DOCUMENT))
    await writer.drain()


async def test_a_service_that_is_away_records_nothing_and_the_job_tries_again(
    world: World,
) -> None:
    source = await world.source()
    _, revision = await world.add(source, "a", b"PK-a", media_type=wire.DOCX)

    with pytest.raises(ExtractorUnavailable):
        await world.run(source, OfficeServiceExtractor(closed_port()))

    assert await world.links() == {}
    assert await world.rows("SELECT id FROM extractions") == []
    assert await world.stalls() == {revision: ("service_unavailable", "docling", 1)}
    async with raw_server(ends_on_one_file) as base:
        await world.run(source, OfficeServiceExtractor(base))
    assert await world.stalls() == {}
    assert (await world.links())[revision][:2] == ("extracted", None)


async def test_a_file_that_always_ends_the_service_is_set_aside_and_the_next_are_read(
    world: World,
) -> None:
    source = await world.source()
    _, fatal = await world.add(source, "fatal", FATAL, media_type=wire.DOCX)
    good = [
        (await world.add(source, name, f"PK-{name}".encode(), media_type=wire.DOCX))[1]
        for name in ("b", "c", "d", "e")
    ]
    async with raw_server(ends_on_one_file) as base:
        adapter = OfficeServiceExtractor(base)
        for attempt in (1, 2, 3, 4):
            with pytest.raises(ExtractorUnavailable):
                await world.run(source, adapter, attempts=attempt)
        await world.run(source, adapter, attempts=5)

    links = await world.links()
    assert set(links) == set(good)
    assert await world.stalls() == {fatal: ("service_unavailable", "docling", 5)}
