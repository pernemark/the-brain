"""One revision to claims (M09-8 decisions 1 and 2): the file parser over its bytes and the text
parser over its document. Parsers run off the event loop. Parsed content is data: nothing in it is
fetched or opened (spec D11).

A blob the parse needs that cannot be read now raises :class:`SetAsideError` (M09-14 decision 1):
it is not a finding about the content."""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import dataclass
from uuid import UUID

from brain.core.content_store import BlobNotFound, ContentIntegrityError
from brain.core.engine_env import Env
from brain.extraction import extract_job
from brain.extraction.document import Document
from brain.extraction.document_policy import essence_of
from brain.extraction.extraction_store import blob_size
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.extractor_guard import run
from brain.extraction.records import RevisionExtraction, extraction_for, load_document
from brain.extraction.text_extractors import TextExtractor
from brain.references import (
    MAX_OPENAPI_BYTES,
    MAX_POM_BYTES,
    MAX_SQL_BYTES,
    Parsed,
    ParseRefused,
    Reference,
    parse_document,
    parse_openapi,
    parse_pom,
    parse_sql,
)
from brain.references.repo_path_policy import valid_repo_path
from brain.relationships import link_calc, link_targets
from brain.relationships.claims import Claim
from brain.relationships.link_store import AConn, Pending

_BOUNDS = {"maven": MAX_POM_BYTES, "openapi": MAX_OPENAPI_BYTES, "sql": MAX_SQL_BYTES}


class SetAsideError(Exception):
    """The revision cannot be parsed now; ``reason`` is ``blob_missing``, ``blob_damaged`` or
    ``result_unreadable``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one revision gives. ``refused`` is set only with ``file_parser``."""

    claims: tuple[Claim, ...]
    extraction_id: UUID | None
    file_parser: str | None
    refused: str | None
    truncated: bool


class _Blob:
    """The revision's source bytes, read at most once and only within a bound."""

    def __init__(self, env: Env, conn: AConn, content_hash: str) -> None:
        self._env, self._conn, self._hash = env, conn, content_hash
        self._content: bytes | None = None

    async def within(self, bound: int) -> bytes | None:
        """The bytes, or ``None`` when they are over ``bound`` (then nothing is read).
        ``SetAsideError`` when the blob has no recorded size, is gone or is damaged."""
        size = await blob_size(self._conn, self._hash)
        if size is None:
            raise SetAsideError("blob_missing")
        if size > bound:
            return None
        if self._content is None:
            try:
                self._content = await self._env.store.get(self._hash)
            except BlobNotFound:
                raise SetAsideError("blob_missing") from None
            except ContentIntegrityError:
                raise SetAsideError("blob_damaged") from None
        return self._content


def _run_file_parser(name: str, data: bytes, location: str) -> Parsed:
    if name == "maven":
        return parse_pom(data, path=location)
    if name == "openapi":
        return parse_openapi(data, path=location)
    return parse_sql(data)


async def _file_references(name: str, blob: _Blob, location: str) -> tuple[Parsed | None, str]:
    """The file parser's result, or ``None`` and the refusal reason."""
    if not valid_repo_path(location):
        return None, "path"
    data = await blob.within(_BOUNDS[name])
    if data is None:
        return None, "too_large"
    try:
        return await asyncio.to_thread(_run_file_parser, name, data, location), ""
    except ParseRefused as refusal:
        return None, refusal.reason


async def _raw_html(env: Env, blob: _Blob) -> Document | None:
    """The source text of an HTML page as blocks of lines, with numeric references decoded."""
    data = await blob.within(env.settings.max_item_bytes)
    if data is None:
        return None
    (selected,) = Extractors((TextExtractor(),)).candidates("text/plain")
    result = await run(
        selected,
        ExtractionRequest(data, "text/plain"),
        max_bytes=env.settings.max_item_bytes,
        timeout=extract_job.EXTRACT_TIMEOUT,
    )
    document = result.outcome
    if type(document) is not Document:
        return None
    return await asyncio.to_thread(_decoded, document)


def _decoded(document: Document) -> Document:
    elements = tuple(
        dataclasses.replace(element, text=link_targets.decode_numeric(element.text))
        for element in document.elements
    )
    return dataclasses.replace(document, elements=elements)


def _claim(pending: Pending, reference: Reference, *, from_html: bool = False) -> Claim | None:
    key = link_targets.target_key(
        reference.target, from_html=from_html, location=pending.location, base=pending.base
    )
    if key is None:
        return None
    predicate, method = link_calc.KINDS[reference.kind]
    return Claim(
        pending.asset_id, predicate, key, None, reference.anchor, method, reference.qualifier
    )


async def parse_revision(
    env: Env, conn: AConn, pending: Pending, project_keys: frozenset[str]
) -> Outcome:
    blob = _Blob(env, conn, pending.content_hash)
    async with conn.transaction():
        record: RevisionExtraction | None = await extraction_for(conn, pending.revision_id)
    claims: list[Claim | None] = []
    truncated = False
    refused: str | None = None
    name = link_calc.file_parser(pending.location)
    if name is not None:
        parsed, reason = await _file_references(name, blob, pending.location)
        if parsed is None:
            refused = reason
        else:
            truncated = parsed.truncated
            claims += [_claim(pending, reference) for reference in parsed.references]
    media_type = pending.media_type
    from_html = media_type is not None and essence_of(media_type) == "text/html"
    if from_html:
        document = await _raw_html(env, blob)
    elif record is None:
        document = None
    else:
        document = await load_document(env.store, record)
        if document is None and record.outcome == "extracted":
            raise SetAsideError("result_unreadable")
    if document is not None:
        text = await asyncio.to_thread(parse_document, document, project_keys=project_keys)
        truncated = truncated or text.truncated
        claims += [_claim(pending, ref, from_html=from_html) for ref in text.references]
    kept, cut = link_calc.cut_claims(claim for claim in claims if claim is not None)
    return Outcome(
        kept,
        None if record is None else record.extraction_id,
        name,
        refused,
        truncated or cut,
    )
