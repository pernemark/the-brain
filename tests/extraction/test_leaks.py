"""No value, text or exception text in any message (M07-1 criterion 12)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from brain.extraction import (
    Document,
    Element,
    ExtractionError,
    ExtractionFailure,
    ExtractionRequest,
    ExtractionResult,
    Extractors,
    LineAnchor,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
    anchor_text,
    decode,
    encode,
    parse_anchor,
    run,
    section_paths,
)
from tests.extraction.support import HASH, Adapter, result_of, sample_documents, selected

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-12"
P1 = PageAnchor(1, 1)


def canary_json(**changes: Any) -> bytes:
    data = json.loads(encode(result_of(sample_documents()["paged"])))
    for path, value in changes.items():
        target = data
        steps = path.split(".")
        for step in steps[:-1]:
            target = target[int(step) if step.isdigit() else step]
        target[int(steps[-1]) if steps[-1].isdigit() else steps[-1]] = value
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


class RaisingName:
    version = "1"
    family = "text"
    media_types = frozenset({"text/plain"})

    @property
    def name(self) -> str:
        raise RuntimeError(CANARY)

    async def extract(self, request: ExtractionRequest) -> Document:
        return Document("paged", ())


ATTEMPTS: dict[str, Callable[[], object]] = {
    "anchor text": lambda: parse_anchor(f"page={CANARY}"),
    "anchor text sheet": lambda: parse_anchor(f"sheet={CANARY}\n!A1"),
    "anchor text raw": lambda: parse_anchor(CANARY),
    "anchor of other kind": lambda: anchor_text(CANARY),  # type: ignore[arg-type]
    "sheet name control": lambda: SheetAnchor(f"{CANARY}\x00", 1, 1, 1, 1),
    "sheet name blank": lambda: SheetAnchor(" ", 1, 1, 1, 1),
    "sheet name long": lambda: SheetAnchor(CANARY * 30, 1, 1, 1, 1),
    "page": lambda: PageAnchor(CANARY, 1),  # type: ignore[arg-type]
    "slide": lambda: SlideAnchor(1, CANARY),  # type: ignore[arg-type]
    "section": lambda: SectionAnchor((CANARY,)),  # type: ignore[arg-type]
    "line": lambda: LineAnchor(CANARY, 1),  # type: ignore[arg-type]
    "section paths": lambda: section_paths((CANARY,)),  # type: ignore[arg-type]
    "element text nul": lambda: Element("text", P1, None, f"{CANARY}\x00"),
    "element text surrogate": lambda: Element("text", P1, None, f"{CANARY}\ud800"),
    "heading text": lambda: Element("heading", P1, None, CANARY, 9),
    "heading kind": lambda: Element(CANARY, P1, None, CANARY),
    "cell": lambda: Element("table", P1, None, "", None, ((CANARY, 1),)),  # type: ignore[arg-type]
    "cell nul": lambda: Element("table", P1, None, "", None, ((f"{CANARY}\x00",),)),
    "rows": lambda: Element("table", P1, None, CANARY, None, [(CANARY,)]),  # type: ignore[arg-type]
    "blank": lambda: Element("text", P1, None, " "),
    "section of element": lambda: Element("text", P1, CANARY, "t"),  # type: ignore[arg-type]
    "document layout": lambda: Document(CANARY, ()),
    "document wrong anchor": lambda: Document("slides", (Element("text", P1, None, CANARY),)),
    "document elements": lambda: Document("paged", (CANARY,)),  # type: ignore[arg-type]
    "part failure": lambda: PartFailure(P1, CANARY),
    "failure": lambda: ExtractionFailure(CANARY),
    "result": lambda: ExtractionResult(CANARY, "a/b", "x", "1", ExtractionFailure("corrupt")),
    "result media type": lambda: ExtractionResult(
        HASH, CANARY, "x", "1", ExtractionFailure("corrupt")
    ),
    "result extractor": lambda: ExtractionResult(
        HASH, "a/b", CANARY, "1", ExtractionFailure("corrupt")
    ),
    "result outcome": lambda: ExtractionResult(HASH, "a/b", "x", "1", CANARY),  # type: ignore[arg-type]
    "media type parameter": lambda: ExtractionRequest(b"", f"text/plain; x={CANARY}\n"),
    "media type": lambda: ExtractionRequest(b"", CANARY),
    "content": lambda: ExtractionRequest(CANARY, "text/plain"),  # type: ignore[arg-type]
    "adapter name raises": lambda: Extractors([RaisingName()]),
    "adapter list": lambda: Extractors(CANARY),  # type: ignore[arg-type]
    "invalid json around": lambda: decode(f'{CANARY}{{"'.encode()),
    "json text": lambda: decode(CANARY.encode()),
    "json bad hash": lambda: decode(canary_json(content_hash=CANARY)),
    "json bad media type": lambda: decode(canary_json(media_type=CANARY)),
    "json bad extractor": lambda: decode(canary_json(extractor=CANARY)),
    "json bad kind": lambda: decode(canary_json(**{"outcome.elements.0.kind": CANARY})),
    "json bad anchor": lambda: decode(canary_json(**{"outcome.elements.0.anchor": CANARY})),
    "json bad text": lambda: decode(canary_json(**{"outcome.elements.0.text": f"{CANARY}\u0000"})),
    "json bad layout": lambda: decode(canary_json(**{"outcome.layout": CANARY})),
    "json bad reason": lambda: decode(canary_json(**{"outcome.part_failures.0.reason": CANARY})),
    "json bad version": lambda: decode(canary_json(format=CANARY)),
    "json extra key": lambda: decode(canary_json(**{CANARY: 1})),
    "json non canonical": lambda: decode(canary_json().replace(b'"Title"', b'"Titl\\u0065"')),
    "json duplicate": lambda: decode(
        canary_json().replace(b'"format":1', f'"format":1,"format":"{CANARY}"'.encode())
    ),
}


@pytest.mark.parametrize("name", list(ATTEMPTS))
def test_no_error_carries_the_canary_a_cause_or_a_context(name: str) -> None:
    with pytest.raises(ExtractionError) as caught:
        ATTEMPTS[name]()
    error = caught.value
    assert CANARY not in str(error)
    assert CANARY not in repr(error)
    assert all(CANARY not in str(arg) for arg in error.args)
    assert error.__cause__ is None
    assert error.__context__ is None


async def test_failure_results_carry_no_canary() -> None:
    async def raise_it(_: ExtractionRequest) -> object:
        raise RuntimeError(CANARY)

    async def raise_group(_: ExtractionRequest) -> object:
        raise ExceptionGroup(CANARY, [ValueError(CANARY)])

    async def bad_value(_: ExtractionRequest) -> object:
        return CANARY

    adapters = [Adapter(raise_it), Adapter(raise_group), Adapter(bad_value)]
    media = "text/x-brain-test; note=" + CANARY
    for adapter in adapters:
        request = ExtractionRequest(CANARY.encode(), media)
        result = await run(selected(adapter), request, max_bytes=100, timeout=5)
        assert not result.ok
        assert CANARY not in repr(result)
        assert CANARY.encode() not in encode(result)
        outcome = result.outcome
        assert isinstance(outcome, ExtractionFailure)
        assert outcome.reason in ("extractor_error", "invalid_output")
    too_big = await run(
        selected(adapters[0]),
        ExtractionRequest(CANARY.encode(), media),
        max_bytes=3,
        timeout=5,
    )
    assert CANARY not in repr(too_big)
    assert CANARY.encode() not in encode(too_big)
